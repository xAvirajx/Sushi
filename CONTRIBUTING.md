# Contributing to Project Sushi

Thanks for helping build **Project Sushi**! Everything stays lean, local-first, safe by default, and free to run with BYOK keys.

## Prerequisites

- **Windows 11 (Interactive Session 1)** for desktop automation, voice, floating orb, and installer builds.
- **Python 3.12+** managed with [`uv`](https://docs.astral.sh/uv/).
- **Rust (`cargo` / `rustc`)** *only* if you edit `rust/sushi_native/` or `rust/sushi_launcher/`.
- **Inno Setup 6 (`ISCC.exe`)** *(optional)* to compile a single-file LZMA2 `SushiSetup.exe`; otherwise `packaging/windows/build_installer.py` emits the native Rust `sushi_setup.exe` bootstrapper + full portable `.zip`.

## Quick Dev Setup

```powershell
# 1. Fork, clone, and create a feature branch
git checkout -b feat/my-change

# 2. Copy local config template (never commit .env!)
Copy-Item .env.example .env

# 3. Install core + dev tools (pytest, ruff, mypy, maturin)
uv sync --extra dev

# 4. Run Sushi or inspect diagnostics
uv run sushi start
uv run sushi doctor
```

## Building Rust Components (If Touching `rust/`)

If you modify **`rust/sushi_native/`** (Win32 UIA, screen capture, HUD overlay, input guard, pill accessibility):

```powershell
# Rebuild and install _native.pyd into .venv
uv run maturin develop --release --manifest-path rust/sushi_native/Cargo.toml

# Run Rust tests
cargo test --manifest-path rust/sushi_native/Cargo.toml
```

If you modify **`rust/sushi_launcher/`** (native launcher or setup bootstrapper):

```powershell
cargo build --release --manifest-path rust/sushi_launcher/Cargo.toml
cargo test --manifest-path rust/sushi_launcher/Cargo.toml
```

## Running Tests & Checks

Before opening a PR:

```powershell
$env:NO_PROXY = "127.0.0.1,localhost"
uv run ruff check .
uv run mypy src
uv run pytest
```

If you touched the local web UI (`src/sushi/server/static/`), also run:

```powershell
$env:NO_PROXY = "127.0.0.1,localhost"
uv run pytest tests/test_pwa_approvals_e2e.py tests/test_pwa_escalation_card.py tests/test_pwa_hybrid.py tests/test_server.py tests/test_phase8_sidepanel_and_gate.py
```

Keep PRs small and focused — add tests for bug fixes/features and never weaken existing tests to pass.

## Core Invariants to Preserve

1. **Free BYOK default:** Zero mandatory paid cloud dependencies; never silently fall back from local/private LLM mode to cloud.
2. **Lean runtime:** Soft target `<= 1024 MiB` / hard ceiling `1536 MiB`; zero `torch`, `torchaudio`, Electron, or WebView2 in the launcher.
3. **Safety first:** Strictly `shell=False`, fail-closed `SafetyGate` (`120s` Red approvals), canonical path jail, `skills.write_approval=true`, and `memory.write_approval=true`.
4. **Zero-build UI & `STRICT_LOCAL_CSP`:** Vanilla HTML/CSS/ES JS only — no inline `<script>`/`<style>`, no `.style.*` or `style="..."`, no `innerHTML`/`eval`, no external CDNs.
5. **Interactive Session 1 only:** Never run desktop automation as a Session 0 Windows Service.

## Never Commit Secrets or Local State

Double-check `git status` and `git diff` before pushing. Never commit or upload:
- `.env` or `.env.*` (only `.env.example` is tracked)
- `.honeytoken.env`, API keys, tokens, `*.pem`, `*.key`, `*.pfx`, `*.p12`
- `data/USER.md`, `data/sushi.db`, `data/honeytokens.json`, `data/logs/`
- `.audit-sandbox/`, `dist/`, or screenshots containing real personal chats/phone numbers

## Packaging a Release Locally

```powershell
.\packaging\windows\build-exe.ps1
```

Outputs `dist\windows\SushiSetup.exe`, `dist\windows\Sushi-<version>-win64-portable.zip`, and `dist\windows\SHA256SUMS.txt`. `build_installer.py` fails closed if any forbidden secret/DB/log/sandbox file enters `stage\` or the archive.
