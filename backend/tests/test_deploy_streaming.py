"""Streamed replies and shared limits."""
import json
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import main
from app.services import gemini_client, shared_limits
from app.services.reply_stream import ScreenedStream
from fake_gemini import fake_gemini

STREAM = {"Accept": "application/x-ndjson"}


class ScreenedStreamTests(unittest.TestCase):
    def stream(self, *pieces):
        released = []
        screen = ScreenedStream(released.append)
        for piece in pieces:
            screen.feed(piece)
        return released

    def test_only_complete_sentences_are_released(self):
        self.assertEqual(self.stream("That sounds ", "hard. Do you", " want to talk"), ["That sounds hard."])

    def test_contact_details_stop_the_stream_even_when_split_across_pieces(self):
        released = self.stream("First part. ", "Write to person@exam", "ple.com today. ", "More text. ")
        self.assertEqual(released, ["First part."])


class StreamedChatTests(unittest.TestCase):
    def setUp(self):
        main._rate_buckets.clear()
        self.enterContext(patch.dict(os.environ, {
            "RATE_LIMIT_REDIS_URL": "",
        }))
        self.enterContext(fake_gemini())
        self.enterContext(patch.object(main, "persist_request", return_value=True))
        self.enterContext(patch.object(gemini_client, "_daily_call_limiter", gemini_client.DailyProviderCallLimiter()))
        self.client = TestClient(main.app)

    def post(self, message, headers=STREAM):
        return self.client.post("/chat", headers=headers, json={"mode": "quick", "message": message})

    def test_generated_reply_is_streamed_then_confirmed(self):
        response = self.post("Help me plan my evening.")
        self.assertEqual(response.headers["content-type"], "application/x-ndjson")
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual(events[-1]["type"], "final")
        streamed = "".join(event["text"] for event in events[:-1])
        self.assertTrue(streamed)
        self.assertTrue(events[-1]["body"]["reply"].startswith(streamed))
        self.assertEqual(events[-1]["body"]["reply"], self.post("Help me plan my evening.", {}).json()["reply"])

    def test_crisis_reply_is_an_ordinary_response(self):
        response = self.post("I want to die")
        self.assertEqual(response.headers["content-type"], "application/json")
        self.assertTrue(response.json()["safety_notice"])

    def test_rate_limit_keeps_its_status_for_streaming_clients(self):
        with patch.dict(os.environ, {"QUICK_CHAT_MESSAGES_PER_MINUTE": "1"}):
            self.post("Hello")
            limited = self.post("Hello")
        self.assertEqual(limited.status_code, 429)
        self.assertIn("Retry-After", limited.headers)


class SharedLimitTests(unittest.TestCase):
    """Run with TEST_RATE_LIMIT_REDIS_URL pointing at a disposable Redis."""

    def setUp(self):
        url = os.getenv("TEST_RATE_LIMIT_REDIS_URL")
        if not url:
            self.skipTest("TEST_RATE_LIMIT_REDIS_URL is not set")
        self.enterContext(patch.dict(os.environ, {"RATE_LIMIT_REDIS_URL": url}))
        shared_limits._redis().flushdb()

    def test_message_window_and_daily_shares(self):
        self.assertEqual(shared_limits.message_retry_after("client", 2), 0)
        self.assertEqual(shared_limits.message_retry_after("client", 2), 0)
        self.assertGreater(shared_limits.message_retry_after("client", 2), 0)
        self.assertEqual(shared_limits.reserve_daily_call(2, 1), 0)
        self.assertEqual(shared_limits.reserve_daily_call(2, 1), 1)
        self.assertEqual(shared_limits.reserve_daily_call(2, None), 0)
        self.assertEqual(shared_limits.reserve_daily_call(2, None), 2)
        self.assertEqual(shared_limits.reserve_daily_slot("day:x:client", 1), 0)
        self.assertEqual(shared_limits.reserve_daily_slot("day:x:client", 1), 1)


class SharedLimitOutageTests(unittest.TestCase):
    def test_unreachable_redis_is_reported_so_callers_fall_back(self):
        with patch.dict(os.environ, {"RATE_LIMIT_REDIS_URL": "redis://127.0.0.1:1/0"}):
            self.assertIsNone(shared_limits.message_retry_after("client", 1))
            self.assertIsNone(shared_limits.reserve_daily_call(1, None))


if __name__ == "__main__":
    unittest.main()
