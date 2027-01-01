"""Dedicated featherweight mobile PWA routes (`/m`, `/m/manifest.json`)."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse

from sushi.core.config import SushiConfig
from sushi.server.auth import (
    SESSION_COOKIE_NAME,
    TAILSCALE_SESSION_TTL_SECONDS,
    has_tailscale_identity_header,
    is_trusted_tailscale_serve_user,
    sign_session_token,
)


def create_mobile_router(*, static_dir: Path, config: SushiConfig) -> APIRouter:
    """Create the decoupled `/m` mobile PWA router."""
    router = APIRouter(tags=["mobile"])

    def _serve_mobile_html(request: Request) -> Response:
        response = FileResponse(static_dir / "mobile.html", media_type="text/html")
        if has_tailscale_identity_header(request):
            if not config.tailscale_allowed_users:
                # Allow phone browsers to authenticate via 6-digit pairing code / QR cookie.
                return response
            ts_user = is_trusted_tailscale_serve_user(
                request, config.tailscale_allowed_users
            )
            if ts_user is None:
                raise HTTPException(
                    status_code=403,
                    detail="Untrusted Tailscale identity header.",
                )
            if config.app_secret:
                token = sign_session_token(
                    config.app_secret,
                    ttl_seconds=TAILSCALE_SESSION_TTL_SECONDS,
                )
                response.set_cookie(
                    key=SESSION_COOKIE_NAME,
                    value=token,
                    max_age=TAILSCALE_SESSION_TTL_SECONDS,
                    httponly=True,
                    samesite="lax",
                    secure=True,
                    path="/",
                )
        return response

    @router.get("/m")
    async def mobile_index(request: Request) -> Response:
        return _serve_mobile_html(request)

    @router.get("/m/pair")
    async def mobile_pair(request: Request) -> Response:
        return _serve_mobile_html(request)

    @router.get("/m/manifest.json")
    async def mobile_manifest() -> FileResponse:
        return FileResponse(
            static_dir / "mobile-manifest.json",
            media_type="application/manifest+json",
        )

    return router
