"""Low-cardinality development metrics for the chat API and Saved Chat worker."""
import os
import time

from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest, start_http_server
from prometheus_client.core import GaugeMetricFamily
from redis.exceptions import RedisError

from app.services import saved_chat_cache


REGISTRY = CollectorRegistry()
HTTP_BUCKETS = (.01, .025, .05, .1, .25, .5, 1, 2.5, 5, 10, 30, 60)
CHAT = Counter("buddy_chat_requests", "Completed POST /chat requests by Buddy outcome.",
               ("mode", "outcome", "status_class"), registry=REGISTRY)
RESPONSE = Histogram("buddy_chat_response_seconds", "Chat time before response send.",
                     ("mode",), buckets=HTTP_BUCKETS, registry=REGISTRY)
STAGE = Histogram("buddy_chat_stage_seconds", "Chat stages with a recorded elapsed time.",
                  ("mode", "stage"), buckets=HTTP_BUCKETS, registry=REGISTRY)
RETRIEVAL = Counter("buddy_retrieval", "Attempted retrievals by source and hit or miss.",
                    ("source", "result"), registry=REGISTRY)
TOKENS = Counter("buddy_gemini_tokens", "Provider-reported token counts by usage field.",
                 ("purpose", "kind"), registry=REGISTRY)
COST = Counter("buddy_gemini_estimated_cost_usd", "Known estimated Gemini cost in USD.",
               ("purpose", "coverage"), registry=REGISTRY)
UNKNOWN_COST = Counter("buddy_gemini_unknown_cost_calls", "Recorded provider calls without a cost estimate.",
                       ("purpose",), registry=REGISTRY)
COMMITS = Counter("buddy_saved_chat_worker_commits", "Successful Saved Chat worker transactions.",
                  ("result",), registry=REGISTRY)
COMMIT_FAILURES = Counter("buddy_saved_chat_worker_commit_failures",
                          "Failed Saved Chat worker PostgreSQL transactions.", registry=REGISTRY)

_CHAT_OUTCOMES = frozenset({
    "authentication_required", "clarification", "clarification_returned", "crisis_response",
    "fixed_decline", "fixed_allowed_part", "fixed_greeting", "fixed_stop", "fixed_continuity",
    "fixed_information", "fixed_planning_help", "fixed_language_preference",
    "harm_to_others_response", "idempotent_replay", "message_rate_limited", "provider_daily_limit",
    "provider_safety_stop", "reply_returned", "save_failed", "saved_chat_guidance",
    "self_harm_safety_check",
})
_PURPOSES = frozenset({"chat", "classifier", "title", "memory", "embedding"})
_TOKEN_KINDS = {
    "promptTokenCount": "input",
    "candidatesTokenCount": "output",
    "thoughtsTokenCount": "thinking",
    "cachedContentTokenCount": "cached_input",
    "totalTokenCount": "total",
}


def enabled():
    return os.getenv("BUDDY_METRICS_ENABLED", "").lower() == "true"


def record_chat(mode, outcome, status, response_ms, stages):
    if not enabled():
        return
    mode = mode if mode in {"quick", "account"} else "unknown"
    if outcome not in _CHAT_OUTCOMES:
        if outcome and outcome.startswith("reply_generation_http_"):
            outcome = "reply_generation_error"
        else:
            outcome = "http_error" if status >= 400 else "other"
    CHAT.labels(mode, outcome, f"{status // 100}xx").inc()
    RESPONSE.labels(mode).observe(response_ms / 1000)
    for stage, elapsed_ms in stages.items():
        if type(elapsed_ms) is int:
            STAGE.labels(mode, stage).observe(elapsed_ms / 1000)


def record_retrieval(source, items):
    if enabled():
        RETRIEVAL.labels(source, "hit" if items else "miss").inc()


def record_provider(purpose, usage, cost, partial):
    if not enabled():
        return
    purpose = purpose if purpose in _PURPOSES else "other"
    for field, kind in _TOKEN_KINDS.items():
        if (count := usage.get(field)) is not None and count < 2**63:
            TOKENS.labels(purpose, kind).inc(count)
    if cost is None:
        UNKNOWN_COST.labels(purpose).inc()
    else:
        COST.labels(purpose, "partial" if partial else "complete").inc(float(cost))


class _QueueCollector:
    def collect(self):
        ready = saved_chat_cache.enabled() and saved_chat_cache.configured()
        if ready:
            try:
                pending, oldest = saved_chat_cache.queue_snapshot(saved_chat_cache.client())
            except RedisError:
                ready = False
        yield GaugeMetricFamily("buddy_redis_queue_up", "Whether the API can read the enabled Saved Chat queue.",
                                value=int(ready))
        if ready:
            age = max(0, time.time() - oldest / 1_000_000) if oldest is not None else 0
            yield GaugeMetricFamily("buddy_redis_pending_exchanges", "Pending Saved Chat exchanges.", value=pending)
            yield GaugeMetricFamily("buddy_redis_oldest_pending_seconds", "Age of the oldest pending exchange.",
                                    value=age)


_QUEUE_REGISTRY = CollectorRegistry()
_QUEUE_REGISTRY.register(_QueueCollector())


def render_api():
    return generate_latest(REGISTRY) + generate_latest(_QUEUE_REGISTRY)


def start_worker_endpoint():
    if enabled():
        return start_http_server(
            int(os.getenv("BUDDY_WORKER_METRICS_PORT", "9109")),
            addr=os.getenv("BUDDY_WORKER_METRICS_HOST", "127.0.0.1"),
            registry=REGISTRY,
        )
