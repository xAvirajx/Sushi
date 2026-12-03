"""Stage 2: Deterministic ground-truth verification checks."""

from __future__ import annotations

import json
from typing import Any

from sushi.core.config import BannedModelError, validate_model_allowed
from sushi.verification.models import (
    DeterministicCheckResult,
    EvidenceBundle,
    VerificationSpec,
)

_JSON_TYPE_CHECKS: dict[str, tuple[type[Any], ...]] = {
    "object": (dict,),
    "array": (list,),
    "string": (str,),
    "number": (int, float),
    "integer": (int,),
    "boolean": (bool,),
}


def _matches_json_type(value: Any, expected_type: str) -> bool:
    if expected_type == "null":
        return value is None
    if expected_type in {"integer", "number"} and isinstance(value, bool):
        return False
    types = _JSON_TYPE_CHECKS.get(expected_type)
    if types is None:
        return True
    return isinstance(value, types)


def _matches_expected_type(value: Any, expected_type: Any) -> bool:
    if isinstance(expected_type, str):
        return _matches_json_type(value, expected_type)
    if isinstance(expected_type, list):
        return any(
            _matches_json_type(value, str(t))
            for t in expected_type
            if isinstance(t, str)
        )
    return True


def _validate_schema(
    value: Any,
    schema: dict[str, Any],
    *,
    path: str = "$",
) -> list[str]:
    errors: list[str] = []
    expected_type = schema.get("type")
    if expected_type is not None and not _matches_expected_type(value, expected_type):
        errors.append(f"{path}: expected type '{expected_type}', got {type(value).__name__}")
        return errors

    enum_vals = schema.get("enum")
    if isinstance(enum_vals, list) and value not in enum_vals:
        errors.append(f"{path}: value {value!r} not in enum {enum_vals!r}")

    min_len = schema.get("minLength", schema.get("min_length"))
    if isinstance(min_len, int) and isinstance(value, (str, list, dict)) and len(value) < min_len:
        errors.append(f"{path}: length {len(value)} < minLength {min_len}")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        minimum = schema.get("minimum")
        if isinstance(minimum, (int, float)) and not isinstance(minimum, bool) and value < minimum:
            errors.append(f"{path}: value {value} < minimum {minimum}")
        maximum = schema.get("maximum")
        if isinstance(maximum, (int, float)) and not isinstance(maximum, bool) and value > maximum:
            errors.append(f"{path}: value {value} > maximum {maximum}")

    if isinstance(value, list):
        items_schema = schema.get("items")
        if isinstance(items_schema, dict):
            for idx, item in enumerate(value):
                errors.extend(_validate_schema(item, items_schema, path=f"{path}[{idx}]"))

    if isinstance(value, dict):
        required = schema.get("required")
        if isinstance(required, list):
            for key in required:
                if str(key) not in value:
                    errors.append(f"{path}.{key}: missing required field")
        properties = schema.get("properties")
        if isinstance(properties, dict):
            for prop_key, prop_schema in properties.items():
                if prop_key in value and isinstance(prop_schema, dict):
                    errors.extend(
                        _validate_schema(
                            value[prop_key],
                            prop_schema,
                            path=f"{path}.{prop_key}",
                        )
                    )
    return errors


def _has_non_empty_evidence(evidence: EvidenceBundle, output_payload: Any) -> bool:
    if output_payload is not None:
        if isinstance(output_payload, str):
            if output_payload.strip():
                return True
        elif output_payload:
            return True
    if any(
        field.strip()
        for field in (
            evidence.stdout_excerpt,
            evidence.dom_excerpt,
            evidence.uia_excerpt,
            evidence.ocr_excerpt,
            evidence.git_diff_stat,
        )
    ):
        return True
    return bool(evidence.file_hashes or evidence.collector_reports)


def run_deterministic_checks(
    spec: VerificationSpec,
    evidence: EvidenceBundle,
    *,
    output_payload: Any = None,
) -> DeterministicCheckResult:
    """Evaluate Stage 2 deterministic invariants before invoking any Critic LLM."""
    failed: list[str] = []
    details: dict[str, Any] = {}

    if spec.required_exit_code is not None and evidence.exit_code != spec.required_exit_code:
        failed.append("exit_code_mismatch")
        details["exit_code"] = {
            "expected": spec.required_exit_code,
            "actual": evidence.exit_code,
        }

    if evidence.soft_denials:
        failed.append("soft_denial_detected")
        details["soft_denials"] = list(evidence.soft_denials)

    if evidence.collector_errors:
        failed.append("collector_error_detected")
        details["collector_errors"] = list(evidence.collector_errors)

    if spec.require_non_empty_output and not _has_non_empty_evidence(evidence, output_payload):
        failed.append("empty_output")

    missing_paths: list[str] = []
    symlink_paths: list[str] = []
    for expected in spec.expected_paths:
        if expected.is_symlink():
            failed.append(f"symlink_expected_path:{expected}")
            symlink_paths.append(str(expected))
        elif not expected.exists():
            failed.append(f"missing_expected_path:{expected}")
            missing_paths.append(str(expected))
    if missing_paths:
        details["missing_paths"] = missing_paths
    if symlink_paths:
        details["symlink_paths"] = symlink_paths

    if (
        spec.require_workspace_mutations
        and not evidence.git_diff_stat.strip()
        and evidence.pre_file_hashes == evidence.file_hashes
    ):
        failed.append("no_workspace_mutations")
        details["pre_file_hashes"] = evidence.pre_file_hashes
        details["post_file_hashes"] = evidence.file_hashes

    if spec.output_schema is not None:
        parsed: Any = None
        json_ok = False
        if output_payload is not None and not isinstance(output_payload, str):
            parsed = output_payload
            json_ok = True
        else:
            raw_json = (
                output_payload
                if isinstance(output_payload, str)
                else evidence.stdout_excerpt
            )
            try:
                parsed = json.loads(raw_json)
                json_ok = True
            except ValueError as exc:
                failed.append("invalid_json_output")
                details["json_error"] = str(exc)
                if output_payload is None and evidence.stdout_excerpt.endswith("...[truncated]"):
                    details["truncated"] = True

        if json_ok:
            schema_errors = _validate_schema(parsed, spec.output_schema)
            if schema_errors:
                failed.append("schema_validation_failed")
                details["schema_errors"] = schema_errors

    if spec.generator_model or spec.generator_provider:
        try:
            validate_model_allowed(
                spec.generator_model,
                provider=spec.generator_provider or None,
            )
        except BannedModelError as exc:
            failed.append("banned_model")
            details["banned_model"] = str(exc)

    return DeterministicCheckResult(
        ok=len(failed) == 0,
        failed_checks=tuple(failed),
        details=details,
    )
