"""MCP server registry, SSRF/stdio validation, and token-bounded deferred tool discovery."""

from __future__ import annotations

import ipaddress
import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from sushi.body.safety import SafetyTier

DEFAULT_MAX_SCHEMA_TOKENS = 2000
_QUERY_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_DISALLOWED_HOSTNAMES = frozenset({"metadata.google.internal", "metadata", "0.0.0.0"})
_SHELL_WRAPPER_NAMES = frozenset(
    {"cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe", "bash", "sh"}
)


class McpConfigError(ValueError):
    """Raised when an MCP server spec fails SSRF, transport, or command validation."""


def validate_mcp_server_url(raw_url: str) -> str:
    """Validate an HTTP/SSE MCP server URL against SSRF and plaintext remote transport."""
    cleaned = raw_url.strip()
    if not cleaned:
        raise McpConfigError("MCP HTTP/SSE server URL cannot be empty.")
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise McpConfigError(
            f"Unsupported MCP URL scheme '{parsed.scheme}': "
            "only https:// (or loopback http://) allowed."
        )
    if parsed.username is not None or parsed.password is not None:
        raise McpConfigError("MCP server URL must not contain embedded userinfo credentials.")
    host = (parsed.hostname or "").strip().lower()
    if not host or not parsed.netloc:
        raise McpConfigError(f"Invalid MCP server URL '{raw_url}': missing host.")
    if host in _DISALLOWED_HOSTNAMES:
        raise McpConfigError(f"MCP server host '{host}' is blocked by SSRF policy.")

    is_loopback = host in _LOOPBACK_HOSTS
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if ip_obj.is_loopback:
            is_loopback = True
        elif (
            ip_obj.is_link_local
            or ip_obj.is_unspecified
            or ip_obj.is_multicast
            or ip_obj.is_private
            or ip_obj.is_reserved
        ):
            raise McpConfigError(
                f"MCP server IP '{host}' is blocked by SSRF policy "
                "(non-loopback private/link-local)."
            )

    if scheme == "http" and not is_loopback:
        raise McpConfigError(
            f"Plaintext http:// MCP URL '{raw_url}' is forbidden for non-loopback hosts; use https://."
        )
    return cleaned


def validate_stdio_command(command: str, args: Sequence[str] = ()) -> str:
    """Validate a stdio MCP command for `shell=False` execution without shell wrappers."""
    cleaned = command.strip()
    if not cleaned:
        raise McpConfigError("MCP stdio command cannot be empty.")
    if "\x00" in cleaned or any("\x00" in a for a in args):
        raise McpConfigError("MCP stdio command/args must not contain null bytes.")

    tokens = cleaned.split()
    exe_name = Path(tokens[0]).name.lower()
    if exe_name in _SHELL_WRAPPER_NAMES:
        raise McpConfigError(
            f"Shell wrapper '{exe_name}' is forbidden in MCP stdio specs (shell=False required)."
        )
    if len(tokens) > 1 and any(tok in {"/c", "-c", "-Command"} for tok in tokens[1:]):
        raise McpConfigError("Inline shell command flags are forbidden in MCP stdio specs.")
    return cleaned


@dataclass(frozen=True, slots=True)
class McpServerSpec:
    """Validated specification for a lazy external MCP server."""

    name: str
    transport: Literal["stdio", "http", "sse"] = "stdio"
    command: str = ""
    args: tuple[str, ...] = ()
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    env_keys: tuple[str, ...] = ()
    read_only_default: bool = True
    enabled: bool = True
    allowed_tools: tuple[str, ...] = ()
    excluded_tools: tuple[str, ...] = ()
    idle_ttl_s: float = 60.0

    def validate(self) -> None:
        """Enforce transport, SSRF, stdio command, and TTL invariants."""
        if not self.name.strip():
            raise McpConfigError("MCP server name cannot be empty.")
        if self.transport not in {"stdio", "http", "sse"}:
            raise McpConfigError(f"Unsupported MCP transport '{self.transport}'.")
        if not math.isfinite(self.idle_ttl_s) or self.idle_ttl_s < 1.0:
            raise McpConfigError("MCP server idle_ttl_s must be finite and >= 1.0.")
        if self.transport == "stdio":
            validate_stdio_command(self.command, self.args)
        else:
            validate_mcp_server_url(self.url)


def estimate_schema_tokens(
    tool_name: str,
    description: str,
    input_schema: dict[str, Any] | None = None,
) -> int:
    """Estimate compact prompt token cost for a single tool descriptor (~4 chars/token)."""
    payload = json.dumps(
        {
            "name": tool_name,
            "description": description,
            "input_schema": input_schema or {},
        },
        separators=(",", ":"),
        sort_keys=True,
    )
    return max(8, (len(payload) + 3) // 4)


@dataclass(frozen=True, slots=True)
class McpToolDescriptor:
    """Compact metadata for deferred MCP tool discovery with pre-computed token cost."""

    server_name: str
    tool_name: str
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=dict)
    keywords: tuple[str, ...] = ()
    read_only: bool = True
    safety_tier: SafetyTier = SafetyTier.GREEN
    estimated_tokens: int = 0

    def __post_init__(self) -> None:
        if self.estimated_tokens <= 0:
            est = estimate_schema_tokens(self.tool_name, self.description, self.input_schema)
            object.__setattr__(self, "estimated_tokens", est)
        if not self.keywords:
            tokens = tuple(
                dict.fromkeys(
                    _QUERY_TOKEN_RE.findall(
                        f"{self.server_name} {self.tool_name} {self.description}".lower()
                    )
                )
            )[:12]
            object.__setattr__(self, "keywords", tokens)


def discover_mcp_tools(
    descriptors: Sequence[McpToolDescriptor],
    query: str = "",
    *,
    limit: int = 5,
    max_schema_tokens: int = DEFAULT_MAX_SCHEMA_TOKENS,
    include_mutating: bool = True,
) -> list[McpToolDescriptor]:
    """Rank deferred MCP tools by front-loaded keywords/BM25 within a strict token budget."""
    if limit <= 0 or max_schema_tokens <= 0 or not descriptors:
        return []

    query_tokens = _QUERY_TOKEN_RE.findall(query.lower())
    candidates = [d for d in descriptors if include_mutating or d.read_only]
    if not candidates:
        return []

    total_docs = max(1, len(candidates))
    doc_freq: dict[str, int] = {}
    if query_tokens:
        for tok in set(query_tokens):
            doc_freq[tok] = sum(
                1
                for d in candidates
                if tok in d.tool_name.lower()
                or tok in d.server_name.lower()
                or tok in d.description.lower()
                or any(tok in kw.lower() for kw in d.keywords)
            )

    scored: list[tuple[float, str, str, McpToolDescriptor]] = []
    for desc in candidates:
        name_low = desc.tool_name.lower()
        srv_low = desc.server_name.lower()
        desc_low = desc.description.lower()
        kw_list = [k.lower() for k in desc.keywords]

        match_score = 0.0
        if query_tokens:
            for tok in query_tokens:
                df = doc_freq.get(tok, 0)
                idf = math.log(1.0 + (total_docs - df + 0.5) / (df + 0.5))
                if tok == name_low or tok in name_low:
                    match_score += 24.0 * idf
                if tok == srv_low or tok in srv_low:
                    match_score += 10.0 * idf
                if kw_list and kw_list[0] == tok:
                    match_score += 20.0 * idf
                elif any(tok == kw or tok in kw for kw in kw_list):
                    match_score += 12.0 * idf
                if tok in desc_low:
                    match_score += 6.0 * idf
            if match_score <= 0.0:
                continue

        readonly_bonus = 100.0 if desc.read_only else 0.0
        tier_bonus = (
            30.0
            if desc.safety_tier == SafetyTier.GREEN
            else 10.0
            if desc.safety_tier == SafetyTier.YELLOW
            else 0.0
        )
        total_score = match_score * 10.0 + readonly_bonus + tier_bonus
        scored.append((-total_score, desc.server_name, desc.tool_name, desc))

    scored.sort(key=lambda item: (item[0], item[1], item[2]))

    selected: list[McpToolDescriptor] = []
    used_tokens = 0
    for _score, _srv, _name, desc in scored:
        if len(selected) >= limit:
            break
        if used_tokens + desc.estimated_tokens > max_schema_tokens:
            continue
        selected.append(desc)
        used_tokens += desc.estimated_tokens
    return selected


class McpToolRegistry:
    """In-memory catalog of configured MCP servers and their deferred tool descriptors."""

    def __init__(self) -> None:
        self._servers: dict[str, McpServerSpec] = {}
        self._tools: dict[str, dict[str, McpToolDescriptor]] = {}

    def register_server(
        self,
        spec: McpServerSpec,
        initial_tools: Sequence[McpToolDescriptor] = (),
    ) -> None:
        """Validate and register an MCP server spec plus optional cached descriptors."""
        spec.validate()
        self._servers[spec.name] = spec
        bucket = self._tools.setdefault(spec.name, {})
        for desc in initial_tools:
            if desc.server_name != spec.name:
                desc = McpToolDescriptor(
                    server_name=spec.name,
                    tool_name=desc.tool_name,
                    description=desc.description,
                    input_schema=desc.input_schema,
                    keywords=desc.keywords,
                    read_only=desc.read_only,
                    safety_tier=desc.safety_tier,
                    estimated_tokens=desc.estimated_tokens,
                )
            bucket[desc.tool_name] = desc

    def set_server_tools(
        self, server_name: str, tools: Sequence[McpToolDescriptor]
    ) -> None:
        """Replace cached descriptors for an already-registered server."""
        if server_name not in self._servers:
            raise McpConfigError(f"Unknown MCP server '{server_name}'.")
        self._tools[server_name] = {
            t.tool_name: (
                t
                if t.server_name == server_name
                else McpToolDescriptor(
                    server_name=server_name,
                    tool_name=t.tool_name,
                    description=t.description,
                    input_schema=t.input_schema,
                    keywords=t.keywords,
                    read_only=t.read_only,
                    safety_tier=t.safety_tier,
                    estimated_tokens=t.estimated_tokens,
                )
            )
            for t in tools
        }

    def get_server(self, server_name: str) -> McpServerSpec | None:
        """Return registered spec for `server_name`, if present."""
        return self._servers.get(server_name)

    def list_servers(self) -> tuple[McpServerSpec, ...]:
        """Return all registered MCP server specs."""
        return tuple(self._servers.values())

    def get_descriptor(self, server_name: str, tool_name: str) -> McpToolDescriptor | None:
        """Return cached descriptor for `(server_name, tool_name)` if registered."""
        return self._tools.get(server_name, {}).get(tool_name)

    def search_tools(
        self,
        query: str = "",
        *,
        limit: int = 5,
        max_schema_tokens: int = DEFAULT_MAX_SCHEMA_TOKENS,
        include_mutating: bool = True,
    ) -> list[McpToolDescriptor]:
        """Search all registered server descriptors within `max_schema_tokens`."""
        all_descs: list[McpToolDescriptor] = []
        for srv_name, spec in self._servers.items():
            if not spec.enabled:
                continue
            all_descs.extend(self._tools.get(srv_name, {}).values())
        return discover_mcp_tools(
            all_descs,
            query,
            limit=limit,
            max_schema_tokens=max_schema_tokens,
            include_mutating=include_mutating,
        )


def _parse_server_entry(name: str, raw: dict[str, Any]) -> McpServerSpec:
    transport_raw = str(raw.get("transport") or ("http" if raw.get("url") else "stdio")).lower()
    if transport_raw not in {"stdio", "http", "sse"}:
        raise McpConfigError(f"Unsupported transport '{transport_raw}' for MCP server '{name}'.")
    transport: Literal["stdio", "http", "sse"] = transport_raw  # type: ignore[assignment]
    raw_args = raw.get("args", ())
    args = tuple(str(a) for a in raw_args) if isinstance(raw_args, (list, tuple)) else ()
    raw_headers = raw.get("headers", {})
    headers = (
        {str(k): str(v) for k, v in raw_headers.items()}
        if isinstance(raw_headers, dict)
        else {}
    )
    raw_env_keys = raw.get("env_keys", ())
    env_keys = (
        tuple(str(k) for k in raw_env_keys)
        if isinstance(raw_env_keys, (list, tuple))
        else ()
    )
    spec = McpServerSpec(
        name=name,
        transport=transport,
        command=str(raw.get("command", "")),
        args=args,
        url=str(raw.get("url", "")),
        headers=headers,
        env_keys=env_keys,
        read_only_default=bool(raw.get("read_only_default", True)),
        enabled=bool(raw.get("enabled", True)),
        allowed_tools=tuple(str(t) for t in raw.get("allowed_tools", ()) or ()),
        excluded_tools=tuple(str(t) for t in raw.get("excluded_tools", ()) or ()),
        idle_ttl_s=float(raw.get("idle_ttl_s", 60.0)),
    )
    spec.validate()
    return spec


def load_mcp_registry_file(path: Path | str) -> list[McpServerSpec]:
    """Load and validate MCP server specs from a JSON registry file."""
    target = Path(path)
    if not str(path).strip() or not target.is_file():
        return []
    try:
        parsed = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise McpConfigError(f"Failed to read MCP registry '{target}': {exc}") from exc

    specs: list[McpServerSpec] = []
    if isinstance(parsed, dict):
        mapping = parsed.get("mcpServers") or parsed.get("servers") or {}
        if not isinstance(mapping, dict):
            raise McpConfigError("MCP registry 'mcpServers'/'servers' must be a JSON object.")
        for srv_name, entry in mapping.items():
            if not isinstance(entry, dict):
                raise McpConfigError(f"MCP server entry '{srv_name}' must be a JSON object.")
            specs.append(_parse_server_entry(str(srv_name), entry))
    elif isinstance(parsed, list):
        for entry in parsed:
            if not isinstance(entry, dict) or not entry.get("name"):
                raise McpConfigError("MCP server list entries must be objects with 'name'.")
            specs.append(_parse_server_entry(str(entry["name"]), entry))
    else:
        raise McpConfigError("MCP registry JSON must be an object or list.")
    return specs
