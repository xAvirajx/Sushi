"""Lightweight repo digest packer, adaptive web extractor, and numbered research state."""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

import httpx

from sushi.body.path_jail import is_protected_relative_path, is_symlink_or_junction
from sushi.core.config import SushiConfig
from sushi.core.redaction import redact_secrets

DEFAULT_IGNORE_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "node_modules",
        "dist",
        "build",
        ".next",
        ".turbo",
    }
)

DEFAULT_BINARY_SUFFIXES: frozenset[str] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".ico",
        ".bmp",
        ".pdf",
        ".zip",
        ".tar",
        ".gz",
        ".7z",
        ".exe",
        ".dll",
        ".pyd",
        ".so",
        ".dylib",
        ".pyc",
        ".pyo",
        ".woff",
        ".woff2",
        ".ttf",
        ".mp3",
        ".wav",
        ".mp4",
        ".onnx",
        ".db",
        ".sqlite",
        ".sqlite3",
    }
)

_SECRET_FILE_RE = re.compile(
    r"^(?:\.env(?:\..+)?|.*\.(?:pem|key|p12|pfx|crt|jks))$",
    re.IGNORECASE,
)
_STEP_DIR_RE = re.compile(r"^(\d{2})_([a-z0-9_]+)$")
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_STATUS_LINE_RE = re.compile(r"^Status:\s*([a-z_]+)\s*$", re.IGNORECASE | re.MULTILINE)


def _is_secret_filename(name: str) -> bool:
    low = name.strip().lower()
    if low == ".env.example":
        return False
    return bool(_SECRET_FILE_RE.match(low))


def _is_probably_binary(data: bytes) -> bool:
    return b"\x00" in data[:4096]


@dataclass(frozen=True, slots=True)
class RepoDigest:
    """Packed repository tree and bounded file contents for low-token prompt injection."""

    root: str
    tree: str
    content: str
    file_count: int
    skipped_count: int
    total_chars: int
    estimated_tokens: int
    truncated: bool = False

    def to_prompt_block(self) -> str:
        """Render the digest as a compact Markdown prompt block."""
        return (
            f"## Repository Tree ({self.file_count} files)\n"
            f"```text\n{self.tree}\n```\n\n"
            f"## File Contents\n{self.content}"
        )


class RepoDigestPacker:
    """Pure-Python Gitingest-style local repo packer bounded to <= 15 MB RAM."""

    def __init__(
        self,
        *,
        max_files: int = 80,
        max_file_bytes: int = 32_768,
        max_total_chars: int = 48_000,
        ignore_dirs: frozenset[str] = DEFAULT_IGNORE_DIRS,
        config: SushiConfig | None = None,
    ) -> None:
        self._max_files = max(1, max_files)
        self._max_file_bytes = max(256, max_file_bytes)
        self._max_total_chars = max(512, max_total_chars)
        self._ignore_dirs = ignore_dirs
        self._config = config

    def pack(
        self,
        root: Path,
        *,
        include_suffixes: Sequence[str] | None = None,
    ) -> RepoDigest:
        """Walk `root` and build a bounded, secret-redacted tree + content digest."""
        resolved_root = root.resolve()
        if not resolved_root.is_dir():
            raise FileNotFoundError(f"Repository root does not exist: {root}")

        suffix_filter = (
            {s.lower() if s.startswith(".") else f".{s.lower()}" for s in include_suffixes}
            if include_suffixes
            else None
        )

        tree_lines: list[str] = [resolved_root.name + "/"]
        content_chunks: list[str] = []
        file_count = 0
        skipped_count = 0
        used_chars = 0
        truncated = False

        for dirpath, dirnames, filenames in os.walk(resolved_root, followlinks=False):
            current = Path(dirpath)
            # Prune ignored or symlinked directories in place.
            kept_dirs: list[str] = []
            for dname in sorted(dirnames):
                if dname in self._ignore_dirs:
                    continue
                candidate_dir = current / dname
                if is_symlink_or_junction(candidate_dir):
                    continue
                rel_dir = candidate_dir.relative_to(resolved_root).as_posix()
                if is_protected_relative_path(rel_dir):
                    continue
                kept_dirs.append(dname)
            dirnames[:] = kept_dirs

            rel_parent = current.relative_to(resolved_root)
            depth = 0 if rel_parent == Path(".") else len(rel_parent.parts)
            if depth > 0:
                indent = "  " * depth
                tree_lines.append(f"{indent}{current.name}/")

            file_indent = "  " * (depth + 1)
            for fname in sorted(filenames):
                fpath = current / fname
                rel_posix = fpath.relative_to(resolved_root).as_posix()

                if (
                    is_symlink_or_junction(fpath)
                    or is_protected_relative_path(rel_posix)
                    or _is_secret_filename(fname)
                ):
                    skipped_count += 1
                    continue

                if fpath.suffix.lower() in DEFAULT_BINARY_SUFFIXES:
                    skipped_count += 1
                    continue

                if suffix_filter is not None and fpath.suffix.lower() not in suffix_filter:
                    skipped_count += 1
                    continue

                if file_count >= self._max_files:
                    truncated = True
                    skipped_count += 1
                    continue

                tree_lines.append(f"{file_indent}{rel_posix}")
                file_count += 1

                chunk, was_truncated = self._read_bounded_file(fpath, rel_posix)
                if was_truncated:
                    truncated = True
                if not chunk:
                    continue

                if used_chars + len(chunk) > self._max_total_chars:
                    remaining = self._max_total_chars - used_chars
                    if remaining > 64:
                        content_chunks.append(chunk[:remaining] + "\n... [truncated total budget]")
                        used_chars += remaining
                    truncated = True
                    continue

                content_chunks.append(chunk)
                used_chars += len(chunk)

        tree_text = "\n".join(tree_lines)
        content_text = "\n\n".join(content_chunks)
        total_chars = len(tree_text) + len(content_text)
        return RepoDigest(
            root=str(resolved_root),
            tree=tree_text,
            content=content_text,
            file_count=file_count,
            skipped_count=skipped_count,
            total_chars=total_chars,
            estimated_tokens=max(1, total_chars // 4),
            truncated=truncated,
        )

    def _read_bounded_file(self, fpath: Path, rel_posix: str) -> tuple[str, bool]:
        try:
            with fpath.open("rb") as fh:
                raw = fh.read(self._max_file_bytes + 1)
        except OSError:
            return "", False

        if _is_probably_binary(raw):
            return "", False

        file_truncated = len(raw) > self._max_file_bytes
        if file_truncated:
            raw = raw[: self._max_file_bytes]

        text = raw.decode("utf-8", errors="replace").strip()
        text = redact_secrets(text, config=self._config)
        if file_truncated:
            text += "\n... [truncated file]"
        return f"=== {rel_posix} ===\n{text}", file_truncated


@dataclass(frozen=True, slots=True)
class WebDigest:
    """Extracted clean text from a web page without headless browser overhead."""

    url: str
    title: str
    text: str
    selector_used: str
    char_count: int
    estimated_tokens: int
    truncated: bool = False


_NOISE_TAGS: frozenset[str] = frozenset(
    {"script", "style", "noscript", "svg", "nav", "footer", "header", "aside"}
)
_BLOCK_TAGS: frozenset[str] = frozenset(
    {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "pre", "blockquote", "div", "section", "tr"}
)
_CONTENT_CLASS_HINTS: tuple[str, ...] = (
    "markdown-body",
    "article-content",
    "post-content",
    "entry-content",
    "main-content",
    "doc-content",
    "prose",
    "article",
    "content",
)


@dataclass(slots=True)
class _DomNode:
    tag: str
    attrs: dict[str, str]
    children: list[_DomNode | str] = field(default_factory=list)


class _LiteDomParser(HTMLParser):
    """Minimal stdlib HTML tree builder ignoring noise tags."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _DomNode(tag="document", attrs={})
        self._stack: list[_DomNode] = [self.root]
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if self._skip_depth > 0 or t in _NOISE_TAGS:
            self._skip_depth += 1
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        node = _DomNode(tag=t, attrs=attr_map)
        self._stack[-1].children.append(node)
        if t not in {"br", "hr", "img", "input", "meta", "link"}:
            self._stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self._skip_depth > 0:
            self._skip_depth -= 1
            return
        for idx in range(len(self._stack) - 1, 0, -1):
            if self._stack[idx].tag == t:
                del self._stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or not data:
            return
        self._stack[-1].children.append(data)


def _node_classes(node: _DomNode) -> set[str]:
    raw = node.attrs.get("class", "")
    return {c.strip().lower() for c in raw.split() if c.strip()}


def _matches_simple_selector(node: _DomNode, selector: str) -> bool:
    sel = selector.strip().lower()
    if not sel:
        return False
    if sel.startswith("#"):
        return node.attrs.get("id", "").strip().lower() == sel[1:]
    if sel.startswith("."):
        return sel[1:] in _node_classes(node)
    if sel == '[role="main"]' or sel == "[role='main']":
        return node.attrs.get("role", "").strip().lower() == "main"
    if "." in sel:
        tag_part, cls_part = sel.split(".", 1)
        return node.tag == tag_part and cls_part in _node_classes(node)
    if "#" in sel:
        tag_part, id_part = sel.split("#", 1)
        return node.tag == tag_part and node.attrs.get("id", "").strip().lower() == id_part
    return node.tag == sel


def _find_first(node: _DomNode, selector: str) -> _DomNode | None:
    if node.tag != "document" and _matches_simple_selector(node, selector):
        return node
    for child in node.children:
        if isinstance(child, _DomNode):
            hit = _find_first(child, selector)
            if hit is not None:
                return hit
    return None


def _extract_node_text(node: _DomNode) -> str:
    parts: list[str] = []

    def _walk(cur: _DomNode | str) -> None:
        if isinstance(cur, str):
            parts.append(cur)
            return
        if cur.tag in _BLOCK_TAGS:
            parts.append("\n")
        for child in cur.children:
            _walk(child)
        if cur.tag in _BLOCK_TAGS or cur.tag == "br":
            parts.append("\n")

    _walk(node)
    raw = "".join(parts)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw.splitlines()]
    cleaned = "\n".join(line for line in lines if line)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def _validate_web_url(url: str, *, allow_private_hosts: bool) -> None:
    parsed = urlparse(url)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError(f"Unsupported URL scheme '{parsed.scheme}'; expected http or https.")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("URL must include a hostname.")
    if allow_private_hosts:
        return
    if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".local"):
        raise ValueError(f"Disallowed private/loopback host '{host}'.")
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        return
    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_reserved
        or ip_obj.is_multicast
    ):
        raise ValueError(f"Disallowed private/reserved IP host '{host}'.")


class WebDigestExtractor:
    """Pure-Python `httpx` + stdlib `HTMLParser` adaptive web-page extractor."""

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        max_download_bytes: int = 1_048_576,
        max_chars: int = 24_000,
        timeout_seconds: float = 12.0,
        allow_private_hosts: bool = False,
        config: SushiConfig | None = None,
    ) -> None:
        self._client = client
        self._max_download_bytes = max(4096, max_download_bytes)
        self._max_chars = max(512, max_chars)
        self._timeout_seconds = timeout_seconds
        self._allow_private_hosts = allow_private_hosts
        self._config = config

    async def extract(
        self,
        url: str,
        *,
        selector: str | None = None,
    ) -> WebDigest:
        """Fetch `url` and extract main text using adaptive fallback selectors."""
        _validate_web_url(url, allow_private_hosts=self._allow_private_hosts)
        html_text = await self._fetch_html(url)
        return self.extract_from_html(html_text, url=url, selector=selector)

    def extract_from_html(
        self,
        html_text: str,
        *,
        url: str = "",
        selector: str | None = None,
    ) -> WebDigest:
        """Parse already-fetched HTML with adaptive selector fallback."""
        parser = _LiteDomParser()
        parser.feed(html_text)
        parser.close()

        title_node = _find_first(parser.root, "title")
        title = _extract_node_text(title_node) if title_node is not None else ""

        candidate_selectors: list[str] = []
        if selector and selector.strip():
            candidate_selectors.append(selector.strip())
        candidate_selectors.extend(["article", "main", '[role="main"]'])
        for hint in _CONTENT_CLASS_HINTS:
            candidate_selectors.append(f".{hint}")
            candidate_selectors.append(f"#{hint}")
        candidate_selectors.extend(["body"])

        chosen_selector = "document"
        chosen_text = ""
        for sel in candidate_selectors:
            hit = _find_first(parser.root, sel)
            if hit is None:
                continue
            text = _extract_node_text(hit)
            if text:
                chosen_selector = sel
                chosen_text = text
                break

        if not chosen_text:
            chosen_text = _extract_node_text(parser.root)

        chosen_text = redact_secrets(chosen_text, config=self._config)
        truncated = len(chosen_text) > self._max_chars
        if truncated:
            chosen_text = chosen_text[: self._max_chars] + "\n... [truncated]"

        return WebDigest(
            url=url,
            title=title,
            text=chosen_text,
            selector_used=chosen_selector,
            char_count=len(chosen_text),
            estimated_tokens=max(1, len(chosen_text) // 4),
            truncated=truncated,
        )

    async def _fetch_html(self, url: str) -> str:
        owns_client = self._client is None
        client = self._client or httpx.AsyncClient(
            timeout=self._timeout_seconds,
            follow_redirects=True,
            headers={"User-Agent": "SushiContextPacker/1.0 (+local-digest)"},
        )
        try:
            async with client.stream("GET", url) as resp:
                resp.raise_for_status()
                chunks: list[bytes] = []
                total = 0
                async for part in resp.aiter_bytes(chunk_size=16_384):
                    if not part:
                        continue
                    remaining = self._max_download_bytes - total
                    if remaining <= 0:
                        break
                    chunks.append(part[:remaining])
                    total += len(chunks[-1])
                raw = b"".join(chunks)
                encoding = resp.encoding or "utf-8"
                return raw.decode(encoding, errors="replace")
        finally:
            if owns_client:
                await client.aclose()


@dataclass(frozen=True, slots=True)
class ResearchStepState:
    """Single `icm-architect`-style numbered markdown state folder."""

    step_number: int
    folder_name: str
    folder_path: Path
    readme_path: Path
    status: str
    content: str


def _slugify_step(label: str) -> str:
    cleaned = _SLUG_RE.sub("_", label.strip().lower()).strip("_")
    return cleaned[:48] or "step"


class ResearchStateManager:
    """Plain-markdown numbered state folders (`01_...`, `02_...`) for resumable research."""

    def __init__(self, task_dir: Path) -> None:
        self._task_dir = task_dir.resolve()

    @property
    def task_dir(self) -> Path:
        return self._task_dir

    def init_task(
        self,
        title: str,
        *,
        steps: Sequence[str] | None = None,
    ) -> list[ResearchStepState]:
        """Initialize numbered step folders (`01_...`, `02_...`) with plain Markdown state."""
        self._task_dir.mkdir(parents=True, exist_ok=True)
        step_labels = list(steps) if steps else ["Scope", "Sources", "Synthesis"]
        created: list[ResearchStepState] = []
        now_iso = datetime.now(UTC).isoformat()

        for idx, label in enumerate(step_labels, start=1):
            folder_name = f"{idx:02d}_{_slugify_step(label)}"
            folder_path = self._task_dir / folder_name
            folder_path.mkdir(parents=True, exist_ok=True)
            readme_path = folder_path / "README.md"
            if not readme_path.exists():
                body = (
                    f"# {idx:02d} — {label.strip()}\n\n"
                    f"Task: {title.strip()}\n"
                    f"Status: pending\n"
                    f"Updated: {now_iso}\n\n"
                    f"## Notes\n\n"
                )
                readme_path.write_text(body, encoding="utf-8")
            created.append(self._load_step_dir(idx, folder_name, folder_path))
        return created

    def list_steps(self) -> list[ResearchStepState]:
        """Return all numbered step folders in ascending numeric order."""
        if not self._task_dir.is_dir():
            return []
        steps: list[ResearchStepState] = []
        for entry in sorted(self._task_dir.iterdir(), key=lambda p: p.name):
            if not entry.is_dir() or is_symlink_or_junction(entry):
                continue
            match = _STEP_DIR_RE.match(entry.name)
            if not match:
                continue
            steps.append(self._load_step_dir(int(match.group(1)), entry.name, entry))
        return steps

    def write_step(
        self,
        step_number: int,
        markdown_notes: str,
        *,
        status: str = "completed",
    ) -> ResearchStepState:
        """Update a numbered step's `README.md` with new notes and status."""
        normalized_status = status.strip().lower()
        if normalized_status not in {"pending", "in_progress", "completed", "blocked"}:
            raise ValueError(f"Unsupported step status '{status}'.")

        target = next((s for s in self.list_steps() if s.step_number == step_number), None)
        if target is None:
            raise FileNotFoundError(
                f"Research step {step_number:02d} not found in {self._task_dir}"
            )

        now_iso = datetime.now(UTC).isoformat()
        header = (
            f"# Step {step_number:02d} ({target.folder_name})\n\n"
            f"Status: {normalized_status}\n"
            f"Updated: {now_iso}\n\n"
            f"## Notes\n\n{markdown_notes.strip()}\n"
        )
        target.readme_path.write_text(header, encoding="utf-8")
        return self._load_step_dir(step_number, target.folder_name, target.folder_path)

    def next_pending_step(self) -> ResearchStepState | None:
        """Return the first `pending` or `in_progress` step, or `None` if all done."""
        for step in self.list_steps():
            if step.status in {"pending", "in_progress"}:
                return step
        return None

    def pack_resume_context(self, *, max_chars: int = 12_000) -> str:
        """Pack numbered step states into a compact Markdown resume digest."""
        blocks: list[str] = []
        used = 0
        for step in self.list_steps():
            snippet = step.content.strip()
            block = f"### {step.folder_name} [{step.status}]\n{snippet}"
            if used + len(block) > max_chars:
                remaining = max_chars - used
                if remaining > 64:
                    blocks.append(block[:remaining] + "\n... [truncated]")
                break
            blocks.append(block)
            used += len(block)
        return "\n\n".join(blocks)

    def _load_step_dir(
        self,
        step_number: int,
        folder_name: str,
        folder_path: Path,
    ) -> ResearchStepState:
        readme_path = folder_path / "README.md"
        content = readme_path.read_text(encoding="utf-8") if readme_path.is_file() else ""
        match = _STATUS_LINE_RE.search(content)
        status = match.group(1).strip().lower() if match else "pending"
        return ResearchStepState(
            step_number=step_number,
            folder_name=folder_name,
            folder_path=folder_path,
            readme_path=readme_path,
            status=status,
            content=content,
        )
