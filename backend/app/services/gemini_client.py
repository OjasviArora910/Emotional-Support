"""Backend-only Gemini API client with a fixed destination and operation set."""
import json
import os
import re
import ssl
import threading
import time
from contextvars import ContextVar
from datetime import date, datetime, timezone
from functools import lru_cache, partial
from typing import Literal
from urllib.parse import urlsplit

import httpx
from starlette.concurrency import run_in_threadpool

from app.services import shared_limits, telemetry
from app.services.audit import record_budget_rejection, record_gemini_operation

Purpose = Literal["chat", "title", "memory", "embedding", "classifier"]
Operation = Literal["generateContent", "embedContent"]
GEMINI_HOST = "generativelanguage.googleapis.com"
_PURPOSE_KEYS = {
    "chat": "GEMINI_CHAT_API_KEY",
    "title": "GEMINI_TITLE_API_KEY",
    "memory": "GEMINI_MEMORY_API_KEY",
    "embedding": "GEMINI_EMBEDDING_API_KEY",
    "classifier": "GEMINI_CLASSIFIER_API_KEY",
}
_MODEL_PATTERN = re.compile(r"[A-Za-z0-9._-]+\Z")
_TELEMETRY_MODEL = re.compile(r"gemini-\d{1,3}(?:[.-]\d{1,4}){0,4}(?:-(?:flash|pro|lite|preview|exp|\d{1,4})){0,8}")
DEFAULT_DAILY_CALL_LIMIT = 1000
# Set per chat request, so signed-out traffic cannot spend the whole daily budget.
anonymous_caller: ContextVar[bool] = ContextVar("buddy_anonymous_caller", default=False)
_PROMPT_SAFETY_REASONS = {"SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "IMAGE_SAFETY"}
_CANDIDATE_SAFETY_REASONS = _PROMPT_SAFETY_REASONS | {"SPII"}
_SAFETY_STOP_CODES = {f"prompt_{reason.lower()}" for reason in _PROMPT_SAFETY_REASONS} | {
    f"candidate_{reason.lower()}" for reason in _CANDIDATE_SAFETY_REASONS
}


class GeminiDailyCallLimitExceeded(RuntimeError):
    """Raised when the process-local UTC-day provider-call budget is exhausted."""


class GeminiSafetyStop(ValueError):
    """A structured safety stop without provider text or user content."""

    def __init__(self, reason_code: str) -> None:
        self.reason_code = reason_code if reason_code in _SAFETY_STOP_CODES else "unspecified"
        super().__init__(self.reason_code)


class GeminiMalformedResponse(ValueError):
    """The provider reply did not have the expected JSON structure."""


def _safety_stop(body: dict) -> str | None:
    feedback = body.get("promptFeedback")
    reason = feedback.get("blockReason") if isinstance(feedback, dict) else None
    if isinstance(reason, str) and reason in _PROMPT_SAFETY_REASONS:
        return f"prompt_{reason.lower()}"
    candidates = body.get("candidates")
    if isinstance(candidates, list) and candidates and isinstance(candidates[0], dict):
        reason = candidates[0].get("finishReason")
        if isinstance(reason, str) and reason in _CANDIDATE_SAFETY_REASONS:
            return f"candidate_{reason.lower()}"
    return None


def chat_reply_text(body: dict) -> str:
    if not isinstance(body, dict):
        raise GeminiMalformedResponse("Invalid Gemini response object.")
    candidates = body.get("candidates", [])
    if not isinstance(candidates, list):
        raise GeminiMalformedResponse("Invalid Gemini candidates.")
    if not candidates:
        return ""
    candidate = candidates[0]
    if not isinstance(candidate, dict):
        raise GeminiMalformedResponse("Invalid Gemini candidate.")
    content = candidate.get("content", {})
    if not isinstance(content, dict) or not isinstance(parts := content.get("parts", []), list):
        raise GeminiMalformedResponse("Invalid Gemini content.")
    if any(not isinstance(part, dict) or not isinstance(part.get("text", ""), str) for part in parts):
        raise GeminiMalformedResponse("Invalid Gemini reply part.")
    return "".join(part.get("text", "") for part in parts).strip()


class DailyProviderCallLimiter:
    """Atomic per-process counter; suitable for single-worker local development only."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._day: date | None = None
        self._reserved_calls = 0
        self._anonymous_calls = 0

    def reserve(self, limit: int, now: datetime | None = None, anonymous_limit: int | None = None) -> None:
        if limit < 1:
            raise ValueError("Gemini daily call limit must be a positive integer.")
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("Gemini daily call limiter requires a timezone-aware clock.")
        current_day = current.astimezone(timezone.utc).date()
        with self._lock:
            if self._day != current_day:
                self._day = current_day
                self._reserved_calls = 0
                self._anonymous_calls = 0
            if anonymous_limit is not None and self._anonymous_calls >= anonymous_limit:
                raise GeminiDailyCallLimitExceeded(
                    "Gemini daily signed-out call limit reached; it resets at 00:00 UTC."
                )
            if self._reserved_calls >= limit:
                raise GeminiDailyCallLimitExceeded(
                    "Gemini daily provider-call limit reached; it resets at 00:00 UTC."
                )
            self._reserved_calls += 1
            if anonymous_limit is not None:
                self._anonymous_calls += 1


_daily_call_limiter = DailyProviderCallLimiter()


def _configured_daily_call_limit() -> int:
    raw_limit = os.getenv("GEMINI_DAILY_CALL_LIMIT", "").strip()
    if not raw_limit:
        return DEFAULT_DAILY_CALL_LIMIT
    try:
        limit = int(raw_limit)
    except ValueError as exc:
        raise RuntimeError("GEMINI_DAILY_CALL_LIMIT must be a positive integer.") from exc
    if limit < 1:
        raise RuntimeError("GEMINI_DAILY_CALL_LIMIT must be a positive integer.")
    return limit


def _configured_anonymous_limit() -> int | None:
    """None for signed-in callers; otherwise their shared slice (half by default)."""
    if not anonymous_caller.get():
        return None
    raw_limit = os.getenv("GEMINI_ANONYMOUS_DAILY_CALL_LIMIT", "").strip()
    if not raw_limit:
        return max(1, _configured_daily_call_limit() // 2)
    try:
        limit = int(raw_limit)
    except ValueError as exc:
        raise RuntimeError("GEMINI_ANONYMOUS_DAILY_CALL_LIMIT must be a positive integer.") from exc
    if limit < 1:
        raise RuntimeError("GEMINI_ANONYMOUS_DAILY_CALL_LIMIT must be a positive integer.")
    return limit


async def _reserve_daily_call() -> None:
    limit, anonymous_limit = _configured_daily_call_limit(), _configured_anonymous_limit()
    if shared_limits.configured():
        status = await run_in_threadpool(shared_limits.reserve_daily_call, limit, anonymous_limit)
        if status == 0:
            return
        if status is not None:
            raise GeminiDailyCallLimitExceeded("Gemini daily call limit reached; it resets at 00:00 UTC.")
    _daily_call_limiter.reserve(limit, anonymous_limit=anonymous_limit)


async def _stream_response(client, url: str, headers: dict, payload: dict, on_text) -> httpx.Response:
    """Read a streamed reply, then return it in the same shape as a normal response."""
    stream_url = url.removesuffix(":generateContent") + ":streamGenerateContent?alt=sse"
    pieces, finish, extra = [], None, {}
    async with client.stream("POST", stream_url, headers=headers, json=payload) as response:
        response.raise_for_status()
        async for line in response.aiter_lines():
            if not line.startswith("data:"):
                continue
            try:
                chunk = json.loads(line[5:])
            except ValueError as exc:
                raise GeminiMalformedResponse("Invalid Gemini stream.") from exc
            if not isinstance(chunk, dict):
                raise GeminiMalformedResponse("Invalid Gemini stream chunk.")
            if isinstance(error := chunk.get("error"), dict):
                # A failure after the stream opened: report it like an HTTP error.
                code = error.get("code") if isinstance(error.get("code"), int) else 502
                request = httpx.Request("POST", url)
                raise httpx.HTTPStatusError(
                    "Gemini stream reported an error.", request=request,
                    response=httpx.Response(code, request=request),
                )
            extra.update({key: chunk[key] for key in ("promptFeedback", "usageMetadata", "modelVersion") if key in chunk})
            candidates = chunk.get("candidates")
            first = candidates[0] if isinstance(candidates, list) and candidates else {}
            if not isinstance(first, dict):
                raise GeminiMalformedResponse("Invalid Gemini candidate.")
            finish = first.get("finishReason") or finish
            content = first.get("content")
            parts = content.get("parts", []) if isinstance(content, dict) else []
            piece = "".join(
                part["text"] for part in parts if isinstance(part, dict) and isinstance(part.get("text"), str)
            )
            pieces.append(piece)
            if not _safety_stop(chunk):
                on_text(piece)
    if finish is None and "promptFeedback" not in extra:
        raise GeminiMalformedResponse("Gemini stream ended early.")
    candidate = {"content": {"parts": [{"text": "".join(pieces)}]}}
    if finish:
        candidate["finishReason"] = finish
    return httpx.Response(200, json={**extra, "candidates": [candidate]}, request=httpx.Request("POST", url))


def api_key_for(purpose: Purpose) -> str | None:
    """Prefer a purpose-specific key; allow the legacy shared key unless disabled."""
    specific_key = os.getenv(_PURPOSE_KEYS[purpose], "").strip()
    if specific_key:
        return specific_key
    disable_fallback = os.getenv("GEMINI_DISABLE_SHARED_KEY_FALLBACK", "false").strip().lower()
    if disable_fallback in {"1", "true", "yes", "on"}:
        return None
    shared_key = os.getenv("GEMINI_API_KEY", "").strip()
    return shared_key or None


@lru_cache(maxsize=1)
def _tls_context() -> ssl.SSLContext:
    """Verify Gemini's certificate against the operating system's trust store.

    The bundle shipped with httpx does not know certificate authorities that an
    organisation installs on its machines, so calls fail behind TLS inspection.
    """
    return ssl.create_default_context()


def _endpoint(model: str, operation: str) -> str:
    if operation not in {"generateContent", "embedContent"}:
        raise ValueError("Gemini operation is not allowed.")
    if not _MODEL_PATTERN.fullmatch(model):
        raise ValueError("Gemini model name is invalid.")
    url = f"https://{GEMINI_HOST}/v1beta/models/{model}:{operation}"
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != GEMINI_HOST or parsed.port is not None or parsed.username or parsed.password:
        raise ValueError("Gemini destination is not allowed.")
    return url


def _reject_tool_declarations(value: object) -> None:
    if isinstance(value, dict):
        if any(str(key).casefold() in {"tools", "toolconfig", "functiondeclarations", "function_declarations"} for key in value):
            raise ValueError("Gemini tool declarations are not allowed.")
        for nested in value.values():
            _reject_tool_declarations(nested)
    elif isinstance(value, (list, tuple)):
        for nested in value:
            _reject_tool_declarations(nested)


async def post_json(
    purpose: Purpose,
    operation: Operation,
    model: str,
    payload: dict,
    timeout: float,
    on_text=None,
) -> httpx.Response:
    """With on_text, the reply is streamed and each piece of text is passed to it."""
    if purpose not in {"chat", "classifier"} or not telemetry.trace.get_current_span().is_recording():
        return await _post_json(purpose, operation, model, payload, timeout, on_text)
    with telemetry.span(
        "buddy.gemini.generation" if purpose == "chat" else "buddy.gemini.classification",
        {
            "buddy.operation": operation,
            "buddy.outcome": "error",
            "buddy.prompt_version": "reply-v2" if purpose == "chat" else "classifier-v1",
        },
        kind=telemetry.trace.SpanKind.CLIENT,
    ) as provider_span:
        if _TELEMETRY_MODEL.fullmatch(model):
            provider_span.set_attribute("buddy.model", model)
        return await _post_json(purpose, operation, model, payload, timeout, on_text)


async def _post_json(
    purpose: Purpose,
    operation: Operation,
    model: str,
    payload: dict,
    timeout: float,
    on_text=None,
) -> httpx.Response:
    """POST JSON only to the fixed Gemini host, without following redirects."""
    url = _endpoint(model, operation)
    _reject_tool_declarations(payload)
    key = api_key_for(purpose)
    if not key:
        raise RuntimeError(f"Gemini is not configured for {purpose}.")
    record = partial(record_gemini_operation, purpose=purpose)
    started = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, verify=_tls_context()) as client:
            try:
                await _reserve_daily_call()
            except GeminiDailyCallLimitExceeded:
                record_budget_rejection(purpose)
                if purpose in {"chat", "classifier"}:
                    telemetry.trace.get_current_span().set_attribute("buddy.outcome", "quota_rejected")
                raise
            headers = {"x-goog-api-key": key}
            if on_text is not None and operation == "generateContent":
                response = await _stream_response(client, url, headers, payload, on_text)
            else:
                response = await client.post(url, headers=headers, json=payload)
                response.raise_for_status()
        try:
            body = response.json()
            if not isinstance(body, dict):
                raise GeminiMalformedResponse("Invalid Gemini response object.")
            safety_stop = _safety_stop(body) if operation == "generateContent" else None
            outcome = "success"
            if safety_stop:
                outcome = "safety_stop"
            elif purpose == "chat" and operation == "generateContent" and not chat_reply_text(body):
                outcome = "empty_response"
        except ValueError as exc:
            record(operation, model, "invalid_response", getattr(response, "status_code", None), None, int((time.monotonic() - started) * 1000))
            raise GeminiMalformedResponse("Invalid Gemini response.") from exc
        usage = body.get("usageMetadata")
        version = body.get("modelVersion")
        if purpose in {"chat", "classifier"} and isinstance(version, str) and _TELEMETRY_MODEL.fullmatch(version):
            telemetry.trace.get_current_span().set_attribute("buddy.model_version", version)
        record(
            operation, model, outcome, getattr(response, "status_code", None),
            usage if isinstance(usage, dict) else None,
            int((time.monotonic() - started) * 1000),
        )
        if safety_stop:
            raise GeminiSafetyStop(safety_stop)
        return response
    except httpx.TimeoutException:
        record(operation, model, "timeout", None, None, int((time.monotonic() - started) * 1000))
        raise
    except httpx.HTTPStatusError as exc:
        record(operation, model, "provider_error", exc.response.status_code, None, int((time.monotonic() - started) * 1000))
        raise
    except httpx.HTTPError:
        record(operation, model, "provider_error", None, None, int((time.monotonic() - started) * 1000))
        raise
    except GeminiMalformedResponse:
        if on_text is not None:
            record(operation, model, "invalid_response", None, None, int((time.monotonic() - started) * 1000))
        raise
