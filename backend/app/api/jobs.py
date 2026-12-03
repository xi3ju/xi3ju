"""Asynchronous analysis jobs (TRACEN topic 15: queues).

Heavy work off the request path: POST /api/analyze-jobs accepts the
upload, queues it, and returns 202 immediately with a job id. The
background worker processes it; the client polls GET
/api/analyze-jobs/{job_id} for the result. A job that fails after all
retries lands in the dead-letter queue (GET /api/jobs/dead-letter)
instead of clogging the main queue.

The synchronous POST /api/analyze-upload endpoint is unchanged for
backward compatibility.
"""
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse

from app.api.auth import get_current_user, get_optional_user
from app.core import idempotency
from app.core.jobs import Job, job_queue, new_job_id
from app.core.rate_limit import check_upload_rate
from app.models.entities import User
from app.services.pipeline import (
    ALLOWED_EXTENSIONS,
    MAX_UPLOAD_BYTES,
    validate_upload,
)

router = APIRouter(tags=["jobs"])


@router.post("/analyze-jobs", status_code=202)
async def submit_job(
    request: Request,
    file: UploadFile = File(...),
    job_description: str = Form(...),
    job_title: str = Form(""),
    user: User | None = Depends(get_optional_user),
):
    check_upload_rate(request)
    extension = Path(file.filename or "").suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Only PDF and DOCX files are supported.")

    idem_key = request.headers.get("idempotency-key", "").strip()
    scope = idempotency.idempotency_scope(
        user.id if user else None, request.client.host if request.client else "")
    replay = idempotency.get_replay(scope, idem_key) if idem_key else None
    if replay is not None:
        return JSONResponse(content=replay["body"], status_code=replay["status"],
                            headers={"X-Idempotency-Replayed": "true"})

    content = await file.read(MAX_UPLOAD_BYTES + 1)
    validate_upload(content, extension, job_description)

    job = Job(
        id=new_job_id(),
        owner_id=user.id if user else None,
        filename=file.filename or "",
        job_title=job_title.strip(),
        content=content,
        extension=extension,
        job_description=job_description,
    )
    job_queue.submit(job)
    body = {"job_id": job.id, "status": "queued",
            "poll_url": f"/api/analyze-jobs/{job.id}"}
    if idem_key:
        idempotency.store_response(scope, idem_key, 202, body)
    return JSONResponse(content=body, status_code=202)


def _visible_job(job_id: str, user: User | None) -> Job:
    job = job_queue.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    if job.owner_id is not None and (user is None or user.id != job.owner_id):
        raise HTTPException(status_code=404, detail="Job not found.")
    return job


@router.get("/analyze-jobs/{job_id}")
async def get_job(job_id: str, user: User | None = Depends(get_optional_user)):
    return _visible_job(job_id, user).public()


@router.get("/jobs/dead-letter")
async def dead_letter(user: User = Depends(get_current_user)):
    """Failed jobs (after all retries) for this user — the DLQ an
    engineer inspects instead of letting poison jobs clog the queue."""
    jobs = [j for j in job_queue.dead_letter() if j.owner_id == user.id]
    return {"jobs": [j.public() for j in jobs], "count": len(jobs)}
