# ADR 011: General MCP Hub, Native ₹0 Personal Cron, Urgent Call Cascade, Self-Learning & Privacy Router Guard

- **Status:** Accepted (Phase 7 Architectural Lock-In; extends ADR 003, ADR 004, ADR 006, ADR 007, & ADR 010; numbered `011` because `010` is occupied by Phase 6)
- **Date:** 2026-12-03
- **Context:** Phases 0–6 delivered the portable core (`<= 384 MB` steady-state RSS, `500 MB` hard watchdog cap, `< 50 ms` fast-path bypass, zero `torch`), free LLM router, WAL+FTS5 memory, Installable Sushi PWA, Cloudflare 24/7 hybrid relay, Windows Session 1 Local Body, 4-stage Cross-Model Verification v2, headless batch pipeline, Tier 3 Cloud Vision, and Night Watch. Phase 7 transforms Sushi into a daily personal Jarvis brain with an extensible MCP client hub + `sushi-os-mcp` server, personal connectors (Gmail, Google Calendar, GitHub, Canva), native ₹0 personal cron & local trigger engine, a 3-tier `+91`-compliant urgent calling cascade, approval-gated procedural self-learning (`SKILL.md`) + 3-layer progressive memory, a pre-dispatch Privacy/PII Router Guard, and curated runtime analyst/Fabric skills—without adding paid cloud subscriptions, Docker Desktop, or background RAM bloat.

---

## Decision

### 1. General MCP Client Hub, Token Economics & Personal Connectors (`src/sushi/mcp/`, `src/sushi/connectors/`)
1. **Lazy `McpHub` & Deferred Tool Discovery (`hub.py`, `registry.py`):**
   - External stdio/HTTP MCP servers NEVER spawn eagerly at `sushi start` (`0.00 MB` idle RSS delta). `McpHub` spawns a configured server lazily on first tool call and reaps idle transports after `SUSHI_BRIDGE_IDLE_TTL_S` (`60s`), using `shell=False`, `scrub_child_env()`, and recursive `kill_proc_tree()`.
   - To eliminate eager schema token bloat (e.g., ~149K tokens across 15 eager MCP servers), `McpHub` + `registry.py` enforce **front-loaded keyword/BM25 deferred tool discovery** (`discover_mcp_tools(query, top_k=5)`), injecting only top-K matching schemas into the LLM turn, defaulting external servers to read-only (`SafetyTier.GREEN`) unless explicitly promoted via `SafetyGate`.
   - Every external MCP tool response passes through `wrap_untrusted_block()` (`<untrusted_evidence nonce="...">`) before entering LLM or critic prompts.
2. **`sushi-os-mcp` (`FastMCP`) Server (`src/sushi/mcp/os_mcp_server.py`):**
   - Exposes `os_primitives.py` + `SafetyGate` via a thin `FastMCP` stdio entrypoint (`uv run sushi mcp-os`, `0 MB` idle RSS until invoked by an external MCP host), duplicating zero OS execution logic.
3. **Personal App Connectors (`src/sushi/connectors/`):**
   - **Gmail & Google Calendar (`gmail.py`, `calendar.py`, `google_oauth.py`):** Lightweight `httpx` REST adapters authenticated via Google OAuth2 Desktop PKCE. Refresh tokens are stored in **Windows Credential Manager (DPAPI)** via `keyring` (or DPAPI-encrypted fallback) rather than plaintext disk JSON. Gmail is strictly **draft-only** by default (`SafetyTier.YELLOW`); sending external email or permanently deleting messages requires `SafetyTier.RED` (`120s` fail-closed PWA approval).
   - **GitHub (`github_cli.py`):** Uses the `gh` CLI (`shell=False`, `scrub_child_env()` allowing `GH_TOKEN`/OS keyring only) defaulting to read-only queries and PR/issue drafts (`SafetyTier.YELLOW`/`RED` for mutations).
   - **Canva (`canva.py`):** Lazy HTTP/OAuth MCP adapter (`CANVA_MCP_URL` / token); completely disabled (`0 MB` RAM) when unconfigured.

### 2. Native ₹0 Personal Agentic Cron & Local Trigger Engine (`src/sushi/scheduler/`)
1. **SQLite-Backed Cron Registry (`personal_cron.py`, `morning_brief.py`):**
   - Strictly separate from Phase 5's `prompts/hygiene/` dev-repo PR cadence.
   - Persists personal schedules (`cron_jobs`) in SQLite (`8:30 AM` Daily Morning Brief, custom natural-language schedules compiled to cron/interval specs, weekly/monthly **TELOS Drift Audit** comparing recent actions against `SOUL.md`/`USER.md`).
   - **Sleep/Reboot Catch-Up Policy:** Skips missed intermediate runs by default on wake/reboot, **except** jobs with `catch_up_missed=True` (such as the `8:30 AM` Morning Brief), which fire once if missed within a `4-hour` catch-up window and then advance to the next scheduled slot.
2. **Deterministic Local Trigger Engine & Optional `npx n8n` Bridge:**
   - Pure-Python `asyncio` poller inside `lifespan()` (inactive when connectors are unconfigured, `0 MB` idle overhead) runs deterministic `1–5 min` Gmail/Calendar checks: header/sender spam quarantine & newsletter whitelisting, draft-only reply preparation, and an optional **7-minute reply buffer** staged in SQLite `trigger_rules` / queue before surfacing the draft or prompting for send approval.
   - Exposes `POST /api/webhooks/local-trigger` (loopback-bound `127.0.0.1` + constant-time HMAC/shared secret `SUSHI_LOCAL_TRIGGER_SECRET`) so an optional local `npx n8n` instance can trigger Sushi workflows when the laptop is awake.

### 3. 3-Tier Urgent Phone Calling Cascade (`+91` TRAI/Twilio Compliant, `src/sushi/channels/urgent_alerts.py`)
1. **Tier 1A + Tier 1B (Forever-Free Primary):**
   - `ntfy` Priority 5 DND override (Tier 1A) and ₹0 **CallMeBot Telegram Voice Call** (`CALLMEBOT_TELEGRAM_USER`, Tier 1B) fire in parallel. CallMeBot TTS messages are sanitized, secret-redacted via `redact_secrets()`, capped at `256` characters, URL-encoded safely, and scrubbed from logs/error strings (`?user=` / `?text=` never leaked).
2. **Tier 2 (Opt-In Twilio Programmable Voice + 60s Escalation):**
   - Strictly disabled (`0` cost, skipped cleanly) unless `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER`, and `TWILIO_TO_NUMBER` are all configured.
   - **TRAI / Twilio India Block Guard:** Config and dispatch validators **fail closed** if `TWILIO_FROM_NUMBER` starts with `+91` (rejecting Indian From numbers per Twilio's India sender restriction and requiring a US `+1` caller ID), automatically falling back to Tier 1A/1B.
   - **60s Unacknowledged Escalation & Interactive TwiML:** Starts a `60s` `asyncio` timer after Tier 1 dispatch; if unacknowledged via PWA/`/api/alerts/{id}/ack` or TwiML, places a Twilio call using `<Say>` + `<Gather numDigits="1">` (`1` = Acknowledge, `2` = Snooze/Silence), validates callbacks using `X-Twilio-Signature` HMAC-SHA1, and enforces a hard carrier-safe rate limit (`3` calls/hour, `10` calls/day, persisted in `urgent_call_log`) to prevent Indian carrier spam blocking.

### 4. Approval-Gated Self-Learning (`SKILL.md`) & 3-Layer Progressive Memory (`src/sushi/learning/`, `src/sushi/core/memory.py`)
1. **Skill Distiller (`SkillDistiller`):**
   - Prevents trivial "skill hell" by triggering **only** after Stage 3 Verification `PASS` on multi-step tasks (`>= 2` tool calls) or repeated workflows (`>= 2` occurrences).
   - Generates an `agentskills.io`-compliant `SKILL.md` draft with a `< 1,024`-char `description` including `"Don't use for..."` negative triggers, runs a mandatory **static security scanner** (rejecting unexpected network calls, `shell=True`/subprocess injection, credential reads, and prompt-injection patterns), persists the draft to `skill_drafts`, and gates writing to `skills/` behind `SafetyGate` `SafetyTier.RED` (`SUSHI_SKILLS_WRITE_APPROVAL=true` locked default) + Git tracking.
2. **3-Layer Progressive Memory & Byte-Stable Prefix Caps:**
   - Adds `search(query, limit)` (compact index/IDs + snippets) → `timeline(anchor_id, before, after)` (chronological window) → `get_observations(ids)` (full payloads) to `MemoryStore` (`memory_observations` + FTS5) so prompts retrieve only needed context.
   - Enforces hard character caps: `MEMORY.md <= 2,200` chars and `USER.md <= 1,375` chars, preserving `build_static_prefix()` byte stability for LLM prompt caching while keeping `SUSHI_MEMORY_WRITE_APPROVAL=true` locked.

### 5. Privacy/PII Router Guard, Opt-In Enterprise Tiers & Runtime Skill Pack
1. **Pre-Dispatch `PrivacyRouterGuard` (`src/sushi/core/privacy_guard.py` + `router.py`):**
   - Runs deterministically **before** every `LLMRouter` dispatch using compiled regexes (PAN, Aadhaar, bank/card numbers, API keys/tokens, passwords), Shannon-entropy secret detection, and explicit `[private]` prompt tagging.
   - **Hard Block on Google AI Studio Free Keys:** Never sends detected private/PII payloads to `gemini` free-tier keys. If opt-in **Azure AI Foundry** (`AZURE_FOUNDRY_ENDPOINT` + `AZURE_FOUNDRY_API_KEY`, `$100` Student enterprise-privacy tier) or explicitly opted-in **Cloudflare Workers AI** (`SUSHI_PRIVACY_ALLOW_CF=true`) is configured, routes exclusively to that tier; otherwise **fails closed** (`PrivacyBlockedError`) and offers a redacted-retry card in the PWA.
2. **Curated Runtime `agentskills.io` Skill Pack (`skills/runtime/`):**
   - Ships `outskill-analyst`, `outskill-acr`, `fabric-extract-wisdom`, `fabric-analyze-claims`, `fabric-secure-by-design`, `fabric-rate-content`, and `fabric-youtube-transcript` as zero-RAM `SKILL.md` modules (with `< 1,024`-char descriptions + `"Don't use for..."` negative triggers).

---

## Alternatives Considered
- **Paid Cloud n8n / Docker Desktop n8n on Windows:** Rejected because paid Cloud n8n violates the ₹0 forever law and Docker Desktop violates the `<= 384 MB` RAM target on HP EliteBook 840 G2; native Python `asyncio` cron/triggers + optional loopback `npx n8n` webhook bridge gives 100% capability at `0 MB` mandatory overhead.
- **Eagerly Mounting All MCP Server Tool Schemas:** Rejected based on the Corsair MCP benchmark (~149K tokens burned across 15 eager servers); deferred keyword/BM25 discovery keeps token overhead near zero.
- **Plaintext `token.json` on Disk for Google OAuth:** Rejected in favor of Windows Credential Manager (DPAPI) via `keyring` to prevent local secret leaks.
- **Auto-Saving Distilled Skills Without Approval:** Rejected per Safeguard Security Team audit and Constitution IV (`skills.write_approval: true` & `memory.write_approval: true`).

## Consequences & Budgets
- **RAM & Latency:** `McpHub` and personal connectors remain `0.00 MB` idle (`<= 384 MB` steady RSS / `500 MB` hard cap preserved); `PrivacyRouterGuard` and `FastPathRouter` stay deterministic (`< 50 ms` fast-path p99 preserved).
- **₹0 Portability:** All Phase 7 cloud features (Twilio Tier 2, Azure AI Foundry, Canva MCP, local `npx n8n`) are strictly opt-in and disabled cleanly when unconfigured.
- **Security:** `shell=False`, `SafetyGate` `120s` fail-closed Red approvals, `<untrusted_evidence nonce="...">` wrapping, secret redaction, and `write_approval: true` remain enforced end-to-end.
