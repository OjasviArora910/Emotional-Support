"""Rate and daily-call counters shared by every API process, kept in Redis.

Used only when RATE_LIMIT_REDIS_URL is set. Callers fall back to their in-process
counters when Redis is unreachable, so an outage never removes the limits.
"""
import hashlib
import logging
import os
from datetime import datetime, timezone
from functools import lru_cache
from uuid import uuid4

from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry

logger = logging.getLogger("buddy.limits")

# Sliding window on the Redis clock. Returns 0, or the seconds until a slot opens.
_WINDOW = """
local now = redis.call('TIME')
local ms = now[1] * 1000 + math.floor(now[2] / 1000)
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ms - 60000)
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[1]) then
    local oldest = redis.call('ZRANGE', KEYS[1], -tonumber(ARGV[1]), -tonumber(ARGV[1]), 'WITHSCORES')
    return math.max(1, math.ceil((60000 - (ms - tonumber(oldest[2]))) / 1000))
end
redis.call('ZADD', KEYS[1], ms, ARGV[2])
redis.call('PEXPIRE', KEYS[1], 60000)
return 0
"""

# 0 reserved, 1 signed-out share spent, 2 daily budget spent. ARGV[2] < 0 means signed in.
_DAILY = """
local anonymous = tonumber(ARGV[2])
if anonymous >= 0 and tonumber(redis.call('GET', KEYS[2]) or '0') >= anonymous then return 1 end
if tonumber(redis.call('GET', KEYS[1]) or '0') >= tonumber(ARGV[1]) then return 2 end
redis.call('INCR', KEYS[1])
redis.call('EXPIRE', KEYS[1], 172800)
if anonymous >= 0 then
    redis.call('INCR', KEYS[2])
    redis.call('EXPIRE', KEYS[2], 172800)
end
return 0
"""


# 0 reserved, 1 spent.
_SLOT = """
if tonumber(redis.call('GET', KEYS[1]) or '0') >= tonumber(ARGV[1]) then return 1 end
redis.call('INCR', KEYS[1])
redis.call('EXPIRE', KEYS[1], 172800)
return 0
"""


def configured() -> bool:
    return bool(os.getenv("RATE_LIMIT_REDIS_URL", "").strip())


@lru_cache(maxsize=1)
def _client(url: str) -> Redis:
    try:
        return Redis.from_url(url, socket_connect_timeout=0.3, socket_timeout=0.3, retry=Retry(NoBackoff(), 0))
    except (ValueError, TypeError):
        raise RedisError("Invalid rate limit Redis configuration") from None


def _redis() -> Redis:
    return _client(os.getenv("RATE_LIMIT_REDIS_URL", "").strip())


def message_retry_after(bucket: str, limit: int) -> int | None:
    """Consume one message slot. None means Redis is unavailable."""
    key = "buddy:limit:message:" + hashlib.sha256(bucket.encode()).hexdigest()  # no raw IPs stored
    try:
        return int(_redis().eval(_WINDOW, 1, key, limit, uuid4().hex))
    except RedisError:
        logger.warning("shared_limit outcome=redis_unavailable kind=message")
        return None


def reserve_daily_slot(bucket: str, limit: int) -> int | None:
    """Count one action in a dated bucket. None means Redis is unavailable."""
    key = "buddy:limit:slot:" + hashlib.sha256(bucket.encode()).hexdigest()
    try:
        return int(_redis().eval(_SLOT, 1, key, limit))
    except RedisError:
        logger.warning("shared_limit outcome=redis_unavailable kind=slot")
        return None


def reserve_daily_call(limit: int, anonymous_limit: int | None) -> int | None:
    """Reserve one provider call. None means Redis is unavailable."""
    day = datetime.now(timezone.utc).date().isoformat()
    prefix = f"buddy:limit:gemini:{day}"
    try:
        return int(_redis().eval(
            _DAILY, 2, f"{prefix}:all", f"{prefix}:anonymous",
            limit, -1 if anonymous_limit is None else anonymous_limit,
        ))
    except RedisError:
        logger.warning("shared_limit outcome=redis_unavailable kind=daily")
        return None
