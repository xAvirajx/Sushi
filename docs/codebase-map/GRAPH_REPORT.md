# Graph Report - Sushi V2  (2026-12-01)

## Corpus Check
- 25 files · ~8,955 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 8 file(s) not represented in the graph (top: (none) 6, .example 1, .lock 1)

## Summary
- 125 nodes · 117 edges · 19 communities (8 shown, 11 thin omitted)
- Extraction: 100% EXTRACTED · 0% INFERRED · 0% AMBIGUOUS
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `9929d1c2`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- Project Sushi (`sushi`) — Phased Functional Specification
- README.md
- Core Principles
- update_graph.py
- Project Sushi (`sushi`) — System Architecture & Design
- Project Sushi (`sushi`) — Master Agent Rules
- Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails
- test_smoke.py
- 004-sushi-pwa-mobile-app.md
- 002-wispr-hotkey-and-voice-fallback.md
- 003-forever-free-portable-architecture.md
- sushi
- Project Sushi (`Sushi`) — Session Summary & Execution Roadmap
- Deep Research & Blueprint Index

## God Nodes (most connected - your core abstractions)
1. `Project Sushi (`sushi`) — System Architecture & Design` - 8 edges
2. `Project Sushi (`sushi`) — Phased Functional Specification` - 8 edges
3. `Core Principles` - 8 edges
4. `Project Sushi (`sushi`) — Implementation Progress` - 7 edges
5. `update_graph()` - 6 edges
6. `Project Sushi (`Sushi`) — Session Summary & Execution Roadmap` - 6 edges
7. `7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts` - 5 edges
8. `Project Sushi Constitution` - 5 edges
9. `Project Sushi (`sushi`) — Master Agent Rules` - 5 edges
10. `find_graphify_executable()` - 4 edges

## Surprising Connections (you probably didn't know these)
- None detected - all connections are within the same source files.

## Import Cycles
- None detected.

## Communities (19 total, 11 thin omitted)

### Community 0 - "Project Sushi (`sushi`) — Phased Functional Specification"
Cohesion: 0.10
Nodes (20): Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Functional Requirements, Functional Requirements (+12 more)

### Community 1 - "README.md"
Cohesion: 0.13
Nodes (11): Project Sushi (`sushi`) — Canonical Glossary, Phase 0 — Greenfield Setup & Persistent Environment (`[x]` Complete), Phase 1A — All-Local Core + Installable Sushi PWA (`[~]` Gate 0–2 Done → Gate 3 Next), Phase 1B — Cloudflare Worker 24/7 Relay (`SUSHI_MODE=hybrid`) (`[ ]` Pending), Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`[ ]` Pending), Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`[ ]` Pending), Phase 4 — Hardening, BYO Linux Split Bundle & 72h Soak Test (`[ ]` Pending), Project Sushi (`sushi`) — Implementation Progress (+3 more)

### Community 2 - "Core Principles"
Cohesion: 0.15
Nodes (12): Core Principles, Development Workflow & Quality Gates, Governance, I. Forever-Free, Open-Source Portability (NON-NEGOTIABLE), II. Low-RAM Discipline (`<= 384 MB` Target / `500 MB` Hard Cap), III. Windows Interactive Session 1 Execution, IV. Tiered Permission Gates & Locked Security Defaults, Project Sushi Constitution (+4 more)

### Community 3 - "update_graph.py"
Cohesion: 0.27
Nodes (3): find_graphify_executable(), main(), update_graph()

### Community 4 - "Project Sushi (`sushi`) — System Architecture & Design"
Cohesion: 0.13
Nodes (15): 1. Portable Deployment Modes (`SUSHI_MODE`), 2. 4-Tier Execution Pyramid (Windows Interactive Session 1), 3. Hands-Free Wake & Voice Input, 4-Stage Verification Pipeline, 4. Verified Late-2026 Free LLM Fallback Router (`src/sushi/core/router.py`), 5. 3-Tier SQLite WAL+FTS5 + Markdown Memory (`src/sushi/core/memory.py`), 6. Safety Gates & Generalized 4-Stage Verification Loop, 7. Phase 1A PWA Server, WebSocket Envelope, Urgent Alerts & Tunnel Contracts (+7 more)

### Community 5 - "Project Sushi (`sushi`) — Master Agent Rules"
Cohesion: 0.25
Nodes (7): 1. Environment, Paths & Cross-Machine Rules, 2. Graphify-First Codebase Navigation Rule, 3. Permanent Architectural Laws (Summary), 4. Mandatory Start-of-Chat & End-of-Chat Handoff Protocol, End of Every Chat, Project Sushi (`sushi`) — Master Agent Rules, Start of Every Chat

### Community 6 - "Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails"
Cohesion: 0.40
Nodes (4): 1. `sushi-v1-archive` Architectural & Code Pitfalls (DO NOT REPEAT), 2. Retired / Banned Late-2026 LLM Endpoints (HARD REJECT), 3. Workspace & Tooling Notes, Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails

### Community 17 - "Project Sushi (`Sushi`) — Session Summary & Execution Roadmap"
Cohesion: 0.20
Nodes (9): 1. Core Architectural Decisions, 2. Completed vs. Current State, 3. `.env` Setup Checklist (`D:\Sushi V2\.env`), 4. Next Steps Execution Sequence, 5. Standard Cross-Chat Handoff Snippets, Project Sushi (`Sushi`) — Session Summary & Execution Roadmap, Step 1: Build Phase 1A in a Fresh Antigravity Chat, Step 2: Launch & Install Sushi on Your Phone (+1 more)

## Knowledge Gaps
- **1 isolated node(s):** `sushi`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 86 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **11 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `Project Sushi (`sushi`) — Phased Functional Specification` connect `Project Sushi (`sushi`) — Phased Functional Specification` to `004-sushi-pwa-mobile-app.md`?**
  _High betweenness centrality (0.172) - this node is a cross-community bridge._
- **What connects `sushi` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `Project Sushi (`sushi`) — Phased Functional Specification` be split into smaller, more focused modules?**
  _Cohesion score 0.1 - nodes in this community are weakly interconnected._
- **Why does `Project Sushi (`sushi`) — System Architecture & Design` connect `Project Sushi (`sushi`) — System Architecture & Design` to `README.md`?**
  _High betweenness centrality (0.131) - this node is a cross-community bridge._
- **Should `README.md` be split into smaller, more focused modules?**
  _Cohesion score 0.13333333333333333 - nodes in this community are weakly interconnected._
- **Should `Project Sushi (`sushi`) — System Architecture & Design` be split into smaller, more focused modules?**
  _Cohesion score 0.13333333333333333 - nodes in this community are weakly interconnected._