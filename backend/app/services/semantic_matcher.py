"""Semantic similarity between resume text and job description.

Tries, in order:
1. sentence-transformers (all-MiniLM-L6-v2) if HIRESENSE_SEMANTIC_MODEL=1
   and the model loads (off by default so a cold start never downloads
   weights unexpectedly).
2. TF-IDF cosine similarity via scikit-learn — labelled "tfidf".
3. Plain word-overlap fallback if scikit-learn is missing.

TRACEN resilience (topics 10–13) on the embedding path:
- The model is loaded ONCE and cached (was: re-loaded on every call).
- Loading is wrapped in a circuit breaker (3 failures -> open for 60s)
  and a strict 20s load timeout, with retries + backoff on transient
  errors. When the breaker is open or the load fails, the call degrades
  gracefully to TF-IDF — the request still succeeds, just with a
  different similarity method. A download timeout never hangs a request.

Returns {score: 0-100, method: str}. A document-similarity signal only —
never a hiring score on its own.
"""
import os
import re
from concurrent.futures import ThreadPoolExecutor

from app.core.circuit_breaker import CircuitOpenError, get_breaker
from app.core.resilience import is_transient, retry_sync

_WORD = re.compile(r"[a-z0-9][a-z0-9+\-#]*")
MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
MODEL_LOAD_TIMEOUT = float(os.environ.get("HIRESENSE_MODEL_LOAD_TIMEOUT", "20"))

_embedding_breaker = get_breaker("sentence-transformers", failure_threshold=3,
                                  reset_timeout=60.0)
_model = None  # loaded once, then cached
_model_load_failed = False


def _tokens(text: str) -> set[str]:
    return set(_WORD.findall((text or "").lower()))


def _load_model():
    """Load (once) and return the embedding model. Raises on failure."""
    global _model
    if _model is not None:
        return _model
    from sentence_transformers import SentenceTransformer

    _model = SentenceTransformer(MODEL_NAME)
    return _model


def _load_model_with_timeout():
    """Model load with a strict timeout — a stuck download must never
    hang the request. The download thread may keep running in the
    background, but the caller proceeds to the TF-IDF fallback."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_load_model)
        try:
            return future.result(timeout=MODEL_LOAD_TIMEOUT)
        except Exception:
            future.cancel()
            raise


def _embedding_similarity(resume_text: str, job_text: str) -> dict:
    """Embedding path, guarded by breaker + retry + timeout. Raises on
    failure so the caller can degrade to TF-IDF."""
    from sklearn.metrics.pairwise import cosine_similarity

    def _encode():
        model = _embedding_breaker.call(_load_model_with_timeout)
        return model.encode([resume_text[:8000], job_text[:8000]])

    vectors = retry_sync(_encode, max_attempts=2, base_delay=1.0)
    value = float(cosine_similarity([vectors[0]], [vectors[1]])[0][0])
    return {"score": round(max(0.0, value) * 100, 2), "method": "sentence-transformers"}


def semantic_similarity(resume_text: str, job_text: str) -> dict:
    if not (resume_text or "").strip() or not (job_text or "").strip():
        return {"score": 0.0, "method": "none"}

    if os.environ.get("HIRESENSE_SEMANTIC_MODEL") == "1":
        try:
            return _embedding_similarity(resume_text, job_text)
        except (CircuitOpenError, Exception):
            # Graceful degradation (TRACEN topic 10): the embedding
            # service is down, but the analysis still completes via TF-IDF.
            pass

    try:
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.metrics.pairwise import cosine_similarity

        vec = TfidfVectorizer(stop_words="english", max_features=5000)
        matrix = vec.fit_transform([resume_text, job_text])
        value = float(cosine_similarity(matrix[0], matrix[1])[0][0])
        return {"score": round(max(0.0, value) * 100, 2), "method": "tfidf"}
    except Exception:
        pass

    a, b = _tokens(resume_text), _tokens(job_text)
    if not a or not b:
        return {"score": 0.0, "method": "word-overlap"}
    return {"score": round(len(a & b) / len(a | b) * 100, 2), "method": "word-overlap"}
