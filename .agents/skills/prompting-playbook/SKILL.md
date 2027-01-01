---
name: prompting-playbook
description: Production prompting engineering rules from Anthropic's "The prompting playbook". Use when designing, auditing, refactoring, or debugging system prompts, agent instructions, tool-using workflows, or multi-constraint LLM pipelines.
---

# The Prompting Playbook — 7 Production Prompt Engineering Rules

Derived from Anthropic's *"The prompting playbook"* (`http://www.youtube.com/watch?v=G2B0YWuJUgI`). Apply these 7 rules whenever writing, reviewing, or debugging prompts and agentic workflows.

---

## Rule 1: Eval-First Discipline
Before tuning or rewriting any prompt, define **3 concrete evaluation test classes**:
1. **Unambiguous Control Cases:** Straightforward inputs where the expected output/action is crystal clear—proves core competence isn't broken.
2. **Known Failure Edge Cases:** Inputs that previously caused hallucinations, formatting breaks, wrong refusals, or missed constraints—proves regressions stay fixed.
3. **Capability & Escalation Boundaries:** Inputs near the edge of what the model/tool can or should do—proves the model escalates, asks, or abstains appropriately rather than guessing or over-refusing.

Never rely on "vibes" after editing a prompt; run all 3 test classes.

---

## Rule 2: Prompt Hygiene & XML Separation
Structure prompts with clean, unambiguous XML tags to separate concerns so instructions, data, and policies never bleed into each other:
- `<role>`: Who/what the assistant is and its scope.
- `<policy>`: Hard rules, safety boundaries, and non-negotiable invariants.
- `<guidelines>`: Behavioral heuristics, style, and workflow steps.
- `<tone>`: Voice, conciseness, formatting expectations.
- `<context>`: Runtime state, retrieved docs, user environment, untrusted inputs.
- `<output_format>`: Exact response schema or structure required.

**Hard Rule:** Never tell an AI it is a human (e.g., avoid fake human personas like *"You are a human customer support rep named Bob"*). Keep identity grounded, honest, and role-accurate.

---

## Rule 3: Output Contracts & Harness Enforcement
Do not rely on prose instructions alone (e.g., *"Please only output JSON"*) when strict structure is required:
- Define explicit output contracts using strict JSON schemas or dedicated XML wrapper tags (e.g., `<answer>`, `<patch>`, `<verdict>`).
- Enforce those contracts in the **harness** using:
  - Structured output / JSON-schema decoding where supported,
  - Stop sequences to prevent trailing chatter,
  - Programmatic validation (Pydantic / Zod / JSON Schema) with automatic retry/repair on parse failure.

---

## Rule 4: Prune Stale Model Patches
Every defensive rule or patch added to fix a model quirk (e.g., *"CRITICAL: Do not wrap JSON in markdown fences"* or *"Never skip step 2"*) **must include a comment explaining WHY it was added** and which failure mode/model version triggered it.
- When migrating to a newer or stronger frontier model, **audit and prune obsolete patches**.
- Leaving stale heavy-handed patches in place causes stronger models to overfit, become overly cautious, or withhold valid data/actions.

---

## Rule 5: Tools Over Instructions
Never write emphatic text instructions telling an LLM to perform deterministic computation, lookup, or validation in its head (e.g., *"CRITICAL: calculate math accurately"*, *"Make sure your JSON syntax is 100% valid"*, *"Count every line carefully"*).
- Whenever a deterministic tool, script, calculator, linter, parser, or API belongs there: **expose a real tool with a clean schema** and instruct the model to invoke it.
- Offload deterministic precision to deterministic code; reserve LLM reasoning for judgment, synthesis, and orchestration.

---

## Rule 6: Balanced Tradeoffs
One-sided constraints distort frontier model behavior (e.g., *"NEVER make a mistake"* causes excessive refusals or paralysis; *"ALWAYS answer fast"* causes reckless guessing).
- Always state **BOTH sides of a constraint**:
  - The cost of acting wrongly / fabricating / mutating unsafely, **AND**
  - The cost of false-positive refusals, unnecessary escalation, or withholding helpful action.
- Explicitly stating both sides lets frontier models calibrate confidence thresholds and escalation decisions accurately.

---

## Rule 7: Generate -> Evaluate -> Repair Loop
On complex, multi-constraint tasks (long artifacts, strict schemas, multi-rule code/content generation), **replace monolithic mega-prompts** with 3 lean, isolated prompts:
1. **Draft Generator:** Focuses cleanly on producing the primary artifact from the spec without drowning in 40 defensive formatting caveats.
2. **Rule-by-Rule Evaluator:** Inspects the draft against the checklist/rubric and outputs **concrete, line-cited violations** (or `PASS` if none).
3. **Targeted Repairer:** Receives the draft + cited violations and patches only the failing parts.

Keep each stage isolated so attention isn't diluted across competing objectives.
