"""Idempotency keys (TRACEN topic 14).

A client that retries a request (network dropped after the server already
processed it) must not cause the action twice — e.g. two identical
analyses saved to history, or two charges for one payment.

How it works: the client sends a unique `Idempotency-Key` header with a
create request. The server stores the first response under that key for
24h. A retry with the same key returns the stored response immediately
without re-running the work or creating a second record.

Scope: keys are namespaced per caller (user id, or IP for anonymous
traffic) so one user's key can never replay another user's response.
"""
import time

from app.core.cache import get_cache

IDEMPOTENCY_TTL = 24 * 3600  # 24 hours


def _scoped_key(scope: str, key: str) -> str:
    return f"idempotency:{scope}:{key}"


def get_replay(scope: str, key: str) -> dict | None:
    """Return the stored response for this key, or None if never seen."""
    stored = get_cache().get(_scoped_key(scope, key))
    if isinstance(stored, dict) and "status" in stored and "body" in stored:
        return stored
    return None


def store_response(scope: str, key: str, status: int, body: dict) -> None:
    get_cache().set(_scoped_key(scope, key),
                    {"status": status, "body": body, "stored_at": time.time()},
                    ttl=IDEMPOTENCY_TTL)


def idempotency_scope(user_id: str | None, client_ip: str) -> str:
    return f"user:{user_id}" if user_id else f"ip:{client_ip or 'unknown'}"
