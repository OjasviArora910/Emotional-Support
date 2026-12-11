import os
import unittest
from contextlib import contextmanager
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi.testclient import TestClient
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import main
from app.services import audit, gemini_client, metrics, telemetry
from test_chat_routing import FakeDb


@contextmanager
def exported_spans():
    exporter = InMemorySpanExporter()
    provider = TracerProvider(resource=Resource({"service.name": "buddy-test"}))
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    try:
        with patch.object(telemetry, "tracer", provider.get_tracer("buddy.chat")):
            yield exporter
    finally:
        provider.shutdown()


def mock_provider(*, responses=(), failure=None):
    client = MagicMock()
    client.__aenter__.return_value.post = AsyncMock(side_effect=failure or [
        httpx.Response(200, request=httpx.Request("POST", "https://example.invalid"), json=body)
        for body in responses
    ])
    return patch.object(gemini_client.httpx, "AsyncClient", return_value=client)


def print_trace(label, response, root):
    print(f"{label} request_id={response.headers['X-Request-ID']} "
          f"trace_id={root.context.trace_id:032x} status={response.status_code}")


class ChatTelemetryTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)
        self.enterContext(patch.dict(main.app.dependency_overrides, {main.get_db: FakeDb}))
        self.enterContext(patch.object(main, "persist_request"))
        self.enterContext(patch.object(main, "_consume_chat_message_slot", return_value=0))
        self.enterContext(patch.dict(os.environ, {
            "GEMINI_CHAT_API_KEY": "synthetic-provider-credential",
            "GEMINI_CLASSIFIER_API_KEY": "synthetic-provider-credential",
            "GEMINI_MODEL": "gemini-2.5-flash",
            "GEMINI_CLASSIFIER_MODEL": "gemini-2.5-flash",
        }))
        self.enterContext(patch.object(gemini_client._daily_call_limiter, "reserve"))

    def test_fixed_quick_refusal(self):
        with exported_spans() as exporter:
            response = self.client.post("/chat", json={"mode": "quick", "message": "Write Python code."})
        self.assertEqual(response.status_code, 200)
        routing, root = exporter.get_finished_spans()
        self.assertEqual((routing.name, root.name), ("buddy.chat.routing", "buddy.chat.request"))
        self.assertEqual(root.attributes["buddy.outcome"], "fixed_decline")
        self.assertEqual(root.attributes["buddy.request_id"], response.headers["X-Request-ID"])
        self.assertEqual(routing.parent.span_id, root.context.span_id)
        print_trace("Fixed Quick Chat refusal", response, root)

    def test_simulated_provider_timeout(self):
        with exported_spans() as exporter, mock_provider(failure=httpx.ReadTimeout("private-error-text")):
            response = self.client.post("/chat", json={"mode": "quick", "message": "I feel anxious."})
        self.assertEqual(response.status_code, 502)
        spans = {span.name: span for span in exporter.get_finished_spans()}
        provider = spans["buddy.gemini.generation"]
        root = spans["buddy.chat.request"]
        self.assertEqual(provider.attributes["buddy.outcome"], "timeout")
        self.assertGreaterEqual(provider.attributes["buddy.duration_ms"], 0)
        self.assertEqual(provider.events, ())
        self.assertNotIn(b"private-error-text", encode_spans(spans.values()).SerializeToString())
        self.assertEqual(provider.context.trace_id, root.context.trace_id)
        print_trace("Mocked Gemini timeout", response, root)

    def test_otlp_contains_only_metadata(self):
        response_body = {
            "candidates": [{"content": {"parts": [{"text": "synthetic-completion-text"}]}}],
            "modelVersion": "gemini-2.5-flash-001",
            "usageMetadata": {"promptTokenCount": 110, "candidatesTokenCount": 20,
                              "thoughtsTokenCount": 5, "privateAnnotation": "synthetic-provider-extra"},
        }
        classification = {
            "candidates": [{"content": {"parts": [
                {"text": '{"intent":"conversation","confidence":0.95}'},
            ]}}],
            "modelVersion": "gemini-2.5-flash-synthetic-model-identifier",
        }
        with (
            exported_spans() as exporter,
            mock_provider(responses=[classification, response_body]),
            patch.dict(audit.TOKEN_PRICES_PER_MILLION, {"gemini-2.5-flash": (Decimal("1"), Decimal("2"))}),
        ):
            response = self.client.post("/chat", headers={
                "X-Request-ID": "synthetic-caller-identifier",
                "traceparent": "00-11111111111111111111111111111111-2222222222222222-01",
                "baggage": "private=synthetic-baggage",
            }, json={
                "mode": "quick", "message": "synthetic-prompt-text",
                "quick_history": [{"role": "user", "content": "synthetic-transcript-text, example@example.test"}],
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["reply"], "synthetic-completion-text")
        spans = {span.name: span for span in exporter.get_finished_spans()}
        root = spans["buddy.chat.request"]
        self.assertIsNone(root.parent)
        self.assertNotIn("buddy.request_id", root.attributes)
        for name in ("routing", "prompt_assembly", "output_validation"):
            self.assertEqual(spans[f"buddy.chat.{name}"].parent.span_id, root.context.span_id)
        for purpose, version in (("classification", "classifier-v1"), ("generation", "reply-v2")):
            provider = spans[f"buddy.gemini.{purpose}"]
            self.assertEqual(provider.parent.span_id, root.context.span_id)
            self.assertEqual(provider.attributes["buddy.prompt_version"], version)
        generation = spans["buddy.gemini.generation"].attributes
        self.assertEqual(generation["buddy.model_version"], "gemini-2.5-flash-001")
        self.assertEqual(generation["buddy.tokens.promptTokenCount"], 110)
        self.assertGreater(generation["buddy.estimated_cost_usd"], 0)
        wire = encode_spans(spans.values()).SerializeToString()
        for secret in ("prompt-text", "transcript-text", "completion-text", "provider-credential",
                       "provider-extra", "caller-identifier", "baggage", "model-identifier"):
            self.assertNotIn(f"synthetic-{secret}".encode(), wire)
        self.assertNotIn(b"example@example.test", wire)
        self.assertNotIn(main.SYSTEM.encode(), wire)
