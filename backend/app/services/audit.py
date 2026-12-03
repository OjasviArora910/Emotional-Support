"""Request-scoped, data-minimizing audit collection."""
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from decimal import Decimal
import time
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import AuditOperation, AuditRequest, AuditSource, User
from app.db.session import make_engine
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
) -> None:
    context = _AUDIT_CONTEXT.get()
    if context is None:
        return
    safe_usage = {
        key: value for key in _USAGE_FIELDS
        if usage is not None and (value := _token_count(usage, key)) is not None
    }
    cost, partial = _estimate(model, operation, safe_usage)
    context.operations.append(OperationRecord(
        provider="gemini",
        operation=operation,
        model=model[:120],
        outcome=outcome[:32],
        provider_status=provider_status,
        usage_metadata=safe_usage,
        cost_estimate_usd=cost,
        estimate_partial=partial,
        latency_ms=max(0, latency_ms),
    ))


def persist_request(context: AuditContext, engine=None) -> bool:
    """Persist only route metadata, UUID sources and whitelisted usage counters."""
    route = context.route[:180]
    summary = sanitize_audit_summary(f"{context.method} {route}")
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
            decisions=sorted(context.decisions),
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
        db.commit()
    return True


def persist_anonymous_request(context: AuditContext) -> bool:
    """Keep anonymous requests, but never let a deleted actor be relabeled anonymous."""
    if context.actor_user_id is not None:
        return False
    return persist_request(context)
