# Project Sushi — Stage 13–19 Agent Skills Map

Canonical workspace skills live exclusively in `.agents/skills/<skill-name>/` (with byte-identical `.claude/skills/` mirrors only for the 3 workflow skills asserted by repo harness tests: `harness-ablation-audit`, `headless-batch-loop`, `vertical-slice-build`). Global skills are restricted to `~/.gemini/config/skills/project-skill-loader` plus Marketplace plugins filtered via `.agents/plugins.json` (`chrome-devtools-plugin`, `gemini-api`). Runtime product skills live in `skills/runtime/`.

## Active Workspace Skills (`.agents/skills/`)

| Skill | Primary Role | Stages |
| --- | --- | --- |
| `async-python-patterns` | Asyncio concurrency, cancellation, streaming, backpressure | 13, 15, 16, 18 |
| `browser-automation` | Semantic Playwright UI verification for `/`, `/m`, drawers, controls | 17 |
| `harness-ablation-audit` | Harness budget, MCP config, and lockfile hygiene verification | 13, 18, 19 |
| `headless-batch-loop` | Deterministic headless stage/benchmark execution | 19 |
| `mcp-builder` | MCP server architecture (`stdio` + Streamable HTTP, schemas, errors) | 18 |
| `python-performance-optimization` | RAM ceiling, frame-diff/latency profiling, `p50`/`p95` telemetry | 14, 16, 19 |
| `security-auditor` | Fail-closed `SafetyGate`, `IsPassword` redaction, Credential Manager, Private Mode, bearer auth | 14, 15, 16, 17, 18 |
| `surgical-patch` | Narrowest-layer regression fixes without unrelated refactors | 13 |
| `sushi-ui-system` | Warm Tactile Earthy Industrial tokens, `STRICT_LOCAL_CSP`, Broadwell-U GPU wall | 13, 17 |
| `systematic-debugging` | Root-cause investigation before patching (VAD, Win32, COM, MME mic) | 13, 14, 15, 16 |
| `test-driven-development` | Red-Green-Refactor test-first discipline across Python & Rust | 13, 14, 15, 16, 17, 18, 19 |
| `verification-before-completion` | Observed command verification before claiming pass/complete | 13, 14, 15, 16, 17, 18, 19 |
| `vertical-slice-build` | 1–4 strictly scoped, test-first vertical slices | 14, 15, 16, 17, 18 |

## Stage-by-Stage Assignment (Stages 13–19)

### Stage 13 — Live Runtime Stabilization & Git Hygiene (`gemini-4-hydrogen-high`)
- **Pinned Workspace Skills:** `systematic-debugging`, `surgical-patch`, `async-python-patterns`, `test-driven-development`, `sushi-ui-system`, `harness-ablation-audit`, `verification-before-completion`
- **Plugin Skills Used:** `gemini-live-api-dev` (`gemini-api` plugin)
- **Why:** Fixes live voice `send_realtime_input` VAD bug, 64-bit Win32 `ctypes.wintypes`, `WM_SETCURSOR`/pump, Spotify GSMTC, MME mic sharing, and `.gitattributes` LF lock with root-cause diagnosis and surgical regression tests.

### Stage 14 — Rust Windows UIA Tree, Set-of-Marks & 1:1 Crop-Zoom (`gemini-4-hydrogen-xhigh`)
- **Pinned Workspace Skills:** `vertical-slice-build`, `test-driven-development`, `python-performance-optimization`, `security-auditor`, `systematic-debugging`, `verification-before-completion`
- **Why:** Delivers Rust COM `IUIAutomation` (`uia_tree`), Set-of-Marks compositor, sharp PNG/WebP frame-diff + `zoom_region`, hard `IsPassword` redaction, and 1.0–1.5 GiB RAM profiling in thin verified slices.

### Stage 15 — 4-Mode Executor, Hard Takeover & GUI SafetyGate (`gemini-4-hydrogen-xhigh`)
- **Pinned Workspace Skills:** `vertical-slice-build`, `test-driven-development`, `async-python-patterns`, `security-auditor`, `systematic-debugging`, `verification-before-completion`
- **Why:** Implements `background`/`drive`/`dry_run`/`guide`/`demo` modes, hardened Rust `input_guard` (`WH_MOUSE_LL`/`WH_KEYBOARD_LL`, atomic `ABORT`, queue flush, modifier key-up), and fail-closed GUI irreversibility `SafetyGate`.

### Stage 16 — Two-Brain Multi-Provider Router, `LineParser` Streaming & Self-Correction (`gemini-4-hydrogen-xhigh`)
- **Pinned Workspace Skills:** `vertical-slice-build`, `async-python-patterns`, `python-performance-optimization`, `security-auditor`, `test-driven-development`, `systematic-debugging`, `verification-before-completion`
- **Plugin Skills Used:** `gemini-api-dev`, `gemini-live-api-dev` (`gemini-api` plugin)
- **Why:** Builds async streaming provider adapters with Windows Credential Manager keys, Action DSL + `LineParser` concurrent execution, 600ms parallel Decision Brain with offline fallback, closed-loop self-correction, and speculative partial-transcript voice.

### Stage 17 — Native Win32 Click-Through Guide HUD, UI Mode Controls & Rust Private Mode (`gemini-4-hydrogen-high`)
- **Pinned Workspace Skills:** `sushi-ui-system`, `browser-automation`, `security-auditor`, `vertical-slice-build`, `test-driven-development`, `verification-before-completion`
- **Plugin Skills Used:** `chrome-devtools`, `a11y-debugging` (`chrome-devtools-plugin`)
- **Why:** Enforces `STRICT_LOCAL_CSP` and Broadwell-U GPU rules across Win32 layered/transparent Guide HUD, Presence Pill, Desktop `/`, Mobile `/m`, STOP, Outbound Payload Log drawer, and Rust Private Mode redaction.

### Stage 18 — `sushi mcp` Desktop Control Server (`gemini-4-hydrogen-high`)
- **Pinned Workspace Skills:** `mcp-builder`, `security-auditor`, `async-python-patterns`, `vertical-slice-build`, `test-driven-development`, `harness-ablation-audit`, `verification-before-completion`
- **Why:** Guides `uv run sushi mcp` (`--transport stdio` and bearer-auth `127.0.0.1:8766` HTTP) and routes `sushi_observe`, `sushi_act`, `sushi_guide`, `sushi_tasks`, `sushi_set_mode`, `sushi_stop` through `SafetyGate` and `Private Mode`.

### Stage 19 — `sushi doctor`, `sushi replay` Telemetry & Benchmark Suite (`gemini-4-hydrogen-medium`)
- **Pinned Workspace Skills:** `python-performance-optimization`, `test-driven-development`, `harness-ablation-audit`, `headless-batch-loop`, `verification-before-completion`
- **Why:** Verifies `runs/<run_id>.jsonl` telemetry, `sushi doctor` preflight, `p50`/`p95` `sushi replay` metrics, `scripts/bench_skydive_parity.py`, and final harness/AgentShield checks.
