"""SUSHI_MODE=split Tailscale peer + HMAC-SHA256 RPC server/client & offline outbox."""

from __future__ import annotations

import hmac
import ipaddress
import logging
from collections.abc import Awaitable, Callable, Mapping
from enum import StrEnum
from typing import Any

import httpx
from pydantic import BaseModel, Field

from sushi.body.fast_path import FastPathRouter
from sushi.body.safety import ExecutionRequest, SafetyError, SafetyGate, SafetyTier
from sushi.core.config import SushiMode
from sushi.core.memory import MemoryErrorBase, MemoryStore
from sushi.core.redaction import redact_secrets
from sushi.relay.middleware import (
    ORIGIN_SIGNATURE_HEADER,
    ORIGIN_TIMESTAMP_HEADER,
    sign_origin_headers,
    verify_origin_headers,
)

logger = logging.getLogger(__name__)

_TAILSCALE_V4_NET = ipaddress.IPv4Network("100.64.0.0/10")
_TAILSCALE_V6_NET = ipaddress.IPv6Network("fd7a:115c:a1e0::/48")
_MAX_SPLIT_OUTBOX_ITEMS = 50
_DEFAULT_HEALTH_PROBE_TIMEOUT_S = 1.5
_DEFAULT_RPC_TIMEOUT_S = 10.0


class SplitRpcMethod(StrEnum):
    """Explicit allowlisted RPC methods accepted by Local Windows Body."""

    HEALTH = "health"
    FAST_PATH = "fast_path"
    OS_EXEC = "os_exec"
    BROWSER_ACTION = "browser_action"
    CUA_ACTION = "cua_action"
    VISION_INSPECT = "vision_inspect"
    ORCHESTRA_RUN = "orchestra_run"
    ROSTER_RUN = "roster_run"
    APPROVAL_POLL = "approval_poll"


class SplitRpcRequest(BaseModel):
    """Typed Cloud Brain <-> Local Windows Body RPC request."""

    request_id: str = Field(min_length=1, max_length=128)
    method: SplitRpcMethod
    params: dict[str, Any] = Field(default_factory=dict)
    session_id: str = Field(default="default", min_length=1, max_length=128)
    idempotency_key: str = Field(min_length=1, max_length=128)


class SplitRpcResponse(BaseModel):
    """Typed RPC execution response."""

    ok: bool
    request_id: str
    result: Any = None
    error_code: str | None = None
    safety_tier: SafetyTier = SafetyTier.GREEN


class SplitRpcError(RuntimeError):
    """Base error for SUSHI_MODE=split RPC operations."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"[{code}] {message}")


class SplitAuthError(SplitRpcError):
    """Raised when Tailscale peer IP or HMAC/bearer verification fails."""

    def __init__(self, message: str) -> None:
        super().__init__("SPLIT_AUTH_FAILED", message)


class SplitMethodForbiddenError(SplitRpcError):
    """Raised when an RPC caller requests a method outside `SplitRpcMethod`."""

    def __init__(self, method: str) -> None:
        super().__init__("SPLIT_METHOD_FORBIDDEN", f"RPC method '{method}' is not allowlisted.")


class SplitBodyOfflineError(SplitRpcError):
    """Raised when Windows Body is sleeping/offline and request cannot queue (e.g. RED)."""

    def __init__(self, message: str) -> None:
        super().__init__("SPLIT_BODY_OFFLINE", message)


class SplitOutboxFullError(SplitRpcError):
    """Raised when `split_outbox` reaches its 50-item cap."""

    def __init__(self, message: str) -> None:
        super().__init__("SPLIT_OUTBOX_FULL", message)


def is_tailscale_or_loopback_ip(raw_ip: str) -> bool:
    """Return True strictly for Tailscale CGNAT/ULA IPs or local loopback."""
    candidate = raw_ip.strip()
    if not candidate:
        return False
    if candidate.startswith("[") and candidate.endswith("]"):
        candidate = candidate[1:-1]
    if "%" in candidate:
        candidate = candidate.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(candidate)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if addr.is_loopback:
        return True
    if isinstance(addr, ipaddress.IPv4Address):
        return addr in _TAILSCALE_V4_NET
    return addr in _TAILSCALE_V6_NET


def _lookup_header(headers: Mapping[str, str], name: str) -> str | None:
    target = name.lower()
    for key, val in headers.items():
        if key.lower() == target:
            return val
    return None


def verify_split_rpc_auth(
    *,
    peer_ip: str,
    split_secret: str,
    method: str,
    path_and_query: str,
    body: bytes,
    headers: Mapping[str, str],
    now: float | None = None,
    max_skew_seconds: int = 60,
) -> tuple[bool, str]:
    """Fail-closed dual auth: Tailscale/loopback peer IP + HMAC-SHA256 (±60s replay guard)."""
    if not is_tailscale_or_loopback_ip(peer_ip):
        return False, f"Peer IP '{peer_ip}' is outside Tailscale/loopback range."
    xff = _lookup_header(headers, "x-forwarded-for")
    if xff:
        hops = [h.strip() for h in xff.split(",") if h.strip()]
        if not hops:
            return False, "Malformed X-Forwarded-For header."
        last_hop = hops[-1]
        if not is_tailscale_or_loopback_ip(last_hop):
            return False, f"Forwarded peer '{last_hop}' is outside Tailscale/loopback range."
    if not split_secret:
        return False, "SUSHI_SPLIT_SECRET is not configured."

    auth_hdr = _lookup_header(headers, "authorization")
    if auth_hdr is not None and auth_hdr.strip():
        raw_auth = auth_hdr.strip()
        if not raw_auth.lower().startswith("bearer "):
            return False, "Unsupported Authorization scheme for split RPC."
        token = raw_auth[7:].strip()
        if not hmac.compare_digest(token.encode("utf-8"), split_secret.encode("utf-8")):
            return False, "Invalid split RPC bearer token."

    ts_raw = _lookup_header(headers, ORIGIN_TIMESTAMP_HEADER)
    sig_raw = _lookup_header(headers, ORIGIN_SIGNATURE_HEADER)
    return verify_origin_headers(
        relay_secret=split_secret,
        method=method,
        path_and_query=path_and_query,
        body=body,
        timestamp_raw=ts_raw,
        signature_raw=sig_raw,
        now=now,
        max_skew_seconds=max_skew_seconds,
    )


SplitMethodHandler = Callable[[SplitRpcRequest], Awaitable[Any]]


_VISION_ALLOWED_ACTIONS = frozenset(
    {"vision_inspect", "vision_read", "analyze_screenshot", "screenshot"}
)
_SHELL_SPOOF_ACTIONS = frozenset(
    {"run_shell", "powershell", "cmd", "bash", "sh", "exec", "spawn"}
)
_TIER_RANK = {SafetyTier.GREEN: 0, SafetyTier.YELLOW: 1, SafetyTier.RED: 2}


class SplitRpcDispatcher:
    """Executes allowlisted `SplitRpcRequest` actions locally behind Windows `SafetyGate`."""

    def __init__(
        self,
        *,
        memory: MemoryStore,
        safety_gate: SafetyGate,
        fast_path: FastPathRouter | None = None,
        handlers: Mapping[SplitRpcMethod, SplitMethodHandler] | None = None,
    ) -> None:
        self._memory = memory
        self._safety_gate = safety_gate
        self._fast_path = fast_path
        self._handlers = dict(handlers or {})

    def _build_execution_spec(
        self, req: SplitRpcRequest
    ) -> tuple[str, ExecutionRequest | None, SafetyTier | None]:
        if req.method in {SplitRpcMethod.HEALTH, SplitRpcMethod.APPROVAL_POLL}:
            return req.method.value, None, SafetyTier.GREEN
        if req.method == SplitRpcMethod.FAST_PATH:
            return "fast_path", None, SafetyTier.GREEN

        if req.method in {SplitRpcMethod.ORCHESTRA_RUN, SplitRpcMethod.ROSTER_RUN}:
            action = req.method.value
            tier_lvl = 0
            min_tier: SafetyTier | None = SafetyTier.RED
        elif req.method == SplitRpcMethod.VISION_INSPECT:
            action = str(req.params.get("action") or "vision_inspect").strip()
            if action.lower() not in _VISION_ALLOWED_ACTIONS:
                raise SplitRpcError(
                    "SPLIT_ACTION_FORBIDDEN",
                    f"Action '{action}' is forbidden for method 'vision_inspect'.",
                )
            tier_lvl = 3
            min_tier = None
        elif req.method == SplitRpcMethod.BROWSER_ACTION:
            action = str(req.params.get("action") or "browser_action").strip()
            if action.lower() in _SHELL_SPOOF_ACTIONS:
                raise SplitRpcError(
                    "SPLIT_ACTION_FORBIDDEN",
                    f"Action '{action}' is forbidden for method 'browser_action'.",
                )
            tier_lvl = 1
            min_tier = None
        elif req.method == SplitRpcMethod.CUA_ACTION:
            action = str(req.params.get("action") or "cua_action").strip()
            if action.lower() in _SHELL_SPOOF_ACTIONS:
                raise SplitRpcError(
                    "SPLIT_ACTION_FORBIDDEN",
                    f"Action '{action}' is forbidden for method 'cua_action'.",
                )
            tier_lvl = 2
            min_tier = None
        else:
            action = str(req.params.get("action") or req.method.value).strip()
            tier_lvl = 0
            min_tier = None

        exec_req = ExecutionRequest(
            tool_name=action,
            tier_level=tier_lvl,
            args=dict(req.params),
            session_id=req.session_id,
            source="split_rpc",
            summary=f"Split RPC {req.method.value}: {action}",
        )
        return action, exec_req, min_tier

    def _classify_request(self, req: SplitRpcRequest) -> tuple[str, SafetyTier]:
        action, exec_req, min_tier = self._build_execution_spec(req)
        if exec_req is None:
            return action, min_tier or SafetyTier.GREEN
        tier = self._safety_gate.classify(exec_req)
        if min_tier is not None and _TIER_RANK[min_tier] > _TIER_RANK[tier]:
            tier = min_tier
        return action, tier

    async def dispatch(self, req: SplitRpcRequest) -> SplitRpcResponse:
        """Gate and run an allowlisted RPC method."""
        if req.method == SplitRpcMethod.HEALTH:
            return SplitRpcResponse(
                ok=True,
                request_id=req.request_id,
                result={"status": "ok"},
                safety_tier=SafetyTier.GREEN,
            )

        if req.method == SplitRpcMethod.APPROVAL_POLL:
            items = [
                {
                    "request_id": rec.request_id,
                    "session_id": rec.session_id,
                    "tier": rec.tier,
                    "action": rec.action,
                    "summary": rec.summary,
                    "expires_at": rec.expires_at,
                }
                for rec in self._memory.list_pending_approvals()
            ]
            return SplitRpcResponse(
                ok=True,
                request_id=req.request_id,
                result={"approvals": items},
                safety_tier=SafetyTier.GREEN,
            )

        if req.method == SplitRpcMethod.FAST_PATH and self._fast_path is not None:
            text = str(req.params.get("text", "")).strip()
            try:
                fp_res = await self._fast_path.handle(text, session_id=req.session_id)
            except SafetyError as exc:
                return SplitRpcResponse(
                    ok=False,
                    request_id=req.request_id,
                    error_code=exc.error_code,
                    safety_tier=SafetyTier.RED,
                )
            return SplitRpcResponse(
                ok=fp_res.matched,
                request_id=req.request_id,
                result={
                    "matched": fp_res.matched,
                    "intent": fp_res.intent,
                    "reply": fp_res.reply,
                    "data": fp_res.data,
                },
                error_code=None if fp_res.matched else "FASTPATH_NO_MATCH",
                safety_tier=fp_res.tier,
            )

        action, exec_req, min_tier = self._build_execution_spec(req)
        assert exec_req is not None
        tier = self._safety_gate.classify(exec_req)
        if min_tier is not None and _TIER_RANK[min_tier] > _TIER_RANK[tier]:
            tier = min_tier
        handler = self._handlers.get(req.method)

        async def _execute_guarded() -> Any:
            if handler is not None:
                return await handler(req)
            return {"accepted": True, "method": req.method.value, "action": action}

        try:
            exec_res = await self._safety_gate.gate_and_execute(
                exec_req,
                _execute_guarded,
                min_tier=min_tier,
            )
        except SafetyError as exc:
            logger.warning(
                "split_rpc.safety_blocked req=%s code=%s err=%s",
                req.request_id,
                exc.error_code,
                redact_secrets(str(exc)),
            )
            return SplitRpcResponse(
                ok=False,
                request_id=req.request_id,
                error_code=exc.error_code,
                safety_tier=tier,
            )
        return SplitRpcResponse(
            ok=True,
            request_id=req.request_id,
            result=exec_res.output,
            safety_tier=tier,
        )


class SplitBodyClient:
    """Cloud Brain -> Local Windows Body RPC client with bounded `split_outbox` fallback."""

    def __init__(
        self,
        *,
        body_url: str,
        split_secret: str,
        memory: MemoryStore,
        http_client: httpx.AsyncClient | None = None,
        health_timeout_s: float = _DEFAULT_HEALTH_PROBE_TIMEOUT_S,
        rpc_timeout_s: float = _DEFAULT_RPC_TIMEOUT_S,
    ) -> None:
        self._body_url = body_url.strip().rstrip("/")
        self._split_secret = split_secret
        self._memory = memory
        self._health_timeout_s = max(0.2, float(health_timeout_s))
        self._rpc_timeout_s = max(1.0, float(rpc_timeout_s))
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            trust_env=False,
            timeout=self._rpc_timeout_s,
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def probe_health(self) -> bool:
        """Probe Local Body `/api/health` within 1.5s fail-closed timeout."""
        if not self._body_url:
            return False
        try:
            resp = await self._client.get(
                f"{self._body_url}/api/health",
                timeout=self._health_timeout_s,
            )
            return resp.status_code == 200
        except httpx.HTTPError as exc:
            logger.info("split_rpc.body_probe_offline err=%s", redact_secrets(str(exc)))
            return False

    async def _post_rpc(self, req: SplitRpcRequest) -> SplitRpcResponse:
        if not self._body_url or not self._split_secret:
            raise SplitAuthError("SUSHI_SPLIT_BODY_URL and SUSHI_SPLIT_SECRET are required.")
        raw_body = req.model_dump_json().encode("utf-8")
        headers = sign_origin_headers(
            self._split_secret,
            "POST",
            "/api/split/rpc",
            raw_body,
        )
        headers["Content-Type"] = "application/json"
        resp = await self._client.post(
            f"{self._body_url}/api/split/rpc",
            content=raw_body,
            headers=headers,
            timeout=self._rpc_timeout_s,
        )
        if resp.status_code in {401, 403}:
            raise SplitAuthError(f"Body rejected split RPC ({resp.status_code}).")
        resp.raise_for_status()
        return SplitRpcResponse.model_validate(resp.json())

    async def call_or_queue(
        self,
        req: SplitRpcRequest,
        *,
        safety_tier: SafetyTier = SafetyTier.GREEN,
    ) -> SplitRpcResponse:
        """Execute RPC on Windows Body or queue non-RED requests in `split_outbox` when offline."""
        awake = await self.probe_health()
        if awake:
            try:
                return await self._post_rpc(req)
            except httpx.HTTPError as exc:
                logger.warning("split_rpc.post_failed err=%s", redact_secrets(str(exc)))

        if safety_tier == SafetyTier.RED:
            raise SplitBodyOfflineError(
                "Windows Body is offline; SafetyTier.RED commands are rejected fail-closed."
            )

        try:
            item = self._memory.enqueue_split_outbox(
                idempotency_key=req.idempotency_key,
                method=req.method.value,
                params=req.params,
                safety_tier=safety_tier.value,
                session_id=req.session_id,
                max_pending=_MAX_SPLIT_OUTBOX_ITEMS,
            )
        except MemoryErrorBase as exc:
            raise SplitOutboxFullError(str(exc)) from exc

        return SplitRpcResponse(
            ok=True,
            request_id=req.request_id,
            result={"queued": True, "item_id": item.item_id},
            safety_tier=safety_tier,
        )

    async def drain_outbox(self) -> int:
        """Replay queued `split_outbox` items in FIFO order when Body is reachable."""
        pending = self._memory.list_pending_split_outbox(limit=_MAX_SPLIT_OUTBOX_ITEMS)
        if not pending:
            return 0
        if not await self.probe_health():
            return 0
        sent = 0
        for item in pending:
            req = SplitRpcRequest(
                request_id=item.item_id,
                method=SplitRpcMethod(item.method),
                params=item.params,
                session_id=item.session_id,
                idempotency_key=item.idempotency_key,
            )
            try:
                resp = await self._post_rpc(req)
            except (httpx.HTTPError, SplitRpcError) as exc:
                logger.warning(
                    "split_rpc.outbox_drain_halted item=%s err=%s",
                    item.item_id,
                    redact_secrets(str(exc)),
                )
                break
            if resp.ok or resp.error_code is not None:
                self._memory.mark_split_outbox_sent(item.item_id)
                sent += 1
        return sent


class BodyToBrainFallback:
    """Checks Cloud Brain reachability and falls back to `SUSHI_MODE=local` if offline."""

    def __init__(
        self,
        *,
        brain_url: str,
        http_client: httpx.AsyncClient | None = None,
        timeout_s: float = _DEFAULT_HEALTH_PROBE_TIMEOUT_S,
    ) -> None:
        self._brain_url = brain_url.strip().rstrip("/")
        self._timeout_s = max(0.2, float(timeout_s))
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            trust_env=False,
            timeout=self._timeout_s,
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def is_brain_reachable(self) -> bool:
        if not self._brain_url:
            return False
        try:
            resp = await self._client.get(
                f"{self._brain_url}/api/health",
                timeout=self._timeout_s,
            )
            return resp.status_code == 200
        except httpx.HTTPError:
            return False

    async def effective_mode(self, configured_mode: SushiMode) -> SushiMode:
        """Return `SushiMode.LOCAL` automatically if `split` Cloud Brain is unreachable."""
        if configured_mode != SushiMode.SPLIT:
            return configured_mode
        return SushiMode.SPLIT if await self.is_brain_reachable() else SushiMode.LOCAL
