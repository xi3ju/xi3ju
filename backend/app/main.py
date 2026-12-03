import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.analysis import router as analysis_router
from app.api.auth import router as auth_router
from app.api.history import router as history_router
from app.api.jobs import router as jobs_router
from app.api.reports import router as reports_router
from app.core.cache import cache_backend, get_cache
from app.core.circuit_breaker import breaker_statuses
from app.core.database import init_db
from app.core.jobs import job_queue
from app.core.rate_limit import RateLimitMiddleware


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    await job_queue.start_worker()  # background analysis worker (TRACEN 15)
    yield
    await job_queue.stop_worker()


app = FastAPI(
    title="HireSense API",
    description="Resume and job-description skill comparison API",
    version="0.3.0",
    lifespan=lifespan,
)

origins = [o.strip() for o in os.environ.get(
    "FRONTEND_ORIGIN", "http://localhost:3000").split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["*"],
)
# Rate limiting at the edge (TRACEN topic 01): 429 + Retry-After before
# any handler runs. (Starlette runs the most-recently-added middleware
# first, so this runs before CORS; the middleware itself exempts OPTIONS
# preflights so they never consume quota.)
app.add_middleware(RateLimitMiddleware)

app.include_router(analysis_router, prefix="/api")
app.include_router(auth_router, prefix="/api")
app.include_router(history_router, prefix="/api")
app.include_router(jobs_router, prefix="/api")
app.include_router(reports_router, prefix="/api")


@app.get("/")
def root():
    return {"status": "ok", "service": "HireSense API"}


@app.get("/api/health")
def health():
    """Liveness + resilience state: circuit breakers, job queue depth,
    dead-letter count and cache backend (TRACEN topics 02, 10, 15)."""
    return {
        "status": "ok",
        "service": "HireSense API",
        "resilience": {
            "cache_backend": cache_backend(),
            "cache_entries": len(get_cache()),
            "circuit_breakers": breaker_statuses(),
            "jobs_queued": job_queue.depth(),
            "jobs_dead_letter": job_queue.dead_letter_count(),
        },
    }
