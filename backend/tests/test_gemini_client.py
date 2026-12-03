import asyncio
import os
import unittest
from unittest.mock import patch

from app.services import gemini_client
from app.services.audit import begin_request, end_request


class GeminiClientTests(unittest.TestCase):
    def test_only_fixed_gemini_host_and_two_operations_are_sent_without_redirects(self):
        calls = []

        class Response:
            def raise_for_status(self): pass
            def json(self): return {"usageMetadata": {"promptTokenCount": 2, "candidatesTokenCount": 3}}

        class Client:
            def __init__(self, **kwargs): calls.append(("client", kwargs))
            async def __aenter__(self): return self
            async def __aexit__(self, *_): pass
            async def post(self, url, **kwargs):
                calls.append((url, kwargs))
                return Response()

        audit_context, audit_token = begin_request("gemini-mock-request", "POST")
        try:
            with patch.dict(os.environ, {"GEMINI_CHAT_API_KEY": "chat-key", "GEMINI_EMBEDDING_API_KEY": "embed-key"}), \
                 patch.object(gemini_client.httpx, "AsyncClient", Client):
                asyncio.run(gemini_client.post_json("chat", "generateContent", "gemini-2.5-flash", {}, 5))
                asyncio.run(gemini_client.post_json("embedding", "embedContent", "gemini-embedding-001", {}, 5))
            self.assertEqual([operation.operation for operation in audit_context.operations], ["generateContent", "embedContent"])
            self.assertTrue(all(operation.usage_metadata["promptTokenCount"] == 2 for operation in audit_context.operations))
            self.assertTrue(all(operation.estimate_partial for operation in audit_context.operations))
        finally:
            end_request(audit_token)

        sent = [call for call in calls if isinstance(call[0], str) and call[0].startswith("https://")]
        self.assertEqual([call[0] for call in sent], [
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-001:embedContent",
        ])
        self.assertTrue(all(call[1]["headers"]["x-goog-api-key"] in {"chat-key", "embed-key"} for call in sent))
        self.assertTrue(all(call[1]["follow_redirects"] is False for call in calls if call[0] == "client"))

    def test_rejects_other_operations_models_and_tool_declarations_before_request(self):
        with patch.dict(os.environ, {"GEMINI_CHAT_API_KEY": "chat-key"}), \
             patch.object(gemini_client.httpx, "AsyncClient", side_effect=AssertionError("request must not be sent")):
            for operation, model, payload in (
                ("streamGenerateContent", "gemini-2.5-flash", {}),
                ("generateContent", "gemini-2.5-flash/attacker", {}),
                ("generateContent", "gemini-2.5-flash", {"tools": [{"functionDeclarations": []}]}),
                ("generateContent", "gemini-2.5-flash", {"nested": {"toolConfig": {}}}),
                ("generateContent", "gemini-2.5-flash", {"functionDeclarations": []}),
            ):
                with self.subTest(operation=operation, model=model, payload=payload):
                    with self.assertRaises(ValueError):
                        asyncio.run(gemini_client.post_json("chat", operation, model, payload, 5))

    def test_shared_key_fallback_can_be_disabled(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "shared-key", "GEMINI_DISABLE_SHARED_KEY_FALLBACK": "true"}, clear=True):
            self.assertIsNone(gemini_client.api_key_for("chat"))
        with patch.dict(os.environ, {"GEMINI_API_KEY": "shared-key", "GEMINI_CHAT_API_KEY": "chat-key", "GEMINI_DISABLE_SHARED_KEY_FALLBACK": "true"}, clear=True):
            self.assertEqual(gemini_client.api_key_for("chat"), "chat-key")
