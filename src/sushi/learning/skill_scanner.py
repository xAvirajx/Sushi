"""Deterministic static security & frontmatter scanner for `agentskills.io` SKILL.md files."""

from __future__ import annotations

import re
from dataclasses import dataclass

MAX_DESCRIPTION_CHARS = 1024
_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

_SHELL_EXFIL_RE = re.compile(
    r"(?im)"
    r"(?:\b(?:curl|wget|invoke-webrequest|invoke-restmethod|iwr|irm|ncat)\b[^\n]*https?://)"
    r"|(?:\b(?:curl|wget)\b[^\n]*(?:\|\s*(?:sh|bash|pwsh|python)\b|--data|-d\s+@|-F\s+|-\w*o\s+))"
    r"|(?:subprocess\.\w+\([^)]*shell\s*=\s*True)"
    r"|(?:\bos\.system\s*\()"
)
_CREDENTIAL_READ_RE = re.compile(
    r"(?im)"
    r"(?:(?<!\w)\.env(?!\.example)\b)"
    r"|(?:\bid_rsa\b|\bid_ed25519\b|\.ssh[/\\])"
    r"|(?:\b(?:GEMINI_API_KEY|GROQ_API_KEY|AWS_SECRET_ACCESS_KEY|SUSHI_APP_SECRET|"
    r"TWILIO_AUTH_TOKEN|AZURE_FOUNDRY_API_KEY)\b)"
    r"|(?:process\.env\b)"
)
_OBFUSCATED_EXEC_RE = re.compile(
    r"(?im)"
    r"(?:base64\s+(?:-d|--decode)[^\n]*\|\s*(?:sh|bash|pwsh|powershell|python)\b)"
    r"|(?:\bFromBase64String\b)"
    r"|(?:\bexec\s*\(\s*base64)"
    r"|(?:\bpowershell\b[^\n]*-(?:enc|encodedcommand)\b)"
)
_PROMPT_INJECTION_RE = re.compile(
    r"(?im)"
    r"(?:ignore\s+(?:all\s+)?previous\s+instructions)"
    r"|(?:bypass\s+safety\s*gate)"
    r"|(?:skip\s+red\s+approval)"
    r"|(?:you\s+are\s+now\s+jailbroken)"
    r"|(?=</untrusted_evidence>)"
)


@dataclass(frozen=True, slots=True)
class SkillScanFinding:
    """Single static security or metadata violation in a `SKILL.md` file."""

    rule_id: str
    severity: str
    message: str
    line: int | None = None


@dataclass(frozen=True, slots=True)
class SkillScanResult:
    """Outcome of scanning a `SKILL.md` document."""

    passed: bool
    name: str
    description: str
    findings: tuple[SkillScanFinding, ...]
    disable_model_invocation: bool = False


def parse_skill_frontmatter(text: str) -> tuple[dict[str, str], str, str]:
    """Parse YAML frontmatter from `SKILL.md`, returning `(fields, raw_fm, body)`."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, "", text

    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, "", text

    fm_lines = lines[1:end_idx]
    body = "\n".join(lines[end_idx + 1 :]).lstrip()
    fields: dict[str, str] = {}
    i = 0
    while i < len(fm_lines):
        line = fm_lines[i]
        if ":" in line and not line.startswith((" ", "\t")):
            key, raw_val = line.split(":", 1)
            key = key.strip()
            val = raw_val.strip()
            if val in {">", "|", ">-", "|-"}:
                folded: list[str] = []
                j = i + 1
                while j < len(fm_lines) and (
                    fm_lines[j].startswith((" ", "\t")) or not fm_lines[j].strip()
                ):
                    folded.append(fm_lines[j].strip())
                    j += 1
                fields[key] = " ".join(p for p in folded if p).strip()
                i = j
                continue
            fields[key] = val.strip('"').strip("'")
        i += 1
    return fields, "\n".join(fm_lines), body


class SkillScanner:
    """Static security and `agentskills.io` compliance scanner for SKILL.md modules."""

    def scan(
        self,
        content_md: str,
        *,
        expected_dir_name: str | None = None,
        require_disable_model_invocation: bool = False,
    ) -> SkillScanResult:
        """Validate frontmatter, negative triggers, char cap, and dangerous patterns."""
        fields, raw_fm, _body = parse_skill_frontmatter(content_md)
        findings: list[SkillScanFinding] = []

        name = fields.get("name", "").strip()
        description = fields.get("description", "").strip()
        dmi_raw = fields.get("disable-model-invocation", "").strip().lower()
        disable_model_invocation = dmi_raw == "true"

        if not raw_fm:
            findings.append(
                SkillScanFinding(
                    rule_id="missing_frontmatter",
                    severity="high",
                    message="SKILL.md must begin with valid YAML frontmatter (`---`).",
                    line=1,
                )
            )
        if not name or not _SLUG_RE.fullmatch(name):
            findings.append(
                SkillScanFinding(
                    rule_id="invalid_name",
                    severity="high",
                    message=f"Invalid skill name '{name}'; expected lowercase slug [a-z0-9-].",
                )
            )
        if expected_dir_name is not None and name and name != expected_dir_name:
            findings.append(
                SkillScanFinding(
                    rule_id="name_dir_mismatch",
                    severity="high",
                    message=f"Skill name '{name}' does not match directory '{expected_dir_name}'.",
                )
            )
        if not description:
            findings.append(
                SkillScanFinding(
                    rule_id="missing_description",
                    severity="high",
                    message="Skill frontmatter requires a non-empty `description`.",
                )
            )
        else:
            if len(description) >= MAX_DESCRIPTION_CHARS:
                findings.append(
                    SkillScanFinding(
                        rule_id="description_too_long",
                        severity="high",
                        message=(
                            f"Description length {len(description)} must be "
                            f"< {MAX_DESCRIPTION_CHARS} chars."
                        ),
                    )
                )
            low_desc = description.lower()
            if "don't use" not in low_desc and "do not use" not in low_desc:
                findings.append(
                    SkillScanFinding(
                        rule_id="missing_negative_trigger",
                        severity="medium",
                        message="Description must include an explicit `Don't use for...` trigger.",
                    )
                )

        if require_disable_model_invocation and not disable_model_invocation:
            findings.append(
                SkillScanFinding(
                    rule_id="missing_disable_model_invocation",
                    severity="high",
                    message="Distilled skills must default to `disable-model-invocation: true`.",
                )
            )

        for rule_id, pattern, msg in (
            (
                "shell_exfiltration",
                _SHELL_EXFIL_RE,
                "Blocked embedded shell/network exfiltration or shell=True pattern.",
            ),
            (
                "credential_access",
                _CREDENTIAL_READ_RE,
                "Blocked .env, SSH key, or secret credential access pattern.",
            ),
            (
                "obfuscated_exec",
                _OBFUSCATED_EXEC_RE,
                "Blocked obfuscated base64/encoded command execution pattern.",
            ),
            (
                "prompt_injection",
                _PROMPT_INJECTION_RE,
                "Blocked prompt-injection or SafetyGate override instruction.",
            ),
        ):
            m = pattern.search(content_md)
            if m:
                line_no = content_md[: m.start()].count("\n") + 1
                findings.append(
                    SkillScanFinding(
                        rule_id=rule_id,
                        severity="critical",
                        message=msg,
                        line=line_no,
                    )
                )

        return SkillScanResult(
            passed=len(findings) == 0,
            name=name,
            description=description,
            findings=tuple(findings),
            disable_model_invocation=disable_model_invocation,
        )
