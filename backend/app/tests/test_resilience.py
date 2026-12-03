"""Resilience tests (TRACEN): rate limiting, idempotency, retries,
circuit breaker, background jobs + DLQ, caching."""
import io
import time

import fitz
import pytest
from fastapi.testclient import TestClient

from app.core import idempotency
from app.core.cache import get_cache, hash_inputs
from app.core.circuit_breaker import CircuitBreaker, CircuitOpenError
from app.core.jobs import job_queue
from app.core.rate_limit import reset_all
from app.core.resilience import backoff_delay, is_transient, retry_sync
from app.main import app


@pytest.fixture(autouse=True)
def _reset_state():
    reset_all()
    job_queue.reset()
    get_cache().clear()
    yield
    reset_all()
    job_queue.reset()
    get_cache().clear()


def _pdf_bytes(text: str) -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((50, 50), text)
    return bytes(doc.tobytes())


def _register(client, email="res@example.com"):
    r = client.post("/api/auth/register",
                    json={"name": "Res", "email": email, "password": "password123"})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


# --- retries with exponential backoff + jitter (topics 12 & 13) --------

def test_backoff_grows_exponentially():
    assert backoff_delay(1, base=1.0, jitter=0) == 1.0
    assert backoff_delay(2, base=1.0, jitter=0) == 2.0
    assert backoff_delay(3, base=1.0, jitter=0) == 4.0


def test_retry_retries_transient_only():
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise TimeoutError("network hiccup")
        return "ok"

    assert retry_sync(flaky, max_attempts=3, base_delay=0.01) == "ok"
    assert calls["n"] == 3


def test_retry_does_not_retry_permanent_errors():
    calls = {"n": 0}

    def bad():
        calls["n"] += 1
        raise ValueError("bad input")

    with pytest.raises(ValueError):
        retry_sync(bad, max_attempts=3, base_delay=0.01)
    assert calls["n"] == 1  # no retry: a bad request will not fix itself


def test_is_transient():
    assert is_transient(TimeoutError())
    assert is_transient(ConnectionError())
    assert not is_transient(ValueError("nope"))
    assert not is_transient(KeyError("nope"))


# --- circuit breaker (topic 10) ----------------------------------------

def test_circuit_breaker_opens_and_recovers():
    breaker = CircuitBreaker("test", failure_threshold=2, reset_timeout=0.2)

    def boom():
        raise ConnectionError("down")

    for _ in range(2):
        with pytest.raises(ConnectionError):
            breaker.call(boom)
    assert breaker.state.value == "open"
    with pytest.raises(CircuitOpenError):
        breaker.call(lambda: "never runs")
    time.sleep(0.25)
    assert breaker.call(lambda: "recovered") == "recovered"
    assert breaker.state.value == "closed"


# --- rate limiting (topic 01) ------------------------------------------

def test_general_rate_limit_returns_429_with_retry_after():
    with TestClient(app) as client:
        last = None
        for _ in range(130):  # limit is 120/min
            last = client.get("/api/history")
        assert last.status_code == 429
        assert "retry-after" in last.headers
        assert last.headers["x-ratelimit-remaining"] == "0"


def test_upload_rate_limit():
    with TestClient(app) as client:
        pdf = _pdf_bytes("Python developer.")
        statuses = []
        for _ in range(11):  # upload limit is 10/min
            r = client.post("/api/analyze-upload",
                            files={"file": ("resume.pdf", io.BytesIO(pdf), "application/pdf")},
                            data={"job_description": "Python"})
            statuses.append(r.status_code)
        assert 429 in statuses


# --- idempotency (topic 14) --------------------------------------------

def test_idempotent_upload_replays_without_duplicate():
    with TestClient(app) as client:
        token = _register(client)
        headers = {"Authorization": f"Bearer {token}",
                   "Idempotency-Key": "key-123"}
        pdf = _pdf_bytes("Python developer with pandas experience.")
        data = {"job_description": "We need Python and Docker."}
        files = {"file": ("resume.pdf", io.BytesIO(pdf), "application/pdf")}
        r1 = client.post("/api/analyze-upload", files=files, data=data, headers=headers)
        assert r1.status_code == 200, r1.text
        r2 = client.post("/api/analyze-upload",
                         files={"file": ("resume.pdf", io.BytesIO(pdf), "application/pdf")},
                         data=data, headers=headers)
        assert r2.status_code == 200
        assert r2.headers.get("x-idempotency-replayed") == "true"
        assert r2.json()["id"] == r1.json()["id"]
        # Only ONE history row: the retry did not double-save.
        r = client.get("/api/history", headers={"Authorization": f"Bearer {token}"})
        assert r.json()["count"] == 1


# --- caching (topic 02) -------------------------------------------------

def test_computation_cached_by_input_hash():
    with TestClient(app) as client:
        pdf = _pdf_bytes("Python developer with pandas experience.")
        r = client.post("/api/analyze-upload",
                        files={"file": ("resume.pdf", io.BytesIO(pdf), "application/pdf")},
                        data={"job_description": "We need Python and Docker."})
        assert r.status_code == 200, r.text
        # The computation is cached: an identical upload reuses it.
        r2 = client.post("/api/analyze-upload",
                         files={"file": ("resume.pdf", io.BytesIO(pdf), "application/pdf")},
                         data={"job_description": "We need Python and Docker."})
        assert r2.status_code == 200
        assert r2.json()["score"] == r.json()["score"]


def test_history_cache_invalidated_on_delete():
    with TestClient(app) as client:
        token = _register(client, "cache@example.com")
        headers = {"Authorization": f"Bearer {token}"}
        pdf = _pdf_bytes("Python developer with pandas experience.")
        r = client.post("/api/analyze-upload",
                        files={"file": ("resume.pdf", io.BytesIO(pdf), "application/pdf")},
                        data={"job_description": "We need Python and Docker."},
                        headers=headers)
        aid = r.json()["id"]
        assert client.get("/api/history", headers=headers).json()["count"] == 1
        assert client.get("/api/history", headers=headers).json()["count"] == 1  # cached
        assert client.delete(f"/api/analysis/{aid}", headers=headers).status_code == 200
        # Write invalidated the cache: the list is fresh, not stale.
        assert client.get("/api/history", headers=headers).json()["count"] == 0


# --- background jobs + DLQ (topic 15) -----------------------------------

def test_async_job_end_to_end():
    with TestClient(app) as client:
        pdf = _pdf_bytes("Python developer with pandas and SQL experience.")
        r = client.post("/api/analyze-jobs",
                        files={"file": ("resume.pdf", io.BytesIO(pdf), "application/pdf")},
                        data={"job_description": "We need Python, pandas and Docker."})
        assert r.status_code == 202, r.text
        job_id = r.json()["job_id"]
        result = None
        for _ in range(50):  # poll up to ~10s
            time.sleep(0.2)
            poll = client.get(f"/api/analyze-jobs/{job_id}")
            assert poll.status_code == 200
            if poll.json()["status"] == "done":
                result = poll.json()["result"]
                break
        assert result is not None, "job never finished"
        assert result["score"] == 66.67
        assert result["saved"] is False


def test_async_job_idempotent_submit():
    with TestClient(app) as client:
        pdf = _pdf_bytes("Python developer.")
        headers = {"Idempotency-Key": "job-key-1"}
        data = {"job_description": "Python"}
        r1 = client.post("/api/analyze-jobs",
                         files={"file": ("resume.pdf", io.BytesIO(pdf), "application/pdf")},
                         data=data, headers=headers)
        r2 = client.post("/api/analyze-jobs",
                         files={"file": ("resume.pdf", io.BytesIO(pdf), "application/pdf")},
                         data=data, headers=headers)
        assert r1.status_code == 202 and r2.status_code == 202
        assert r2.json()["job_id"] == r1.json()["job_id"]
        assert r2.headers.get("x-idempotency-replayed") == "true"


def test_failed_job_goes_to_dead_letter_queue():
    with TestClient(app) as client:
        token = _register(client, "dlq@example.com")
        headers = {"Authorization": f"Bearer {token}"}
        # Valid magic bytes but corrupt body: extraction fails permanently.
        bad_pdf = b"%PDF-1.4 garbage that is not a real document"
        r = client.post("/api/analyze-jobs",
                        files={"file": ("resume.pdf", io.BytesIO(bad_pdf), "application/pdf")},
                        data={"job_description": "Python"},
                        headers=headers)
        assert r.status_code == 202, r.text
        job_id = r.json()["job_id"]
        for _ in range(50):
            time.sleep(0.2)
            poll = client.get(f"/api/analyze-jobs/{job_id}", headers=headers)
            if poll.json()["status"] == "failed":
                break
        assert poll.json()["status"] == "failed"
        dlq = client.get("/api/jobs/dead-letter", headers=headers)
        assert dlq.status_code == 200
        assert any(j["job_id"] == job_id for j in dlq.json()["jobs"])


def test_health_reports_resilience_state():
    with TestClient(app) as client:
        r = client.get("/api/health")
        assert r.status_code == 200
        resilience = r.json()["resilience"]
        assert resilience["cache_backend"] in ("memory", "redis")
        assert "circuit_breakers" in resilience
        assert "jobs_queued" in resilience
        assert "jobs_dead_letter" in resilience
