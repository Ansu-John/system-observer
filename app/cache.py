"""Redis-based caching and request-throttling layer.

Key design
----------
* Cache key: ``SHA256(metric_name:start_time:end_time:window_size:threshold)``
* Throttle key: ``throttle:<cache_key>`` — Redis INCR with TTL window.
* When the request count for a key exceeds ``CACHE_MAX_REQUESTS`` within
  the TTL window the middleware returns HTTP 429.

Every function uses ``redis.asyncio`` for non-blocking I/O.
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncGenerator
from typing import Any

from redis.asyncio import ConnectionPool, Redis

from app.settings import settings

_pool: ConnectionPool | None = None
_redis: Redis | None = None


# ═══════════════════════════════════════════════════════════════════════
# Lifecycle
# ═══════════════════════════════════════════════════════════════════════


async def setup_redis() -> None:
    """Create the Redis connection pool (call during app startup)."""
    global _pool, _redis  # noqa: PLW0603
    _pool = ConnectionPool.from_url(
        settings.REDIS_URL,
        max_connections=50,
        decode_responses=True,
    )
    _redis = Redis(connection_pool=_pool)


async def teardown_redis() -> None:
    """Close all Redis connections (call during app shutdown)."""
    global _pool, _redis  # noqa: PLW0603
    if _redis is not None:
        await _redis.aclose()
        _redis = None
    if _pool is not None:
        await _pool.disconnect()
        _pool = None


def get_redis() -> Redis:
    """Return the global Redis instance (must be called after ``setup_redis``)."""
    if _redis is None:
        msg = "Redis not initialised. Call setup_redis() first."
        raise RuntimeError(msg)
    return _redis


# ═══════════════════════════════════════════════════════════════════════
# Cache key helpers
# ═══════════════════════════════════════════════════════════════════════


def build_cache_key(
    metric_name: str,
    start_time: str,
    end_time: str,
    window_size: str | None = None,
    threshold: float | None = None,
) -> str:
    """Deterministic cache key for an analysis request."""
    raw = f"{metric_name}:{start_time}:{end_time}:{window_size or ''}:{threshold or ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ═══════════════════════════════════════════════════════════════════════
# Cache operations
# ═══════════════════════════════════════════════════════════════════════

_CACHE_PREFIX = "obs:cache:"
_THROTTLE_PREFIX = "obs:throttle:"


async def get_cached(key: str) -> dict[str, Any] | None:
    """Return cached data for *key*, or ``None``."""
    redis = get_redis()
    raw = await redis.get(f"{_CACHE_PREFIX}{key}")
    if raw is None:
        return None
    import json  # noqa: PLC0415 — avoid circular import at module level

    return json.loads(raw)  # type: ignore[no-any-return]


async def set_cached(key: str, data: dict[str, Any], ttl: int | None = None) -> None:
    """Store *data* at *key* with the given *ttl* (default from settings)."""
    redis = get_redis()
    import json  # noqa: PLC0415

    await redis.setex(
        f"{_CACHE_PREFIX}{key}",
        ttl or settings.CACHE_TTL_SECONDS,
        json.dumps(data, default=str),
    )


async def check_throttle(key: str) -> bool:
    """Increment the request counter for *key*.

    Returns ``True`` if the request is allowed, ``False`` if it exceeds
    ``CACHE_MAX_REQUESTS`` (HTTP 429).
    """
    redis = get_redis()
    throttle_key = f"{_THROTTLE_PREFIX}{key}"
    count = await redis.incr(throttle_key)
    if count == 1:
        # First request — set expiry on the key
        await redis.expire(throttle_key, settings.CACHE_TTL_SECONDS)
    return count <= settings.CACHE_MAX_REQUESTS


async def reset_throttle(key: str) -> None:
    """Manually reset the throttle counter for *key*."""
    redis = get_redis()
    await redis.delete(f"{_THROTTLE_PREFIX}{key}")


# ═══════════════════════════════════════════════════════════════════════
# Health
# ═══════════════════════════════════════════════════════════════════════


async def ping_redis() -> bool:
    """Return ``True`` if Redis is reachable."""
    try:
        redis = get_redis()
        return await redis.ping()  # type: ignore[no-any-return]
    except Exception:
        return False