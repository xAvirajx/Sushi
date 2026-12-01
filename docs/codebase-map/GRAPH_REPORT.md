# Graph Report - Sushi V2  (2026-12-01)

## Corpus Check
- 22 files · ~5,601 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 8 file(s) not represented in the graph (top: (none) 6, .example 1, .lock 1)

## Summary
- 105 nodes · 98 edges · 17 communities (7 shown, 10 thin omitted)
- Extraction: 100% EXTRACTED · 0% INFERRED · 0% AMBIGUOUS
- Token cost: 0 input · 0 output

## Community Hubs (Navigation)
- Project Sushi (`sushi`) — Phased Functional Specification
- README.md
- Core Principles
- update_graph.py
- Project Sushi (`sushi`) — System Architecture & Design
- Project Sushi (`sushi`) — Master Agent Rules
- Project Sushi (`sushi`) — Implementation Progress
- test_smoke.py
- 001-whatsapp-cloud-api.md
- 002-wispr-hotkey-and-voice-fallback.md
- 003-forever-free-portable-architecture.md
- sushi

## God Nodes (most connected - your core abstractions)
1. `Project Sushi (`sushi`) — Phased Functional Specification` - 8 edges
2. `Core Principles` - 8 edges
3. `Project Sushi (`sushi`) — System Architecture & Design` - 7 edges
4. `Project Sushi (`sushi`) — Implementation Progress` - 7 edges
5. `update_graph()` - 6 edges
6. `Project Sushi Constitution` - 5 edges
7. `Project Sushi (`sushi`) — Master Agent Rules` - 5 edges
8. `find_graphify_executable()` - 4 edges
9. `Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails` - 4 edges
10. `Phase 0 — Greenfield Setup & Persistent Environment (`COMPLETE`)` - 3 edges

## Surprising Connections (you probably didn't know these)
- None detected - all connections are within the same source files.

## Import Cycles
- None detected.

## Communities (17 total, 10 thin omitted)

### Community 0 - "Project Sushi (`sushi`) — Phased Functional Specification"
Cohesion: 0.10
Nodes (20): Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Acceptance Gate, Functional Requirements, Functional Requirements (+12 more)

### Community 1 - "README.md"
Cohesion: 0.15
Nodes (8): Project Sushi (`sushi`) — Canonical Glossary, 1. `sushi-v1-archive` Architectural & Code Pitfalls (DO NOT REPEAT), 2. Retired / Banned Late-2026 LLM Endpoints (HARD REJECT), 3. Workspace & Tooling Notes, Project Sushi (`sushi`) — Lessons Learned & Pitfall Guardrails, Key Documents, Project Sushi (`sushi`), Quick Start

### Community 2 - "Core Principles"
Cohesion: 0.15
Nodes (12): Core Principles, Development Workflow & Quality Gates, Governance, I. Forever-Free, Open-Source Portability (NON-NEGOTIABLE), II. Low-RAM Discipline (`<= 384 MB` Target / `500 MB` Hard Cap), III. Windows Interactive Session 1 Execution, IV. Tiered Permission Gates & Locked Security Defaults, Project Sushi Constitution (+4 more)

### Community 3 - "update_graph.py"
Cohesion: 0.27
Nodes (3): find_graphify_executable(), main(), update_graph()

### Community 4 - "Project Sushi (`sushi`) — System Architecture & Design"
Cohesion: 0.20
Nodes (10): 1. Portable Deployment Modes (`SUSHI_MODE`), 2. 4-Tier Execution Pyramid (Windows Interactive Session 1), 3. Hands-Free Wake & Voice Input, 4-Stage Verification Pipeline, 4. Verified Late-2026 Free LLM Fallback Router, 5. 3-Tier SQLite + Markdown Memory (Zero ChromaDB), 6. Safety Gates & Generalized 4-Stage Verification Loop, Memory Budget (`local` Mode on HP EliteBook 840 G2) (+2 more)

### Community 5 - "Project Sushi (`sushi`) — Master Agent Rules"
Cohesion: 0.25
Nodes (7): 1. Environment, Paths & Cross-Machine Rules, 2. Graphify-First Codebase Navigation Rule, 3. Permanent Architectural Laws (Summary), 4. Mandatory Start-of-Chat & End-of-Chat Handoff Protocol, End of Every Chat, Project Sushi (`sushi`) — Master Agent Rules, Start of Every Chat

### Community 6 - "Project Sushi (`sushi`) — Implementation Progress"
Cohesion: 0.29
Nodes (7): Phase 0 — Greenfield Setup & Persistent Environment (`[x]` Complete), Phase 1A — All-Local Core + WhatsApp Cloud API via `cloudflared` (`[ ]` Queued), Phase 1B — Cloudflare Worker 24/7 Relay (`SUSHI_MODE=hybrid`) (`[ ]` Pending), Phase 2 — Local Windows Body, Wake/Wispr & 4-Tier GUI Pyramid (`[ ]` Pending), Phase 3 — Generalized 4-Stage Verification Loop & Antigravity Bridge (`[ ]` Pending), Phase 4 — Hardening, BYO Linux Split Bundle & 72h Soak Test (`[ ]` Pending), Project Sushi (`sushi`) — Implementation Progress

## Knowledge Gaps
- **1 isolated node(s):** `sushi`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 72 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **10 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `Project Sushi (`sushi`) — System Architecture & Design` connect `Project Sushi (`sushi`) — System Architecture & Design` to `README.md`?**
  _High betweenness centrality (0.110) - this node is a cross-community bridge._
- **What connects `sushi` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `Project Sushi (`sushi`) — Phased Functional Specification` be split into smaller, more focused modules?**
  _Cohesion score 0.09523809523809523 - nodes in this community are weakly interconnected._