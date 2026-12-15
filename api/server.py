"""FastAPI app: security middleware, API routes, media files and the built React app."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from api.common import get_config
from api.routes_approvals import router as approvals_router
from api.routes_core import router as core_router
from api.routes_research import router as research_router
from api.routes_studio import router as studio_router
from api.routes_production import router as production_router
from api.routes_publish import router as publish_router
from api.routes_settings import router as settings_router
from api.routes_library import router as library_router
from api.routes_autopilot import router as autopilot_router
from core.logger import get_logger, redact_sensitive_text, setup_logging

logger = get_logger("api")

# Browser origins allowed to call the API: the built app (same origin) and the Vite dev server.
ALLOWED_ORIGINS = {
    "http://127.0.0.1:8765",
    "http://localhost:8765",
    "http://127.0.0.1:5173",
    "http://localhost:5173",
}
CLIENT_HEADER = "x-studio-client"


def _same_local_origin(origin: str, host: str) -> bool:
    """The page this server itself served (any port), but only on a loopback name.

    Checking the host name stops DNS-rebinding pages (evil.example pointing at 127.0.0.1), whose Host
    header would carry their own name.
    """
    name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    return name in {"127.0.0.1", "localhost"} and origin == f"http://{host}"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
FRONTEND_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"


class LocalOnlyGuard(BaseHTTPMiddleware):
    """Block requests that other websites could make the browser send to this local API.

    - Requests from a browser must come from an allowed origin.
    - Write requests must carry the X-Studio-Client header. A custom header forces a CORS
      preflight, which only the allowed origins pass, so a random web page can't trigger
      renders, uploads or approvals.
    """

    async def dispatch(self, request: Request, call_next):  # type: ignore[override]
        if request.url.path.startswith("/api/"):
            origin = request.headers.get("origin")
            if origin and origin not in ALLOWED_ORIGINS and not _same_local_origin(origin, request.headers.get("host", "")):
                return JSONResponse({"detail": "Origin not allowed."}, status_code=403)
            if request.method not in SAFE_METHODS and request.headers.get(CLIENT_HEADER) != "web":
                return JSONResponse({"detail": "Missing X-Studio-Client header."}, status_code=403)
        return await call_next(request)


def create_app() -> FastAPI:
    config = get_config()
    setup_logging(config.logs_dir)
    app = FastAPI(title="YouTube AI Studio API", docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.add_middleware(LocalOnlyGuard)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=sorted(ALLOWED_ORIGINS),
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["content-type", CLIENT_HEADER],
    )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:  # noqa: ARG001
        logger.exception("API request failed", extra={"context": {"path": request.url.path}})
        return JSONResponse({"detail": redact_sensitive_text(f"Unexpected error: {exc}")}, status_code=500)

    app.include_router(core_router, prefix="/api")
    app.include_router(approvals_router, prefix="/api")
    app.include_router(research_router, prefix="/api")
    app.include_router(studio_router, prefix="/api")
    app.include_router(production_router, prefix="/api")
    app.include_router(publish_router, prefix="/api")
    app.include_router(settings_router, prefix="/api")
    app.include_router(library_router, prefix="/api")
    app.include_router(autopilot_router, prefix="/api")

    @app.get("/api/media/{rel_path:path}", include_in_schema=False)
    def media(rel_path: str) -> FileResponse:
        """Files from content/ only (thumbnails, videos, audio). Anything outside is refused."""
        root = Path(config.content_dir).resolve()
        target = (root / rel_path).resolve()
        if root not in target.parents or not target.is_file():
            raise HTTPException(status_code=404, detail="File not found.")
        return FileResponse(target)

    # The built React app, with client-side routes falling back to index.html.
    if FRONTEND_DIST.is_dir():
        @app.get("/{full_path:path}", include_in_schema=False)
        def spa(full_path: str) -> FileResponse:
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404)
            candidate = (FRONTEND_DIST / full_path).resolve()
            if full_path and FRONTEND_DIST in candidate.parents and candidate.is_file():
                # Hashed build files never change; cache them for a year.
                immutable = full_path.startswith("assets/")
                return FileResponse(
                    candidate,
                    headers={"Cache-Control": "public, max-age=31536000, immutable" if immutable else "no-cache"},
                )
            # index.html must always be re-checked, or a new build would keep loading old files.
            return FileResponse(FRONTEND_DIST / "index.html", headers={"Cache-Control": "no-cache"})

    return app

