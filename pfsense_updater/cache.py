"""Idempotence guard.

An upgrade campaign is long, interruptible and re-runnable. Rather than making
every step individually idempotent against the firewall, whole pipelines are
guarded by a keyed marker with a TTL: if the marker is present, the pipeline
already ran and is skipped.

Redis is used when REDIS_URL is set, otherwise an in-process dict, which is
enough for a single CLI run.
"""

import json
import logging
import time
from typing import Any, Dict, Optional, Protocol, Tuple

logger = logging.getLogger(__name__)


class Cache(Protocol):
    def get(self, key: str) -> Any: ...

    def set(self, key: str, data: Any, ttl: Optional[int] = None) -> None: ...


class MemoryCache:
    """In-process cache. Markers do not survive the process."""

    def __init__(self) -> None:
        self._data: Dict[str, Tuple[Any, Optional[float]]] = {}

    def get(self, key: str) -> Any:
        item = self._data.get(key)
        if item is None:
            return None
        value, expires_at = item
        if expires_at is not None and time.time() > expires_at:
            del self._data[key]
            return None
        return value

    def set(self, key: str, data: Any, ttl: Optional[int] = None) -> None:
        expires_at = time.time() + ttl if ttl else None
        self._data[key] = (data, expires_at)


class RedisCache:
    """Redis-backed cache. Markers survive across runs and across hosts."""

    def __init__(self, url: str) -> None:
        import redis

        self._client = redis.Redis.from_url(url)

    def get(self, key: str) -> Any:
        cache = self._client.get(key)
        if cache is None:
            return None
        if isinstance(cache, bytes):
            return json.loads(cache.decode("utf-8"))
        return json.loads(str(cache))

    def set(self, key: str, data: Any, ttl: Optional[int] = None) -> None:
        if ttl is None:
            self._client.set(key, json.dumps(data))
        else:
            self._client.setex(key, ttl, json.dumps(data))


def build_cache(redis_url: Optional[str]) -> Cache:
    if redis_url:
        return RedisCache(redis_url)
    logger.debug("REDIS_URL not set, falling back to in-process cache")
    return MemoryCache()
