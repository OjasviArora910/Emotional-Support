"""Metadata-only tracing for the chat request and its worker handoff."""
import os
import re
import time
from contextlib import contextmanager

from opentelemetry import context, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator


tracer = trace.NoOpTracer()
_propagator = TraceContextTextMapPropagator()
_uuid = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")


def configure():
    if not (os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")):
        return
    provider = TracerProvider(resource=Resource({"service.name": "buddy"}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    global tracer
    tracer = provider.get_tracer("buddy.chat")


@contextmanager
def span(name, attributes=None, *, parent=None, kind=trace.SpanKind.INTERNAL, start_time=None):
    with tracer.start_as_current_span(
        name, context=parent, kind=kind, attributes=attributes, start_time=start_time,
        record_exception=False, set_status_on_exception=False,
    ) as current:
        try:
            yield current
        except Exception:
            current.set_status(trace.StatusCode.ERROR)
            raise


def chat_request(audit_context, server_generated_id):
    attributes = {"buddy.audit_id": str(audit_context.audit_id), "http.request.method": "POST", "http.route": "/chat"}
    if server_generated_id:
        attributes["buddy.request_id"] = audit_context.request_id
    return span("buddy.chat.request", attributes, parent=context.Context(), kind=trace.SpanKind.SERVER)


def queued_correlation(exchange, audit_id, request_id):
    if not trace.get_current_span().is_recording():
        return
    carrier = {}
    _propagator.inject(carrier)
    metadata = {"traceparent": carrier["traceparent"], "submitted_ns": time.time_ns(), "audit_id": audit_id}
    # Only copy the middleware-generated request ID, never the caller's header.
    if request_id:
        metadata["request_id"] = request_id
    exchange["telemetry"] = metadata


def worker_parent(exchange, started_ns):
    metadata = exchange.get("telemetry")
    attributes = {"buddy.mode": "account", "buddy.operation": "persist_exchange"}
    if not isinstance(metadata, dict):
        return context.Context(), attributes
    traceparent = metadata.get("traceparent")
    parent = context.Context()
    if isinstance(traceparent, str):
        parent = _propagator.extract({"traceparent": traceparent}, context=parent)
    submitted = metadata.get("submitted_ns")
    if type(submitted) is int and submitted > 0:
        attributes["buddy.queue_wait_ms"] = max(0, started_ns - submitted) / 1_000_000
    attributes.update({
        f"buddy.{key}": value for key in ("audit_id", "request_id")
        if isinstance(value := metadata.get(key), str) and _uuid.fullmatch(value)
    })
    return parent, attributes
