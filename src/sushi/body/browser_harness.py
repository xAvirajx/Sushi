"""Lightweight attach-only CDP browser harness with bounded headless cleanup."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote, urlparse

import httpx
import websockets

from sushi.body.os_primitives import resolve_safe_executable, resolve_windows_app
from sushi.body.safety import (
    DEFAULT_DESKTOP_APPROVAL_TTL_S,
    ExecutionRequest,
    ExecutionResult,
    SafetyGate,
    SafetyTier,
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
MAX_DOM_REFS = 150
AUTO_LAUNCH_WAIT_S = 8.0
_BROWSER_EXECUTABLES: tuple[str, ...] = ("msedge", "chrome", "chromium", "google-chrome")
_PERSISTENT_BROWSER_ALIASES: tuple[str, ...] = ("chrome", "msedge", "brave")
_APPS_FOLDER_PREFIX = "shell:AppsFolder\\"
_CDP_DOM_REF_JS_TEMPLATE = r"""(() => {
  const maxEls = __MAX_ELS__;
  const selectors = [
    'a[href]', 'button', 'input', 'select', 'textarea',
    '[role="button"]', '[contenteditable="true"]',
    'ytd-video-renderer a#video-title',
    'ytd-reel-item-renderer a',
    'ytm-shorts-lockup-view-model a',
    '[data-testid="cell-frame-container"]',
    'div[contenteditable="true"][data-tab]'
  ].join(',');
  document.querySelectorAll('[data-sushi-ref]').forEach(el => el.removeAttribute('data-sushi-ref'));
  const seen = new Set();
  const candidates = Array.from(document.querySelectorAll(selectors));
  const refs = [];
  const interactive = [];
  let seq = 0;
  for (const el of candidates) {
    if (seen.has(el)) continue;
    seen.add(el);
    const rect = el.getBoundingClientRect();
    if (!rect || rect.width < 2 || rect.height < 2) continue;
    const style = window.getComputedStyle(el);
    if (
      style &&
      (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0')
    ) continue;
    if (rect.bottom < -20 || rect.top > (window.innerHeight + 600)) continue;
    if (rect.right < -20 || rect.left > (window.innerWidth + 200)) continue;
    seq += 1;
    el.setAttribute('data-sushi-ref', String(seq));
    const rawText = (
      el.innerText ||
      el.getAttribute('aria-label') ||
      el.getAttribute('placeholder') ||
      el.getAttribute('title') ||
      el.value ||
      ''
    ).replace(/\s+/g, ' ').trim().slice(0, 120);
    const cx = Math.round(rect.left + rect.width / 2);
    const cy = Math.round(rect.top + rect.height / 2);
    const item = {
      ref: seq,
      tag: el.tagName.toLowerCase(),
      text: rawText,
      id: el.id || '',
      name: el.getAttribute('name') || '',
      href: (el.getAttribute('href') || '').slice(0, 200),
      aria_label: (el.getAttribute('aria-label') || '').slice(0, 120),
      placeholder: (el.getAttribute('placeholder') || '').slice(0, 120),
      role: el.getAttribute('role') || '',
      type: el.getAttribute('type') || '',
      x: cx,
      y: cy
    };
    refs.push(item);
    if (interactive.length < 25) {
      interactive.push({
        tag: item.tag,
        text: item.text.slice(0, 80),
        id: item.id,
        name: item.name,
        href: item.href
      });
    }
    if (seq >= maxEls) break;
  }
  return {
    title: document.title || '',
    url: location.href || '',
    text: document.body ? document.body.innerText : '',
    interactive,
    refs
  };
})()"""


def _default_persistent_profile_dir(config: SushiConfig) -> Path:
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app:
        return Path(local_app) / "Sushi" / "BrowserProfile"
    return Path(config.data_dir) / "browser_profile"


def _format_ref_line(item: dict[str, Any]) -> str:
    ref = item.get("ref", "?")
    tag = str(item.get("tag") or "el")
    label = str(
        item.get("text")
        or item.get("aria_label")
        or item.get("placeholder")
        or item.get("name")
        or item.get("id")
        or ""
    ).strip()[:80]
    x = int(item.get("x") or 0)
    y = int(item.get("y") or 0)
    return f'[{ref}] {tag} "{label}" ({x}, {y})'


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
        allow_auto_launch: bool = False,
        persistent_profile_dir: Path | None = None,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
        ws_factory: Callable[[str], Awaitable[CdpWebSocketProtocol]] | None = None,
        rss_fn: Callable[[int], float] | None = None,
        kill_fn: Callable[[int], bool] | None = None,
        which_fn: Callable[[str], str | None] | None = None,
        popen_fn: Callable[..., Any] | None = None,
        clock: Callable[[], float] | None = None,
        amber_countdown_s: float = DEFAULT_AMBER_COUNTDOWN_S,
        cdp_timeout_s: float = 15.0,
        auto_launch_wait_s: float = AUTO_LAUNCH_WAIT_S,
        cursor_overlay: Any | None = None,
    ) -> None:
        self._config = config
        self._safety_gate = safety_gate
        self._cdp_url = config.browser_cdp_url.rstrip("/")
        self._allow_bounded_headless = allow_bounded_headless
        self._allow_auto_launch = allow_auto_launch
        self._persistent_profile_dir = (
            Path(persistent_profile_dir)
            if persistent_profile_dir is not None
            else _default_persistent_profile_dir(config)
        )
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
        self._auto_launch_wait_s = max(0.5, float(auto_launch_wait_s))
        self._cursor_overlay = cursor_overlay

        self._ws: CdpWebSocketProtocol | None = None
        self._spawned_pid: int | None = None
        self._spawned_persistent_pid: int | None = None
        self._temp_profile_dir: tempfile.TemporaryDirectory[str] | None = None
        self._snapshot_dir: tempfile.TemporaryDirectory[str] | None = None
        self._snapshot_files: list[Path] = []
        self._snapshot_seq = 0
        self._last_used_at: float | None = None
        self._msg_id = 0
        self._opened_target_ids: list[str] = []
        self._last_target_id: str | None = None
        self._lock = asyncio.Lock()

    def _record_opened_target(self, target_id: str) -> None:
        tid = target_id.strip()
        if not tid:
            return
        if tid in self._opened_target_ids:
            self._opened_target_ids.remove(tid)
        self._opened_target_ids.append(tid)
        self._last_target_id = tid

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

    def _find_persistent_browser_binary(self) -> str:
        for alias in _PERSISTENT_BROWSER_ALIASES:
            resolved = resolve_windows_app(alias, which_fn=self._which)
            if resolved and not resolved.startswith(_APPS_FOLDER_PREFIX):
                return resolved
        return self._find_browser_binary()

    async def _launch_persistent_chrome(self) -> None:
        current_rss = self._rss_fn(os.getpid())
        projected_rss = current_rss + BOUNDED_HEADLESS_ESTIMATE_MB
        hard_cap = float(self._config.watchdog_hard_mb)
        if projected_rss >= hard_cap:
            raise WatchdogCapExceededError(projected_rss, hard_cap)

        exe = self._find_persistent_browser_binary()
        parsed = urlparse(self._cdp_url)
        port = parsed.port or 9222
        profile_dir = self._persistent_profile_dir
        profile_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            exe,
            f"--remote-debugging-port={port}",
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "about:blank",
        ]
        popen_kwargs: dict[str, Any] = {
            "shell": False,
            "env": scrub_child_env(),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if sys.platform == "win32" and self._popen is subprocess.Popen:
            popen_kwargs["creationflags"] = (
                subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
            )
        proc = self._popen(cmd, **popen_kwargs)
        self._spawned_persistent_pid = int(proc.pid)
        deadline = self._clock() + self._auto_launch_wait_s
        while True:
            if hasattr(proc, "poll") and proc.poll() is not None:
                raise BrowserCdpUnreachableError(
                    self._cdp_url,
                    f"Persistent Chrome exited early (code={proc.poll()}).",
                )
            try:
                await self._probe_json("/json/list")
                return
            except Exception as exc:
                if self._clock() >= deadline:
                    raise BrowserCdpUnreachableError(
                        self._cdp_url,
                        f"Launched Chrome failed to expose CDP on port {port} "
                        f"within {self._auto_launch_wait_s:.1f}s: {exc}",
                    ) from exc
                await asyncio.sleep(0.15)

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
            if self._allow_auto_launch:
                await self._launch_persistent_chrome()
                ws_url = await self._discover_ws_url()
            elif self._allow_bounded_headless:
                await self._launch_bounded_headless()
                ws_url = await self._discover_ws_url()
            else:
                raise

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
                if self._allow_auto_launch:
                    await self._launch_persistent_chrome()
                    raw = await self._probe_json("/json/list")
                elif self._allow_bounded_headless:
                    await self._launch_bounded_headless()
                    raw = await self._probe_json("/json/list")
                else:
                    raise BrowserCdpUnreachableError(self._cdp_url, str(exc)) from exc
            self._last_used_at = self._clock()
            if not isinstance(raw, list):
                return []
            opened = set(self._opened_target_ids)
            out: list[dict[str, Any]] = []
            for item in raw:
                if not isinstance(item, dict):
                    continue
                entry = dict(item)
                tid = str(entry.get("target_id") or entry.get("id") or "")
                entry.setdefault("target_id", tid)
                entry.setdefault("id", tid)
                entry.setdefault("title", str(entry.get("title") or ""))
                entry.setdefault("url", str(entry.get("url") or ""))
                entry["opened_by_sushi"] = bool(tid and tid in opened)
                out.append(entry)
            return out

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

    async def dom_snapshot(
        self, *, max_elements: int = 50, session_id: str = "default"
    ) -> ExecutionResult:
        """Tag visible interactive DOM elements with `data-sushi-ref` and return compact refs."""
        clamped = max(1, min(int(max_elements), MAX_DOM_REFS))

        async def _exec() -> dict[str, Any]:
            expr = _CDP_DOM_REF_JS_TEMPLATE.replace("__MAX_ELS__", str(clamped))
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
                raw_refs = val.get("refs", [])
                refs: list[dict[str, Any]] = []
                if isinstance(raw_refs, list):
                    for idx, item in enumerate(raw_refs[:clamped], start=1):
                        if not isinstance(item, dict):
                            continue
                        refs.append(
                            {
                                "ref": int(item.get("ref") or idx),
                                "tag": str(item.get("tag") or "el")[:32],
                                "text": str(item.get("text") or "")[:MAX_INTERACTIVE_FIELD_CHARS],
                                "aria_label": str(item.get("aria_label") or "")[:120],
                                "placeholder": str(item.get("placeholder") or "")[:120],
                                "href": str(item.get("href") or "")[:200],
                                "id": str(item.get("id") or "")[:80],
                                "name": str(item.get("name") or "")[:80],
                                "role": str(item.get("role") or "")[:40],
                                "type": str(item.get("type") or "")[:40],
                                "x": int(item.get("x") or 0),
                                "y": int(item.get("y") or 0),
                            }
                        )
            else:
                title = ""
                url = ""
                full_text = str(val)
                interactive = []
                refs = []

            formatted_refs = [_format_ref_line(r) for r in refs]
            snap_path, full_bytes, truncated = self._write_snapshot_artifact(
                {
                    "url": url,
                    "title": title,
                    "interactive": interactive,
                    "refs": refs,
                    "text": full_text,
                }
            )
            excerpt = full_text[:MAX_INLINE_DOM_EXCERPT_CHARS]
            return {
                "url": url,
                "title": title,
                "interactive_elements": interactive,
                "refs": refs,
                "formatted_refs": formatted_refs,
                "excerpt": excerpt,
                "snapshot_path": str(snap_path),
                "full_bytes": full_bytes,
                "truncated": truncated or len(full_text) > MAX_INLINE_DOM_EXCERPT_CHARS,
            }

        return await self._run_gated(
            "browser_dom_snapshot", {"max_elements": clamped}, _exec, session_id=session_id
        )

    async def browser_screenshot(
        self,
        *,
        image_format: str = "png",
        quality: int = 70,
        session_id: str = "default",
    ) -> ExecutionResult:
        """Capture base64 screenshot via `Page.captureScreenshot` (Green)."""
        fmt = "jpeg" if image_format.strip().lower() in {"jpeg", "jpg"} else "png"
        params: dict[str, Any] = {"format": fmt}
        if fmt == "jpeg":
            params["quality"] = max(10, min(100, int(quality)))
        return await self._run_gated(
            "browser_screenshot",
            {"format": fmt},
            lambda: self._cdp_call("Page.captureScreenshot", params),
            session_id=session_id,
        )

    async def get_page_info(
        self, *, max_text_chars: int = MAX_INLINE_DOM_EXCERPT_CHARS, session_id: str = "default"
    ) -> ExecutionResult:
        """Return live `url`, `title`, and visible main text excerpt (Green)."""
        cap = max(100, min(int(max_text_chars), 8000))

        async def _exec() -> dict[str, Any]:
            expr = (
                "(() => ({"
                "url: location.href || '',"
                "title: document.title || '',"
                f"text_excerpt: (document.body ? document.body.innerText : '').slice(0, {cap})"
                "}))()"
            )
            res = await self._cdp_call(
                "Runtime.evaluate", {"expression": expr, "returnByValue": True}
            )
            val = res.get("result", {}).get("value", {})
            if not isinstance(val, dict):
                return {"url": "", "title": "", "text_excerpt": str(val)[:cap]}
            return {
                "url": str(val.get("url") or ""),
                "title": str(val.get("title") or ""),
                "text_excerpt": str(val.get("text_excerpt") or "")[:cap],
            }

        return await self._run_gated("browser_get_page_info", {}, _exec, session_id=session_id)

    async def open_url(
        self,
        url: str,
        *,
        new_tab: bool = False,
        wait_timeout_s: float = 10.0,
        session_id: str = "default",
    ) -> ExecutionResult:
        """Open/navigate active (or new) tab to `url` and wait for `document.readyState`."""
        target_url = url.strip()

        async def _exec() -> dict[str, Any]:
            navigated_via_new = False
            opened_target_id = ""
            if new_tab:
                try:
                    encoded = quote(target_url, safe="")
                    async with self._http_factory() as client:
                        resp = await client.put(f"{self._cdp_url}/json/new?{encoded}")
                        resp.raise_for_status()
                        tab = resp.json()
                    if isinstance(tab, dict) and tab.get("id"):
                        opened_target_id = str(tab["id"])
                        self._record_opened_target(opened_target_id)
                    ws_url = tab.get("webSocketDebuggerUrl") if isinstance(tab, dict) else None
                    if ws_url:
                        old_ws = self._ws
                        self._ws = None
                        if old_ws is not None:
                            with suppress(Exception):
                                await old_ws.close()
                        self._ws = await self._ws_factory(str(ws_url))
                        navigated_via_new = True
                except Exception:
                    created = await self._cdp_call("Target.createTarget", {"url": target_url})
                    if isinstance(created, dict) and created.get("targetId"):
                        opened_target_id = str(created["targetId"])
                        self._record_opened_target(opened_target_id)
                        tabs = await self._probe_json("/json/list")
                        if isinstance(tabs, list):
                            for item in tabs:
                                if (
                                    isinstance(item, dict)
                                    and item.get("id") == created["targetId"]
                                    and item.get("webSocketDebuggerUrl")
                                ):
                                    old_ws = self._ws
                                    self._ws = None
                                    if old_ws is not None:
                                        with suppress(Exception):
                                            await old_ws.close()
                                    self._ws = await self._ws_factory(
                                        str(item["webSocketDebuggerUrl"])
                                    )
                                    navigated_via_new = True
                                    break
            if not navigated_via_new:
                await self._cdp_call("Page.navigate", {"url": target_url})

            deadline = self._clock() + max(0.5, float(wait_timeout_s))
            state = "unknown"
            final_url = target_url
            title = ""
            while True:
                res = await self._cdp_call(
                    "Runtime.evaluate",
                    {
                        "expression": (
                            "({state: document.readyState, url: location.href, "
                            "title: document.title})"
                        ),
                        "returnByValue": True,
                    },
                )
                val = res.get("result", {}).get("value", {})
                if isinstance(val, dict):
                    state = str(val.get("state") or state)
                    final_url = str(val.get("url") or final_url)
                    title = str(val.get("title") or title)
                if state == "complete" or self._clock() >= deadline:
                    break
                await asyncio.sleep(0.2)
            return {
                "url": final_url,
                "title": title,
                "ready_state": state,
                "new_tab": bool(new_tab),
                "target_id": opened_target_id,
            }

        return await self._run_gated(
            "browser_open_url",
            {"url": target_url, "new_tab": bool(new_tab)},
            _exec,
            session_id=session_id,
            summary=f"Open URL {target_url}",
        )

    async def close_tab(
        self,
        *,
        target_id: str | None = None,
        url_contains: str | None = None,
        close_last_opened: bool = True,
        session_id: str = "default",
    ) -> ExecutionResult:
        """Close a Sushi-opened tab (Green) or explicitly targeted tab (Yellow)."""
        raw_tabs: list[dict[str, Any]] = []
        try:
            probed = await self._probe_json("/json/list")
            if isinstance(probed, list):
                raw_tabs = [dict(t) for t in probed if isinstance(t, dict)]
        except Exception as exc:
            raise BrowserCdpUnreachableError(self._cdp_url, str(exc)) from exc

        page_tabs = [t for t in raw_tabs if t.get("type", "page") == "page"]
        tabs_by_id = {str(t.get("id") or ""): t for t in page_tabs if t.get("id")}
        opened_set = set(self._opened_target_ids)
        resolved_id = ""

        req_tid = (target_id or "").strip()
        req_url = (url_contains or "").strip().casefold()
        if req_tid:
            resolved_id = req_tid
        elif req_url:
            matches = [
                str(t.get("id") or "")
                for t in page_tabs
                if t.get("id") and req_url in str(t.get("url") or "").casefold()
            ]
            # Prefer a Sushi-opened matching tab (most recent first) before user tabs.
            sushi_matches = [
                tid for tid in reversed(self._opened_target_ids) if tid in matches
            ]
            resolved_id = sushi_matches[0] if sushi_matches else (matches[0] if matches else "")
        elif close_last_opened:
            for tid in reversed(self._opened_target_ids):
                if tid in tabs_by_id:
                    resolved_id = tid
                    break

        if not resolved_id:
            return ExecutionResult(
                ok=False,
                tier_level=1,
                safety_tier=SafetyTier.GREEN,
                output={
                    "ok": False,
                    "closed": False,
                    "error_code": "NO_SUSHI_TAB_TO_CLOSE",
                    "error": "No matching Sushi-opened browser tab found to close.",
                },
                error_code="NO_SUSHI_TAB_TO_CLOSE",
            )

        is_sushi_tab = resolved_id in opened_set
        target_meta = tabs_by_id.get(resolved_id, {})
        target_url = str(target_meta.get("url") or "")

        async def _exec() -> dict[str, Any]:
            method_used = "cdp"
            try:
                await self._cdp_call("Target.closeTarget", {"targetId": resolved_id})
            except Exception:
                method_used = "http"
                encoded_id = quote(resolved_id, safe="")
                async with self._http_factory() as client:
                    resp = await client.get(f"{self._cdp_url}/json/close/{encoded_id}")
                    resp.raise_for_status()

            if resolved_id in self._opened_target_ids:
                self._opened_target_ids.remove(resolved_id)
            if self._last_target_id == resolved_id:
                self._last_target_id = (
                    self._opened_target_ids[-1] if self._opened_target_ids else None
                )
                old_ws = self._ws
                self._ws = None
                if old_ws is not None:
                    with suppress(Exception):
                        await old_ws.close()
            return {
                "ok": True,
                "closed": True,
                "closed_target_id": resolved_id,
                "url": target_url,
                "opened_by_sushi": is_sushi_tab,
                "method": method_used,
            }

        return await self._run_gated(
            "browser_close_tab",
            {
                "target_id": resolved_id,
                "url_contains": url_contains or "",
                "opened_by_sushi": is_sushi_tab,
            },
            _exec,
            session_id=session_id,
            summary=f"Close browser tab '{target_url or resolved_id}'",
        )

    async def _resolve_dom_element(
        self,
        *,
        ref: int | str | None = None,
        selector: str = "",
        text: str = "",
    ) -> dict[str, Any]:
        payload = json.dumps(
            {
                "ref": str(ref).strip() if ref is not None and str(ref).strip() else "",
                "selector": selector.strip(),
                "text": text.strip(),
            }
        )
        expr = (
            f"(() => {{"
            f"const q = {payload};"
            "let el = null;"
            "if (q.ref) {"
            " const safeRef = String(q.ref).replace(/[^0-9a-zA-Z_-]/g, '');"
            " if (safeRef) el = document.querySelector('[data-sushi-ref=\"' + safeRef + '\"]');"
            "}"
            "if (!el && q.selector) {"
            " try { el = document.querySelector(q.selector); } catch (e) {}"
            "}"
            "if (!el && q.text) {"
            "  const needle = q.text.toLowerCase();"
            "  const pool = Array.from(document.querySelectorAll("
            "    'a,button,[role=\"button\"],input,textarea,select,'"
            "    + '[contenteditable=\"true\"],[data-sushi-ref]'"
            "  ));"
            "  const txtOf = c => (c.innerText || c.getAttribute('aria-label')"
            "    || c.placeholder || '').trim().toLowerCase();"
            "  el = pool.find(c => txtOf(c) === needle)"
            "    || pool.find(c => txtOf(c).includes(needle));"
            "}"
            "if (!el) return {found: false, url: location.href || ''};"
            "el.scrollIntoView({block: 'center', inline: 'center'});"
            "const rect = el.getBoundingClientRect();"
            "const label = (el.innerText || el.getAttribute('aria-label')"
            " || el.getAttribute('placeholder') || el.getAttribute('title')"
            " || el.value || '').replace(/\\s+/g, ' ').trim().slice(0, 120);"
            "const iconEl = el.querySelector && el.querySelector('[data-icon]');"
            "const icon = el.getAttribute('data-icon')"
            " || (iconEl ? iconEl.getAttribute('data-icon') : '') || '';"
            "const testid = el.getAttribute('data-testid') || '';"
            "const isCE = !!(el.isContentEditable"
            " || el.getAttribute('contenteditable') === 'true');"
            "const host = (location.hostname || '').toLowerCase();"
            "const isWa = host.includes('whatsapp.com');"
            "const isWaSend = isWa && ("
            " icon === 'send' || testid === 'compose-btn-send'"
            " || /\\bsend\\b/i.test(label) || /\\bsend\\b/i.test(q.selector)"
            ");"
            "const isWaComposer = isWa && ("
            " isCE || el.getAttribute('data-tab') === '10' || /message/i.test(label)"
            ");"
            "return {"
            "  found: true,"
            "  tag: el.tagName.toLowerCase(),"
            "  type: el.getAttribute('type') || '',"
            "  role: el.getAttribute('role') || '',"
            "  label,"
            "  aria_label: el.getAttribute('aria-label') || '',"
            "  testid,"
            "  icon,"
            "  is_contenteditable: isCE,"
            "  is_whatsapp_send: isWaSend,"
            "  is_whatsapp_composer: isWaComposer,"
            "  url: location.href || '',"
            "  x: Math.round(rect.left + rect.width / 2),"
            "  y: Math.round(rect.top + rect.height / 2)"
            "};"
            "})()"
        )
        res = await self._cdp_call(
            "Runtime.evaluate", {"expression": expr, "returnByValue": True}
        )
        val = res.get("result", {}).get("value", {})
        return dict(val) if isinstance(val, dict) else {"found": False, "url": ""}

    def _emit_browser_cursor(
        self, vx: int, vy: int, *, label: str = "", width: int = 0, height: int = 0
    ) -> None:
        cur = self._cursor_overlay
        if cur is None:
            return
        ox, oy = 0, 0
        if sys.platform == "win32":
            with suppress(Exception):
                import ctypes
                from ctypes import wintypes

                from sushi.body.os_primitives import (
                    _default_enum_windows_with_pid,
                    _default_process_name,
                )

                u32 = ctypes.windll.user32
                for hwnd, _title, pid in _default_enum_windows_with_pid():
                    pname = _default_process_name(pid).casefold()
                    if any(b in pname for b in ("chrome", "msedge", "brave")):
                        rc = wintypes.RECT()
                        if u32.GetWindowRect(hwnd, ctypes.byref(rc)):
                            ox = int(rc.left)
                            oy = int(rc.top) + 84  # Chrome tab + omnibox chrome offset
                            break
        sx, sy = ox + int(vx), oy + int(vy)
        with suppress(Exception):
            if width > 2 and height > 2:
                cur.highlight_rect(
                    sx - width // 2, sy - height // 2, int(width), int(height), label=label[:28]
                )
            cur.move_to(sx, sy)
            cur.pulse_click(sx, sy)

    async def click_element(
        self,
        *,
        ref: int | str | None = None,
        selector: str = "",
        text: str = "",
        session_id: str = "default",
        abort_event: asyncio.Event | None = None,
        ttl_seconds: float = DEFAULT_DESKTOP_APPROVAL_TTL_S,
    ) -> ExecutionResult:
        """Click an exact DOM element by `data-sushi-ref`, CSS selector, or visible text."""
        meta = await self._resolve_dom_element(ref=ref, selector=selector, text=text)
        if not meta.get("found"):
            return ExecutionResult(
                ok=False,
                tier_level=1,
                safety_tier=SafetyTier.GREEN,
                output={
                    "ok": False,
                    "error_code": "ELEMENT_NOT_FOUND",
                    "error": (
                        f"Element not found (ref={ref!r}, selector={selector!r}, text={text!r})."
                    ),
                },
                error_code="ELEMENT_NOT_FOUND",
            )
        cx = int(meta.get("x") or 0)
        cy = int(meta.get("y") or 0)
        label = str(meta.get("label") or text or selector or f"ref:{ref}")
        gate_args = {
            "ref": ref,
            "selector": selector,
            "label": label,
            "aria_label": str(meta.get("aria_label") or ""),
            "tag": str(meta.get("tag") or ""),
            "url": str(meta.get("url") or ""),
            "action_hint": "send" if meta.get("is_whatsapp_send") else str(meta.get("icon") or ""),
            "whatsapp_send": bool(meta.get("is_whatsapp_send")),
        }

        async def _exec() -> dict[str, Any]:
            self._emit_browser_cursor(cx, cy, label=label)
            await self._cdp_call(
                "Input.dispatchMouseEvent",
                {"type": "mouseMoved", "x": cx, "y": cy},
            )
            await self._cdp_call(
                "Input.dispatchMouseEvent",
                {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1},
            )
            await self._cdp_call(
                "Input.dispatchMouseEvent",
                {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1},
            )
            return {
                "clicked": True,
                "ref": ref,
                "label": label,
                "tag": meta.get("tag"),
                "x": cx,
                "y": cy,
                "url": meta.get("url"),
            }

        return await self._run_gated(
            "browser_click",
            gate_args,
            _exec,
            session_id=session_id,
            summary=f"Browser click '{label[:60]}'",
            abort_event=abort_event,
            ttl_seconds=ttl_seconds,
        )

    async def type_in_element(
        self,
        *,
        ref: int | str | None = None,
        selector: str = "",
        text: str = "",
        press_enter: bool = False,
        clear_first: bool = False,
        session_id: str = "default",
        abort_event: asyncio.Event | None = None,
        ttl_seconds: float = DEFAULT_DESKTOP_APPROVAL_TTL_S,
    ) -> ExecutionResult:
        """Focus DOM element, insert text via `Input.insertText`, and optionally press Enter."""
        meta = await self._resolve_dom_element(ref=ref, selector=selector, text="")
        if not meta.get("found"):
            return ExecutionResult(
                ok=False,
                tier_level=1,
                safety_tier=SafetyTier.GREEN,
                output={
                    "ok": False,
                    "error_code": "ELEMENT_NOT_FOUND",
                    "error": f"Input element not found (ref={ref!r}, selector={selector!r}).",
                },
                error_code="ELEMENT_NOT_FOUND",
            )
        cx = int(meta.get("x") or 0)
        cy = int(meta.get("y") or 0)
        label = str(meta.get("label") or selector or f"ref:{ref}")
        input_type = str(meta.get("type") or "").lower()
        is_ce = bool(meta.get("is_contenteditable"))
        whatsapp_send = bool(press_enter and meta.get("is_whatsapp_composer"))
        gate_args = {
            "ref": ref,
            "selector": selector,
            "label": label,
            "field_type": input_type,
            "url": str(meta.get("url") or ""),
            "is_contenteditable": is_ce,
            "press_enter": bool(press_enter),
            "whatsapp_send": whatsapp_send,
            "text_len": len(text),
        }

        async def _exec() -> dict[str, Any]:
            self._emit_browser_cursor(cx, cy, label=label)
            await self._cdp_call(
                "Input.dispatchMouseEvent",
                {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1},
            )
            await self._cdp_call(
                "Input.dispatchMouseEvent",
                {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1},
            )
            target_js = json.dumps(
                {
                    "ref": str(ref).strip() if ref is not None and str(ref).strip() else "",
                    "selector": selector.strip(),
                }
            )
            focus_expr = (
                f"(() => {{ const q = {target_js};"
                "const safeRef = q.ref ? String(q.ref).replace(/[^0-9a-zA-Z_-]/g, '') : '';"
                "let el = safeRef"
                " ? document.querySelector('[data-sushi-ref=\"' + safeRef + '\"]') : null;"
                "if (!el && q.selector) el = document.querySelector(q.selector);"
                "if (el) { el.focus();"
                + (
                    "if (typeof el.select === 'function') { el.select(); }"
                    "document.execCommand('selectAll', false, null);"
                    "document.execCommand('delete', false, null);"
                    if clear_first
                    else ""
                )
                + "} return !!el; })()"
            )
            await self._cdp_call(
                "Runtime.evaluate", {"expression": focus_expr, "returnByValue": True}
            )
            if text:
                await self._cdp_call("Input.insertText", {"text": text})
            if press_enter:
                await self._cdp_call(
                    "Input.dispatchKeyEvent",
                    {
                        "type": "rawKeyDown",
                        "windowsVirtualKeyCode": 13,
                        "key": "Enter",
                        "code": "Enter",
                        "text": "\r",
                    },
                )
                await self._cdp_call(
                    "Input.dispatchKeyEvent",
                    {
                        "type": "keyUp",
                        "windowsVirtualKeyCode": 13,
                        "key": "Enter",
                        "code": "Enter",
                    },
                )
            return {
                "typed": True,
                "text_len": len(text),
                "press_enter": bool(press_enter),
                "clear_first": bool(clear_first),
                "label": label,
                "url": meta.get("url"),
            }

        return await self._run_gated(
            "browser_type",
            gate_args,
            _exec,
            session_id=session_id,
            summary=f"Browser type into '{label[:50]}'"
            + (" + Enter" if press_enter else ""),
            abort_event=abort_event,
            ttl_seconds=ttl_seconds,
        )

    async def press_key(
        self,
        key: str,
        *,
        session_id: str = "default",
    ) -> ExecutionResult:
        """Dispatch a keyboard key event over CDP (Red on WhatsApp Enter)."""
        clean_key = key.strip() or "Enter"
        info = await self._cdp_call(
            "Runtime.evaluate",
            {"expression": "location.href || ''", "returnByValue": True},
        )
        cur_url = str(info.get("result", {}).get("value") or "")
        key_map = {
            "enter": (13, "Enter", "Enter", "\r"),
            "return": (13, "Enter", "Enter", "\r"),
            "tab": (9, "Tab", "Tab", ""),
            "escape": (27, "Escape", "Escape", ""),
            "esc": (27, "Escape", "Escape", ""),
            "backspace": (8, "Backspace", "Backspace", ""),
        }
        vk, k_name, k_code, k_text = key_map.get(
            clean_key.lower(), (0, clean_key, clean_key, clean_key if len(clean_key) == 1 else "")
        )

        async def _exec() -> dict[str, Any]:
            down_params: dict[str, Any] = {
                "type": "rawKeyDown",
                "key": k_name,
                "code": k_code,
            }
            if vk:
                down_params["windowsVirtualKeyCode"] = vk
            if k_text:
                down_params["text"] = k_text
            await self._cdp_call("Input.dispatchKeyEvent", down_params)
            up_params: dict[str, Any] = {"type": "keyUp", "key": k_name, "code": k_code}
            if vk:
                up_params["windowsVirtualKeyCode"] = vk
            await self._cdp_call("Input.dispatchKeyEvent", up_params)
            return {"pressed": k_name, "url": cur_url}

        return await self._run_gated(
            "browser_press_key",
            {"key": k_name, "url": cur_url},
            _exec,
            session_id=session_id,
            summary=f"Browser key '{k_name}'",
        )

    async def eval_js(
        self,
        expression: str,
        *,
        mutating: bool = True,
        session_id: str = "default",
    ) -> ExecutionResult:
        """Evaluate JavaScript over CDP (`mutating=True` requires Red-tier approval)."""
        return await self._run_gated(
            "js",
            {"expression_len": len(expression), "mutating": bool(mutating)},
            lambda: self._cdp_call(
                "Runtime.evaluate",
                {"expression": expression, "returnByValue": True, "awaitPromise": True},
            ),
            session_id=session_id,
            summary="Browser JS evaluation",
        )

    async def browser_cdp(
        self,
        *,
        action: str,
        url: str = "",
        new_tab: bool = False,
        selector: str = "",
        ref: int | str | None = None,
        text: str = "",
        key: str = "",
        js: str = "",
        max_elements: int = 50,
        press_enter: bool = False,
        clear_first: bool = False,
        mutating: bool = True,
        session_id: str = "default",
    ) -> ExecutionResult:
        """Universal CDP action dispatcher matching the `browser_cdp` tool declaration."""
        act = action.strip().lower()
        if act in {"open_url", "goto_url", "navigate", "open"}:
            return await self.open_url(url, new_tab=new_tab, session_id=session_id)
        if act in {"dom_snapshot", "snapshot", "refs"}:
            return await self.dom_snapshot(max_elements=max_elements, session_id=session_id)
        if act in {"get_page_info", "page_info", "info"}:
            return await self.get_page_info(session_id=session_id)
        if act in {"screenshot", "browser_screenshot"}:
            return await self.browser_screenshot(image_format="jpeg", session_id=session_id)
        if act in {"click", "click_element"}:
            return await self.click_element(
                ref=ref, selector=selector, text=text, session_id=session_id
            )
        if act in {"type", "type_text"}:
            return await self.type_in_element(
                ref=ref,
                selector=selector,
                text=text,
                press_enter=press_enter,
                clear_first=clear_first,
                session_id=session_id,
            )
        if act in {"press_key", "key"}:
            return await self.press_key(key or text or "Enter", session_id=session_id)
        if act in {"list_tabs", "tabs"}:
            return await self.list_tabs(session_id=session_id)
        if act in {"close_tab", "browser_close_tab"}:
            return await self.close_tab(
                target_id=str(ref) if ref is not None else None,
                url_contains=url or None,
                session_id=session_id,
            )
        if act in {"dom_text", "text"}:
            return await self.dom_text(session_id=session_id)
        if act in {"js", "eval", "eval_js"}:
            return await self.eval_js(js or text, mutating=mutating, session_id=session_id)
        return ExecutionResult(
            ok=False,
            tier_level=1,
            safety_tier=SafetyTier.GREEN,
            output={
                "ok": False,
                "error_code": "INVALID_BROWSER_ACTION",
                "error": f"Unsupported browser_cdp action '{action}'.",
            },
            error_code="INVALID_BROWSER_ACTION",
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
