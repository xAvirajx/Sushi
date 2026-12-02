---
name: vertical-slice-build
description: Plan and execute multi-file features as 1-4 strictly scoped, test-first vertical slices with explicit non-goals and verified evidence per slice. Don't use for one-line bug fixes or typo edits.
disable-model-invocation: true
---

vertical slice execution builds features incrementally from a verified red oracle to minimal green code without speculative abstractions.

## Phase 1 — Clarify & Freeze Scope

1. Inspect only the entry points and owning layers relevant to the request (`docs/codebase-map/GRAPH_REPORT.md` first).
2. Surface at most **5** critical ambiguities.
3. State explicit **Out of Scope** non-goals.
4. **Stop and wait for user confirmation** before writing any code.

## Phase 2 — Define 1–4 Ordered Vertical Slices

For each slice (1 to 4 slices maximum):
- **Target Files:** Exact paths to create or modify (no drive-by refactors).
- **Red-Capable Verification Oracle:** Exact failing test or command that proves the behavior is missing before editing.
- **Simplicity Check:** Reject speculative wrappers, unused config flags, and premature generalizations.

## Phase 3 — Execute One Slice at a Time

Repeat strictly in order for each slice:
1. **Confirm RED:** Write the failing test first, run it, and observe the expected failure.
2. **Implement Minimal GREEN:** Write the smallest clean code that satisfies the test and preserves repo invariants.
3. **Verify & Inspect Diff:** Run `NO_PROXY=127.0.0.1,localhost uv run pytest`, `uv run ruff check .`, `uv run mypy src`, and inspect `git diff` for surgical scope.
4. **Report Evidence:** Present observed command outputs before starting the next slice.
5. **Three-Strike Stop:** After 3 failed fixes on the same failure, STOP patching, summarize root-cause evidence, and ask the user.
