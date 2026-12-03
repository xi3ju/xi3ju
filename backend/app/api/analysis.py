"""Upload analysis endpoint (synchronous).

Security: extension + file-signature (magic bytes) validation, 5 MB limit,
per-IP upload rate limiting, and no resume text in logs or error responses.
If the caller is logged in, the analysis is saved to their history;
anonymous analysis still works and is not persisted.

TRACEN resilience applied here:
- Rate limiting: the shared token-bucket upload limiter (10/min per IP),
  429 with Retry-After (topic 01).
- Idempotency: a client-supplied `Idempotency-Key` header replays the
  stored response instead of re-processing and double-saving (topic 14).
- Computation cache: identical resume + job description returns the
  cached computation for 1h (topic 02) — see app.services.pipeline.
- Heavy work also exists as an async job: POST /api/analyze-jobs returns
  202 immediately and processes in the background (topic 15). This
  synchronous endpoint is kept for backward compatibility with the
  existing frontend.
"""
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.api.auth import get_optional_user
from app.core import idempotency
from app.core.database import get_db
from app.core.rate_limit import check_upload_rate
from app.models.entities import User
from app.services.pipeline import (
    ALLOWED_EXTENSIONS,
    MAX_UPLOAD_BYTES,
    persist_analysis,
    run_analysis_pipeline,
    validate_upload,
)

router = APIRouter(tags=["analysis"])


@router.post("/analyze-upload")
async def analyze_upload(
    request: Request,
    file: UploadFile = File(...),
    job_description: str = Form(...),
    job_title: str = Form(""),
    db: Session = Depends(get_db),
    user: User | None = Depends(get_optional_user),
):
    check_upload_rate(request)
    extension = (file.filename or "").rsplit(".", 1)[-1].lower()
    extension = "." + extension if extension else ""
    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Only PDF and DOCX files are supported.")

    # Idempotency (TRACEN topic 14): replay the stored response instead of
    # re-processing and creating a second history row.
    idem_key = request.headers.get("idempotency-key", "").strip()
    scope = idempotency.idempotency_scope(
        user.id if user else None, request.client.host if request.client else "")
    replay = idempotency.get_replay(scope, idem_key) if idem_key else None
    if replay is not None:
        return JSONResponse(content=replay["body"], status_code=replay["status"],
                            headers={"X-Idempotency-Replayed": "true"})

    content = await file.read(MAX_UPLOAD_BYTES + 1)
    validate_upload(content, extension, job_description)

    payload = run_analysis_pipeline(
        content, extension, file.filename or "", job_description, job_title)

    analysis_id = None
    if user is not None:
        analysis_id = persist_analysis(db, user.id, payload)

    response = {k: v for k, v in payload.items() if k not in ("filename", "job_title")}
    body = {"id": analysis_id, "saved": analysis_id is not None, **response}
    if idem_key:
        idempotency.store_response(scope, idem_key, 200, body)
    return body
