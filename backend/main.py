import asyncio
import os
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from backend.core.config import settings, BASE_DIR
from backend.database.db import init_db
from backend.api.routes import router as api_router
from backend.api.metrics import metrics_router
from backend.api.diagnostics import diagnostics_router
from backend.api.auth import auth_router
from backend.automations.scheduler import automation_scheduler
from backend.execution.browser import BrowserManager

from backend.api.websocket import redis_ws_bridge_loop


# Per-endpoint rate limiting middleware (sliding window)
# Configurable via env: BENNIE_RATE_LIMIT_PER_MIN, BENNIE_RATE_LIMIT_PER_ENDPOINT_PER_MIN
_RATE_LIMIT_WINDOWS: dict[str, deque] = defaultdict(deque)

# Endpoint-specific limits (requests per minute)
# Default: 60 req/min for GET, 30 req/min for POST/PUT/DELETE
ENDPOINT_RATE_LIMITS: dict[str, int] = {
    "GET": int(os.getenv("BENNIE_RATE_LIMIT_GET_PER_MIN", "60")),
    "POST": int(os.getenv("BENNIE_RATE_LIMIT_POST_PER_MIN", "30")),
    "PUT": int(os.getenv("BENNIE_RATE_LIMIT_PUT_PER_MIN", "30")),
    "DELETE": int(os.getenv("BENNIE_RATE_LIMIT_DELETE_PER_MIN", "30")),
}

# Endpoint-specific overrides
ENDPOINT_OVERRIDES: dict[str, int] = {
    "/api/tasks": int(os.getenv("BENNIE_RATE_LIMIT_TASKS_PER_MIN", "30")),
    "/api/research": int(os.getenv("BENNIE_RATE_LIMIT_RESEARCH_PER_MIN", "10")),
    "/api/memory": int(os.getenv("BENNIE_RATE_LIMIT_MEMORY_PER_MIN", "60")),
    "/api/automations": int(os.getenv("BENNIE_RATE_LIMIT_AUTOMATIONS_PER_MIN", "20")),
    "/api/extension/handover": int(os.getenv("BENNIE_RATE_LIMIT_EXTENSION_PER_MIN", "20")),
}


async def rate_limit_middleware(request: Request, call_next):
    """Per-endpoint rate limiting using sliding window."""
    # Skip rate limiting for health checks and static files
    path = request.url.path
    if path in ("/api/health", "/api/health/", "/health", "/health/", "/", "/favicon.ico"):
        return await call_next(request)
    if path.startswith("/screenshots/") or path.startswith("/assets/") or path.startswith("/static/"):
        return await call_next(request)

    # Determine rate limit key: owner + endpoint + method
    owner = request.headers.get("X-Bennie-Owner", "anonymous").strip()
    if not owner:
        owner = "anonymous"
    method = request.method
    endpoint_key = f"{owner}:{method}:{path}"

    # Determine limit
    limit = ENDPOINT_OVERRIDES.get(path)
    if limit is None:
        limit = ENDPOINT_RATE_LIMITS.get(method, 60)

    if limit <= 0:
        return await call_next(request)

    now = time.monotonic()
    bucket = _RATE_LIMIT_WINDOWS[endpoint_key]

    # Clean old entries
    while bucket and (now - bucket[0]) > 60.0:
        bucket.popleft()

    if len(bucket) >= limit:
        return JSONResponse(
            status_code=429,
            content={
                "detail": f"Rate limit exceeded for {method} {path} ({limit} req/min). Please retry shortly.",
                "retry_after": 60,
            },
            headers={"Retry-After": "60"},
        )

    bucket.append(now)
    response = await call_next(request)
    # Add rate limit headers
    response.headers["X-RateLimit-Limit"] = str(limit)
    response.headers["X-RateLimit-Remaining"] = str(max(0, limit - len(bucket)))
    response.headers["X-RateLimit-Reset"] = str(int(now + 60))
    return response

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: initialize SQLite database tables and safe automation scheduler
    await init_db()
    await automation_scheduler.start_background_loop(poll_seconds=15.0)
    print("Creating Redis WebSocket bridge task...", flush=True)

    async def _bridge_wrapper():
        try:
            await redis_ws_bridge_loop()
        except Exception as e:
            print(f"Redis WebSocket bridge ERROR: {e}", flush=True)
            import traceback
            traceback.print_exc()

    ws_task = asyncio.create_task(_bridge_wrapper())
    print(f"Redis WebSocket bridge task created: {ws_task}", flush=True)
    yield
    # Shutdown: stop scheduler & cleanly close browser if open
    ws_task.cancel()
    await automation_scheduler.stop_background_loop()
    browser = BrowserManager.get_instance()
    await browser.close()

app = FastAPI(
    title=settings.app_name,
    version=settings.version,
    description="Trustworthy, local-first autonomous browser agent",
    lifespan=lifespan
)

# CORS — restricted to local desktop origins and exact Bennie Chrome extension ID when configured
_default_origins = ["http://127.0.0.1:8000", "http://localhost:8000", "http://127.0.0.1:8011", "http://localhost:8011", "http://127.0.0.1:3000", "http://localhost:3000"]
_env_origins = [o.strip() for o in os.getenv("BENNIE_ALLOWED_ORIGINS", "").split(",") if o.strip()]
_allowed_origins = list(_env_origins or _default_origins)
_ext_id = os.getenv("BENNIE_EXTENSION_ID", "").strip()
if _ext_id:
    _allowed_origins.append(f"chrome-extension://{_ext_id}")
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

# Add rate limiting middleware
app.middleware("http")(rate_limit_middleware)

# Mount API
app.include_router(auth_router, prefix="/api")
app.include_router(api_router, prefix="/api")
app.include_router(metrics_router, prefix="/api")
app.include_router(diagnostics_router, prefix="/api")
# WebSocket endpoints are already included via api_router with prefix="/api"

# Mount static screenshots and assets
app.mount("/screenshots", StaticFiles(directory=settings.screenshots_dir), name="screenshots")
app.mount("/assets", StaticFiles(directory=str(BASE_DIR / "assets")), name="assets")

# Mount frontend
frontend_dir = BASE_DIR / "frontend"
if (frontend_dir / "index.html").exists():
    app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")
