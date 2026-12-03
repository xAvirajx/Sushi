---
name: fabric-secure-by-design
description: >-
  Use when performing a security architecture review, threat model, or trust-boundary
  audit on code, APIs, webhooks, or agent workflows. Don't use for non-technical
  prose editing or general lifestyle queries.
---

# Fabric Secure By Design

Threat-modeling and fail-closed security architecture checklist.

## Audit Checklist

1. **Trust Boundaries & Untrusted Input:**
   Identify every boundary crossing (HTTP, WebSocket, webhooks, scraped DOM/MCP output) and verify strict input validation, size caps, and nonce fencing.
2. **Authentication & Authorization:**
   Confirm constant-time signature/secret checks (`hmac.compare_digest`), origin/CSRF enforcement, and fail-closed defaults when credentials are absent.
3. **Least Privilege & Execution Safety:**
   Verify `shell=False`, path canonicalization/jail checks, scrubbed child environments, and human-in-the-loop gates (`SafetyTier.RED`) for destructive or external actions.
4. **Secrets & Privacy:**
   Ensure zero secrets in logs, URLs, or public LLM endpoints, and verify redaction before persistence.
5. **Findings Report:** Rank issues by `Critical | High | Medium | Low` with concrete remediations.
