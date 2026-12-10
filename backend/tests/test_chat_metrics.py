import os
import unittest
from decimal import Decimal
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from prometheus_client.parser import text_string_to_metric_families

from app import main
from app.services import audit, gemini_client
from test_chat_routing import FakeDb
from test_chat_telemetry import mock_provider


def metric_samples(response):
    return {
        (sample.name, frozenset(sample.labels.items())): sample.value
        for family in text_string_to_metric_families(response.text)
        for sample in family.samples
    }


def sample(samples, name, **labels):
    return samples.get((name, frozenset(labels.items())), 0)


class ChatMetricsTests(unittest.TestCase):
    def test_endpoint_disabled_by_default(self):
        with patch.dict(os.environ, {"BUDDY_METRICS_ENABLED": "false"}):
            self.assertEqual(TestClient(main.app).get("/metrics").status_code, 404)

    def test_chat_outcomes_latency_usage_and_privacy(self):
        client = TestClient(main.app)
        provider_reply = {
            "candidates": [{"content": {"parts": [{"text": "Synthetic private completion."}]}}],
            "usageMetadata": {"promptTokenCount": 110, "candidatesTokenCount": 20, "thoughtsTokenCount": 5},
        }
        with (
            patch.dict(main.app.dependency_overrides, {main.get_db: FakeDb}),
            patch.object(main, "persist_request"),
            patch.object(main, "_consume_chat_message_slot", return_value=True),
            patch.object(gemini_client._daily_call_limiter, "reserve"),
            patch.dict(os.environ, {
                "BUDDY_METRICS_ENABLED": "true",
                "GEMINI_CHAT_API_KEY": "synthetic-private-credential",
                "GEMINI_MODEL": "gemini-2.5-flash",
                "SAVED_CHAT_REDIS_ENABLED": "false",
            }),
            patch.dict(audit.TOKEN_PRICES_PER_MILLION, {"gemini-2.5-flash": (Decimal("1"), Decimal("2"))}),
        ):
            before = metric_samples(client.get("/metrics"))
            with mock_provider(responses=[provider_reply]):
                normal = client.post("/chat", json={"mode": "quick", "message": "I feel anxious."},
                                     headers={"X-Request-ID": "synthetic-private-request"})
            refusal = client.post("/chat", json={"mode": "quick", "message": "Write Python code."})
            with mock_provider(failure=httpx.ReadTimeout("synthetic-private-error")):
                timeout = client.post("/chat", json={"mode": "quick", "message": "I feel overwhelmed."})
            exposition = client.get("/metrics")
            after = metric_samples(exposition)
        self.assertEqual([normal.status_code, refusal.status_code, timeout.status_code], [200, 200, 502])

        def delta(name, **labels):
            return sample(after, name, **labels) - sample(before, name, **labels)

        for outcome, status_class in (("reply_returned", "2xx"), ("fixed_decline", "2xx"),
                                      ("reply_generation_error", "5xx")):
            self.assertEqual(delta("buddy_chat_requests_total", mode="quick", outcome=outcome,
                                   status_class=status_class), 1)
        self.assertEqual(delta("buddy_chat_response_seconds_count", mode="quick"), 3)
        for stage, count in (("routing", 3), ("prompt_assembly", 2), ("reply_generation", 2),
                             ("output_validation", 1), ("classification", 0), ("memory_retrieval", 0)):
            self.assertEqual(delta("buddy_chat_stage_seconds_count", mode="quick", stage=stage), count)
        self.assertEqual(delta("buddy_gemini_tokens_total", purpose="chat", kind="input"), 110)
        self.assertAlmostEqual(delta("buddy_gemini_estimated_cost_usd_total", purpose="chat",
                                     coverage="complete"), 0.00016)
        self.assertEqual(delta("buddy_gemini_unknown_cost_calls_total", purpose="chat"), 1)
        self.assertNotIn("buddy_redis_pending_exchanges", exposition.text)
        for value in ("synthetic-private", "Synthetic private", "I feel anxious", "Write Python code",
                      refusal.headers["X-Request-ID"], timeout.headers["X-Request-ID"]):
            self.assertNotIn(value, exposition.text)
        print("Quick Chat metrics: reply=1 refusal=1 timeout=1 response_samples=3 "
              "routing_samples=3 prompt_samples=2 output_validation_samples=1 "
              "input_tokens=110 fixture_cost_usd=0.00016 unknown_cost_calls=1")
