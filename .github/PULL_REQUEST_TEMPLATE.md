## Summary

<!-- Briefly describe what changed and why. -->

## Related Issue

<!-- Link any related issue, e.g. Closes #123 -->

## Component(s)

- [ ] Python Backend / MCP (`src/sushi/`)
- [ ] Rust Native UI Automation (`rust/sushi_native/`, `rust/sushi_launcher/`)
- [ ] Voice (`faster-whisper` / `piper-tts` / live session)
- [ ] Desktop Orb / Workbench UI (`src/sushi/presence/`, `src/sushi/server/static/`)
- [ ] Mobile / Tailscale / Cloudflare Relay (`relay/`, `mobile_routes.py`)
- [ ] Packaging / Installer / Docs

## Verification

- [ ] `NO_PROXY=127.0.0.1,localhost uv run pytest` (and `ruff check .` / `mypy src` if Python changed)
- [ ] `cargo test` for modified crates under `rust/` (`sushi_launcher` and/or `sushi_native`)
- [ ] `npx vitest run` (in `relay/`) if the Cloudflare Worker relay changed
- [ ] UI / `STRICT_LOCAL_CSP` checks if `src/sushi/server/static/` changed

## Local-First & Safety Checklist

- [ ] No hardcoded API keys, tokens, `.env` values, telemetry, or personal data
- [ ] Preserves Win32 automation safety boundaries (`shell=False`, fail-closed `SafetyGate`, path jailing, Interactive Session 1)
- [ ] No silent fallback from local/private LLM mode to cloud APIs
- [ ] Updated docs / ADRs / `CHANGELOG.md` if behavior or configuration changed
