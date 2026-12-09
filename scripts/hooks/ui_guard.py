"""PostToolUse deterministic UI/CSP/Broadwell-U guardrail (stdlib only, shell=False)."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

PATH_KEYS = frozenset(
    {
        "path",
        "file_path",
        "filepath",
        "target_file",
        "targetfile",
        "absolutepath",
        "filename",
        "file",
    }
)

_STATIC_EXTS = frozenset({".html", ".css", ".js"})
_SIDEPANEL_EXTS = frozenset({".html", ".css", ".js"})
_CSS_KEYWORDS_SAFE = frozenset({"none", "inherit", "initial", "unset", "revert"})

_RE_HTTP_URL = re.compile(r"https?://", re.IGNORECASE)
_RE_BACKDROP_FILTER = re.compile(r"\bbackdrop-filter\b", re.IGNORECASE)
_RE_INLINE_STYLE_ATTR = re.compile(r"""\bstyle\s*=\s*["']""", re.IGNORECASE)
_RE_STYLE_TAG = re.compile(r"<style\b", re.IGNORECASE)
_RE_INLINE_SCRIPT = re.compile(r"<script\b(?![^>]*\bsrc\s*=)[^>]*>", re.IGNORECASE)
_RE_DOT_STYLE_DOT = re.compile(r"\.style\.")
_RE_EVAL_CALL = re.compile(r"\beval\s*\(")
_RE_BOX_SHADOW = re.compile(r"\bbox-shadow\s*:\s*([^;{}]+)", re.IGNORECASE)
_RE_LENGTH_TOKEN = re.compile(
    r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:px|em|rem|pt|pc|in|cm|mm|vh|vw|vmin|vmax|ch|ex|%)?$",
    re.IGNORECASE,
)
_RE_NUM_PREFIX = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)")
_RE_PRESENCE_BANNED = re.compile(
    r"\b(?:d3d11|dxgi|dcomp|directcomposition|pyqt\d*|pyside\d*|tkinter|pywebview|webview)\b",
    re.IGNORECASE,
)

_STATIC_LITERAL_FORBIDDEN: tuple[str, ...] = (
    "innerHTML",
    "outerHTML",
    "insertAdjacentHTML",
    "document.write",
    "new Function",
)

_SIDEPANEL_LITERAL_FORBIDDEN: tuple[str, ...] = (
    "innerHTML",
    "outerHTML",
    "insertAdjacentHTML",
    "document.write",
    "new Function",
    "chrome.storage.sync",
    "chrome.cookies",
    "<all_urls>",
)


def _extract_file_path(raw: str) -> str | None:
    """Extract an edited file path from JSON tool stdin or a raw text path."""
    stripped = raw.strip()
    if not stripped:
        return None
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        return stripped.splitlines()[0].strip()

    found: list[str] = []

    def _walk(obj: Any, key_hint: str = "") -> None:
        if isinstance(obj, str):
            if key_hint.lower() in PATH_KEYS and obj.strip():
                found.append(obj.strip())
        elif isinstance(obj, list):
            for item in obj:
                _walk(item, key_hint=key_hint)
        elif isinstance(obj, dict):
            for k, v in obj.items():
                _walk(v, key_hint=str(k))

    _walk(payload)
    return found[0] if found else None


def _split_top_level_commas(value: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    buf: list[str] = []
    for ch in value:
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
            continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _strip_parens(text: str) -> str:
    out: list[str] = []
    depth = 0
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def _has_nonzero_box_shadow_blur(text: str) -> bool:
    for match in _RE_BOX_SHADOW.finditer(text):
        raw_val = match.group(1).strip()
        if not raw_val or raw_val.lower() in _CSS_KEYWORDS_SAFE:
            continue
        for layer in _split_top_level_commas(raw_val):
            cleaned = _strip_parens(layer)
            lengths = [tok for tok in cleaned.split() if _RE_LENGTH_TOKEN.match(tok)]
            if len(lengths) >= 3:
                num_match = _RE_NUM_PREFIX.match(lengths[2])
                if num_match and float(num_match.group(0)) != 0.0:
                    return True
            elif len(lengths) < 2 and layer.lower() not in _CSS_KEYWORDS_SAFE:
                return True
    return False


def check_file_violations(rel_posix: str, content: str) -> list[str]:
    """Return UI guardrail violation messages for a repo-relative path and text content."""
    norm = rel_posix.replace("\\", "/").lstrip("./").lower()
    suffix = Path(norm).suffix.lower()
    violations: list[str] = []

    if norm.startswith("src/sushi/server/static/") and suffix in _STATIC_EXTS:
        if _RE_HTTP_URL.search(content):
            violations.append("external http(s):// URL forbidden in static assets")
        if _RE_BACKDROP_FILTER.search(content):
            violations.append("backdrop-filter forbidden (Broadwell-U GPU wall)")
        if _RE_INLINE_STYLE_ATTR.search(content):
            violations.append('inline style="..." attribute forbidden (STRICT_LOCAL_CSP)')
        if _RE_STYLE_TAG.search(content):
            violations.append("inline <style> tag forbidden (STRICT_LOCAL_CSP)")
        if _RE_INLINE_SCRIPT.search(content):
            violations.append("inline <script> without src= forbidden (STRICT_LOCAL_CSP)")
        if _RE_DOT_STYLE_DOT.search(content):
            violations.append("JS .style.* mutation forbidden (STRICT_LOCAL_CSP)")
        for literal in _STATIC_LITERAL_FORBIDDEN:
            if literal in content:
                violations.append(f"forbidden DOM/eval sink '{literal}'")
        if _RE_EVAL_CALL.search(content):
            violations.append("forbidden 'eval(' call")
        if suffix == ".css" and _has_nonzero_box_shadow_blur(content):
            violations.append("box-shadow with non-zero blur radius forbidden (Broadwell-U)")
        return violations

    if norm.startswith("extensions/sushi-sidepanel/") and suffix in _SIDEPANEL_EXTS:
        if _RE_BACKDROP_FILTER.search(content):
            violations.append("backdrop-filter forbidden in sidepanel")
        if _RE_INLINE_STYLE_ATTR.search(content):
            violations.append('inline style="..." attribute forbidden in sidepanel')
        if _RE_STYLE_TAG.search(content):
            violations.append("inline <style> tag forbidden in sidepanel")
        if _RE_INLINE_SCRIPT.search(content):
            violations.append("inline <script> without src= forbidden in sidepanel")
        for literal in _SIDEPANEL_LITERAL_FORBIDDEN:
            if literal in content:
                violations.append(f"forbidden verify_phase8 string '{literal}'")
        if _RE_EVAL_CALL.search(content):
            violations.append("forbidden verify_phase8 string 'eval('")
        return violations

    if norm.startswith("src/sushi/presence/") and suffix == ".py":
        for hit in sorted({m.group(0) for m in _RE_PRESENCE_BANNED.finditer(content)}):
            violations.append(f"forbidden GPU/GUI dependency reference '{hit}' in presence")
        return violations

    return violations


def main() -> int:
    """Validate edited UI/extension/presence files against Sushi UI & CSP guardrails."""
    raw = sys.stdin.read()
    file_str = _extract_file_path(raw)
    if not file_str:
        return 0

    repo_root = Path(__file__).resolve().parent.parent.parent.resolve()
    target = Path(file_str)
    if not target.is_absolute():
        target = repo_root / target
    target = target.resolve(strict=False)
    if not target.is_file():
        return 0

    try:
        rel_posix = target.relative_to(repo_root).as_posix()
    except ValueError:
        return 0

    content = target.read_text(encoding="utf-8", errors="ignore")
    violations = check_file_violations(rel_posix, content)
    if violations:
        print(f"ui_guard: blocked {rel_posix}:", file=sys.stderr)
        for msg in violations:
            print(f"  - {msg}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
