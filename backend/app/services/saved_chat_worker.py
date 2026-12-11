"""Drain Saved Chat exchanges and retry Redis cleanup from PostgreSQL."""
import asyncio
import logging
import time
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app import main
from app.db.models import Conversation, SavedChatPurge
from app.db.session import make_engine, SessionLocal
from app.services import saved_chat_cache as cache
from app.services import metrics, telemetry
from app.services.audit import add_source, begin_request, end_request, persist_request, set_actor
from app.services.deletion import lock_active_user
from fastapi import HTTPException


logger = logging.getLogger("buddy.saved_chat_worker")


async def persist_one(redis, engine):
    started_ns = time.time_ns()
    member = cache.queued_member(redis)
    if member is None:
        return False
    user_key, conversation_key, request_id = member.split(":", 2)
    user_id, conversation_id = UUID(user_key), UUID(conversation_key)
    with SessionLocal(bind=engine) as db:
        try:
            user = lock_active_user(db, user_id)
        except HTTPException as exc:
            if exc.status_code != 410:
                raise
            cache.purge(redis, user_id, conversation_id)
            return True
        conversation = db.scalar(select(Conversation).where(
            Conversation.id == conversation_id, Conversation.user_id == user_id,
        ))
        if conversation is None:
            cache.purge(redis, user_id, conversation_id)
            return True
        exchange = cache.pending_exchange(redis, user_id, conversation_id, request_id)
        if exchange is None:
            # Another worker or deletion already handled the entry.
            cache.acknowledge(redis, member)
            return True
        parent, attributes = telemetry.worker_parent(exchange, started_ns)
        with telemetry.span("buddy.saved_chat.worker", attributes, parent=parent,
                            kind=telemetry.trace.SpanKind.CONSUMER, start_time=started_ns) as worker_span:
            started = time.perf_counter()
            prior = cache.saved_message(db, conversation_id, request_id)
            assistant = cache.saved_message(db, conversation_id, f"{request_id}:assistant")
            with telemetry.span("buddy.saved_chat.postgres_commit", {
                "buddy.operation": "commit",
            }, kind=telemetry.trace.SpanKind.CLIENT) as commit_span:
                try:
                    if assistant is None:
                        user_message, assistant = cache.persist_exchange(db, conversation, exchange, prior)
                        result = "committed"
                    else:
                        user_message = prior
                        db.commit()
                        result = "already_saved"
                except SQLAlchemyError:
                    if metrics.enabled():
                        metrics.COMMIT_FAILURES.inc()
                    raise
                if metrics.enabled():
                    metrics.COMMITS.labels(result).inc()
                commit_span.set_attribute("buddy.outcome", result)
            logger.info("saved_chat_persist outcome=committed elapsed_ms=%.3f", (time.perf_counter() - started) * 1000)

            # If an outage fallback won the database transaction, use its transcript
            # and let its original post-save logic own the side effects.
            if user_message is not None and assistant.created_at == datetime.fromisoformat(exchange["messages"][-1]["created_at"]):
                await _after_commit(db, engine, user, conversation, user_message, exchange)
            worker_span.set_attribute("buddy.outcome", "persisted")

    cache.acknowledge(redis, member)
    return True


async def _after_commit(db, engine, user, conversation, message, exchange):
    context, token = begin_request(exchange["audit_request_id"], "WORKER")
    context.status_code = 200
    context.route = "/chat"
    set_actor(user.id)
    add_source("conversation", conversation.id)
    add_source("message", message.id)
    try:
        if exchange["first_exchange"]:
            db.refresh(conversation)
            if conversation.title == main.DEFAULT_CONVERSATION_TITLE:
                await main._finish_conversation_title(
                    user.id, conversation.id, message.content, exchange["generate_title"],
                )
        if exchange["extract"] and main._memory_enabled(db, user):
            await main.process_one_pending_extraction(db, user)
    except Exception as exc:
        db.rollback()
        logger.warning("saved_chat_post_commit outcome=failed error_type=%s", type(exc).__name__)
    finally:
        try:
            if context.operations or context.decisions:
                persist_request(context, engine=engine)
        except Exception as exc:
            logger.warning("saved_chat_worker_audit outcome=failed error_type=%s", type(exc).__name__)
        finally:
            end_request(token)


def purge_one(redis, engine):
    with SessionLocal(bind=engine) as db:
        job = db.scalar(select(SavedChatPurge).order_by(SavedChatPurge.conversation_id)
                        .limit(1).with_for_update(skip_locked=True))
        if job is None:
            return False
        cache.finish_purge(db, redis, job)
        return True


async def run():
    if not cache.configured():
        raise SystemExit("Set the backend REDIS_URL before starting the Saved Chat worker.")
    engine = make_engine()
    try:
        metrics.start_worker_endpoint()
    except (OSError, ValueError) as exc:
        logger.warning("saved_chat_worker_metrics outcome=unavailable error_type=%s", type(exc).__name__)
    while True:
        try:
            redis = cache.client()
            cleaned = purge_one(redis, engine)
            persisted = await persist_one(redis, engine)
            if not (cleaned or persisted):
                await asyncio.sleep(0.25)
        except Exception as exc:
            logger.warning("saved_chat_worker outcome=retry error_type=%s", type(exc).__name__)
            await asyncio.sleep(1)


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
