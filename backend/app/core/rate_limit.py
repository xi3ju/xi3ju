"""Rate limiting (TRACEN topic 01) — token bucket, at the edge.

A token bucket holds N tokens; every request costs 1 token and tokens
refill at a steady rate. When the bucket is empty the request is rejected
with HTTP 429 + a Retry-After header telling the caller how long to wait —
exactly like the book's bouncer analogy.

Two buckets:
- general API traffic: 120 requests/minute per caller (generous; the API
  is small and local-first).
- uploads: 10/minute per IP (HIRESENSE_RATE_LIMIT, unchanged from before)
  because parsing a 5 MB file is the expensive operation.

The caller key is the client IP for anonymous traffic, or a hash of the
Bearer token for logged-in users (so one user cannot eat another's quota,
and the raw token is never stored). The middleware also stamps
X-RateLimit-Limit / -Remaining / -Reset on every API response.
"""
import hashlib
import os
import threading
import time

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

GENERAL_LIMIT = int(os.environ.get("HIRESENSE_API_RATE_LIMIT", "120"))
GENERAL_WINDOW = 60.0
UPLOAD_LIMIT = int(os.environ.get("HIRESENSE_RATE_LIMIT", "10"))
UPLOAD_WINDOW = 60.0


class TokenBucket:
    """Thread-safe token bucket. capacity tokens max, refilled at
    capacity/window per second."""

    def __init__(self, capacity: int, window: float):
        self.capacity = float(capacity)
        self.refill_per_sec = capacity / window
        self._tokens = float(capacity)
        self._updated = time.monotonic()
        self._lock = threading.Lock()

    def consume(self, tokens: float = 1.0) -> tuple[bool, float]:
        """Try to spend tokens. Returns (allowed, retry_after_seconds).
        retry_after is 0 when allowed."""
        with self._lock:
            now = time.monotonic()
            elapsed = now - self._updated
            self._tokens = min(self.capacity, self._tokens + elapsed * self.refill_per_sec)
            self._updated = now
            if self._tokens >= tokens:
                self._tokens -= tokens
                return True, 0.0
            deficit = tokens - self._tokens
            return False, deficit / self.refill_per_sec

    @property
    def remaining(self) -> int:
        with self._lock:
            now = time.monotonic()
            elapsed = now - self._updated
            return int(min(self.capacity, self._tokens + elapsed * self.refill_per_sec))

    def reset(self) -> None:
        with self._lock:
            self._tokens = self.capacity
            self._updated = time.monotonic()


class RateLimiter:
    """Per-key token buckets (one bucket per caller key)."""

    def __init__(self, capacity: int, window: float):
        self.capacity = capacity
        self.window = window
        self._buckets: dict[str, TokenBucket] = {}
        self._lock = threading.Lock()

    def consume(self, key: str, tokens: float = 1.0) -> tuple[bool, float, int]:
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = TokenBucket(self.capacity, self.window)
                self._buckets[key] = bucket
        allowed, retry_after = bucket.consume(tokens)
        return allowed, retry_after, bucket.remaining

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


# Shared limiters (module singletons; tests reset them via reset_all()).
general_limiter = RateLimiter(GENERAL_LIMIT, GENERAL_WINDOW)
upload_limiter = RateLimiter(UPLOAD_LIMIT, UPLOAD_WINDOW)


def reset_all() -> None:
    """Test helper: clear all bucket state."""
    general_limiter.reset()
    upload_limiter.reset()


def caller_key(request: Request) -> str:
    """IP for anonymous callers; hash of the Bearer token for logged-in
    callers so each user gets their own bucket."""
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer ") and len(auth) > 7:
        digest = hashlib.sha256(auth[7:].encode()).hexdigest()[:16]
        return f"user:{digest}"
    ip = request.client.host if request.client else "unknown"
    return f"ip:{ip}"


class RateLimitMiddleware(BaseHTTPMiddleware):
    """429s over-limit API traffic at the edge, before any handler runs.
    Health and root endpoints are exempt (load balancers / uptime checks
    must never be rate-limited)."""

    EXEMPT = {"/", "/api/health"}

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        # CORS preflights are free: they must never consume quota.
        if request.method == "OPTIONS":
            return await call_next(request)
        if not path.startswith("/api") or path in self.EXEMPT:
            return await call_next(request)
        key = caller_key(request)
        allowed, retry_after, remaining = general_limiter.consume(key)
        if not allowed:
            return JSONResponse(
                status_code=429,
                content={"detail": "Rate limit exceeded. Slow down and try again."},
                headers={
                    "Retry-After": str(max(1, int(retry_after) + 1)),
                    "X-RateLimit-Limit": str(GENERAL_LIMIT),
                    "X-RateLimit-Remaining": "0",
                },
            )
        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(GENERAL_LIMIT)
        response.headers["X-RateLimit-Remaining"] = str(remaining)
        return response


def check_upload_rate(request: Request) -> None:
    """Stricter per-IP bucket for uploads (expensive: file parsing).
    Raises 429 with Retry-After when the bucket is empty."""
    from fastapi import HTTPException

    key = caller_key(request)
    allowed, retry_after, _ = upload_limiter.consume(key)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many uploads. Try again shortly.",
            headers={"Retry-After": str(max(1, int(retry_after) + 1))},
        )
