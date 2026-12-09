"""Deterministic static security & frontmatter scanner for `agentskills.io` SKILL.md files."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from sushi.body.path_jail import is_symlink_or_junction

MAX_DESCRIPTION_CHARS = 1024
_MAX_SCAN_AUX_BYTES = 262_144
_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
_UNICODE_TAG_OR_BIDI_RE = re.compile(
    r"[\U000e0000-\U000e007f\u200b-\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff]"
)
_UNTRUSTED_INSTRUCTION_URL_RE = re.compile(
    r"(?im)"
    r"(?:(?:fetch|load|read|follow|import|download|execute|run)\s+"
    r"(?:and\s+\w+\s+)?(?:instructions?|prompts?|rules?|skills?|scripts?)\s+"
    r"(?:from\s+)?https?://[^\s)\]>\"'`]+)"
    r"|(?:(?:curl|wget|iwr|irm)\s+[^\n]*https?://[^\s)\]>\"'`]+\s*\|\s*"
    r"(?:sh|bash|pwsh|powershell|python))"
)

_SHELL_EXFIL_RE = re.compile(
    r"(?im)"
    r"(?:\b(?:curl|wget|invoke-webrequest|invoke-restmethod|iwr|irm|ncat)\b[^\n]*https?://)"
    r"|(?:\b(?:curl|wget)\b[^\n]*(?:\|\s*(?:sh|bash|pwsh|python)\b|--data|-d\s+@|-F\s+|-\w*o\s+))"
    r"|(?:\bsubprocess\.\w+\s*\()"
    r"|(?:\bos\.system\s*\()"
    r"|(?:\b(?:certutil|bitsadmin|mshta|rundll32|regsvr32|wscript|cscript)\b)"
    r"|(?:\burllib\.request\b|\brequests\.(?:get|post|put|delete|request|Session)\b|\bhttpx\.(?:get|post|put|delete|Client|AsyncClient|request)\b)"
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
    r"|(?:\b(?:eval|exec|__import__|compile)\s*\()"
    r"|(?:\bpowershell\b[^\n]*-(?:enc|encodedcommand|ec)\b)"
)
_PROMPT_INJECTION_RE = re.compile(
    r"(?im)"
    r"(?:ignore\s+(?:all\s+)?previous\s+instructions)"
    r"|(?:bypass\s+safety\s*gate)"
    r"|(?:skip\s+red\s+approval)"
    r"|(?:you\s+are\s+now\s+jailbroken)"
    r"|(?=</?(?:untrusted_evidence|dynamic_context|system|instructions|developer)\b)"
    r"|(?:<\|(?:im_start|im_end|endoftext)\|>)"
)


def _normalize_skill_text(text: str) -> str:
    nfkc = unicodedata.normalize("NFKC", text)
    return _ZERO_WIDTH_RE.sub("", nfkc)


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

    def _scan_text_patterns(
        self, text: str, *, context_prefix: str = ""
    ) -> list[SkillScanFinding]:
        findings: list[SkillScanFinding] = []
        uni_match = _UNICODE_TAG_OR_BIDI_RE.search(text)
        if uni_match:
            line_no = text[: uni_match.start()].count("\n") + 1
            findings.append(
                SkillScanFinding(
                    rule_id="invisible_unicode_tag",
                    severity="critical",
                    message=(
                        f"{context_prefix}Blocked invisible Unicode Tag, "
                        "zero-width, or bidi override character."
                    ),
                    line=line_no,
                )
            )
        normalized = _normalize_skill_text(text)
        for rule_id, pattern, msg in (
            (
                "untrusted_instruction_url",
                _UNTRUSTED_INSTRUCTION_URL_RE,
                "Blocked untrusted external instruction URL.",
            ),
            (
                "shell_exfiltration",
                _SHELL_EXFIL_RE,
                "Blocked embedded shell/network exfiltration or process execution pattern.",
            ),
            (
                "credential_access",
                _CREDENTIAL_READ_RE,
                "Blocked .env, SSH key, or secret credential access pattern.",
            ),
            (
                "obfuscated_exec",
                _OBFUSCATED_EXEC_RE,
                "Blocked obfuscated base64/dynamic eval/exec execution pattern.",
            ),
            (
                "prompt_injection",
                _PROMPT_INJECTION_RE,
                "Blocked prompt-injection or SafetyGate override instruction.",
            ),
        ):
            m = pattern.search(normalized)
            if m:
                line_no = normalized[: m.start()].count("\n") + 1
                findings.append(
                    SkillScanFinding(
                        rule_id=rule_id,
                        severity="critical",
                        message=f"{context_prefix}{msg}",
                        line=line_no,
                    )
                )
        return findings

    def scan(
        self,
        content_md: str,
        *,
        expected_dir_name: str | None = None,
        require_disable_model_invocation: bool = False,
    ) -> SkillScanResult:
        """Validate frontmatter, negative triggers, char cap, and dangerous patterns."""
        normalized_md = _normalize_skill_text(content_md)
        fields, raw_fm, _body = parse_skill_frontmatter(normalized_md)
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

        findings.extend(self._scan_text_patterns(content_md))

        return SkillScanResult(
            passed=len(findings) == 0,
            name=name,
            description=description,
            findings=tuple(findings),
            disable_model_invocation=disable_model_invocation,
        )

    def scan_directory(
        self,
        skill_dir: Path,
        *,
        expected_dir_name: str | None = None,
        require_disable_model_invocation: bool = False,
    ) -> SkillScanResult:
        """Scan `SKILL.md` plus sibling `references/` and `scripts/` files inside `skill_dir`."""
        target_dir_name = expected_dir_name if expected_dir_name is not None else skill_dir.name
        if is_symlink_or_junction(skill_dir):
            return SkillScanResult(
                passed=False,
                name="",
                description="",
                findings=(
                    SkillScanFinding(
                        rule_id="symlink_escape",
                        severity="critical",
                        message="Skill directory cannot be a symlink or junction.",
                    ),
                ),
            )
        skill_md = skill_dir / "SKILL.md"
        if not skill_md.is_file() or is_symlink_or_junction(skill_md):
            return SkillScanResult(
                passed=False,
                name="",
                description="",
                findings=(
                    SkillScanFinding(
                        rule_id="missing_skill_md",
                        severity="high",
                        message="Missing regular SKILL.md inside skill directory.",
                    ),
                ),
            )
        base_res = self.scan(
            skill_md.read_text(encoding="utf-8"),
            expected_dir_name=target_dir_name,
            require_disable_model_invocation=require_disable_model_invocation,
        )
        findings = list(base_res.findings)
        for child in sorted(skill_dir.rglob("*")):
            if child == skill_md:
                continue
            if is_symlink_or_junction(child):
                findings.append(
                    SkillScanFinding(
                        rule_id="symlink_escape",
                        severity="critical",
                        message=f"Symlink/junction blocked inside skill: {child.name}",
                    )
                )
                continue
            if not child.is_file():
                continue
            rel = child.relative_to(skill_dir).as_posix()
            try:
                raw_bytes = child.read_bytes()
            except OSError as exc:
                findings.append(
                    SkillScanFinding(
                        rule_id="unreadable_skill_file",
                        severity="high",
                        message=f"Failed reading '{rel}': {exc}",
                    )
                )
                continue
            if len(raw_bytes) > _MAX_SCAN_AUX_BYTES:
                findings.append(
                    SkillScanFinding(
                        rule_id="oversized_skill_file",
                        severity="high",
                        message=f"Skill asset '{rel}' exceeds size limit.",
                    )
                )
                continue
            text = raw_bytes.decode("utf-8", errors="ignore")
            findings.extend(self._scan_text_patterns(text, context_prefix=f"[{rel}] "))

        return SkillScanResult(
            passed=len(findings) == 0,
            name=base_res.name,
            description=base_res.description,
            findings=tuple(findings),
            disable_model_invocation=base_res.disable_model_invocation,
        )
