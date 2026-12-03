"""Background job queue + worker + dead-letter queue (TRACEN topics 15 & 20).

Heavy work never blocks the request: an analysis upload is accepted,
queued, and processed by a background worker; the client polls for the
result. If a job fails after all retries it is moved to the Dead Letter
Queue instead of clogging the main queue forever — engineers can inspect
it later via GET /api/jobs/dead-letter.

Implementation notes:
- In-memory FIFO queue (asyncio.Queue) + one worker task. This is the
  single-process shape of a message queue; swapping in Redis/RabbitMQ
  later only changes this module, not the API.
- CPU-bound pipeline work runs in a thread (asyncio.to_thread) so the
  event loop stays responsive.
- Retries: transient failures are retried with exponential backoff +
  jitter (max 3 attempts, see app.core.resilience). Permanent failures
  (bad file, empty text) go straight to the DLQ — retrying them cannot
  help.
"""
import asyncio
import threading
import time
from dataclasses import dataclass, field
from uuid import uuid4

from app.core.resilience import backoff_delay, is_transient

MAX_ATTEMPTS = 3
MAX_DLQ = 100


@dataclass
class Job:
    id: str
    status: str = "queued"  # queued | processing | done | failed
    owner_id: str | None = None
    filename: str = ""
    job_title: str = ""
    result: dict | None = None
    error: str | None = None
    attempts: int = 0
    created_at: float = field(default_factory=time.time)
    # Payload (kept in memory; uploads are capped at 5 MB):
    content: bytes = b""
    extension: str = ""
    job_description: str = ""

    def public(self) -> dict:
        return {
            "job_id": self.id,
            "status": self.status,
            "result": self.result,
            "error": self.error,
            "attempts": self.attempts,
            "created_at": self.created_at,
        }


class JobQueue:
    def __init__(self):
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._jobs: dict[str, Job] = {}
        self._dlq: list[Job] = []
        self._lock = threading.Lock()
        self._worker_task: asyncio.Task | None = None

    # -- submission ---------------------------------------------------
    def submit(self, job: Job) -> Job:
        with self._lock:
            self._jobs[job.id] = job
        self._queue.put_nowait(job.id)
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def depth(self) -> int:
        return self._queue.qsize()

    def dead_letter(self) -> list[Job]:
        with self._lock:
            return list(self._dlq)

    def dead_letter_count(self) -> int:
        with self._lock:
            return len(self._dlq)

    def reset(self) -> None:
        """Test helper: empty the queue, jobs and DLQ."""
        with self._lock:
            self._jobs.clear()
            self._dlq.clear()
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    # -- worker -------------------------------------------------------
    async def start_worker(self) -> None:
        if self._worker_task is None or self._worker_task.done():
            # asyncio.Queue binds to the event loop that first uses it.
            # A fresh loop (app reload, or a new TestClient portal in
            # tests) needs a fresh queue — carry pending ids across.
            pending: list[str] = []
            while not self._queue.empty():
                try:
                    pending.append(self._queue.get_nowait())
                except asyncio.QueueEmpty:
                    break
            self._queue = asyncio.Queue()
            for job_id in pending:
                self._queue.put_nowait(job_id)
            self._worker_task = asyncio.create_task(self._run())

    async def stop_worker(self) -> None:
        if self._worker_task is not None:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
            self._worker_task = None

    async def _run(self) -> None:
        from app.services.pipeline import run_job  # deferred: avoids import cycle

        while True:
            job_id = await self._queue.get()
            job = self.get(job_id)
            if job is None:
                self._queue.task_done()
                continue
            job.status = "processing"
            try:
                result = await asyncio.to_thread(run_job, job)
                job.result = result
                job.status = "done"
            except Exception as exc:  # noqa: BLE001 — failure path below
                job.attempts += 1
                if is_transient(exc) and job.attempts < MAX_ATTEMPTS:
                    await asyncio.sleep(backoff_delay(job.attempts, base=0.5))
                    job.status = "queued"
                    self._queue.put_nowait(job.id)
                else:
                    job.status = "failed"
                    job.error = str(exc) or type(exc).__name__
                    with self._lock:
                        self._dlq.append(job)
                        if len(self._dlq) > MAX_DLQ:
                            self._dlq.pop(0)
            finally:
                self._queue.task_done()


job_queue = JobQueue()


def new_job_id() -> str:
    return str(uuid4())
