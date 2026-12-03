"""Retries with exponential backoff + jitter (TRACEN topics 12 & 13).

Rules from the Trail:
- Retry only transient failures: timeouts and 5xx-style errors. Never retry
  client errors (4xx) — retrying a bad request will not fix it.
- Wait longer between each attempt (1s, 2s, 4s by default) and add random
  jitter so many clients do not all retry at the exact same millisecond
  (which would DDoS the recovering server).
- Max 3 attempts total (1 try + 2 retries) unless the caller says otherwise.
"""
import asyncio
import random
import time
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")

DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BASE_DELAY = 1.0  # seconds; attempts wait 1s, 2s, 4s, ...


def backoff_delay(attempt: int, base: float = DEFAULT_BASE_DELAY,
                  jitter: float = 0.5) -> float:
    """Delay before retry number `attempt` (1-based): base * 2**(attempt-1)
    plus uniform jitter in [0, jitter * base]."""
    return base * (2 ** (attempt - 1)) + random.uniform(0, jitter * base)


def is_transient(exc: BaseException) -> bool:
    """True for failures worth retrying: timeouts and 5xx-style errors.
    Everything else (validation, auth, bad input) is permanent."""
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return True
    status = getattr(exc, "status_code", None) or getattr(exc, "status", None)
    if isinstance(status, int) and status >= 500:
        return True
    name = type(exc).__name__.lower()
    return any(word in name for word in ("timeout", "temporarily", "unavailable",
                                         "connection", "reset"))


def retry_sync(fn: Callable[..., T], *args, max_attempts: int = DEFAULT_MAX_ATTEMPTS,
               base_delay: float = DEFAULT_BASE_DELAY,
               sleep: Callable[[float], None] = time.sleep, **kwargs) -> T:
    """Call fn(*args, **kwargs), retrying transient failures with
    exponential backoff + jitter. Raises the last exception if all
    attempts fail."""
    last: BaseException | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 — re-raised below if permanent
            last = exc
            if not is_transient(exc) or attempt == max_attempts:
                raise
            sleep(backoff_delay(attempt, base_delay))
    raise last  # pragma: no cover — loop always raises or returns


async def retry_async(fn: Callable[..., T], *args, max_attempts: int = DEFAULT_MAX_ATTEMPTS,
                      base_delay: float = DEFAULT_BASE_DELAY, **kwargs) -> T:
    """Async version of retry_sync; fn may be a coroutine function."""
    last: BaseException | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            result = fn(*args, **kwargs)
            if asyncio.iscoroutine(result):
                result = await result
            return result
        except Exception as exc:  # noqa: BLE001 — re-raised below if permanent
            last = exc
            if not is_transient(exc) or attempt == max_attempts:
                raise
            await asyncio.sleep(backoff_delay(attempt, base_delay))
    raise last  # pragma: no cover — loop always raises or returns
