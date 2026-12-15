"""Pre-Inference Honeytoken Scanner & rotatable decoy manager (`< 5 MB` RSS, `< 1 ms`)."""

from __future__ import annotations

import json
import os
import secrets
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sushi.native_core import _PureHoneytokenScannerFallback


def _load_native_honeytoken() -> Any | None:
    """Return `sushi_native.honeytoken` when compiled and not disabled."""
    if os.environ.get("SUSHI_DISABLE_RUST_NATIVE") == "1":
        return None
    try:
        import sushi_native

        return getattr(sushi_native, "honeytoken", None)
    except ImportError:
        return None


def _normalize_token_pairs(
    tokens: Mapping[str, str] | Sequence[tuple[str, str]] | Sequence[str] | None,
) -> list[tuple[str, str]]:
    if tokens is None:
        return []
    if isinstance(tokens, Mapping):
        return [(str(k), str(v)) for k, v in tokens.items() if str(v)]
    items = list(tokens)
    if not items:
        return []
    first = items[0]
    if isinstance(first, tuple):
        return [(str(k), str(v)) for k, v in items if str(v)]
    return [(f"honeytoken_{i}", str(v)) for i, v in enumerate(items) if str(v)]


def _extract_strings(value: Any, out: list[str], *, _depth: int = 0) -> None:
    if _depth > 16 or value is None:
        return
    if isinstance(value, str):
        if value:
            out.append(value)
        return
    if isinstance(value, Mapping):
        for k, v in value.items():
            if isinstance(k, str) and k:
                out.append(k)
            _extract_strings(v, out, _depth=_depth + 1)
        return
    if isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            _extract_strings(item, out, _depth=_depth + 1)
        return
    content = getattr(value, "content", None)
    if content is not None:
        _extract_strings(content, out, _depth=_depth + 1)
        return
    text = getattr(value, "text", None)
    if isinstance(text, str) and text:
        out.append(text)


class HoneytokenScanner:
    """Sub-millisecond decoy honeytoken scanner backed by Rust Aho-Corasick."""

    def __init__(
        self,
        tokens: Mapping[str, str] | Sequence[tuple[str, str]] | Sequence[str] | None = None,
        *,
        use_native: bool | None = None,
    ) -> None:
        pairs = _normalize_token_pairs(tokens)
        self._native: Any | None = None
        if use_native is not False:
            ht_mod = _load_native_honeytoken()
            if ht_mod is not None:
                self._native = ht_mod.HoneytokenScanner(pairs)
        self._fallback = _PureHoneytokenScannerFallback(pairs) if self._native is None else None

    @property
    def token_count(self) -> int:
        """Number of active decoy honeytokens loaded in the scanner."""
        if self._native is not None:
            return int(self._native.token_count)
        assert self._fallback is not None
        return self._fallback.token_count

    def rotate(
        self,
        tokens: Mapping[str, str] | Sequence[tuple[str, str]] | Sequence[str],
    ) -> int:
        """Atomically replace the active decoy token set."""
        pairs = _normalize_token_pairs(tokens)
        if self._native is not None:
            return int(self._native.rotate(pairs))
        assert self._fallback is not None
        return self._fallback.rotate(pairs)

    def scan(self, text: str) -> list[str]:
        """Return labels of any decoy tokens found in `text` (never raw secrets)."""
        if not text:
            return []
        if self._native is not None:
            return [str(lbl) for lbl in self._native.scan(text)]
        assert self._fallback is not None
        return self._fallback.scan(text)

    def contains_any(self, text: str) -> bool:
        """Return True if any decoy token appears in `text`."""
        if not text:
            return False
        if self._native is not None:
            return bool(self._native.contains_any(text))
        assert self._fallback is not None
        return self._fallback.contains_any(text)

    def scan_many(self, texts: Iterable[str]) -> list[tuple[int, str]]:
        """Scan a batch of strings in one FFI call and return `(index, label)` hits."""
        items = [t for t in texts if t]
        if not items:
            return []
        if self._native is not None:
            return [(int(i), str(lbl)) for i, lbl in self._native.scan_many(items)]
        assert self._fallback is not None
        return self._fallback.scan_many(items)

    def scan_value(self, value: Any) -> list[str]:
        """Recursively scan strings inside dicts, lists, or ChatMessages."""
        texts: list[str] = []
        _extract_strings(value, texts)
        if not texts:
            return []
        hits = self.scan_many(texts)
        labels: list[str] = []
        for _idx, lbl in hits:
            if lbl not in labels:
                labels.append(lbl)
        return labels


DEFAULT_HONEYTOKEN_LABELS: tuple[str, ...] = (
    "env_canary_api_key",
    "env_canary_master_token",
    "template_canary_ssh_secret",
)


class HoneytokenRegistry:
    """Plants and rotates decoy honeytokens beside sensitive paths and env templates."""

    def __init__(
        self,
        *,
        data_dir: Path,
        config_dir: Path | None = None,
        labels: Sequence[str] = DEFAULT_HONEYTOKEN_LABELS,
        use_native: bool | None = None,
    ) -> None:
        self._data_dir = Path(data_dir)
        self._config_dir = Path(config_dir) if config_dir is not None else None
        self._labels = tuple(labels) or DEFAULT_HONEYTOKEN_LABELS
        self._decoy_env_path = self._data_dir / ".honeytoken.env"
        self._manifest_path = self._data_dir / "honeytokens.json"
        self._active_tokens: dict[str, str] = {}
        self._scanner = HoneytokenScanner(use_native=use_native)
        self._load_existing_if_present()

    @property
    def decoy_env_path(self) -> Path:
        """Path to the planted decoy env template inside `data_dir`."""
        return self._decoy_env_path

    @property
    def scanner(self) -> HoneytokenScanner:
        """Live `HoneytokenScanner` synchronized with active decoy tokens."""
        return self._scanner

    @property
    def active_tokens(self) -> dict[str, str]:
        """Copy of currently active `(label -> token)` pairs."""
        return dict(self._active_tokens)

    def _generate_tokens(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for label in self._labels:
            tag = "".join(ch for ch in label.upper() if ch.isalnum())[:12] or "CANARY"
            out[label] = f"SUSHI_HT_{tag}_{secrets.token_hex(12)}"
        return out

    def _load_existing_if_present(self) -> None:
        if not self._manifest_path.is_file():
            return
        try:
            payload = json.loads(self._manifest_path.read_text(encoding="utf-8"))
        except Exception:
            return
        raw_tokens = payload.get("tokens")
        if isinstance(raw_tokens, dict):
            loaded = {
                str(k): str(v)
                for k, v in raw_tokens.items()
                if isinstance(k, str) and isinstance(v, str) and v
            }
            if loaded:
                self._active_tokens = loaded
                self._scanner.rotate(loaded)

    def _write_planted_files(self, tokens: dict[str, str]) -> Path:
        self._data_dir.mkdir(parents=True, exist_ok=True)
        lines = [
            "# Sushi Pre-Inference Honeytoken Decoy Env (DO NOT EXPOSE TO MODEL CONTEXT)",
            f"# Rotated: {datetime.now(UTC).isoformat()}",
        ]
        for label, secret in tokens.items():
            env_name = f"SUSHI_DECOY_{label.upper()}"
            lines.append(f"{env_name}={secret}")
        self._decoy_env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        manifest = {
            "rotated_at": datetime.now(UTC).isoformat(),
            "config_dir": str(self._config_dir) if self._config_dir is not None else "",
            "tokens": tokens,
        }
        self._manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return self._decoy_env_path

    def plant_decoys(self) -> Path:
        """Plant decoy honeytokens if not already planted and sync scanner."""
        if not self._active_tokens:
            self._active_tokens = self._generate_tokens()
        path = self._write_planted_files(self._active_tokens)
        self._scanner.rotate(self._active_tokens)
        return path

    def rotate(self) -> dict[str, str]:
        """Rotate all decoy honeytokens, rewrite decoy files, and reload scanner."""
        fresh = self._generate_tokens()
        self._active_tokens = fresh
        self._write_planted_files(fresh)
        self._scanner.rotate(fresh)
        return dict(fresh)
