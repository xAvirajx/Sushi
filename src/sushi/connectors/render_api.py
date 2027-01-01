"""Clean httpx Render REST API client with SafetyGate gating and CDP dashboard fallback."""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import httpx

from sushi.body.safety import ExecutionRequest, SafetyGate, SafetyTier
from sushi.config.keyring_store import CredentialKeyringStore
from sushi.core.config import SushiConfig
from sushi.core.redaction import redact_secrets

if TYPE_CHECKING:
    from sushi.body.browser_harness import BrowserHarness

RENDER_API_BASE = "https://api.render.com/v1"
RENDER_DASHBOARD_URL = "https://dashboard.render.com"
_SERVICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,80}$")


class RenderApiError(RuntimeError):
    """Structured exception for Render API validation or HTTP failures."""

    def __init__(self, error_code: str, message: str) -> None:
        self.error_code = error_code
        self.message = message
        super().__init__(f"[{error_code}] {message}")


def _default_http_client_factory() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=20.0, trust_env=False)


def _validate_https_public_url(raw_url: str, *, require_onrender: bool = False) -> str:
    cleaned = raw_url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() != "https":
        raise RenderApiError("INVALID_URL", "Render URL must use https://.")
    if parsed.username is not None or parsed.password is not None:
        raise RenderApiError("INVALID_URL", "Render URL must not contain userinfo.")
    if parsed.port not in (None, 443):
        raise RenderApiError("INVALID_URL", "Render URL must use default HTTPS port 443.")
    host = (parsed.hostname or "").lower()
    if not host:
        raise RenderApiError("INVALID_URL", "Render URL is missing hostname.")
    try:
        ip = ipaddress.ip_address(host)
        if not ip.is_global:
            raise RenderApiError("INVALID_URL", "Private/loopback IP URLs are forbidden.")
    except ValueError:
        pass
    if require_onrender and not host.endswith(".onrender.com"):
        raise RenderApiError(
            "INVALID_RENDER_HOST",
            f"Expected *.onrender.com URL, got '{host}'.",
        )
    return cleaned


class RenderApiClient:
    """Async Render REST API connector (`list_services`, `create_web_service`, deploys, verify)."""

    def __init__(
        self,
        *,
        safety_gate: SafetyGate,
        config: SushiConfig | None = None,
        api_key: str = "",
        keyring_store: CredentialKeyringStore | None = None,
        browser_harness: BrowserHarness | None = None,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self._safety_gate = safety_gate
        self._config = config
        self._explicit_api_key = api_key.strip()
        self._keyring = keyring_store
        self._browser = browser_harness
        self._http_factory = http_client_factory or _default_http_client_factory

    def _resolve_api_key(self) -> str:
        if self._explicit_api_key:
            return self._explicit_api_key
        if self._config is not None:
            cfg_key = str(getattr(self._config, "render_api_key", "") or "").strip()
            if cfg_key:
                return cfg_key
        if self._keyring is not None:
            stored = self._keyring.get_api_key("render")
            if stored and stored.strip():
                return stored.strip()
        return os.environ.get("RENDER_API_KEY", "").strip()

    @property
    def has_api_key(self) -> bool:
        """Return True when a Render API key is available from config, keyring, or env."""
        return bool(self._resolve_api_key())

    def _scrub(self, text: str) -> str:
        cleaned = redact_secrets(text, config=self._config)
        key = self._resolve_api_key()
        if key and len(key) >= 6:
            cleaned = cleaned.replace(key, "[REDACTED]")
        return cleaned

    async def _fallback_dashboard(self, *, session_id: str, action: str) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": False,
            "error_code": "RENDER_API_KEY_MISSING",
            "message": (
                f"RENDER_API_KEY is not configured for '{action}'. "
                "Add RENDER_API_KEY in Settings/keyring/env or finish in Render Dashboard."
            ),
            "dashboard_url": RENDER_DASHBOARD_URL,
        }
        if self._browser is not None:
            try:
                res = await self._browser.open_url(RENDER_DASHBOARD_URL, session_id=session_id)
                payload["fallback"] = "browser_cdp"
                payload["browser_opened"] = bool(res.ok)
                payload["browser_result"] = res.output
            except Exception as exc:
                payload["fallback"] = "browser_cdp_failed"
                payload["browser_error"] = self._scrub(str(exc))
        return payload

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        api_key = self._resolve_api_key()
        if not api_key:
            raise RenderApiError("RENDER_API_KEY_MISSING", "RENDER_API_KEY is not configured.")
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        async with self._http_factory() as client:
            resp = await client.request(
                method,
                f"{RENDER_API_BASE}{path}",
                headers=headers,
                params=params,
                json=json_body,
            )
            if resp.status_code >= 400:
                detail = self._scrub(resp.text[:300])
                raise RenderApiError(
                    "RENDER_HTTP_ERROR",
                    f"Render API {method} {path} failed (HTTP {resp.status_code}): {detail}",
                )
            if not resp.content:
                return {}
            return resp.json()

    async def list_services(
        self, *, limit: int = 20, session_id: str = "default"
    ) -> dict[str, Any]:
        """List Render services (Green read-only)."""
        if not self.has_api_key:
            return await self._fallback_dashboard(session_id=session_id, action="list_services")

        async def _exec() -> dict[str, Any]:
            raw = await self._request(
                "GET", "/services", params={"limit": max(1, min(int(limit), 50))}
            )
            items = raw if isinstance(raw, list) else []
            services: list[dict[str, Any]] = []
            for entry in items:
                svc = entry.get("service", entry) if isinstance(entry, dict) else {}
                if not isinstance(svc, dict):
                    continue
                details = svc.get("serviceDetails", {})
                services.append(
                    {
                        "id": str(svc.get("id") or ""),
                        "name": str(svc.get("name") or ""),
                        "type": str(svc.get("type") or ""),
                        "url": str(details.get("url") or "")
                        if isinstance(details, dict)
                        else "",
                        "branch": str(svc.get("branch") or ""),
                        "suspended": str(svc.get("suspended") or ""),
                    }
                )
            return {"ok": True, "action": "list_services", "services": services}

        res = await self._safety_gate.gate_and_execute(
            ExecutionRequest(
                tool_name="render_read",
                tier_level=0,
                args={"action": "list_services", "limit": limit},
                session_id=session_id,
                source="connector:render_api",
                summary="List Render services",
            ),
            _exec,
            min_tier=SafetyTier.GREEN,
        )
        return dict(res.output)

    async def get_deploy_status(
        self, service_id: str, *, limit: int = 5, session_id: str = "default"
    ) -> dict[str, Any]:
        """Fetch recent deployment statuses for a Render service (Green read-only)."""
        sid = service_id.strip()
        if not _SERVICE_ID_RE.fullmatch(sid):
            raise RenderApiError("INVALID_SERVICE_ID", f"Invalid Render service_id '{service_id}'.")
        if not self.has_api_key:
            return await self._fallback_dashboard(
                session_id=session_id, action="get_deploy_status"
            )

        async def _exec() -> dict[str, Any]:
            raw = await self._request(
                "GET",
                f"/services/{sid}/deploys",
                params={"limit": max(1, min(int(limit), 20))},
            )
            items = raw if isinstance(raw, list) else []
            deploys: list[dict[str, Any]] = []
            for entry in items:
                dep = entry.get("deploy", entry) if isinstance(entry, dict) else {}
                if not isinstance(dep, dict):
                    continue
                deploys.append(
                    {
                        "id": str(dep.get("id") or ""),
                        "status": str(dep.get("status") or ""),
                        "commit": str((dep.get("commit") or {}).get("id") or "")
                        if isinstance(dep.get("commit"), dict)
                        else "",
                        "created_at": str(dep.get("createdAt") or ""),
                        "finished_at": str(dep.get("finishedAt") or ""),
                    }
                )
            return {
                "ok": True,
                "action": "get_deploy_status",
                "service_id": sid,
                "deploys": deploys,
            }

        res = await self._safety_gate.gate_and_execute(
            ExecutionRequest(
                tool_name="render_read",
                tier_level=0,
                args={"action": "get_deploy_status", "service_id": sid},
                session_id=session_id,
                source="connector:render_api",
                summary=f"Check Render deploy status for {sid}",
            ),
            _exec,
            min_tier=SafetyTier.GREEN,
        )
        return dict(res.output)

    async def create_web_service(
        self,
        *,
        repo_url: str,
        service_name: str,
        branch: str = "main",
        build_command: str = "",
        start_command: str = "",
        owner_id: str = "",
        runtime: str = "python",
        plan: str = "free",
        region: str = "oregon",
        session_id: str = "default",
    ) -> dict[str, Any]:
        """Create a Render web service (Red-tier approval required)."""
        clean_repo = _validate_https_public_url(repo_url, require_onrender=False)
        clean_name = service_name.strip()
        if not clean_name:
            raise RenderApiError("INVALID_SERVICE_NAME", "service_name cannot be empty.")
        if not self.has_api_key:
            return await self._fallback_dashboard(
                session_id=session_id, action="create_web_service"
            )

        body: dict[str, Any] = {
            "type": "web_service",
            "name": clean_name,
            "repo": clean_repo,
            "branch": branch.strip() or "main",
            "autoDeploy": "yes",
            "serviceDetails": {
                "env": runtime.strip() or "python",
                "plan": plan.strip() or "free",
                "region": region.strip() or "oregon",
                "envSpecificDetails": {
                    "buildCommand": build_command.strip(),
                    "startCommand": start_command.strip(),
                },
            },
        }
        if owner_id.strip():
            body["ownerId"] = owner_id.strip()

        async def _exec() -> dict[str, Any]:
            raw = await self._request("POST", "/services", json_body=body)
            svc = raw.get("service", raw) if isinstance(raw, dict) else {}
            details = svc.get("serviceDetails", {}) if isinstance(svc, dict) else {}
            return {
                "ok": True,
                "action": "create_web_service",
                "service_id": str(svc.get("id") or "") if isinstance(svc, dict) else "",
                "name": clean_name,
                "url": str(details.get("url") or "") if isinstance(details, dict) else "",
            }

        res = await self._safety_gate.gate_and_execute(
            ExecutionRequest(
                tool_name="render_deploy_mutate",
                tier_level=0,
                args={
                    "action": "create_web_service",
                    "repo_url": clean_repo,
                    "service_name": clean_name,
                    "branch": branch,
                },
                session_id=session_id,
                source="connector:render_api",
                summary=f"Create Render web service '{clean_name}' from {clean_repo}",
            ),
            _exec,
            min_tier=SafetyTier.RED,
        )
        return dict(res.output)

    async def trigger_deploy(
        self,
        service_id: str,
        *,
        clear_cache: bool = False,
        session_id: str = "default",
        ttl_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Trigger a Render deployment (Red-tier approval required)."""
        sid = service_id.strip()
        if not _SERVICE_ID_RE.fullmatch(sid):
            raise RenderApiError("INVALID_SERVICE_ID", f"Invalid Render service_id '{service_id}'.")
        if not self.has_api_key:
            return await self._fallback_dashboard(session_id=session_id, action="trigger_deploy")

        async def _exec() -> dict[str, Any]:
            raw = await self._request(
                "POST",
                f"/services/{sid}/deploys",
                json_body={"clearCache": "clear" if clear_cache else "do_not_clear"},
            )
            dep = raw.get("deploy", raw) if isinstance(raw, dict) else {}
            return {
                "ok": True,
                "action": "trigger_deploy",
                "service_id": sid,
                "deploy_id": str(dep.get("id") or "") if isinstance(dep, dict) else "",
                "status": str(dep.get("status") or "") if isinstance(dep, dict) else "",
            }

        res = await self._safety_gate.gate_and_execute(
            ExecutionRequest(
                tool_name="render_deploy_mutate",
                tier_level=0,
                args={
                    "action": "trigger_deploy",
                    "service_id": sid,
                    "clear_cache": bool(clear_cache),
                },
                session_id=session_id,
                source="connector:render_api",
                summary=f"Trigger Render deploy for service '{sid}'",
            ),
            _exec,
            min_tier=SafetyTier.RED,
            ttl_seconds=ttl_seconds,
        )
        return dict(res.output)

    async def verify_live(
        self,
        url: str,
        *,
        expected_status: int = 200,
        require_onrender: bool = True,
        session_id: str = "default",
    ) -> dict[str, Any]:
        """Verify HTTP status on a live `.onrender.com` deployment URL (Green)."""
        safe_url = _validate_https_public_url(url, require_onrender=require_onrender)

        async def _exec() -> dict[str, Any]:
            async with self._http_factory() as client:
                resp = await client.get(safe_url, follow_redirects=False)
                ok = resp.status_code == int(expected_status)
                return {
                    "ok": ok,
                    "action": "verify_live",
                    "url": safe_url,
                    "status_code": resp.status_code,
                    "expected_status": int(expected_status),
                }

        res = await self._safety_gate.gate_and_execute(
            ExecutionRequest(
                tool_name="render_read",
                tier_level=0,
                args={"action": "verify_live", "url": safe_url},
                session_id=session_id,
                source="connector:render_api",
                summary=f"Verify live URL {safe_url}",
            ),
            _exec,
            min_tier=SafetyTier.GREEN,
        )
        return dict(res.output)

    async def execute_action(
        self,
        *,
        action: str,
        service_id: str = "",
        repo_url: str = "",
        service_name: str = "",
        branch: str = "main",
        build_command: str = "",
        start_command: str = "",
        owner_id: str = "",
        live_url: str = "",
        session_id: str = "default",
    ) -> dict[str, Any]:
        """Dispatch Render connector action cleanly by name."""
        act = action.strip().lower()
        if act == "list_services":
            return await self.list_services(session_id=session_id)
        if act == "create_web_service":
            return await self.create_web_service(
                repo_url=repo_url,
                service_name=service_name,
                branch=branch,
                build_command=build_command,
                start_command=start_command,
                owner_id=owner_id,
                session_id=session_id,
            )
        if act == "trigger_deploy":
            return await self.trigger_deploy(service_id, session_id=session_id)
        if act == "get_deploy_status":
            return await self.get_deploy_status(service_id, session_id=session_id)
        if act == "verify_live":
            return await self.verify_live(live_url or repo_url, session_id=session_id)
        raise RenderApiError("INVALID_ACTION", f"Unsupported render_deploy action '{action}'.")
