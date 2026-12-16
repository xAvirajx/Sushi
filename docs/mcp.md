# Project Sushi — `sushi mcp` Desktop Control Server

Project Sushi exposes a local-first **Model Context Protocol (MCP)** server (`sushi-desktop-mcp`) built on the official Python `mcp` SDK (`2.3.0`), supporting both **`stdio`** and **Streamable HTTP** (`http://127.0.0.1:8766/mcp`).

All desktop observations and actions route strictly through Sushi's active `DesktopObserver`, `ExecutionMode`, Stage 17 `Private Mode` + `SUSHI_EXCLUDE_APPS` masking, Stage 15 `SafetyGate` GUI irreversibility classifier, `OutboundPayloadLog`, and Rust `input_guard`.

---

## Quick Start

### 1. Start `stdio` transport (recommended for local IDE/CLI agents)

```powershell
uv run sushi mcp --transport stdio
```

### 2. Start Streamable HTTP transport (`127.0.0.1:8766/mcp`)

```powershell
# Optional: supply your own high-entropy token, or let Sushi auto-generate a 256-bit token
# stored in Windows Credential Manager (service: sushi.mcp_server) or data/runtime/mcp_token.
$env:SUSHI_MCP_TOKEN = "<YOUR_256_BIT_BEARER_TOKEN>"
uv run sushi mcp --transport http --host 127.0.0.1 --port 8766
```

To allow an external MCP client to request `drive` mode (disabled by default for safety):

```powershell
$env:SUSHI_MCP_ALLOW_DRIVE = "true"
uv run sushi mcp --transport http --host 127.0.0.1 --port 8766
```

---

## Client Configurations

> Replace `D:\\Sushi V2` with your local Project Sushi checkout path and `<YOUR_SUSHI_MCP_TOKEN>` with your `SUSHI_MCP_TOKEN` (or the token generated in Windows Credential Manager / `data/runtime/mcp_token`).

### Antigravity (`mcp_config.json`)

**Stdio (recommended):**

```json
{
  "mcpServers": {
    "sushi": {
      "command": "uv",
      "args": ["--directory", "D:\\Sushi V2", "run", "sushi", "mcp", "--transport", "stdio"]
    }
  }
}
```

**Streamable HTTP:**

```json
{
  "mcpServers": {
    "sushi": {
      "serverUrl": "http://127.0.0.1:8766/mcp",
      "headers": {
        "Authorization": "Bearer <YOUR_SUSHI_MCP_TOKEN>"
      }
    }
  }
}
```

---

### Claude Code (`.mcp.json` or CLI)

**CLI (`stdio`):**

```powershell
claude mcp add --transport stdio sushi -- uv --directory "D:\Sushi V2" run sushi mcp --transport stdio
```

**CLI (`http`):**

```powershell
claude mcp add --transport http sushi http://127.0.0.1:8766/mcp --header "Authorization: Bearer <YOUR_SUSHI_MCP_TOKEN>"
```

**Project `.mcp.json`:**

```json
{
  "mcpServers": {
    "sushi-stdio": {
      "command": "uv",
      "args": ["--directory", "D:\\Sushi V2", "run", "sushi", "mcp", "--transport", "stdio"]
    },
    "sushi-http": {
      "type": "http",
      "url": "http://127.0.0.1:8766/mcp",
      "headers": {
        "Authorization": "Bearer <YOUR_SUSHI_MCP_TOKEN>"
      }
    }
  }
}
```

---

### Cursor (`.cursor/mcp.json`)

**Stdio:**

```json
{
  "mcpServers": {
    "sushi": {
      "command": "uv",
      "args": ["--directory", "D:\\Sushi V2", "run", "sushi", "mcp", "--transport", "stdio"]
    }
  }
}
```

**Streamable HTTP:**

```json
{
  "mcpServers": {
    "sushi": {
      "url": "http://127.0.0.1:8766/mcp",
      "headers": {
        "Authorization": "Bearer <YOUR_SUSHI_MCP_TOKEN>"
      }
    }
  }
}
```

---

### Codex (`~/.codex/config.toml`)

**Stdio:**

```toml
[mcp_servers.sushi]
command = "uv"
args = ["--directory", "D:\\Sushi V2", "run", "sushi", "mcp", "--transport", "stdio"]
```

**Streamable HTTP:**

```toml
[mcp_servers.sushi]
url = "http://127.0.0.1:8766/mcp"
bearer_token_env_var = "SUSHI_MCP_TOKEN"
```

*(Set `SUSHI_MCP_TOKEN` in your shell environment before starting Codex.)*

---

## Exposed Tools & Resources

| Name | Kind | Description |
| --- | --- | --- |
| `sushi_observe` | Tool | Returns active window metadata, optional masked/SoM PNG image, numbered UIA controls (`IsPassword` redacted), and Private Mode state. Supports `window_title` and `zoom_bbox=(x, y, w, h)`. |
| `sushi_act` | Tool | Parses Action DSL lines via `LineParser`, runs `DecisionBrain` + `SafetyGate` checks, executes in active/allowed mode (`background`, `dry_run`, `drive`, `guide`, `demo`), and returns per-step results or `PENDING_CONFIRMATION`. |
| `sushi_guide` | Tool | Renders click-through Guide HUD bounding boxes, pointer arrows, and labels on the Windows desktop via `GuideHud`. |
| `sushi_tasks` | Tool | Lists active and recent desktop tasks, step outcomes, verification verdicts, and pending Red confirmations. |
| `sushi_set_mode` | Tool | Switches execution mode (`background`, `guide`, `dry_run`, `drive`) and optionally locks/unlocks Single-App `Private Mode` (`private_app`). |
| `sushi_stop` | Tool | Emergency STOP: triggers Rust atomic `ABORT`, flushes queued commands, releases modifier keys, and clears Guide HUD overlays. |
| `sushi://status` | Resource | Live JSON health, active mode, `allow_drive` policy, RAM RSS, Private Mode state, and pending confirmation count. |
| `sushi://outbound-log` | Resource | Recent outbound visual/model audit entries from `OutboundPayloadLog`. |

---

## Security Guidelines

1. **Loopback-Only by Default:** `uv run sushi mcp --transport http` binds strictly to `127.0.0.1:8766` and refuses non-loopback addresses (`0.0.0.0`, LAN IPs) unless `--allow-non-loopback` is explicitly passed alongside a security warning. Never expose HTTP transport to an untrusted network without a TLS-terminating tunnel.
2. **Mandatory Bearer Token Authentication:** Every HTTP request to `/mcp` requires `Authorization: Bearer <token>`, verified in constant time (`hmac.compare_digest` over SHA-256 digests). Missing or invalid tokens return `401 Unauthorized`.
3. **DNS Rebinding & Browser CSRF Defense:** HTTP requests are validated for loopback `Host` (`421 Misdirected Request` on mismatch) and loopback `Origin` (`403 Forbidden` on untrusted or `null` origins).
4. **No Silent `drive` Escalation:** `SUSHI_MCP_ALLOW_DRIVE` defaults to `false`. External MCP clients cannot escalate into `drive` mode unless Sushi is already in `drive` mode or `SUSHI_MCP_ALLOW_DRIVE=true` is explicitly configured by the local operator.
5. **Fail-Closed `SafetyGate` & `Private Mode`:** Irreversible GUI actions (payments, deletes, credentials, security prompts, external sends) return `PENDING_CONFIRMATION` instead of executing silently. Password fields (`IsPassword=True`), `SUSHI_EXCLUDE_APPS` (e.g., KeePass, Bitwarden, 1Password), and Single-App `Private Mode` windows are masked in Rust before leaving the process.
6. **Hardware Emergency Stop:** Double-`Esc` on the keyboard or calling `sushi_stop` immediately aborts active execution, flushes pending queues, and releases any held modifier keys.
