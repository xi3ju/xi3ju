# HireSense architecture

## Request flow
1. User selects a PDF/DOCX and pastes a job description in Next.js.
2. Browser sends multipart form data to FastAPI.
3. FastAPI validates extension, size, and job-description presence.
4. Parser extracts text from PDF or DOCX.
5. Skill extractor identifies terms from the starter vocabulary.
6. Matcher compares unique recognized job skills against resume skills.
7. API returns a coverage percentage and matched/missing lists.
8. Next.js renders the result.

## Current limitations
- No OCR for scanned/image-only PDFs.
- Skill vocabulary is intentionally small and exact-match based.
- Semantic model is an optional future experiment, not active in the request path.
- Database models are a foundation; the initial API does not persist uploads or analyses.
- Authentication, dashboard history, report export, and LLM recommendations are roadmap items.

## Resilience (TRACEN Vibe Coding Trail, applied 2026-12-03)

Production rules from the TRACEN trail, implemented as working code
(no redesign, no new user-facing features):

- **Rate limiting (topic 01)** — `app/core/rate_limit.py`: token-bucket
  middleware on all `/api/*` routes (120 req/min per caller; 10 uploads/min
  per IP), 429 + `Retry-After` + `X-RateLimit-*` headers. Health/root exempt.
- **Caching with TTL (topic 02)** — `app/core/cache.py`: in-memory TTL cache,
  Redis when `REDIS_URL` is set (compose ships a redis service); falls back
  to memory if Redis is unreachable. Analysis computations cached 1h by
  input hash; history/single-analysis GETs cached 60s; writes invalidate.
- **Timeouts (topics 10–11)** — 15s axios timeout in the Next.js client;
  20s cap (`HIRESENSE_MODEL_LOAD_TIMEOUT`) on the optional embedding-model
  load; the static site's analysis worker has a 30s safety timeout with a
  synchronous fallback.
- **Retries with exponential backoff + jitter (topics 12–13)** —
  `app/core/resilience.py`: max 3 attempts, 1s/2s/4s + jitter, transient
  failures only (timeouts/5xx). Used by the model load and the job worker;
  the frontend retries the same way (honouring `Retry-After` on 429).
- **Circuit breaker (topic 10)** — `app/core/circuit_breaker.py`: the
  sentence-transformers load trips open after 3 failures for 60s; semantic
  similarity then degrades gracefully to TF-IDF. State visible in
  `GET /api/health` under `resilience`.
- **Idempotency (topic 14)** — `app/core/idempotency.py`: clients send
  `Idempotency-Key` on POST `/api/analyze-upload` and `/api/analyze-jobs`;
  replays return the stored response (`X-Idempotency-Replayed: true`)
  without re-processing or double-saving. The Next.js client attaches a
  fresh key per logical request (reused across retries).
- **Background queue + DLQ (topic 15)** — `app/core/jobs.py` + `app/api/jobs.py`:
  POST `/api/analyze-jobs` returns 202 with a job id; a worker processes it
  off the request path; clients poll GET `/api/analyze-jobs/{id}`. Failed
  jobs go to the dead-letter queue (`GET /api/jobs/dead-letter`, login
  required). The synchronous `/api/analyze-upload` is kept for compatibility.
- **CI/CD (topic 06)** — `.github/workflows/ci.yml`: backend pytest +
  frontend build + Docker build check on push/PR to main. The static Pages
  site has its own deploy workflow in `hiresense-pages/.github/workflows/pages.yml`.
- **Docker (topic 07)** — existing Dockerfiles + compose verified (compose
  now includes a redis service). No Docker daemon was available in the
  sandbox, so `docker build` / `docker compose config` were not run there;
  the CI workflow runs the Docker build check on GitHub runners.

Deliberately skipped: Kubernetes (single-app project, no orchestration
need), load balancer / API gateway (no multi-service topology yet),
sagas and distributed transactions (single database), pub/sub and EDA
(no cross-service events), cron jobs (no scheduled work in the app —
the profile-cards workflow already covers the one daily job).
