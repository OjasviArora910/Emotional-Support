"""A stand-in for the Gemini HTTP endpoint, for tests only.

The application code is unchanged by it: requests are built, authenticated,
counted and parsed exactly as in production, but never leave the process.
"""
import json
import os
from contextlib import contextmanager
from unittest.mock import patch

import httpx

KEY = "synthetic-provider-credential"
REPLY = "That sounds like a lot to carry. Let's keep tonight simple. What would help most?"
_RealAsyncClient = httpx.AsyncClient


def _candidate(text: str, finish: str | None = "STOP") -> dict:
    candidate = {"content": {"role": "model", "parts": [{"text": text}]}}
    if finish:
        candidate["finishReason"] = finish
    return {"candidates": [candidate], "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5}}


def reply(request: httpx.Request) -> httpx.Response:
    """A successful classification or reply, streamed when the app asks for a stream."""
    config = json.loads(request.content).get("generationConfig", {})
    is_classifier = config.get("responseMimeType") == "application/json"
    if "streamGenerateContent" in request.url.path:
        pieces = [word + " " for word in REPLY.split()]
        pieces[-1] = pieces[-1].rstrip()
        events = [_candidate(piece, "STOP" if index == len(pieces) - 1 else None) for index, piece in enumerate(pieces)]
        return httpx.Response(200, text="".join(f"data: {json.dumps(event)}\n\n" for event in events))
    if is_classifier:
        return httpx.Response(200, json=_candidate(json.dumps({"intent": "conversation", "confidence": 0.98, "language": "en"})))
    return httpx.Response(200, json=_candidate(REPLY))


@contextmanager
def fake_gemini(handler=reply):
    """Yield the list of requests the app sent."""
    sent: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return handler(request)

    def client(*args, **kwargs):
        return _RealAsyncClient(*args, **{**kwargs, "transport": httpx.MockTransport(record), "trust_env": False})

    keys = {name: KEY for name in ("GEMINI_API_KEY", "GEMINI_CHAT_API_KEY", "GEMINI_CLASSIFIER_API_KEY")}
    with patch.dict(os.environ, keys), patch.object(httpx, "AsyncClient", client):
        yield sent
