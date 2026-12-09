---
name: skill-specter-scanner
description: Autonomous skill syntax, frontmatter, and security verifier. Audits SKILL.md files for valid YAML headers, proper path linking, and clean execution scripts.
---

# Skill Specter Scanner

Automated validator ensuring all Antigravity and Claude Code skills meet production quality standards.

## Audit Checklist
1. Valid YAML frontmatter (`name`, `description`).
2. Exact matching directory names.
3. Clean cross-platform path handling (Windows forward-slashes and backslashes).
4. Zero unescaped syntax errors in code examples.\n