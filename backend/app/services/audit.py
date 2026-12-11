"""Request-scoped, data-minimizing audit collection."""
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from decimal import Decimal
import time
import uuid

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db.models import AuditOperation, AuditRequest, AuditSource, User
from app.db.session import make_engine
from app.services import metrics, telemetry
from app.services.pii import sanitize_audit_summary
from app.services.pricing import PRICING_AS_OF, TOKEN_PRICES_PER_MILLION

_AUDIT_CONTEXT: ContextVar["AuditContext | None"] = ContextVar("buddy_audit_context", default=None)
_USAGE_FIELDS = (
    "promptTokenCount",
    "candidatesTokenCount",
    "thoughtsTokenCount",
    "totalTokenCount",
    "cachedContentTokenCount",
    "toolUsePromptTokenCount",
)


@dataclass
class OperationRecord:
    provider: str
    operation: str
    purpose: str
    model: str
    outcome: str
    provider_status: int | None
    usage_metadata: dict
    cost_estimate_usd: Decimal | None
    estimate_partial: bool
    latency_ms: int


@dataclass
class AuditContext:
    audit_id: uuid.UUID
    request_id: str
    method: str
    actor_user_id: uuid.UUID | None = None
    route: str = "unmatched"
    status_code: int | None = None
    latency_ms: int = 0
    sources: set[tuple[str, str]] = field(default_factory=set)
    decisions: set[str] = field(default_factory=set)
    operations: list[OperationRecord] = field(default_factory=list)
    stage_timings: dict[str, int | str] = field(default_factory=dict)
    final_outcome: str | None = None
    started_at_monotonic: float = field(default_factory=time.monotonic)


def begin_request(request_id: str, method: str) -> tuple[AuditContext, Token]:
    context = AuditContext(uuid.uuid4(), request_id, method)
    return context, _AUDIT_CONTEXT.set(context)


def end_request(token: Token) -> None:
    _AUDIT_CONTEXT.reset(token)


def set_actor(user_id: uuid.UUID) -> None:
    context = _AUDIT_CONTEXT.get()
    if context is not None:
        context.actor_user_id = user_id


def add_source(source_type: str, source_id: object | None) -> None:
    context = _AUDIT_CONTEXT.get()
    if context is not None and source_id is not None:
        context.sources.add((source_type[:40], str(source_id)[:128]))


def add_decision(decision: str) -> None:
    context = _AUDIT_CONTEXT.get()
    if context is not None:
        context.decisions.add(decision[:80])


def set_final_outcome(outcome: str) -> None:
    context = _AUDIT_CONTEXT.get()
    if context is not None:
        context.final_outcome = outcome[:48]
        context.decisions.add(f"chat_outcome_{outcome}"[:80])


def record_budget_rejection(purpose: str) -> None:
    add_decision(f"gemini_budget_rejected_{purpose}")


CHAT_STAGES = (
    "authentication_validation",
    "routing",
    "classification",
    "conversation_history",
    "memory_retrieval",
    "prompt_assembly",
    "reply_generation",
    "output_validation",
    "chat_persistence",
    "title_generation",
    "title_persistence",
    "memory_extraction_retry",
    "memory_extraction_post",
    "embedding",
    "audit_persistence",
)


def initialize_chat_timings() -> None:
    context = _AUDIT_CONTEXT.get()
    if context is not None:
        context.stage_timings.update({stage: "skipped" for stage in CHAT_STAGES})


def record_stage_timing(stage: str, duration_ms: int | str) -> None:
    context = _AUDIT_CONTEXT.get()
    if context is not None and stage in CHAT_STAGES:
        context.stage_timings[stage] = max(0, duration_ms) if isinstance(duration_ms, int) else duration_ms


@contextmanager
def timed_stage(stage: str):
    started = time.monotonic()
    try:
        yield
    finally:
        record_stage_timing(stage, int((time.monotonic() - started) * 1000))


def operation_summaries() -> list[str]:
    context = _AUDIT_CONTEXT.get()
    if context is None:
        return []
    return [
        f"{operation.purpose}:{operation.operation}:{operation.outcome}:{operation.latency_ms}ms"
        for operation in context.operations
    ]


def _decision_labels(context: AuditContext) -> list[str]:
    labels = set(context.decisions)
    labels.update(
        f"timing_{stage}_ms={duration}"
        for stage, duration in context.stage_timings.items()
    )
    return sorted(label[:80] for label in labels)


def _token_count(usage: dict, key: str) -> int | None:
    value = usage.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _estimate(model: str, operation: str, usage: dict) -> tuple[Decimal | None, bool]:
    prices = TOKEN_PRICES_PER_MILLION.get(model)
    input_tokens = _token_count(usage, "promptTokenCount")
    if prices is None or input_tokens is None:
        return None, True
    input_price, output_price = prices
    if operation == "embedContent":
        return (input_price * input_tokens / 1_000_000).quantize(Decimal("0.000000001")), False
    candidates = _token_count(usage, "candidatesTokenCount")
    thoughts = _token_count(usage, "thoughtsTokenCount")
    if candidates is None:
        return None, True
    output_tokens = candidates + (thoughts or 0)
    return (
        (input_price * input_tokens + output_price * output_tokens) / 1_000_000
    ).quantize(Decimal("0.000000001")), thoughts is None


def record_gemini_operation(
    operation: str,
    model: str,
    outcome: str,
    provider_status: int | None,
    usage: dict | None,
    latency_ms: int,
    purpose: str = "unspecified",
) -> None:
    context = _AUDIT_CONTEXT.get()
    if context is None:
        return
    safe_usage = {
        key: value for key in _USAGE_FIELDS
        if usage is not None and (value := _token_count(usage, key)) is not None
    }
    cost, partial = _estimate(model, operation, safe_usage)
    metrics.record_provider(purpose, safe_usage, cost, partial)
    if purpose in {"chat", "classifier"}:
        span = telemetry.trace.get_current_span()
        if span.is_recording():
            span.set_attributes({
                "buddy.outcome": outcome,
                "buddy.duration_ms": max(0, latency_ms),
                **{f"buddy.tokens.{key}": value for key, value in safe_usage.items() if value < 2**63},
            })
            if cost is not None:
                span.set_attributes({
                    "buddy.estimated_cost_usd": float(cost),
                    "buddy.cost_estimate_partial": partial,
                })
    context.operations.append(OperationRecord(
        provider="gemini",
        operation=operation,
        purpose=purpose[:24],
        model=model[:120],
        outcome=outcome[:32],
        provider_status=provider_status,
        usage_metadata=safe_usage,
        cost_estimate_usd=cost,
        estimate_partial=partial,
        latency_ms=max(0, latency_ms),
    ))
    context.decisions.add(f"gemini_{purpose[:16]}_{operation}_{outcome}"[:80])
    if purpose == "embedding":
        previous = context.stage_timings.get("embedding", 0)
        previous_ms = previous if isinstance(previous, int) else 0
        context.stage_timings["embedding"] = previous_ms + max(0, latency_ms)


def persist_request(context: AuditContext, engine=None) -> bool:
    """Persist only route metadata, UUID sources and whitelisted usage counters."""
    route = context.route[:180]
    summary = sanitize_audit_summary(f"{context.method} {route}")
    persistence_started = time.monotonic()
    with Session(engine or make_engine()) as db:
        if context.actor_user_id is not None and db.scalar(
            select(User.id).where(User.id == context.actor_user_id)
        ) is None:
            return False
        request = AuditRequest(
            id=context.audit_id,
            request_id=context.request_id,
            actor_user_id=context.actor_user_id,
            anonymous=context.actor_user_id is None,
            method=context.method[:10],
            route=route,
            summary=summary,
            status_code=context.status_code,
            latency_ms=context.latency_ms,
            decisions=_decision_labels(context),
        )
        db.add(request)
        db.flush()
        db.add_all([
            AuditSource(audit_request_id=context.audit_id, source_type=source_type, source_id=source_id)
            for source_type, source_id in sorted(context.sources)
        ])
        db.add_all([
            AuditOperation(
                audit_request_id=context.audit_id,
                provider=op.provider,
                operation=op.operation,
                model=op.model,
                outcome=op.outcome,
                provider_status=op.provider_status,
                usage_metadata=op.usage_metadata,
                cost_estimate_usd=op.cost_estimate_usd,
                estimate_partial=op.estimate_partial,
                pricing_as_of=PRICING_AS_OF,
                latency_ms=op.latency_ms,
            )
            for op in context.operations
        ])
        db.flush()
        db.commit()
        context.stage_timings["audit_persistence"] = max(
            0, int((time.monotonic() - persistence_started) * 1000)
        )
        context.latency_ms = max(
            0, int((time.monotonic() - context.started_at_monotonic) * 1000)
        )
        db.execute(
            update(AuditRequest)
            .where(AuditRequest.id == context.audit_id)
            .values(
                latency_ms=context.latency_ms,
                decisions=_decision_labels(context),
            )
        )
        db.commit()
    return True
