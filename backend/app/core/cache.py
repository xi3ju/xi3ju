"""Response/computation caching with TTL (TRACEN topic 02).

Cache-aside, in-memory by default; if REDIS_URL is set and the `redis`
package is importable, Redis is used instead (the docker-compose stack
ships a redis service). Redis failing at startup falls back to memory —
the app never refuses to start because the cache is down.

Rules from the Trail:
- Cache only data that is frequently read, infrequently updated, and
  expensive to compute. Here: the analysis computation (skill extraction +
  TF-IDF similarity + recommendations) keyed by a hash of the inputs, and
  short-lived GET responses (history / single analysis).
- Always set a TTL. Analysis computations: 1 hour. GET responses: 60s.
- Writes invalidate: saving or deleting an analysis clears that user's
  cached history / analysis entries.
"""
import hashlib
import json
import os
import threading
import time
from typing import Any

DEFAULT_TTL = 3600          # analysis computations: 1 hour
RESPONSE_TTL = 60           # GET responses: 60 seconds
MAX_ENTRIES = 512


class TTLCache:
    """Thread-safe in-memory cache with per-key expiry and a size cap."""

    def __init__(self, max_entries: int = MAX_ENTRIES):
        self._store: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()
        self.max_entries = max_entries

    def get(self, key: str) -> Any | None:
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            expires, value = entry
            if time.monotonic() > expires:
                del self._store[key]
                return None
            return value

    def set(self, key: str, value: Any, ttl: float = DEFAULT_TTL) -> None:
        with self._lock:
            if len(self._store) >= self.max_entries:
                now = time.monotonic()
                expired = [k for k, (e, _) in self._store.items() if e <= now]
                for k in expired:
                    del self._store[k]
                if len(self._store) >= self.max_entries:
                    oldest = min(self._store, key=lambda k: self._store[k][0])
                    del self._store[oldest]
            self._store[key] = (time.monotonic() + ttl, value)

    def delete(self, key: str) -> None:
        with self._lock:
            self._store.pop(key, None)

    def delete_prefix(self, prefix: str) -> int:
        with self._lock:
            doomed = [k for k in self._store if k.startswith(prefix)]
            for k in doomed:
                del self._store[k]
            return len(doomed)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._store)


class RedisCache:
    """Same interface as TTLCache, backed by Redis (JSON values)."""

    def __init__(self, client):
        self._client = client

    def get(self, key: str) -> Any | None:
        raw = self._client.get(key)
        return json.loads(raw) if raw is not None else None

    def set(self, key: str, value: Any, ttl: float = DEFAULT_TTL) -> None:
        self._client.setex(key, int(ttl), json.dumps(value))

    def delete(self, key: str) -> None:
        self._client.delete(key)

    def delete_prefix(self, prefix: str) -> int:
        count = 0
        for key in self._client.scan_iter(match=prefix + "*"):
            self._client.delete(key)
            count += 1
        return count

    def clear(self) -> None:
        self._client.flushdb()

    def __len__(self) -> int:
        return self._client.dbsize()


_CACHE: TTLCache | RedisCache | None = None
_BACKEND = "memory"


def get_cache() -> TTLCache | RedisCache:
    """Singleton cache. Redis when REDIS_URL is set and reachable,
    otherwise in-memory (never raises)."""
    global _CACHE, _BACKEND
    if _CACHE is not None:
        return _CACHE
    url = os.environ.get("REDIS_URL", "").strip()
    if url:
        try:
            import redis  # type: ignore

            client = redis.Redis.from_url(
                url, socket_connect_timeout=2, socket_timeout=2,
                decode_responses=True,
            )
            client.ping()
            _CACHE = RedisCache(client)
            _BACKEND = "redis"
            return _CACHE
        except Exception:
            pass  # fall through to memory — cache must never break the app
    _CACHE = TTLCache()
    _BACKEND = "memory"
    return _CACHE


def cache_backend() -> str:
    get_cache()
    return _BACKEND


def reset_cache() -> None:
    """Test helper: drop the singleton so the next get_cache() rebuilds."""
    global _CACHE, _BACKEND
    _CACHE = None
    _BACKEND = "memory"


def hash_inputs(*parts: str) -> str:
    """Stable cache key from input texts (resume text + job description)."""
    h = hashlib.sha256()
    for part in parts:
        h.update((part or "").encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()
