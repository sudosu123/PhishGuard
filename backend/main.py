"""FastAPI application entry point.

Run from the project root:
    uvicorn backend.main:app --reload
"""

from __future__ import annotations

import time
from collections import defaultdict, deque
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.config import settings
from backend.routes.chat import router as chat_router

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_DIR = PROJECT_ROOT / "frontend"

app = FastAPI(
    title="PhishGuard API",
    description="Backend API for PhishGuard, an AI-powered phishing detection and awareness chatbot.",
    version="1.0.0",
)

# --- CORS ---
# Allows the frontend (served from file://, localhost, or the same server) to call the API.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
)


# --- Simple in-memory rate limiting (best-effort, per-process) ---
# This is a small safety guard for local/dev use. It is NOT a replacement for
# production-grade rate limiting (which would use Redis or a gateway).
_RATE_LIMIT_WINDOW_SECONDS = 60
_RATE_LIMIT_MAX_REQUESTS = 30  # max chat requests per IP per window
_rate_buckets: dict[str, deque[float]] = defaultdict(deque)


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    # Only rate-limit chat requests (the expensive endpoint).
    if request.url.path == "/chat" and request.method.upper() == "POST":
        client_ip = request.client.host if request.client else "unknown"
        now = time.monotonic()
        bucket = _rate_buckets[client_ip]

        # Drop timestamps outside the window.
        window_start = now - _RATE_LIMIT_WINDOW_SECONDS
        while bucket and bucket[0] < window_start:
            bucket.popleft()

        if len(bucket) >= _RATE_LIMIT_MAX_REQUESTS:
            return JSONResponse(
                status_code=429,
                content={
                    "ok": False,
                    "error": "Too many requests. Please wait a minute before trying again.",
                },
            )

        bucket.append(now)

    return await call_next(request)


# --- Routes ---
app.include_router(chat_router)


@app.get("/health")
async def health_check():
    """Simple health check used by the frontend and for manual testing."""
    primary = settings.primary_provider
    if primary == "freeai":
        model = settings.freeai_model
    elif primary == "gemini":
        model = settings.gemini_model
    else:
        model = None

    return {
        "status": "ok",
        "message": "PhishGuard backend is running",
        "provider": primary,
        "model": model,
        "api_key_configured": settings.has_api_key,
        "providers": {
            "freeai": {"configured": settings.has_freeai_key, "model": settings.freeai_model},
            "gemini": {"configured": settings.has_gemini_key, "model": settings.gemini_model},
        },
    }


@app.get("/v1/models")
async def list_models_compat():
    """Compatibility endpoint for tools that probe OpenAI-style APIs.

    This app's own chat API is POST /chat (SSE). This endpoint exists only to
    prevent noisy 404 probes from clients/extensions.
    """
    models = []
    if settings.has_freeai_key:
        models.append({"id": settings.freeai_model, "object": "model", "owned_by": "freeai"})
    if settings.has_gemini_key:
        models.append({"id": settings.gemini_model, "object": "model", "owned_by": "gemini"})
    if not models:
        models.append({"id": "none", "object": "model", "owned_by": "unconfigured"})
    return {"object": "list", "data": models}


@app.get("/favicon.ico")
async def favicon():
    # No favicon bundled; return no-content to avoid 404 noise.
    from fastapi.responses import Response
    return Response(status_code=204)


# --- Serve the frontend (convenient for local use) ---
# Mount /css and /js so the HTML can reference them with relative paths.
if FRONTEND_DIR.exists():
    app.mount("/css", StaticFiles(directory=FRONTEND_DIR / "css"), name="css")
    app.mount("/js", StaticFiles(directory=FRONTEND_DIR / "js"), name="js")


@app.get("/")
async def serve_frontend():
    """Serve the chat UI."""
    index_path = FRONTEND_DIR / "index.html"
    if index_path.exists():
        return FileResponse(index_path)
    return JSONResponse(
        {"message": "Frontend not found. Open frontend/index.html manually."},
        status_code=404,
    )


# --- Friendly error handlers ---
@app.exception_handler(404)
async def not_found_handler(request: Request, exc):
    return JSONResponse(status_code=404, content={"ok": False, "error": "Endpoint not found."})


@app.exception_handler(405)
async def method_not_allowed_handler(request: Request, exc):
    return JSONResponse(status_code=405, content={"ok": False, "error": "Method not allowed."})


@app.exception_handler(500)
async def internal_error_handler(request: Request, exc):
    # Never leak stack traces to the client.
    return JSONResponse(
        status_code=500,
        content={"ok": False, "error": "An unexpected server error occurred. Please try again."},
    )
