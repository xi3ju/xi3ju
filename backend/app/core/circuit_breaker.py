"""Circuit breaker (TRACEN topic 10) with graceful degradation.

If a downstream dependency fails repeatedly, the breaker "opens" (trips):
for a while every call fast-fails instead of waiting on the broken
dependency, giving it time to recover. After the reset timeout a single
probe call is let through (half-open); success closes the breaker again.

HireSense's only outbound dependency is the optional sentence-transformers
model download. When its breaker is open, semantic similarity degrades
gracefully to TF-IDF instead of failing the request — the user still gets
a full analysis, just with a different similarity method.
"""
import threading
import time
from collections.abc import Callable
from enum import Enum
from typing import TypeVar

T = TypeVar("T")


class BreakerState(str, Enum):
    CLOSED = "closed"      # calls pass through normally
    OPEN = "open"          # fast-fail, dependency is down
    HALF_OPEN = "half-open"  # one probe call allowed


class CircuitBreaker:
    def __init__(self, name: str, failure_threshold: int = 3,
                 reset_timeout: float = 60.0):
        self.name = name
        self.failure_threshold = failure_threshold
        self.reset_timeout = reset_timeout
        self._state = BreakerState.CLOSED
        self._failures = 0
        self._opened_at: float | None = None
        self._lock = threading.Lock()

    @property
    def state(self) -> BreakerState:
        with self._lock:
            if self._state is BreakerState.OPEN and self._opened_at is not None:
                if time.monotonic() - self._opened_at >= self.reset_timeout:
                    self._state = BreakerState.HALF_OPEN
            return self._state

    def call(self, fn: Callable[..., T], *args, **kwargs) -> T:
        """Run fn, tracking failures. Raises CircuitOpenError immediately
        when the breaker is open instead of calling fn."""
        state = self.state
        if state is BreakerState.OPEN:
            raise CircuitOpenError(f"Circuit '{self.name}' is open")
        try:
            result = fn(*args, **kwargs)
        except Exception:
            self._record_failure()
            raise
        self._record_success()
        return result

    def _record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._state is BreakerState.HALF_OPEN or self._failures >= self.failure_threshold:
                self._state = BreakerState.OPEN
                self._opened_at = time.monotonic()

    def _record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._state = BreakerState.CLOSED
            self._opened_at = None

    def status(self) -> dict:
        return {"name": self.name, "state": self.state.value,
                "failures": self._failures,
                "failure_threshold": self.failure_threshold}


class CircuitOpenError(RuntimeError):
    """Raised when a call is refused because the circuit is open."""


# Registry so /api/health can report every breaker.
_BREAKERS: dict[str, CircuitBreaker] = {}
_REGISTRY_LOCK = threading.Lock()


def get_breaker(name: str, **kwargs) -> CircuitBreaker:
    with _REGISTRY_LOCK:
        if name not in _BREAKERS:
            _BREAKERS[name] = CircuitBreaker(name, **kwargs)
        return _BREAKERS[name]


def breaker_statuses() -> list[dict]:
    with _REGISTRY_LOCK:
        return [b.status() for b in _BREAKERS.values()]
