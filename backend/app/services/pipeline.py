"""The shared resume-analysis pipeline (TRACEN: heavy work in one place,
so both the synchronous endpoint and the background worker run the exact
same computation).

Flow: validate upload -> extract text (PDF/DOCX) -> extract skills ->
match against the job description -> semantic similarity ->
recommendations. The expensive computation is cached (TRACEN topic 02):
the same resume + job description returns the cached computation for
1 hour instead of re-running extraction, matching and TF-IDF.
"""
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.cache import DEFAULT_TTL, get_cache, hash_inputs
from app.models.entities import Analysis
from app.services.docx_parser import extract_docx_text
from app.services.matcher import match_skills
from app.services.pdf_parser import extract_pdf_text
from app.services.recommendations import build_recommendations
from app.services.semantic_matcher import semantic_similarity
from app.services.skill_extractor import extract_skills, extract_skills_by_category

MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_BYTES", str(5 * 1024 * 1024)))
ALLOWED_EXTENSIONS = {".pdf", ".docx"}
# Magic bytes: PDF starts with %PDF; DOCX is a ZIP archive (PK\x03\x04).
MAGIC = {".pdf": b"%PDF", ".docx": b"PK\x03\x04"}


class PermanentAnalysisError(HTTPException):
    """A failure retrying cannot fix (bad file, empty text). Jobs with
    this error go straight to the dead-letter queue."""


def validate_upload(content: bytes, extension: str, job_description: str) -> None:
    """Shared upload validation for the sync endpoint and the job queue.
    Raises HTTPException (400/413/422) — never retried."""
    if extension not in ALLOWED_EXTENSIONS:
        raise PermanentAnalysisError(status_code=400, detail="Only PDF and DOCX files are supported.")
    if not (job_description or "").strip():
        raise PermanentAnalysisError(status_code=422, detail="Job description cannot be empty.")
    if not content:
        raise PermanentAnalysisError(status_code=400, detail="The uploaded file is empty.")
    if len(content) > MAX_UPLOAD_BYTES:
        raise PermanentAnalysisError(status_code=413, detail="File exceeds the 5 MB limit.")
    if not content.startswith(MAGIC[extension]):
        raise PermanentAnalysisError(
            status_code=400,
            detail="File contents do not match its extension. Upload a real PDF or DOCX file.",
        )


def _extract_text(content: bytes, extension: str) -> str:
    temp_path = None
    try:
        with NamedTemporaryFile(suffix=extension, delete=False) as temp:
            temp.write(content)
            temp_path = temp.name
        text = extract_pdf_text(temp_path) if extension == ".pdf" else extract_docx_text(temp_path)
    except Exception as exc:
        raise PermanentAnalysisError(status_code=422, detail="Could not read this document.") from exc
    finally:
        if temp_path and os.path.exists(temp_path):
            os.remove(temp_path)
    if not text.strip():
        raise PermanentAnalysisError(
            status_code=422,
            detail="No readable text found. Scanned PDFs need OCR, which is not included yet.",
        )
    return text


def _compute(resume_text: str, job_description: str) -> dict:
    """The expensive part, cached by input hash (TRACEN topic 02)."""
    cache = get_cache()
    key = "computation:" + hash_inputs(resume_text, job_description)
    cached = cache.get(key)
    if cached is not None:
        return cached

    resume_skills = extract_skills(resume_text)
    job_skills = extract_skills(job_description)
    result = match_skills(resume_skills, job_skills)
    semantic = semantic_similarity(resume_text, job_description)
    recommendations = build_recommendations(result["missing_skills"], job_description)
    computed = {
        "score": result["score"],
        "score_type": "recognized_required_skill_coverage",
        "semantic_score": semantic["score"],
        "semantic_method": semantic["method"],
        "resume_skills": resume_skills,
        "job_skills": job_skills,
        "matched_skills": result["matched_skills"],
        "missing_skills": result["missing_skills"],
        "total_required": result["total_required"],
        "by_category": extract_skills_by_category(resume_text),
        "recommendations": recommendations,
        "note": (
            "This is a keyword-based skill coverage metric, not an ATS score "
            "or a prediction of hiring success."
            if job_skills
            else "No skills from the taxonomy were recognized in the job description."
        ),
    }
    cache.set(key, computed, ttl=DEFAULT_TTL)
    return computed


def run_analysis_pipeline(content: bytes, extension: str, filename: str,
                          job_description: str, job_title: str = "") -> dict:
    """Validate + extract + compute. Returns the analysis payload WITHOUT
    persistence fields (id/saved are added by the caller)."""
    validate_upload(content, extension, job_description)
    resume_text = _extract_text(content, extension)
    computed = _compute(resume_text, job_description)
    return {
        "filename": filename,
        "job_title": job_title.strip() or None,
        **computed,
    }


def persist_analysis(db: Session, user_id: str, payload: dict) -> str:
    """Save a computed analysis to a user's history; returns the row id.
    Also invalidates that user's cached history/analysis GET responses
    (TRACEN topic 02: writes invalidate)."""
    from app.core.cache import get_cache

    row = Analysis(
        user_id=user_id, filename=payload.get("filename") or "",
        job_title=payload.get("job_title"),
        score=payload["score"], semantic_score=payload["semantic_score"],
        semantic_method=payload["semantic_method"],
        resume_skills=payload["resume_skills"], job_skills=payload["job_skills"],
        matched_skills=payload["matched_skills"],
        missing_skills=payload["missing_skills"],
        recommendations=payload["recommendations"],
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    get_cache().delete_prefix(f"response:history:{user_id}:")
    get_cache().delete_prefix(f"response:analysis:{user_id}:")
    return row.id


def run_job(job) -> dict:
    """Worker entry point (runs in a thread): compute the analysis and
    persist it for logged-in users. Returns the API-shaped result dict."""
    from app.core.database import SessionLocal

    payload = run_analysis_pipeline(
        job.content, job.extension, job.filename, job.job_description, job.job_title)
    analysis_id = None
    if job.owner_id:
        db = SessionLocal()
        try:
            analysis_id = persist_analysis(db, job.owner_id, payload)
        finally:
            db.close()
    # Response shape matches the synchronous endpoint exactly.
    response = {k: v for k, v in payload.items() if k not in ("filename", "job_title")}
    return {"id": analysis_id, "saved": analysis_id is not None, **response}
