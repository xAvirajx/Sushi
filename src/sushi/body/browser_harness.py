"""Lightweight attach-only CDP browser harness with bounded headless cleanup."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import tempfile
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx
import websockets

from sushi.body.os_primitives import resolve_safe_executable
from sushi.body.safety import (
    DEFAULT_DESKTOP_APPROVAL_TTL_S,
    ExecutionRequest,
    ExecutionResult,
    SafetyGate,
)
from sushi.body.watchdog import (
    WatchdogCapExceededError,
    kill_proc_tree,
    process_tree_rss_mb,
)
from sushi.core.config import SushiConfig
from sushi.core.redaction import scrub_child_env

logger = logging.getLogger(__name__)

BOUNDED_HEADLESS_ESTIMATE_MB = 220.0
DEFAULT_AMBER_COUNTDOWN_S = 3.0
MAX_INLINE_DOM_EXCERPT_CHARS = 1200
MAX_SNAPSHOT_DUMP_BYTES = 512 * 1024
MAX_INTERACTIVE_ELEMENTS = 25
MAX_RETAINED_SNAPSHOT_FILES = 8
MAX_SNAPSHOT_TITLE_CHARS = 512
MAX_SNAPSHOT_URL_CHARS = 2048
MAX_INTERACTIVE_FIELD_CHARS = 160
_BROWSER_EXECUTABLES: tuple[str, ...] = ("msedge", "chrome", "chromium", "google-chrome")


def _is_symlink_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction_fn = getattr(os.path, "isjunction", None)
    if callable(is_junction_fn):
        try:
            return bool(is_junction_fn(path))
        except OSError:
            return False
    return False


def _bound_interactive_items(raw_interactive: Any) -> list[dict[str, str]]:
    if not isinstance(raw_interactive, list):
        return []
    bounded: list[dict[str, str]] = []
    for item in raw_interactive[:MAX_INTERACTIVE_ELEMENTS]:
        if not isinstance(item, dict):
            continue
        bounded.append(
            {
                str(k)[:32]: str(v)[:MAX_INTERACTIVE_FIELD_CHARS]
                for k, v in item.items()
            }
        )
    return bounded


class BrowserCdpUnreachableError(RuntimeError):
    """Raised when attach-only CDP endpoint is unreachable and headless is disabled."""

    error_code = "BROWSER_CDP_UNREACHABLE"

    def __init__(self, cdp_url: str, reason: str) -> None:
        self.cdp_url = cdp_url
        self.reason = reason
        super().__init__(f"[{self.error_code}] CDP '{cdp_url}' unreachable: {reason}")


class CdpWebSocketProtocol(Protocol):
    """Minimal WebSocket interface used for CDP JSON-RPC transport."""

    async def send(self, payload: str) -> Any: ...

    async def recv(self) -> Any: ...

    async def close(self) -> Any: ...


async def _default_ws_factory(ws_url: str) -> CdpWebSocketProtocol:
    return await websockets.connect(ws_url, open_timeout=5.0, close_timeout=2.0)


def _default_http_client_factory() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=5.0, trust_env=False)


class BrowserHarness:
    """Tier 1 lightweight CDP connector (attach-only default; bounded headless opt-in)."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        safety_gate: SafetyGate,
        allow_bounded_headless: bool = False,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
        ws_factory: Callable[[str], Awaitable[CdpWebSocketProtocol]] | None = None,
        rss_fn: Callable[[int], float] | None = None,
        kill_fn: Callable[[int], bool] | None = None,
        which_fn: Callable[[str], str | None] | None = None,
        popen_fn: Callable[..., Any] | None = None,
        clock: Callable[[], float] | None = None,
        amber_countdown_s: float = DEFAULT_AMBER_COUNTDOWN_S,
        cdp_timeout_s: float = 15.0,
    ) -> None:
        self._config = config
        self._safety_gate = safety_gate
        self._cdp_url = config.browser_cdp_url.rstrip("/")
        self._allow_bounded_headless = allow_bounded_headless
        self._http_factory = http_client_factory or _default_http_client_factory
        self._ws_factory = ws_factory or _default_ws_factory
        self._rss_fn = rss_fn or process_tree_rss_mb
        self._kill_fn = kill_fn or kill_proc_tree
        self._which = which_fn
        self._popen = popen_fn or subprocess.Popen
        self._clock = clock or time.monotonic
        self._idle_ttl_s = float(config.bridge_idle_ttl_s)
        self._amber_countdown_s = amber_countdown_s
        self._cdp_timeout_s = cdp_timeout_s

        self._ws: CdpWebSocketProtocol | None = None
        self._spawned_pid: int | None = None
        self._temp_profile_dir: tempfile.TemporaryDirectory[str] | None = None
        self._snapshot_dir: tempfile.TemporaryDirectory[str] | None = None
        self._snapshot_files: list[Path] = []
        self._snapshot_seq = 0
        self._last_used_at: float | None = None
        self._msg_id = 0
        self._lock = asyncio.Lock()

    async def _probe_json(self, path: str) -> Any:
        async with self._http_factory() as client:
            resp = await client.get(f"{self._cdp_url}{path}")
            resp.raise_for_status()
            return resp.json()

    async def _discover_ws_url(self) -> str:
        try:
            targets = await self._probe_json("/json/list")
            if isinstance(targets, list):
                for item in targets:
                    if (
                        isinstance(item, dict)
                        and item.get("type") == "page"
                        and item.get("webSocketDebuggerUrl")
                    ):
                        return str(item["webSocketDebuggerUrl"])
            version = await self._probe_json("/json/version")
            if isinstance(version, dict) and version.get("webSocketDebuggerUrl"):
                return str(version["webSocketDebuggerUrl"])
        except Exception as exc:
            raise BrowserCdpUnreachableError(self._cdp_url, str(exc)) from exc
        raise BrowserCdpUnreachableError(self._cdp_url, "No webSocketDebuggerUrl advertised.")

    def _find_browser_binary(self) -> str:
        for name in _BROWSER_EXECUTABLES:
            resolved = resolve_safe_executable(name, which_fn=self._which)
            if resolved:
                return resolved
        raise BrowserCdpUnreachableError(
            self._cdp_url,
            "No browser executable found for bounded headless "
            f"({', '.join(_BROWSER_EXECUTABLES)}).",
        )

    async def _launch_bounded_headless(self) -> None:
        current_rss = self._rss_fn(os.getpid())
        projected_rss = current_rss + BOUNDED_HEADLESS_ESTIMATE_MB
        hard_cap = float(self._config.watchdog_hard_mb)
        if projected_rss >= hard_cap:
            raise WatchdogCapExceededError(projected_rss, hard_cap)

        exe = self._find_browser_binary()
        parsed = urlparse(self._cdp_url)
        port = parsed.port or 9222
        profile_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._temp_profile_dir = profile_dir
        cmd = [
            exe,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            f"--remote-debugging-port={port}",
            f"--user-data-dir={profile_dir.name}",
            "about:blank",
        ]
        try:
            proc = self._popen(
                cmd,
                shell=False,
                env=scrub_child_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._spawned_pid = int(proc.pid)
            deadline = self._clock() + 10.0
            while True:
                if hasattr(proc, "poll") and proc.poll() is not None:
                    raise BrowserCdpUnreachableError(
                        self._cdp_url,
                        f"Bounded headless process exited early (code={proc.poll()}).",
                    )
                try:
                    await self._probe_json("/json/version")
                    return
                except Exception as exc:
                    if self._clock() >= deadline:
                        raise BrowserCdpUnreachableError(
                            self._cdp_url,
                            f"Bounded headless failed to expose CDP: {exc}",
                        ) from exc
                    await asyncio.sleep(0.1)
        except Exception:
            await self.close()
            raise

    async def _ensure_ws(self) -> CdpWebSocketProtocol:
        if self._ws is not None:
            self._last_used_at = self._clock()
            return self._ws

        try:
            ws_url = await self._discover_ws_url()
        except BrowserCdpUnreachableError:
            if not self._allow_bounded_headless:
                raise
            await self._launch_bounded_headless()
            ws_url = await self._discover_ws_url()

        self._ws = await self._ws_factory(ws_url)
        self._last_used_at = self._clock()
        return self._ws

    async def _reset_dead_ws(self, ws: CdpWebSocketProtocol) -> None:
        if self._ws is ws:
            self._ws = None
        try:
            await ws.close()
        except Exception as exc:
            logger.warning("browser_harness.ws_reset_close_failed err=%s", exc)

    async def _cdp_call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        async with self._lock:
            ws = await self._ensure_ws()
            self._msg_id += 1
            msg_id = self._msg_id
            deadline = self._clock() + self._cdp_timeout_s
            try:
                await asyncio.wait_for(
                    ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}})),
                    timeout=self._cdp_timeout_s,
                )
                while True:
                    remaining = deadline - self._clock()
                    if remaining <= 0:
                        raise TimeoutError(f"CDP {method} timed out after {self._cdp_timeout_s}s.")
                    raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
                    text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                    payload = json.loads(text)
                    if payload.get("id") != msg_id:
                        continue
                    self._last_used_at = self._clock()
                    if "error" in payload:
                        err = payload["error"]
                        raise RuntimeError(f"CDP {method} failed: {err}")
                    return payload.get("result", {})
            except RuntimeError as exc:
                if str(exc).startswith(f"CDP {method} failed:"):
                    raise
                await self._reset_dead_ws(ws)
                raise
            except Exception:
                await self._reset_dead_ws(ws)
                raise

    @asynccontextmanager
    async def bounded_session(self) -> AsyncIterator[BrowserHarness]:
        """Scope a browser flow with guaranteed `try/finally` process-tree cleanup."""
        try:
            yield self
        finally:
            await self.close()

    async def _run_gated(
        self,
        tool_name: str,
        args: dict[str, Any],
        executor: Callable[[], Awaitable[Any]],
        *,
        session_id: str = "default",
        summary: str = "",
        abort_event: asyncio.Event | None = None,
        ttl_seconds: float = DEFAULT_DESKTOP_APPROVAL_TTL_S,
    ) -> ExecutionResult:
        req = ExecutionRequest(
            tool_name=tool_name,
            tier_level=1,
            args=args,
            session_id=session_id,
            source="local",
            summary=summary or f"Tier 1 Browser: {tool_name}",
        )
        return await self._safety_gate.gate_and_execute(
            req,
            executor,
            countdown_s=self._amber_countdown_s,
            abort_event=abort_event,
            ttl_seconds=ttl_seconds,
        )

    async def list_tabs(self, *, session_id: str = "default") -> ExecutionResult:
        """List open browser page targets via CDP `/json/list` (Green)."""

        async def _exec() -> list[dict[str, Any]]:
            try:
                raw = await self._probe_json("/json/list")
            except Exception as exc:
                if not self._allow_bounded_headless:
                    raise BrowserCdpUnreachableError(self._cdp_url, str(exc)) from exc
                await self._launch_bounded_headless()
                raw = await self._probe_json("/json/list")
            self._last_used_at = self._clock()
            if not isinstance(raw, list):
                return []
            return [dict(item) for item in raw if isinstance(item, dict)]

        return await self._run_gated("list_tabs", {}, _exec, session_id=session_id)

    async def page_info(self, *, session_id: str = "default") -> ExecutionResult:
        """Read current page title and URL via `Runtime.evaluate` (Green)."""

        async def _exec() -> Any:
            res = await self._cdp_call(
                "Runtime.evaluate",
                {
                    "expression": "({title: document.title, url: location.href})",
                    "returnByValue": True,
                },
            )
            return res.get("result", {}).get("value", res)

        return await self._run_gated("page_info", {}, _exec, session_id=session_id)

    def _write_snapshot_artifact(self, payload: dict[str, Any]) -> tuple[Path, int, bool]:
        if self._snapshot_dir is None:
            self._snapshot_dir = tempfile.TemporaryDirectory(
                prefix="sushi_snap_", ignore_cleanup_errors=True
            )
        snap_dir = Path(self._snapshot_dir.name)
        if not snap_dir.is_dir() or _is_symlink_or_junction(snap_dir):
            raise RuntimeError(f"Unsafe or missing snapshot directory '{snap_dir}'.")

        self._snapshot_seq += 1
        snap_path = snap_dir / f"snapshot_{self._snapshot_seq}.json"
        if _is_symlink_or_junction(snap_path) or snap_path.exists():
            raise RuntimeError(f"Refusing to overwrite existing/symlink snapshot '{snap_path}'.")
        if snap_path.resolve(strict=False).parent != snap_dir.resolve(strict=False):
            raise RuntimeError(f"Snapshot path '{snap_path}' escapes temp directory '{snap_dir}'.")

        bounded_payload = dict(payload)
        if "url" in bounded_payload:
            bounded_payload["url"] = str(bounded_payload["url"])[:MAX_SNAPSHOT_URL_CHARS]
        if "title" in bounded_payload:
            bounded_payload["title"] = str(bounded_payload["title"])[:MAX_SNAPSHOT_TITLE_CHARS]
        if "interactive" in bounded_payload:
            bounded_payload["interactive"] = _bound_interactive_items(
                bounded_payload["interactive"]
            )

        raw_bytes = json.dumps(bounded_payload, ensure_ascii=False).encode("utf-8")
        truncated = False
        if len(raw_bytes) > MAX_SNAPSHOT_DUMP_BYTES:
            truncated = True
            bounded_payload["truncated"] = True
            raw_text = str(bounded_payload.get("text", ""))
            lo = 0
            hi = len(raw_text)
            best_bytes = b""
            while lo <= hi:
                mid = (lo + hi) // 2
                bounded_payload["text"] = raw_text[:mid]
                cand = json.dumps(bounded_payload, ensure_ascii=False).encode("utf-8")
                if len(cand) <= MAX_SNAPSHOT_DUMP_BYTES:
                    best_bytes = cand
                    lo = mid + 1
                else:
                    hi = mid - 1
            if not best_bytes:
                bounded_payload["text"] = ""
                bounded_payload.pop("interactive", None)
                best_bytes = json.dumps(bounded_payload, ensure_ascii=False).encode("utf-8")[
                    :MAX_SNAPSHOT_DUMP_BYTES
                ]
            raw_bytes = best_bytes

        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(snap_path, flags, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw_bytes)
        except Exception:
            snap_path.unlink(missing_ok=True)
            raise

        self._snapshot_files.append(snap_path)
        while len(self._snapshot_files) > MAX_RETAINED_SNAPSHOT_FILES:
            stale = self._snapshot_files.pop(0)
            stale.unlink(missing_ok=True)
        return snap_path, len(raw_bytes), truncated

    def cleanup_snapshots(self) -> None:
        """Delete temporary file-backed DOM snapshot artifacts."""
        self._snapshot_files.clear()
        snap_dir = self._snapshot_dir
        self._snapshot_dir = None
        if snap_dir is not None:
            snap_dir.cleanup()

    async def dom_text(self, *, session_id: str = "default") -> ExecutionResult:
        """Read bounded visible page text via `Runtime.evaluate`, spilling large text to temp."""

        async def _exec() -> Any:
            res = await self._cdp_call(
                "Runtime.evaluate",
                {
                    "expression": "document.body ? document.body.innerText : ''",
                    "returnByValue": True,
                },
            )
            val = res.get("result", {}).get("value", res)
            text_val = val if isinstance(val, str) else json.dumps(val, ensure_ascii=False)
            if len(text_val) <= MAX_INLINE_DOM_EXCERPT_CHARS:
                return val
            snap_path, full_bytes, _ = self._write_snapshot_artifact({"text": text_val})
            return {
                "excerpt": text_val[:MAX_INLINE_DOM_EXCERPT_CHARS],
                "snapshot_path": str(snap_path),
                "full_bytes": full_bytes,
                "truncated": True,
            }

        return await self._run_gated("dom_text", {}, _exec, session_id=session_id)

    async def dom_snapshot(self, *, session_id: str = "default") -> ExecutionResult:
        """Capture DOM/interactive tree to a bounded temp file and return a compact summary."""

        async def _exec() -> dict[str, Any]:
            expr = (
                "(() => {"
                "const els = Array.from(document.querySelectorAll("
                "'a,button,input,select,textarea,[role=\"button\"]')).slice(0, 50).map(el => ({"
                "tag: el.tagName.toLowerCase(),"
                "text: (el.innerText || el.value || el.getAttribute('aria-label') || '')"
                ".trim().slice(0, 80),"
                "id: el.id || '',"
                "name: el.getAttribute('name') || '',"
                "href: el.getAttribute('href') || ''"
                "}));"
                "return {"
                "title: document.title || '',"
                "url: location.href || '',"
                "text: document.body ? document.body.innerText : '',"
                "interactive: els"
                "};"
                "})()"
            )
            res = await self._cdp_call(
                "Runtime.evaluate",
                {"expression": expr, "returnByValue": True},
            )
            val = res.get("result", {}).get("value", res)
            if isinstance(val, dict):
                title = str(val.get("title", ""))[:MAX_SNAPSHOT_TITLE_CHARS]
                url = str(val.get("url", ""))[:MAX_SNAPSHOT_URL_CHARS]
                full_text = str(val.get("text", ""))
                interactive = _bound_interactive_items(val.get("interactive", []))
            else:
                title = ""
                url = ""
                full_text = str(val)
                interactive = []

            snap_path, full_bytes, truncated = self._write_snapshot_artifact(
                {
                    "url": url,
                    "title": title,
                    "interactive": interactive,
                    "text": full_text,
                }
            )
            excerpt = full_text[:MAX_INLINE_DOM_EXCERPT_CHARS]
            return {
                "url": url,
                "title": title,
                "interactive_elements": interactive,
                "excerpt": excerpt,
                "snapshot_path": str(snap_path),
                "full_bytes": full_bytes,
                "truncated": truncated or len(full_text) > MAX_INLINE_DOM_EXCERPT_CHARS,
            }

        return await self._run_gated("dom_snapshot", {}, _exec, session_id=session_id)

    async def browser_screenshot(self, *, session_id: str = "default") -> ExecutionResult:
        """Capture base64 PNG screenshot via `Page.captureScreenshot` (Green)."""
        return await self._run_gated(
            "browser_screenshot",
            {},
            lambda: self._cdp_call("Page.captureScreenshot", {"format": "png"}),
            session_id=session_id,
        )

    async def goto_url(
        self,
        url: str,
        *,
        session_id: str = "default",
        abort_event: asyncio.Event | None = None,
        ttl_seconds: float = DEFAULT_DESKTOP_APPROVAL_TTL_S,
    ) -> ExecutionResult:
        """Navigate active tab to `url` (Yellow)."""
        return await self._run_gated(
            "goto_url",
            {"url": url},
            lambda: self._cdp_call("Page.navigate", {"url": url}),
            session_id=session_id,
            abort_event=abort_event,
            ttl_seconds=ttl_seconds,
        )

    async def click_at_xy(
        self,
        x: int,
        y: int,
        *,
        label: str = "",
        selector: str = "",
        session_id: str = "default",
        abort_event: asyncio.Event | None = None,
        ttl_seconds: float = DEFAULT_DESKTOP_APPROVAL_TTL_S,
    ) -> ExecutionResult:
        """Click viewport coordinates (Yellow, or Red if submit/pay/send/delete label)."""

        async def _exec() -> Any:
            await self._cdp_call(
                "Input.dispatchMouseEvent",
                {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1},
            )
            return await self._cdp_call(
                "Input.dispatchMouseEvent",
                {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1},
            )

        return await self._run_gated(
            "click_at_xy",
            {"x": x, "y": y, "label": label, "selector": selector},
            _exec,
            session_id=session_id,
            abort_event=abort_event,
            ttl_seconds=ttl_seconds,
        )

    async def type_text(
        self,
        text: str,
        *,
        selector: str = "",
        field_type: str = "",
        session_id: str = "default",
        abort_event: asyncio.Event | None = None,
        ttl_seconds: float = DEFAULT_DESKTOP_APPROVAL_TTL_S,
    ) -> ExecutionResult:
        """Insert text into focused element (Yellow, or Red for password/2FA/payment)."""
        return await self._run_gated(
            "type_text",
            {"text_len": len(text), "selector": selector, "field_type": field_type},
            lambda: self._cdp_call("Input.insertText", {"text": text}),
            session_id=session_id,
            abort_event=abort_event,
            ttl_seconds=ttl_seconds,
        )

    async def submit_form(
        self,
        selector: str,
        *,
        session_id: str = "default",
        ttl_seconds: float = DEFAULT_DESKTOP_APPROVAL_TTL_S,
    ) -> ExecutionResult:
        """Submit a form via `SafetyGate` Red-tier approval (fail-closed)."""
        escaped = json.dumps(selector)
        return await self._run_gated(
            "submit",
            {"selector": selector},
            lambda: self._cdp_call(
                "Runtime.evaluate",
                {"expression": f"document.querySelector({escaped})?.submit()"},
            ),
            session_id=session_id,
            ttl_seconds=ttl_seconds,
        )

    async def download_file(
        self,
        url: str,
        *,
        session_id: str = "default",
        ttl_seconds: float = DEFAULT_DESKTOP_APPROVAL_TTL_S,
    ) -> ExecutionResult:
        """Navigate to a file download URL after Red-tier human approval."""
        return await self._run_gated(
            "file_download_exec",
            {"url": url},
            lambda: self._cdp_call("Page.navigate", {"url": url}),
            session_id=session_id,
            ttl_seconds=ttl_seconds,
        )

    async def close(self) -> None:
        """Close CDP WebSocket and terminate any spawned bounded headless process tree."""
        ws = self._ws
        self._ws = None
        pid = self._spawned_pid
        self._spawned_pid = None
        profile_dir = self._temp_profile_dir
        self._temp_profile_dir = None
        self._last_used_at = None

        try:
            if ws is not None:
                try:
                    await ws.close()
                except Exception as exc:
                    logger.warning("browser_harness.ws_close_failed err=%s", exc)
        finally:
            if pid is not None:
                self._kill_fn(pid)
            if profile_dir is not None:
                profile_dir.cleanup()
            self.cleanup_snapshots()

    async def reap_idle(self, *, force: bool = False) -> bool:
        """Close CDP session and kill bounded child when idle >= `SUSHI_BRIDGE_IDLE_TTL_S`."""
        if (
            self._ws is None
            and self._spawned_pid is None
            and self._snapshot_dir is None
            and self._temp_profile_dir is None
        ):
            return False
        if (
            not force
            and self._last_used_at is not None
            and (self._clock() - self._last_used_at) < self._idle_ttl_s
        ):
            return False
        await self.close()
        return True


async def reap_idle(harness: BrowserHarness, *, force: bool = False) -> bool:
    """Module-level helper to reap idle browser harness connections and child trees."""
    return await harness.reap_idle(force=force)
