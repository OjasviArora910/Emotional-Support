"""Backend-only Gemini API client with a fixed destination and operation set."""
import os
import re
import threading
import time
from datetime import date, datetime, timezone
from typing import Literal
from urllib.parse import urlsplit

import httpx

from app.services import telemetry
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

    def reserve(self, limit: int, now: datetime | None = None) -> None:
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
            if self._reserved_calls >= limit:
                raise GeminiDailyCallLimitExceeded(
                    "Gemini daily provider-call limit reached; it resets at 00:00 UTC."
                )
            self._reserved_calls += 1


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
) -> httpx.Response:
    if purpose not in {"chat", "classifier"} or not telemetry.trace.get_current_span().is_recording():
        return await _post_json(purpose, operation, model, payload, timeout)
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
        return await _post_json(purpose, operation, model, payload, timeout)


async def _post_json(
    purpose: Purpose,
    operation: Operation,
    model: str,
    payload: dict,
    timeout: float,
) -> httpx.Response:
    """POST JSON only to the fixed Gemini host, without following redirects."""
    url = _endpoint(model, operation)
    _reject_tool_declarations(payload)
    key = api_key_for(purpose)
    if not key:
        raise RuntimeError(f"Gemini is not configured for {purpose}.")
    started = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            try:
                _daily_call_limiter.reserve(_configured_daily_call_limit())
            except GeminiDailyCallLimitExceeded:
                record_budget_rejection(purpose)
                if purpose in {"chat", "classifier"}:
                    telemetry.trace.get_current_span().set_attribute("buddy.outcome", "quota_rejected")
                raise
            response = await client.post(url, headers={"x-goog-api-key": key}, json=payload)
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
            record_gemini_operation(operation, model, "invalid_response", getattr(response, "status_code", None), None, int((time.monotonic() - started) * 1000), purpose=purpose)
            raise GeminiMalformedResponse("Invalid Gemini response.") from exc
        usage = body.get("usageMetadata")
        version = body.get("modelVersion")
        if purpose in {"chat", "classifier"} and isinstance(version, str) and _TELEMETRY_MODEL.fullmatch(version):
            telemetry.trace.get_current_span().set_attribute("buddy.model_version", version)
        record_gemini_operation(
            operation, model, outcome, getattr(response, "status_code", None),
            usage if isinstance(usage, dict) else None,
            int((time.monotonic() - started) * 1000),
            purpose=purpose,
        )
        if safety_stop:
            raise GeminiSafetyStop(safety_stop)
        return response
    except httpx.TimeoutException:
        record_gemini_operation(operation, model, "timeout", None, None, int((time.monotonic() - started) * 1000), purpose=purpose)
        raise
    except httpx.HTTPStatusError as exc:
        record_gemini_operation(operation, model, "provider_error", exc.response.status_code, None, int((time.monotonic() - started) * 1000), purpose=purpose)
        raise
    except httpx.HTTPError:
        record_gemini_operation(operation, model, "provider_error", None, None, int((time.monotonic() - started) * 1000), purpose=purpose)
        raise
