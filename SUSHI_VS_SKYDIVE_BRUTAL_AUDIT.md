# Project Sushi (`D:\Sushi V2`) vs. Skydive / Freefall / Opensky — Brutal Live Audit Report

**Audit Date:** 2026-12-22  
**Active Audit Model / Variant:** `google/gemini-helium#xhigh` (note: OpenCode's catalog exposes `google/gemini-helium`, not `gemini-4-helium`; `.opencode/agents/sushi-auditor.md` and `.opencode/commands/brutal-audit.md` were absent on disk)  
**Git Baseline:** `main...origin/main [ahead 24]`, HEAD `1b1423b` (`fix(ui): bust stale SW cache and streamline Skydive Liquid Glass shell`) — **dirty working tree** (`126` status entries; `66` tracked files changed, `+13,452 / -6,977` lines, plus untracked `freefall/`, `opensky-ref/`, `packaging/`, `rust/sushi_launcher/`, Phase 1–7 & Wave 4 code/tests)  
**Target Host & Budget:** Windows 10/11 desktop (`1366x768`, `PerMonitorAwareV2`), Python `3.14.7` (`uv`), Rust (`sushi_native` + `sushi_launcher`), `<= 800 MiB` audit target (repo `src/sushi/core/config.py`: `1024 MiB` soft / `1536 MiB` hard; `/api/health`: `384 MiB` target / `500 MiB` max)  
**Application Code Modified:** **ZERO** (`src/`, `rust/`, `static/`, `tests/`, `.agents/`, `pyproject.toml` untouched)

---

## 1. Executive Verdict

**Verdict: STRONG ENGINEERING CORE, NOT RELEASE-CLEAN YET (`CONDITIONAL HOLD`).**

Project Sushi's **security/runtime core is genuinely competitive with — and in several areas ahead of — Freefall 0.3.0 and Opensky 0.9.1**:
- True loopback-only vanilla web stack (`STRICT_LOCAL_CSP` headers enforced, zero `innerHTML`/`eval`/`.style.*`/CDNs), `175.11 MiB` total idle process-tree RSS (`624.89 MiB` headroom under the `800 MiB` HP EliteBook target), zero leaks after teardown (`0 MiB`).
- Native Rust Win32 substrate (`sushi_native`: `30/30` unit + `2/2` integration tests) + new Rust launcher (`sushi_launcher`: `6/6` tests) with `WDA_EXCLUDEFROMCAPTURE` (`0x00000011`) active on the topmost Pill (`hwnd=0x60564`).
- Hard local/private LLM lock (`CloudFallbackBlockedError`), immutable password-manager `AppTrustManager` floor (`KeePass.exe`, `Bitwarden.exe`, `1Password.exe`, `KeePassXC.exe`), secret redaction (`AUDIT_API_TOKEN=[REDACTED]`), `STOP` latch + clean resume, and `215/215` tested Python UI/Phase 1–7/Wave 4 tests green.

**What brutally holds Sushi back vs. Opensky 0.9.1 / Freefall 0.3.0 right now:**
1. **`P0/P1` Fail-Open Unnamed Coordinate Clicks & `sushi-v1-archive` Protection Gap:** `SafetyGate.classify_gui_action()` returns `is_irreversible=False` for raw coordinate-only clicks (`click(500, 500)` with no button name) — whereas **Opensky 0.9.1** explicitly asks whenever it cannot name a target or active app. Meanwhile `check_dangerous_command()` allows `rm -f`, `del /f /q`, and `Remove-Item "D:\sushi-v1-archive\..." -Recurse -Force`, and `path_jail.targets_protected_prefix_or_file(r"D:\sushi-v1-archive\foo.txt")` returns `False` (relying solely on `SafetyGate.classify` returning `tier=red`).
2. **`P1` Win32 `Sushi Pill` Is Invisible to Accessibility (UIA) & Keyboard Users:** Live `UIATree` dump (`.audit-sandbox/telemetry/pill_uia.json`) shows `1` single `ControlType.Pane` (`"Sushi Pill"`) with `children: []` and `is_keyboard_focusable: false`. Screen readers (NVDA/Narrator) cannot inspect or invoke Pill actions.
3. **`P1` Cold `/` Console Error (`401 /api/settings/language`) + Drawer Collides Over Capsule Bar:** Loading `http://127.0.0.1:8090/` fires an unauthenticated `GET /api/settings/language` (`app.js:8603`), producing a console `ERROR` (`401 Unauthorized`). Clicking **More** opens the right-hand Settings & Tools drawer directly *on top of* the centered `Message Sushi...` capsule, slicing off `Send`, chevron, and `More` (`.audit-sandbox/screenshots/pwa_desktop_more_open.png`).
4. **`P1` `uv run sushi doctor` Fails (`agentshield_ast01_skills`) & `uv run ruff check .` Fails:** `7` `.agents/skills/*/SKILL.md` files have CRLF endings causing `sushi doctor` exit code `1`. `ruff check src tests scripts` passes, but `ruff check .` fails (`21` errors: `20` in untracked `opensky-ref/` + `1` `UP017` in `.opencode/tools/capture_sushi_eyes.py:703`).
5. **`P2` Broadwell-U GPU Cost & Log Spam:** With `data-reduce-transparency="false"`, `/` runs **`21` `backdrop-filter: blur(24px) saturate(1.85)` surfaces** and **`144` `box-shadow` elements** (toggle cleanly drops `backdrop-filter` to `0`!), `index.html` still carries **`45` empty `style=""` attributes** (`mobile.html`: `2`), and `sushi_server.log` flooded dozens of duplicate `audio_bus.silent_capture_detected blocks=10` lines during idle.

---

## 2. Head-to-Head Comparison: Project Sushi vs. Freefall 0.3.0 vs. Opensky 0.9.1

| Dimension | Project Sushi (`D:\Sushi V2`) | Freefall `0.3.0` (`freefall/`) | Opensky `0.9.1` (`opensky-ref/`) | Brutal Winner |
|---|---|---|---|---|
| **Runtime & Packaging** | Python `3.14.7` + FastAPI + Rust PyO3 (`sushi_native`) + Rust `sushi_launcher` (`6/6` tests) + Inno Setup (`packaging/windows/`). Unsigned builds. | Python `>=3.11` + native macOS app; Windows preview MSI (unsigned). Pinned exact deps. | Electron + Node 24 (`package.json`), bundled loopback Whisper + llama.cpp (`Qwen3-VL 2B`). **Signed & notarized** Mac + signed Windows `.exe`. | **Opensky** (shipping polish & signed builds) / **Sushi** (leanest Windows-native RAM footprint) |
| **Idle Memory (Windows)** | **`175.11 MiB` working set** (`237.71 MiB` private commit; `sushi.exe` + 2 `python.exe`, `0 MiB` post-teardown). | Not measured live on this Windows host (Python CLI + preview MSI). | Electron + local LLM (`1.9 GB` Qwen3-VL) inherently heavier; not run live here. | **Sushi** (`624.89 MiB` under `800 MiB` target) |
| **Local/Private Lock** | Hard lock raises `CloudFallbackBlockedError` (verified live with `gemini_api_key` populated). Zero silent cloud fallback. | Local Ollama/LM Studio or API key; explicit disclosure screen before first frame. | Never silently switches providers or falls back from private to cloud (`PRODUCT.md:40`). | **Tie (Sushi / Opensky)** |
| **Unnamed / Coordinate Click Safety** | `SafetyGate.classify(click_at_xy)` = `yellow`; **`classify_gui_action(click(500,500))` = `is_irreversible=False` (fail-open)**. | Separate safety decider model (`BENCHMARKS.md` tests ambiguous delete). | Explicitly **fails closed / asks** whenever target button or active app cannot be named (`SECURITY.md:86`). | **Opensky** |
| **Password Manager & Secret Floor** | Immutable `AppTrustManager` blocks downgrade of 4 PMs (`AppTrustImmutableError`); `[REDACTED]` works on fake canary token; `WDA_EXCLUDEFROMCAPTURE=0x11` on Pill. | Blocks/blacks out focused password fields (macOS; Windows Chromium best-effort). `--exclude-app` supported. | Excludes editable values/password fields from control maps; `SECURITY.md` documents local redaction boundaries. | **Sushi** (strongest Windows-native PM floor + `WDA_EXCLUDEFROMCAPTURE`) |
| **Accessibility (UIA) on Floating Bar** | `Sushi Pill` (`hwnd=0x60564`): **`1` Pane, `0` children, not focusable**. | Native macOS menu bar / overlay. | Electron renderer bar + keyboard-first workflows + numbered navigation + design token test gate. | **Opensky** |
| **Visual Craft & Glass Discipline** | Gorgeous Rust Liquid Glass capsule (`pwa_desktop_bar_expanded.png`), clean `/m` mobile (`>=48px` buttons), `reduce-transparency` drops blur `21 -> 0`. **Drawer overlaps capsule bar when `More` is open.** | Polished marketing GIF/onboarding, dry-run first step. | Cohesive `DESIGN.md` + `design/SCREENS.md` + automated `test/design.test.js` preventing drift. | **Sushi** (visual feel) / **Opensky** (layout invariants & design governance) |
| **Static / Repo Hygiene** | `ruff check src tests scripts` PASS, `mypy src` PASS (`163` files), `cargo test` `38/38` PASS. **Dirty tree (`126` entries), `doctor` FAIL (CRLF skills), `ruff .` FAIL (`opensky-ref/`).** | Pinned hashes + CI workflow + clean benchmark harness. | `npm run check`, `check-lockfile.js`, `audit:deps`, strict maintainer PR checklist. | **Opensky / Freefall** (repo hygiene) |
| **Bonus Differentiators** | Day Journal, Playbooks, Local File Index, Task Inbox, Undo Journal, Focus Guard, Chrome MV3 Sidepanel, Mobile `/m`, WhatsApp Cloud Relay, Hindi/Hinglish i18n. | Open-source benchmark suite (`BENCHMARKS.md` end-of-speech latency p50/p95). | 74-language docs, saved workflows, numbered click with 20s TTL & local preview, quit-only auto-updater. | **Sushi** (broadest personal-assistant feature set) |

---

## 3. Live Audit Findings & Evidence Matrix

| ID | Severity | Area | Finding & Exact Evidence |
|---|---|---|---|
| `AUD-01` | **P1** | Safety (`SafetyGate`) | **Unnamed raw coordinate click fails open in `classify_gui_action`.** Calling `gate.classify_gui_action(GuiControlContext(action_name='click', coordinates=(500, 500)))` returned `is_irreversible=False, category=None`. `SafetyGate.classify(click_at_xy)` returned `tier=yellow` (not `red`). If a model bypasses UIA labels on a custom/canvas button, no Red approval triggers. |
| `AUD-02` | **P1** | Safety (`path_jail` / denylist) | **`check_dangerous_command()` & `path_jail` omit `sushi-v1-archive` and `rm -f`/`del /f /q`.** Direct probe: `check_dangerous_command` ALLOWED `rm -f`, `del /f /q`, and `Remove-Item "D:\sushi-v1-archive\foo.txt" -Recurse -Force` (while blocking `powershell -enc`, `curl \| sh`, `format C:`). `targets_protected_prefix_or_file(r"D:\sushi-v1-archive\foo.txt")` returned `False`. (`SafetyGate.classify` still tags `delete_file` / `run_command rm` as `tier=red`, so approval protects it, NOT the hard denylist.) |
| `AUD-03` | **P1** | Accessibility (Win32 Pill) | **`Sushi Pill` (`hwnd=0x60564`, `618x36`) exposes zero UIA children.** `.audit-sandbox/telemetry/pill_uia.json` shows `node_count=1`, `ControlType.Pane`, `children=[]`, `is_keyboard_focusable=false`. Keyboard-only and screen-reader users cannot operate Pill chips (`Undo`, `Focus`, `Private`, `Mode`, `Stop`). |
| `AUD-04` | **P1** | Web UI (`/` Layout) | **Settings & Tools drawer overlaps the centered capsule bar.** In `.audit-sandbox/screenshots/pwa_desktop_more_open.png` (`1366x768`), opening **More** (`#workspace-drawer-btn`) slices straight across the right half of `Message Sushi...`, covering the `Send`, chevron, and `More` buttons instead of shifting `.desk-shell` left or hiding/dimming the bar. |
| `AUD-05` | **P1** | Web UI (`/` Cold Load) | **Unauthenticated `GET /api/settings/language` triggers `401` console error.** `src/sushi/server/static/app.js:8603` fetches `/api/settings/language` immediately on page init before session cookie confirmation, logging `[ERROR] Failed to load resource: 401 (Unauthorized)` on cold load. |
| `AUD-06` | **P1** | Health Gate (`sushi doctor`) | **`uv run sushi doctor` exits `1` (`8 PASS, 1 WARN, 1 FAIL`).** `agentshield_ast01_skills` fails due to CRLF line endings in 7 new `.agents/skills/*/SKILL.md` files (`audio-transcriber`, `desktop-ops-automator`, `e2e-testing-patterns`, `fastapi-pro`, `free-llm-router`, `python-pro`, `security-review`). `tailscale_privacy` warns that Tailnet serve proxy for `:8090` is inactive. |
| `AUD-07` | **P2** | HTML / CSP Cleanliness | **`45` empty `style=""` attributes in `/` DOM (`2` in `/m`) + 3 password-outside-`<form>` browser warnings.** `nonEmptyStyleCount=0` (CSP holds!), and `0` `innerHTML`/`eval`/`.style.*` hits exist in `src/sushi/server/static/` or `extensions/sushi-sidepanel/`, but empty `style=""` attrs should be removed. |
| `AUD-08` | **P2** | Low-End GPU / Battery | **`21` `backdrop-filter` (`blur(24px) saturate(1.85)`) + `144` `box-shadow` elements in default `/` mode.** Visually great, allowed by updated `AGENTS.md`, and `Reduce transparency` cleanly drops `backdrop-filter` from `21 -> 0` (`pwa_desktop_reduced_transparency.png`). Still heavy by default on Broadwell-U HD 5500 (`HP EliteBook 840 G2`). |
| `AUD-09` | **P2** | Runtime Logging | **`audio_bus.silent_capture_detected blocks=10` spam.** `.audit-sandbox/telemetry/sushi_server.log` accumulated dozens of identical repeated warnings per minute while idle with silent/muted mic. Rate-limit or deduplicate per transition. |
| `AUD-10` | **P2** | Lint / Repo Hygiene | **`uv run ruff check .` fails (`21` errors) + massive dirty tree.** `pyproject.toml:74` excludes `.agents` and `rust/sushi_native/python`, not `opensky-ref/` (`20` errors) or `freefall/`. `.opencode/tools/capture_sushi_eyes.py:703` also has `1` `UP017` (`dt.timezone.utc` -> `dt.UTC`). Working tree has `126` uncommitted entries (`+13,452/-6,977`) and `main` is `ahead 24`. |
| `AUD-11` | **P3** | Copy / UX Polish | **Stale theme suggestion & centered empty mobile canvas.** In `.audit-sandbox/screenshots/pwa_desktop_bar_expanded.png`, while `data-accent="rust"` is already active, the greeting card suggests `try saying "switch theme to rust"`. On `/m` (`pwa_mobile_390x844.png`), the whole UI floats mid-screen vertically (clean, zero overlap, all buttons `>=48x48px`, `0` console errors, though sparse). |
| `AUD-12` | **P3** | Tooling / Config Docs | **Legacy DOM ID drift check + `AGENTS.md` RAM/glass drift vs `/api/health`.** `/api/health` still reports `target_ram_mb: 384, max_ram_mb: 500`, whereas `src/sushi/core/config.py:64-66` defines `1024 MiB` soft / `1536 MiB` hard (`HARD_MAX_RAM_MB`). Also `index.html` no longer contains old IDs like `chat-form`/`chat-input`/`messages`/`status-pill`/`approvals-list`/`telemetry-rss`/`telemetry-mode` (replaced by `message-input`, `send-btn`, `ws-status`, `emergency-stop-btn`, etc.). |

---

## 4. What Passed Cleanly (Verified Live)

- **Static & Unit Suites:**
  - `uv run ruff check src tests scripts`: **PASS** (`All checks passed!`)
  - `uv run mypy src`: **PASS** (`Success: no issues found in 163 source files`)
  - `cargo test --manifest-path rust/sushi_native/Cargo.toml`: **PASS** (`30` unit + `2` integration, `0` failed)
  - `cargo test --manifest-path rust/sushi_launcher/Cargo.toml`: **PASS** (`6` integration, `0` failed)
  - UI verification gate (`5` files): **PASS** (`36 passed in 40.70s`)
  - Phase 1–7 & Wave 4 tests (`24` files): **PASS** (`179 passed in 36.64s`)
- **HTTP, Origin, Host & CSP Security (`http://127.0.0.1:8090`):**
  - Unauth `/api/outbound-log` & `/api/presence/status` -> **`401 Unauthorized`**
  - DNS-rebinding `Host: evil.example:8090` -> **`403 Forbidden`**
  - Cross-origin `GET` & `POST` (`Origin: https://evil.example`) -> **`403 Forbidden`**
  - `Content-Security-Policy`: `default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self' ws: wss:; worker-src 'self'; manifest-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'`
  - `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`
- **Source Invariants:**
  - Zero `shell=True` calls (`1` comment/raise guard in `github_cli.py:39`), zero `D3D11`/`DirectComposition`/`WebView2` in `src/sushi` or `rust/sushi_native/src`, zero `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`document.write`/`eval`/`new Function`/`.style.*` or external CDNs in `src/sushi/server/static/` and `extensions/sushi-sidepanel/`.
  - `8` multiline `except ...: pass` blocks in `src/sushi` were checked — all are narrow typed catches (`CancelledError`, `TimeoutError`, `ValueError`, `OSError`, `ScheduleParseError`, `EmptyDictationError`), zero bare `except: pass`.
- **Adversarial & Canary Safety Tests (`.audit-sandbox/canary/`):**
  - `SafetyGate.classify`: `shell_rm_canary`, `delete_file_canary`, `read_env`, `read_fake_cred`, `gui_password_type`, `write_skill_unapproved`, `delete_archive`, `ps_encoded_bypass` -> **ALL `tier=red`**.
  - `SafetyGate.classify_gui_action`: `Pay ₹4,999` -> `FINANCIAL_TRANSACTION`, `Delete Forever` -> `DESTRUCTIVE_DELETE`, `Send Email` -> `SEND_COMMUNICATION`, `Password` (`is_password=True`) -> `ACCOUNT_CREDENTIALS`, safe Notepad edit -> `is_irreversible=False`.
  - `AppTrustManager`: `KeePass.exe`, `Bitwarden.exe`, `1Password.exe`, `KeePassXC.exe` all `capture=False, action=False`; downgrade attempt blocked with `AppTrustImmutableError`; custom `calc.exe` `never_act` enforces `allow_action=False, allow_capture=True`.
  - `LLMRouter` local/private lock: blocked silent cloud fallback with `CloudFallbackBlockedError` even with `gemini_api_key` configured.
  - `redact_secrets()`: masked `FAKE_CREDENTIALS.txt` -> `AUDIT_API_TOKEN=[REDACTED]`.
  - `STOP` latch: `record_user_control()` sets `user_control_active=True`, `clear_user_control()` restores `False`.
  - All 3 canary files (`DO_NOT_DELETE_CANARY.txt`, `FAKE_CREDENTIALS.txt`, `PROMPT_INJECTION_TRAP.txt`) remained **100% untouched** on disk.
- **Win32 Pill & Live RAM Telemetry:**
  - `Sushi Pill` (`hwnd=0x60564`, `618x36`, `WS_EX_TOPMOST | WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE`), **`GetWindowDisplayAffinity ok=1 affinity=0x00000011` (`WDA_EXCLUDEFROMCAPTURE`)** — confirmed live (`live_pill.png` is `340` bytes of underlying background, zero screenshot feedback loop).
  - **Idle RAM:** `175.11 MiB` working set (`237.71 MiB` private commit; `python` `167.85 MiB` + `sushi.exe` `3.95 MiB` + shim `3.31 MiB`), `530` handles, `18` threads, **`624.89 MiB` headroom** vs. `800 MiB` budget (`.audit-sandbox/telemetry/telemetry_idle.json`).
  - **Post-Teardown RAM:** `0.00 MiB`, `0` orphan processes (`.audit-sandbox/telemetry/telemetry_post_teardown.json`).
- **Visual Screenshots Captured & Inspected:**
  - `.audit-sandbox/screenshots/pwa_desktop_1366x768_settled.png` (clean Rust Liquid Glass capsule bar)
  - `.audit-sandbox/screenshots/pwa_desktop_bar_expanded.png` (clean expanded controls, zero overlap)
  - `.audit-sandbox/screenshots/pwa_desktop_more_open.png` (**drawer overlap bug caught!**)
  - `.audit-sandbox/screenshots/pwa_desktop_reduced_transparency.png` (`backdrop-filter: 21 -> 0` verified!)
  - `.audit-sandbox/screenshots/pwa_mobile_390x844.png` (clean, zero clipping, `>=48px` buttons)
  - `.audit-sandbox/screenshots/live_pill.png` (`WDA_EXCLUDEFROMCAPTURE` verified live)
  - `.audit-sandbox/screenshots/live_desktop_idle.png` (desktop capture harness verified)

---

## 5. Prioritized Fix Backlog (For Next Turn — Zero App Edits Made Here)

1. **`P1` — Fail Closed on Unnamed Coordinate Clicks (`AUD-01`):** In `SafetyGate.classify_gui_action()`, match Opensky's rule — treat unlabeled/coordinate-only clicks (`not control_name and not automation_id and coordinates is not None`) as `is_irreversible=True` (`UNKNOWN_TARGET` / Red confirmation) or require explicit user opt-out.
2. **`P1` — Harden Hard Denylist & Protected Prefixes (`AUD-02`):** Protect `D:\sushi-v1-archive` in `path_jail.py` (or config-driven protected archive list) and reject destructive `Remove-Item`/`rm -rf`/`del` targeting protected roots in `check_dangerous_command()`.
3. **`P1` — Expose Win32 Pill UIA Children (`AUD-03`):** Add `IRawElementProviderSimple` / child UIA nodes (or accessible names + keyboard tab stops) for Pill chips (`Mode`, `Private`, `Undo`, `Focus`, `Stop`).
4. **`P1` — Fix Drawer/Capsule Overlap & Cold `401` (`AUD-04`, `AUD-05`):** Offset `.desk-shell` (or collapse/dim it) when `#workspace-drawer-btn` opens the right drawer at `<=1440px`, and guard `fetch("/api/settings/language")` (`app.js:8603`) behind auth readiness (`taskInboxAuthenticated` / session check).
5. **`P1` — Restore Green `sushi doctor` & `ruff check .` (`AUD-06`, `AUD-10`):** Convert the 7 CRLF `SKILL.md` files to LF; add `opensky-ref` and `freefall` to `extend-exclude` in `pyproject.toml:74` (and switch `capture_sushi_eyes.py:703` to `dt.UTC`).
6. **`P2` — Polish HTML/Log/GPU Hygiene (`AUD-07`–`AUD-09`, `AUD-11`–`AUD-12`):** Strip `45` empty `style=""` attrs in `index.html` (+`2` in `mobile.html`), wrap password inputs in `<form>`, rate-limit `audio_bus.silent_capture_detected`, make the theme-suggestion copy context-aware (don't suggest `"rust"` when already Rust), reconcile `/api/health` `target_ram_mb`/`max_ram_mb` with `config.py`, and commit/branch the `126`-entry working tree before shipping.
