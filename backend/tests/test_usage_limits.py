import asyncio
import os
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient

from app import main
from app.db.models import User
from app.services import gemini_client
from app.services.audit import begin_request, end_request


class FakeDb:
    def scalar(self, _statement):
        return None

    def scalars(self, _statement):
        return []

    def add(self, _value):
        pass

    def flush(self):
        pass

    def commit(self):
        pass

    def execute(self, _statement, **_kwargs):
        pass

    def expire(self, _value):
        pass

    def refresh(self, _value):
        pass


def fake_provider_client(calls, include_usage=True):
    class Response:
        status_code = 200

        def __init__(self, value):
            self.value = value

        def raise_for_status(self):
            pass

        def json(self):
            return self.value

    class Client:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def post(self, url, **kwargs):
            calls.append((url, kwargs))
            key = kwargs["headers"]["x-goog-api-key"]
            text = "A supportive reply." if key == "chat-test" else "A calm title."
            value = {"candidates": [{"content": {"parts": [{"text": text}]}}]}
            if include_usage:
                value["usageMetadata"] = {"promptTokenCount": 3, "candidatesTokenCount": 4}
            return Response(value)

    return Client


class MessageLimitTests(unittest.TestCase):
    def setUp(self):
        main._rate_buckets.clear()
        self.client = TestClient(main.app)
        self.client.app.dependency_overrides[main.get_db] = lambda: FakeDb()

    def tearDown(self):
        self.client.app.dependency_overrides.clear()
        main._rate_buckets.clear()

    def test_quick_chat_default_limit_retry_after_and_slot_recovery(self):
        clock = Mock(return_value=100.0)
        with patch.dict(os.environ, {"QUICK_CHAT_MESSAGES_PER_MINUTE": ""}), \
             patch.object(main, "time", Mock(wraps=main.time, monotonic=clock)), \
             patch.object(main, "persist_request"), \
             patch.object(main, "_gemini", new=AsyncMock(return_value="A reply.")) as gemini, \
             patch.object(main, "classify_ambiguous_request", new_callable=AsyncMock) as classifier:
            payload = {"mode": "quick", "message": "I had a really rough day."}
            for _ in range(12):
                self.assertEqual(self.client.post("/chat", json=payload).status_code, 200)
            self.assertEqual(gemini.await_count, 12)
            gemini.reset_mock()

            clock.return_value = 142.25
            limited = self.client.post("/chat", json=payload, headers={"Origin": "http://localhost:3000"})
            self.assertEqual(limited.status_code, 429)
            self.assertEqual(limited.headers["Retry-After"], "18")
            self.assertIn("retry-after", limited.headers["Access-Control-Expose-Headers"].lower())
            self.assertEqual(limited.json(), {"detail": main.CHAT_MESSAGE_LIMIT_RESPONSE})
            gemini.assert_not_awaited()
            classifier.assert_not_awaited()

            clock.return_value = 160.0
            self.assertEqual(self.client.post("/chat", json=payload).status_code, 200)
            gemini.assert_awaited_once()

    def test_quick_chat_respects_override_and_keeps_crisis_response(self):
        with patch.dict(os.environ, {"QUICK_CHAT_MESSAGES_PER_MINUTE": "1"}), \
             patch.object(main, "persist_request"), \
             patch.object(main, "_gemini", new_callable=AsyncMock) as gemini:
            payload = {"mode": "quick", "message": "Hello"}
            self.assertEqual(self.client.post("/chat", json=payload).status_code, 200)
            self.assertEqual(self.client.post(
                "/chat", json=payload, headers={"X-Forwarded-For": "192.0.2.100", "X-Real-IP": "192.0.2.100"},
            ).status_code, 429)
            crisis = self.client.post("/chat", json={"mode": "quick", "message": "i want to commit suicide"})
            self.assertEqual(crisis.status_code, 200)
            self.assertTrue(crisis.json()["safety_notice"])
            self.assertEqual(crisis.json()["reply"], main.CRISIS)
            gemini.assert_not_awaited()

    def test_local_quick_allowance_only_applies_to_loopback_in_local_environment(self):
        for environment, host, allowed in (
            ("local", "127.0.0.1", 3),
            ("local", "::1", 3),
            ("local", "192.0.2.1", 1),
            ("production", "127.0.0.1", 1),
        ):
            with self.subTest(environment=environment, host=host), patch.dict(os.environ, {
                "BUDDY_ENV": environment,
                "QUICK_CHAT_MESSAGES_PER_MINUTE": "1",
                "BUDDY_LOCAL_QUICK_CHAT_MESSAGES_PER_MINUTE": "3",
            }):
                main._rate_buckets.clear()
                for _ in range(allowed):
                    self.assertEqual(main._consume_chat_message_slot("quick", None, host), 0)
                self.assertGreater(main._consume_chat_message_slot("quick", None, host), 0)

    def test_account_message_limit_is_per_verified_user(self):
        first_user = User(id=uuid.uuid4(), firebase_uid="first")
        second_user = User(id=uuid.uuid4(), firebase_uid="second")
        with patch.dict(os.environ, {
            "ACCOUNT_CHAT_MESSAGES_PER_MINUTE": "1",
            "BUDDY_ENV": "local",
            "BUDDY_LOCAL_QUICK_CHAT_MESSAGES_PER_MINUTE": "90",
        }):
            self.assertEqual(main._consume_chat_message_slot("account", first_user, "same-ip"), 0)
            self.assertGreater(main._consume_chat_message_slot("account", first_user, "same-ip"), 0)
            self.assertEqual(main._consume_chat_message_slot("account", second_user, "same-ip"), 0)


class DailyProviderCallLimitTests(unittest.TestCase):
    def test_utc_day_reset_is_calendar_based(self):
        limiter = gemini_client.DailyProviderCallLimiter()
        before_midnight = datetime(2026, 12, 3, 23, 59, tzinfo=timezone.utc)
        after_midnight = before_midnight + timedelta(minutes=1)
        limiter.reserve(1, before_midnight)
        with self.assertRaises(gemini_client.GeminiDailyCallLimitExceeded):
            limiter.reserve(1, before_midnight)
        limiter.reserve(1, after_midnight)

    def test_one_saved_chat_reserves_for_reply_and_title(self):
        calls = []
        persisted = {}
        user = User(id=uuid.uuid4(), firebase_uid="verified-user", display_name="Buddy user")
        now = main.datetime.now(main.timezone.utc)
        conversation = SimpleNamespace(
            id=uuid.uuid4(),
            user_id=user.id,
            title=main.DEFAULT_CONVERSATION_TITLE,
            created_at=now,
            updated_at=now,
        )
        client = TestClient(main.app)
        client.app.dependency_overrides[main.get_db] = lambda: FakeDb()
        client.app.dependency_overrides[main.optional_chat_user] = lambda: user
        main._rate_buckets.clear()

        env = {
            "GEMINI_DAILY_CALL_LIMIT": "2",
            "GEMINI_CHAT_API_KEY": "chat-test",
            "GEMINI_TITLE_API_KEY": "title-test",
            "GEMINI_MEMORY_API_KEY": "memory-test",
            "ACCOUNT_CHAT_MESSAGES_PER_MINUTE": "10",
        }
        try:
            with patch.dict(os.environ, env), \
                 patch.object(gemini_client, "_daily_call_limiter", gemini_client.DailyProviderCallLimiter()), \
                 patch.object(gemini_client.httpx, "AsyncClient", fake_provider_client(calls)), \
                 patch.object(main, "_owned", return_value=conversation), \
                 patch.object(main, "_memory_enabled", return_value=False), \
                 patch.object(main, "lock_active_user"), \
                 patch.object(main, "persist_request", side_effect=lambda context: persisted.update(context=context)):
                response = client.post(
                    "/chat",
                    json={
                        "mode": "account",
                        "message": "Can you help me talk through my day?",
                        "conversation_id": str(conversation.id),
                    },
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["reply"], "A supportive reply.")
                self.assertEqual(len(calls), 2)
                self.assertEqual(
                    [operation.purpose for operation in persisted["context"].operations],
                    ["chat", "title"],
                )
                self.assertTrue(all(
                    operation.operation == "generateContent"
                    for operation in persisted["context"].operations
                ))
                self.assertIn("chat_outcome_reply_returned", persisted["context"].decisions)

                with self.assertRaises(gemini_client.GeminiDailyCallLimitExceeded):
                    asyncio.run(gemini_client.post_json(
                        "memory", "generateContent", "gemini-2.5-flash", {}, 5
                    ))
                self.assertEqual(len(calls), 2)
        finally:
            client.app.dependency_overrides.clear()
            main._rate_buckets.clear()

    def test_fixed_refusal_does_not_reserve_a_provider_call(self):
        calls = []
        client = TestClient(main.app)
        client.app.dependency_overrides[main.get_db] = lambda: FakeDb()
        main._rate_buckets.clear()
        try:
            with patch.dict(os.environ, {
                "GEMINI_DAILY_CALL_LIMIT": "1",
                "GEMINI_CHAT_API_KEY": "chat-test",
                "QUICK_CHAT_MESSAGES_PER_MINUTE": "5",
            }), patch.object(gemini_client, "_daily_call_limiter", gemini_client.DailyProviderCallLimiter()), \
                 patch.object(gemini_client.httpx, "AsyncClient", fake_provider_client(calls)), \
                 patch.object(main, "persist_request"):
                response = client.post(
                    "/chat",
                    json={"mode": "quick", "message": "Can you do my calculus homework?"},
                )
                self.assertEqual(response.status_code, 200)
                self.assertIn("homework", response.json()["reply"].lower())
                self.assertEqual(calls, [])

                asyncio.run(gemini_client.post_json(
                    "chat", "generateContent", "gemini-2.5-flash", {}, 5
                ))
                self.assertEqual(len(calls), 1)
        finally:
            client.app.dependency_overrides.clear()
            main._rate_buckets.clear()

    def test_daily_limit_rejection_and_missing_usage_have_unknown_cost(self):
        calls = []
        audit_context, audit_token = begin_request("usage-limit-test", "POST")
        try:
            env = {
                "GEMINI_DAILY_CALL_LIMIT": "1",
                "GEMINI_CHAT_API_KEY": "chat-test",
            }
            with patch.dict(os.environ, env), \
                 patch.object(gemini_client, "_daily_call_limiter", gemini_client.DailyProviderCallLimiter()), \
                 patch.object(gemini_client.httpx, "AsyncClient", fake_provider_client(calls, include_usage=False)):
                asyncio.run(gemini_client.post_json(
                    "chat", "generateContent", "gemini-2.5-flash", {}, 5
                ))
                with self.assertRaises(gemini_client.GeminiDailyCallLimitExceeded):
                    asyncio.run(gemini_client.post_json(
                        "chat", "generateContent", "gemini-2.5-flash", {}, 5
                    ))

            self.assertEqual(len(calls), 1)
            self.assertEqual(
                [operation.outcome for operation in audit_context.operations],
                ["success"],
            )
            self.assertIn("gemini_budget_rejected_chat", audit_context.decisions)
            for operation in audit_context.operations:
                self.assertEqual(operation.usage_metadata, {})
                self.assertIsNone(operation.cost_estimate_usd)
                self.assertTrue(operation.estimate_partial)
        finally:
            end_request(audit_token)
