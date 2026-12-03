import axios, { type AxiosError, type AxiosRequestConfig, type InternalAxiosRequestConfig } from "axios";

export const api = axios.create({
  baseURL: process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000",
  // TRACEN: strict timeout — a hung backend must fail fast instead of
  // leaving the UI spinning forever. 15s covers a real analysis round-trip.
  timeout: 15000,
});

function newIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) return crypto.randomUUID();
  return `key-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

api.interceptors.request.use((config) => {
  if (typeof window !== "undefined") {
    const token = localStorage.getItem("hiresense_token");
    if (token) config.headers.Authorization = `Bearer ${token}`;
  }
  // TRACEN: idempotency (topic 14). Every POST carries a unique key, and
  // axios reuses the same config (and key) across retries of that request,
  // so a retried upload is de-duplicated server-side instead of running
  // twice. A genuinely new request gets a fresh key.
  if (config.method?.toLowerCase() === "post" && !config.headers["Idempotency-Key"]) {
    config.headers["Idempotency-Key"] = newIdempotencyKey();
  }
  return config;
});

/* ------------------------------------------------------------------ */
/* TRACEN: retries with exponential backoff + jitter.                  */
/* Retries ONLY on network errors (incl. timeouts), 5xx and 429.      */
/* Max 3 retries, delays 1s / 2s / 4s (+ jitter). 4xx other than 429   */
/* is a client error and is never retried. A 429 honours the server's  */
/* Retry-After header when present. POST /api/analyze-upload is safe  */
/* to retry because every POST carries an Idempotency-Key (see the      */
/* request interceptor above) that the backend de-duplicates.          */
/* ------------------------------------------------------------------ */

const MAX_RETRIES = 3;
const BACKOFF_BASE_MS = [1000, 2000, 4000];

type RetryableConfig = InternalAxiosRequestConfig & { _retryCount?: number; _fromCache?: boolean };

function retryDelayMs(error: AxiosError, attempt: number): number {
  const retryAfter = error.response?.headers?.["retry-after"];
  if (error.response?.status === 429 && retryAfter != null) {
    const seconds = Number(retryAfter);
    if (Number.isFinite(seconds) && seconds >= 0) {
      // Honour the server, but cap the wait so a bad header can't stall us.
      return Math.min(seconds * 1000, 30000);
    }
  }
  const base = BACKOFF_BASE_MS[attempt] ?? 4000;
  // Jitter: 50–100% of the base delay, so clients don't retry in lockstep.
  return Math.floor(base * (0.5 + Math.random() * 0.5));
}

function isRetryable(error: AxiosError): boolean {
  if (!error.response) return true; // network error or timeout (no response)
  const status = error.response.status;
  return status === 429 || status >= 500;
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

api.interceptors.response.use(
  (response) => {
    // TRACEN: caching with TTL — remember fresh GET responses (see below).
    const config = response.config as RetryableConfig;
    if (
      config.method?.toLowerCase() === "get" &&
      response.status === 200 &&
      !config._fromCache
    ) {
      getCache.set(cacheKeyFor(config), {
        data: response.data,
        expiresAt: Date.now() + GET_CACHE_TTL_MS,
      });
    }
    return response;
  },
  async (error: AxiosError) => {
    const config = error.config as RetryableConfig | undefined;
    if (!config || !isRetryable(error)) return Promise.reject(error);
    const attempt = config._retryCount ?? 0;
    if (attempt >= MAX_RETRIES) return Promise.reject(error);
    config._retryCount = attempt + 1;
    await sleep(retryDelayMs(error, attempt));
    return api.request(config);
  }
);

/* ------------------------------------------------------------------ */
/* TRACEN: caching with TTL for GET requests.                          */
/* In-memory Map, 60s TTL. Only successful GETs are cached, and only   */
/* the history / single-analysis reads (the two GETs this app makes).  */
/* A DELETE, or a new analysis POST, invalidates those entries so the  */
/* dashboard never shows a deleted or stale analysis.                  */
/* ------------------------------------------------------------------ */

const GET_CACHE_TTL_MS = 60 * 1000;

type CacheEntry = { data: unknown; expiresAt: number };
const getCache = new Map<string, CacheEntry>();

function cacheKeyFor(config: AxiosRequestConfig): string {
  const params = config.params ? JSON.stringify(config.params) : "";
  return `${(config.method || "get").toLowerCase()}::${config.url || ""}::${params}`;
}

function isCachableGet(config: AxiosRequestConfig): boolean {
  if (config.method?.toLowerCase() !== "get") return false;
  const url = config.url || "";
  return url.startsWith("/api/history") || url.startsWith("/api/analysis/");
}

/** Drop every cached history / analysis entry (called after a DELETE or a new analysis). */
export function invalidateAnalysisCache(): void {
  for (const key of getCache.keys()) {
    if (key.includes("/api/history") || key.includes("/api/analysis/")) {
      getCache.delete(key);
    }
  }
}

api.interceptors.request.use((config) => {
  const method = config.method?.toLowerCase();
  if (method === "delete" || (method === "post" && (config.url || "").includes("/api/analyze-upload"))) {
    // Mutations invalidate first, so the next GET refetches fresh data.
    invalidateAnalysisCache();
    return config;
  }
  if (!isCachableGet(config)) return config;
  const entry = getCache.get(cacheKeyFor(config));
  if (entry && Date.now() < entry.expiresAt) {
    // Serve from cache without touching the network: short-circuit axios
    // with an adapter that resolves to the cached response.
    const cfg = config as RetryableConfig;
    cfg._fromCache = true;
    config.adapter = async () => ({
      data: entry.data,
      status: 200,
      statusText: "OK",
      headers: {},
      config,
    });
  } else if (entry) {
    getCache.delete(cacheKeyFor(config)); // expired — drop it, fetch fresh
  }
  return config;
});

export type Recommendation = {
  skill: string;
  evidence: string;
  suggestion: string;
  resource: string;
  url: string;
};

export type AnalysisResult = {
  id?: string | null;
  score: number;
  score_type: string;
  semantic_score?: number;
  semantic_method?: string;
  resume_skills: string[];
  job_skills: string[];
  matched_skills: string[];
  missing_skills: string[];
  total_required: number;
  by_category?: Record<string, string[]>;
  recommendations?: Recommendation[];
  saved?: boolean;
  note: string;
  filename?: string;
  job_title?: string | null;
  created_at?: string | null;
};

export function getStoredUser(): { name: string; email: string } | null {
  if (typeof window === "undefined") return null;
  const raw = localStorage.getItem("hiresense_user");
  return raw ? JSON.parse(raw) : null;
}

export function logout() {
  localStorage.removeItem("hiresense_token");
  localStorage.removeItem("hiresense_user");
}
