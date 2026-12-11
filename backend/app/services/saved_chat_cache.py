"""Redis active context and its independently retained persistence queue."""
import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from uuid import UUID, uuid4, uuid5

from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry
from sqlalchemy import or_, select

from app.db.models import Memory, Message, MemoryEvent


QUEUE = "buddy:saved-chat:v1:queue"
CONTEXT_MESSAGES = 19


def enabled():
    return os.getenv("SAVED_CHAT_REDIS_ENABLED", "").lower() == "true"


def configured():
    return bool(os.getenv("REDIS_URL"))


@lru_cache(maxsize=1)
def _client(url):
    try:
        return Redis.from_url(
            url, decode_responses=True, socket_connect_timeout=0.3,
            socket_timeout=0.3, retry=Retry(NoBackoff(), 0),
        )
    except (ValueError, TypeError):
        raise RedisError("Invalid Saved Chat Redis configuration") from None


def client():
    return _client(os.getenv("REDIS_URL", ""))


def _ttl():
    return max(1, int(os.getenv("SAVED_CHAT_CONTEXT_TTL_SECONDS", "1800")))


def _scope(user_id, conversation_id):
    return f"{user_id}:{conversation_id}"


def _keys(scope):
    prefix = f"buddy:saved-chat:v1:{scope}"
    return f"{prefix}:context", f"{prefix}:pending"


def _activity_key(user_id):
    return f"buddy:saved-chat:v1:{user_id}:activity"


def pending_activity(redis, user_id, limit):
    return {
        UUID(conversation_id): datetime.fromtimestamp(score / 1_000_000, tz=timezone.utc)
        for conversation_id, score in redis.zrevrange(_activity_key(user_id), 0, limit - 1, withscores=True)
    }


def _pack(message):
    return {
        "id": str(message.id),
        "role": message.role,
        "content": message.content,
        "client_request_id": message.client_request_id,
        "created_at": message.created_at.isoformat(),
    }


def _unpack(row):
    return Message(**{
        **row, "id": UUID(row["id"]), "created_at": datetime.fromisoformat(row["created_at"]),
    })


def merge(committed, pending, limit):
    """Newest first. A committed request takes precedence over its queue copy."""
    rows = {row.client_request_id or row.id: row for row in pending}
    rows.update({row.client_request_id or row.id: row for row in committed})
    return sorted(rows.values(), key=lambda row: (row.created_at, row.id), reverse=True)[:limit]


def pending_messages(redis, user_id, conversation_id):
    _, pending_key = _keys(_scope(user_id, conversation_id))
    return [
        _unpack(row)
        for value in redis.hvals(pending_key)
        for row in json.loads(value)["messages"]
    ]


def pending_exchange(redis, user_id, conversation_id, request_id):
    _, pending_key = _keys(_scope(user_id, conversation_id))
    value = redis.hget(pending_key, request_id)
    return json.loads(value) if value else None


def _recent_query(conversation_id, limit, before):
    query = select(Message).where(Message.conversation_id == conversation_id)
    if before is not None:
        query = query.where(Message.created_at < before)
    return query.order_by(Message.created_at.desc(), Message.id.desc()).limit(limit)


def recent(db, conversation_id, limit=CONTEXT_MESSAGES, before=None):
    return list(db.scalars(_recent_query(conversation_id, limit, before)))


def history_page(db, conversation_id, limit, before, pending):
    if not pending:
        return recent(db, conversation_id, limit, before)
    # Read the page and check copies of every pending request in one SQL
    # snapshot. A fallback may have committed a copy with a later timestamp.
    page_ids = _recent_query(conversation_id, limit, before).with_only_columns(Message.id)
    pending_ids = [row.client_request_id for row in pending]
    committed = list(db.scalars(select(Message).where(
        Message.conversation_id == conversation_id,
        or_(Message.id.in_(page_ids), Message.client_request_id.in_(pending_ids)),
    )))
    committed_ids = {row.client_request_id for row in committed}
    pending = [row for row in pending if row.client_request_id not in committed_ids]
    if before is not None:
        pending = [row for row in pending if row.created_at < before]
        committed = [row for row in committed if row.created_at < before]
    return merge(committed, pending, limit)


@dataclass
class Context:
    raw: str
    rows: list[Message]


def load_context(redis, db, conversation, *, seed=False):
    """Only seed a writable snapshot while holding the user's PostgreSQL lock."""
    key, _ = _keys(_scope(conversation.user_id, conversation.id))
    raw = redis.get(key)
    if raw:
        snapshot = json.loads(raw)
        if datetime.fromisoformat(snapshot["watermark"]) >= conversation.updated_at:
            return Context(raw, [_unpack(row) for row in snapshot["messages"]])
    pending = pending_messages(redis, conversation.user_id, conversation.id)
    rows = merge(recent(db, conversation.id), pending, CONTEXT_MESSAGES)
    raw = _snapshot(rows, conversation.updated_at)
    if seed:
        redis.set(key, raw, ex=_ttl())
    return Context(raw, rows)


def _snapshot(rows, watermark):
    return json.dumps({
        "generation": uuid4().hex,
        "watermark": watermark.isoformat(),
        "messages": [_pack(row) for row in rows],
    })


def build_exchange(conversation, request_id, message, reply, history, *, risk,
                   followup_id, followup_at, first_exchange, generate_title, extract, audit_request_id,
                   provider_stopped=False, safety_notice=None):
    sent_at = datetime.now(timezone.utc)
    previous = max((row.created_at for row in history), default=conversation.updated_at)
    sent_at = max(sent_at, previous + timedelta(microseconds=1))
    rows = [
        Message(id=uuid5(conversation.id, request_id), role="user", content=message,
                client_request_id=request_id, created_at=sent_at),
        Message(id=uuid5(conversation.id, f"{request_id}:assistant"), role="assistant",
                content=reply, client_request_id=f"{request_id}:assistant",
                created_at=sent_at + timedelta(microseconds=1)),
    ]
    return {
        "messages": [_pack(row) for row in rows],
        "risk": risk,
        "safety_notice": risk if safety_notice is None else safety_notice,
        "provider_stopped": provider_stopped,
        "followup_id": str(followup_id) if followup_id else None,
        "followup_at": followup_at.isoformat() if followup_at else None,
        "first_exchange": first_exchange,
        "generate_title": generate_title,
        "extract": extract,
        "audit_request_id": audit_request_id,
    }


# Check the snapshot again on the server so a delayed send cannot recreate a
# conversation which has already been purged. Queue members contain IDs only.
_ENQUEUE = """
local existing = redis.call('HGET', KEYS[2], ARGV[1])
if existing then return existing end
if redis.call('GET', KEYS[1]) ~= ARGV[2] then return false end
redis.call('HSET', KEYS[2], ARGV[1], ARGV[3])
redis.call('ZADD', KEYS[3], ARGV[4], ARGV[5])
redis.call('ZADD', KEYS[4], ARGV[4], ARGV[8])
redis.call('SET', KEYS[1], ARGV[6], 'EX', ARGV[7])
return ARGV[3]
"""


def enqueue(redis, conversation, request_id, context, exchange):
    scope = _scope(conversation.user_id, conversation.id)
    rows = [_unpack(row) for row in exchange["messages"]]
    updated = rows[-1].created_at
    snapshot = _snapshot(merge(context.rows, rows, CONTEXT_MESSAGES), updated)
    stored = redis.eval(
        _ENQUEUE, 4, *_keys(scope), QUEUE, _activity_key(conversation.user_id), request_id, context.raw,
        json.dumps(exchange), int(updated.timestamp() * 1_000_000),
        f"{scope}:{request_id}", snapshot, _ttl(), str(conversation.id),
    )
    return json.loads(stored) if stored else None


def queued_member(redis):
    members = redis.zrange(QUEUE, 0, 0)
    return members[0] if members else None


def queue_snapshot(redis):
    """Read size and oldest enqueue score atomically without fetching any exchanges."""
    with redis.pipeline() as pipeline:
        pending, oldest = pipeline.zcard(QUEUE).zrange(QUEUE, 0, 0, withscores=True).execute()
    return pending, oldest[0][1] if oldest else None


_ACKNOWLEDGE = """
redis.call('HDEL', KEYS[1], ARGV[1])
redis.call('ZREM', KEYS[2], ARGV[2])
if redis.call('HLEN', KEYS[1]) == 0 then
    redis.call('ZREM', KEYS[3], ARGV[3])
end
"""


def acknowledge(redis, member):
    user_id, conversation_id, request_id = member.split(":", 2)
    _, pending_key = _keys(_scope(user_id, conversation_id))
    redis.eval(_ACKNOWLEDGE, 3, pending_key, QUEUE, _activity_key(user_id),
               request_id, member, conversation_id)


_RESOLVE = """
local existing = redis.call('HGET', KEYS[2], ARGV[1])
if existing then return existing end
if redis.call('GET', KEYS[1]) == ARGV[2] then
    redis.call('DEL', KEYS[1])
end
return false
"""


def resolve_enqueue(redis, conversation, request_id, context):
    """Recover acceptance or invalidate the guard before falling back."""
    keys = _keys(_scope(conversation.user_id, conversation.id))
    value = redis.eval(_RESOLVE, 2, *keys, request_id, context.raw)
    return json.loads(value) if value else None


_PURGE = """
for _, request_id in ipairs(redis.call('HKEYS', KEYS[2])) do
    redis.call('ZREM', KEYS[3], ARGV[1] .. ':' .. request_id)
end
redis.call('ZREM', KEYS[4], ARGV[2])
return redis.call('DEL', KEYS[1], KEYS[2])
"""


def purge(redis, user_id, conversation_id):
    scope = _scope(user_id, conversation_id)
    redis.eval(_PURGE, 4, *_keys(scope), QUEUE, _activity_key(user_id), scope, str(conversation_id))


def saved_message(db, conversation_id, request_id):
    return db.scalar(select(Message).where(
        Message.conversation_id == conversation_id, Message.client_request_id == request_id,
    ))


def persist_exchange(db, conversation, exchange, prior=None):
    """Use the same transcript transaction for synchronous and queued saves."""
    user_message, assistant = [_unpack(row) for row in exchange["messages"]]
    if prior is None:
        user_message.conversation_id = conversation.id
        db.add(user_message)
    else:
        user_message = prior
    assistant.conversation_id = conversation.id
    db.add(assistant)
    conversation.updated_at = max(conversation.updated_at, assistant.created_at)
    if exchange["followup_id"]:
        followup = db.get(Memory, UUID(exchange["followup_id"]))
        if followup is not None and followup.user_id == conversation.user_id:
            followed_at = followup.last_followed_up_at
            followup_at = datetime.fromisoformat(exchange["followup_at"])
            if followed_at is None or followed_at < followup_at:
                followup.last_followed_up_at = followup_at
    if exchange["risk"] or exchange.get("provider_stopped"):
        reason = "safety_risk" if exchange["risk"] else "provider_safety_stop"
        db.add(MemoryEvent(
            user_id=conversation.user_id, memory_id=None, event_type="extraction_completed",
            event_metadata={"message_id": str(user_message.id), "outcomes": {"rejected": 1, "reason": reason}},
        ))
    db.commit()
    return user_message, assistant


def finish_purge(db, redis, job):
    purge(redis, job.user_id, job.conversation_id)
    db.delete(job)
    db.commit()
