---
paths:
  - "src/sushi/core/**"
  - "src/sushi/server/**"
  - "src/sushi/channels/**"
---

# Core LLM Router, Memory & PWA Server Rules

- **Verified Late-2026 Free LLM Stack (Default):** Google AI Studio (`gemini-3.8-flash`, `gemini-2.5-pro`) -> Groq (`openai/gpt-oss-120b`, `qwen/qwen3.8-27b`, `whisper-large-v3`) -> OpenRouter `:free` -> NVIDIA NIM -> Cloudflare Workers AI.
- **Opt-In Phase 4 Backends (Explicit User Selection Only):** Users may opt in via Settings -> **Your AI** to API-key providers (stored via `CredentialKeyringStore`), ChatGPT/OAuth sign-in (token in OS keyring only, never SQLite/logs), local OpenAI-compatible LLM endpoints (Ollama `127.0.0.1:11434/v1`, LM Studio `127.0.0.1:1234/v1`), or a custom HTTPS/loopback server. **Hard Privacy Lock:** Never silently fall back from local/private mode to any cloud provider without explicit user approval.
- **Banned Endpoints (Hard Reject at Startup & Runtime):** `github_models`, `llama-3.3-70b-versatile`, `gemini-2.0-flash`, `cerebras`, `mistral_free`.
- **3-Tier Memory (`src/sushi/core/memory.py`):** SQLite WAL + FTS5 (`cache_size=-8000`, `mmap_size=0`, `<= 25 MB` RAM) + Tier-3 Markdown (`config/SOUL.md`, `data/USER.md`). Keep `memory.write_approval=True` locked (Red-tier Action Card required for Tier-3 Markdown mutations).
- **PWA & WebSocket Concurrency (`src/sushi/server/`):** Check auth + `Content-Length` on `Request` before calling `await request.form()` (`UploadFile`); validate WS `Origin` before `accept()`; dispatch `/ws` `user_message` turns as background `asyncio.Task`s with per-socket `asyncio.Lock` around `send_json()` so `SafetyGate` Red approvals do not deadlock the receive loop. Guard LLM/SSE `"delta": null` with `isinstance(..., dict)`.
