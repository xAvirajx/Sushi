# STAGE 6: UNLIMITED SCALABLE BI-TEMPORAL + VECTOR PERSISTENT MEMORY

**Workspace:** `D:\Sushi V2`
**Skills to load via `manage_skills.ps1`:** `vertical-slice-build`, `async-python-patterns`, `test-driven-development`, `verification-before-completion`.

## Architectural Constraints (Broadwell-U & Free-Tier Safe)
- Do **NOT** install Neo4j, Docker, ChromaDB, or `graphiti-core` (would violate the 500 MB RAM ceiling and Windows native simplicity).
- Keep **Tier-1 Hot Identity (`USER.md` 1,375 chars / `MEMORY.md` 2,200 chars)** tightly capped for prompt-cache stability and keep `memory.write_approval = true` locked on.
- Move unlimited long-term storage to **Tier-2 (`data/sushi.db`)** using **SQLite WAL + FTS5 + `sqlite-vec` + Graphiti’s bi-temporal entity/edge schema** inside a single local SQLite file (`~15–25 MB` RAM, scales cleanly to millions of facts on disk).

## Objectives

### 1. Remove Hard Long-Term Storage Ceilings (`src/sushi/core/memory.py`)
- Remove the `MAX_KNOWLEDGE_NOTES = 500` FIFO eviction cap at `src/sushi/core/memory.py:1031-1043` (replace hard deletion with unlimited retention + indexed archival/salience scoring so Sushi NEVER forgets old facts just because 500 notes accumulated).
- Preserve bounded **context-window injection** (`MAX_CONTEXT_CHARS = 12,000`) so recall stays compact and fast even when `sushi.db` holds 100,000+ entries.

### 2. Add Graphiti-Style Bi-Temporal Knowledge Graph Tables to SQLite
Extend `data/sushi.db` via clean, idempotent schema migrations:
- `memory_entities (id, name, canonical_key, entity_type, summary, created_at, updated_at, last_accessed_at)`
- `memory_edges (id, source_entity_id, target_entity_id, relation, fact_text, confidence, episode_id, valid_at, invalid_at, expired_at, created_at)`
  - When a user updates a fact (e.g., *"I switched from Spotify Free to Premium"* or *"My exam moved to Tuesday"*), set `invalid_at = now` on the superseded edge and insert the new active edge (`invalid_at IS NULL`)—preserving full historical timeline while returning only currently valid truth by default.
- `memory_episodes (id, source_type, summary, raw_message_ids, created_at)`
- `memory_vectors` (`vec0` virtual table via `sqlite-vec`) storing lightweight float32 embeddings (via fast free cloud embedding API like Gemini `text-embedding-004` / lightweight local non-torch ONNX fallback, gracefully degrading to FTS5+Graph if offline).

### 3. Quota-Safe Async Background Extraction & Hybrid Recall
- **Skip Trivial Turns:** Do NOT run LLM graph extraction on Tier-0 commands (`"play song"`, `"set volume"`, `"battery"`). Run extraction strictly asynchronously in a background queue ONLY on substantive conversational turns, batching into 1 compact structured JSON LLM call per turn.
- **Hybrid RRF Recall (`< 200 ms` target):** Combine (a) SQLite FTS5 keyword hits, (b) `sqlite-vec` semantic nearest neighbors, and (c) active bi-temporal graph edges (`invalid_at IS NULL`) via Reciprocal Rank Fusion (RRF), exposing a 3-layer progressive disclosure interface (`search` -> `timeline` -> `get_observations`) and updating the `Memory (S10)` inspector drawer to show total stored entities, active vs superseded edges, and vector index health.

## Verification Gate
1. Write pytest suite verifying: storing `1,000+` notes triggers **zero FIFO eviction**; updating a conflicting fact properly sets `invalid_at` on the old edge and returns the new fact first; hybrid recall completes in `< 200 ms` on a 5,000-row synthetic DB; trivial Tier-0 commands enqueue `0` extraction LLM calls; `memory.write_approval` remains locked on for `MEMORY.md`.
2. Run `uv run pytest`, `uv run ruff check src tests`, and `uv run mypy src`.
