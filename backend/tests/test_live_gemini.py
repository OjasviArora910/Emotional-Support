"""Live-provider behaviour: counting, failures and quota protection.

Only the network is faked (see fake_gemini); the client, counters and routes are real.
"""
import asyncio
import os
import ssl
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from app import main
from app.services import gemini_client
from fake_gemini import KEY, REPLY, fake_gemini
from fake_gemini import reply as success

PLAN = "Help me plan my evening."  # answered by the model without classification
VAGUE = "synthetic planning fragment"  # classified first, then answered
STREAM = {"Accept": "application/x-ndjson"}


def status(code, **headers):
    return lambda request: httpx.Response(code, headers=headers, json={"error": {"message": "provider detail"}})


def times_out(request):
    raise httpx.ReadTimeout("slow", request=request)


class LiveCase(unittest.TestCase):
    def setUp(self):
        main._rate_buckets.clear()
        self.enterContext(patch.dict(os.environ, {
            "BUDDY_ENV": "", "RATE_LIMIT_REDIS_URL": "", "GEMINI_DAILY_CALL_LIMIT": "100",
            "GEMINI_ANONYMOUS_DAILY_CALL_LIMIT": "", "QUICK_CHAT_MESSAGES_PER_MINUTE": "50",
            "QUICK_CHAT_MESSAGES_PER_DAY": "50",
        }))
        self.enterContext(patch.object(main, "persist_request", return_value=True))
        self.limiter = gemini_client.DailyProviderCallLimiter()
        self.enterContext(patch.object(gemini_client, "_daily_call_limiter", self.limiter))
        self.client = TestClient(main.app)

    def post(self, message, headers=None):
        return self.client.post("/chat", headers=headers or {}, json={"mode": "quick", "message": message})


class ProviderCallTests(LiveCase):
    def test_mock_setting_no_longer_changes_anything(self):
        with patch.dict(os.environ, {"BUDDY_MOCK_GEMINI": "true", "BUDDY_ENV": "local"}), fake_gemini() as sent:
            self.assertEqual(self.post(PLAN).json()["reply"], REPLY)
        self.assertEqual(sent[0].url.host, gemini_client.GEMINI_HOST)
        self.assertNotIn("gemini_mock", self.client.get("/health").json())

    def test_key_travels_only_in_the_request_header(self):
        with fake_gemini() as sent, self.assertLogs("buddy", level="INFO") as logs:
            response = self.post(PLAN)
        self.assertEqual(sent[0].headers["x-goog-api-key"], KEY)
        self.assertNotIn(KEY, str(sent[0].url) + response.text + str(response.headers) + "".join(logs.output))

    def test_certificates_are_always_verified(self):
        context = gemini_client._tls_context()
        self.assertEqual((context.verify_mode, context.check_hostname), (ssl.CERT_REQUIRED, True))

    def test_every_provider_request_is_counted_once(self):
        with fake_gemini() as sent:
            self.post(VAGUE)
            self.post(PLAN)
            self.post("I want to die")  # fixed safety reply, no provider call
        self.assertEqual(len(sent), 3)
        self.assertEqual((self.limiter._reserved_calls, self.limiter._anonymous_calls), (3, 3))

    def test_failed_requests_still_count(self):
        with fake_gemini(status(500)):
            self.post(PLAN)
        self.assertEqual(self.limiter._reserved_calls, 1)

    def test_spent_budget_sends_nothing(self):
        with patch.dict(os.environ, {"GEMINI_ANONYMOUS_DAILY_CALL_LIMIT": "1"}), fake_gemini() as sent:
            self.post(PLAN)
            response = self.post(PLAN)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"], main.GEMINI_DAILY_LIMIT_RESPONSE)
        self.assertEqual(len(sent), 1)


class ProviderFailureTests(LiveCase):
    CASES = (
        (status(429, **{"Retry-After": "7"}), 503, main.GEMINI_QUOTA_RESPONSE),
        (status(500), 502, main.GEMINI_FAILURE_RESPONSE),
        (status(403), 502, main.GEMINI_FAILURE_RESPONSE),
        (times_out, 502, main.GEMINI_TIMEOUT_RESPONSE),
    )

    def test_reply_and_classifier_failures_are_errors_not_canned_replies(self):
        for handler, code, detail in self.CASES:
            for message in (PLAN, VAGUE):
                with self.subTest(code=code, message=message), fake_gemini(handler):
                    response = self.post(message)
                    self.assertEqual((response.status_code, response.json()), (code, {"detail": detail}))
                    self.assertNotIn("provider detail", response.text)

    def test_upstream_quota_passes_on_retry_after(self):
        with fake_gemini(status(429, **{"Retry-After": "7"})):
            self.assertEqual(self.post(PLAN).headers["Retry-After"], "7")

    def test_streaming_client_gets_the_same_error(self):
        with fake_gemini(status(429)):
            response = self.post(PLAN, STREAM)
        self.assertEqual((response.status_code, response.json()["detail"]), (503, main.GEMINI_QUOTA_RESPONSE))

    def test_error_inside_an_open_stream_keeps_its_status(self):
        def quota_mid_stream(request):
            return httpx.Response(200, text='data: {"error": {"code": 429, "message": "provider detail"}}\n\n')

        with fake_gemini(quota_mid_stream):
            response = self.post(PLAN, STREAM)
        self.assertEqual((response.status_code, response.json()["detail"]), (503, main.GEMINI_QUOTA_RESPONSE))

    def test_possible_risk_is_still_answered_when_the_classifier_is_down(self):
        with fake_gemini(status(429)), patch.object(main, "has_risk_hint", return_value=True):
            response = self.post(VAGUE)
        self.assertEqual(response.status_code, 200)
        self.assertIn("?", response.json()["reply"])

    def test_missing_key_is_an_error(self):
        names = ("GEMINI_API_KEY", "GEMINI_CHAT_API_KEY", "GEMINI_CLASSIFIER_API_KEY")
        with patch.dict(os.environ, {name: "" for name in names}):
            for message in (PLAN, VAGUE):
                self.assertIn(self.post(message).status_code, {502, 503})


class DailyCapTests(LiveCase):
    def test_signed_out_daily_cap_stops_calls_but_not_safety_replies(self):
        with patch.dict(os.environ, {"QUICK_CHAT_MESSAGES_PER_DAY": "2"}), fake_gemini() as sent:
            self.post(PLAN)
            self.post(PLAN)
            limited = self.post(PLAN)
            crisis = self.post("I want to die")
        self.assertEqual(limited.status_code, 429)
        self.assertIn("without an account", limited.json()["detail"])
        self.assertNotIn("Retry-After", limited.headers)
        self.assertTrue(crisis.json()["safety_notice"])
        self.assertEqual(len(sent), 2)

    def test_each_account_has_its_own_daily_cap(self):
        first, second = SimpleNamespace(id=uuid.uuid4()), SimpleNamespace(id=uuid.uuid4())
        with patch.dict(os.environ, {"ACCOUNT_CHAT_MESSAGES_PER_DAY": "1"}):
            allowed = [asyncio.run(main._daily_chat_allowed("account", user, None)) for user in (first, first, second)]
            asyncio.run(main._limit_embedding_calls(first))
            with self.assertRaises(main.HTTPException) as limited:
                asyncio.run(main._limit_embedding_calls(first))
        self.assertEqual(allowed, [True, False, True])
        self.assertEqual(limited.exception.status_code, 429)

    def test_ipv6_addresses_share_a_subnet_bucket(self):
        self.assertEqual(main._client_key("2001:db8:1:2::1"), main._client_key("2001:db8:1:2:ffff::9"))
        self.assertNotEqual(main._client_key("2001:db8:1:2::1"), main._client_key("2001:db8:1:3::1"))
        self.assertEqual(main._client_key("::ffff:203.0.113.5"), "203.0.113.5")

    def test_yesterdays_counts_are_dropped(self):
        main._rate_buckets["day:2000-01-01:old"].append(0.0)
        self.assertTrue(main._consume_daily_slot("client", 1))
        self.assertFalse(main._consume_daily_slot("client", 1))
        self.assertNotIn("day:2000-01-01:old", main._rate_buckets)


if __name__ == "__main__":
    unittest.main()
