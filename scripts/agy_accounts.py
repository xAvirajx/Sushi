from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from typing import Any

if sys.platform != "win32":
    raise SystemExit("scripts/agy_accounts.py only supports Windows.")

CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
ERROR_NOT_FOUND = 1168

PREFERRED_TARGETS = [
    "gemini:antigravity-unified",
    "gemini:antigravity",
]
DEFAULT_TARGET_NAME = PREFERRED_TARGETS[0]

PROFILE_DIR = Path.home() / ".gemini" / "agy-profiles"
MANIFEST_PATH = PROFILE_DIR / "manifest.json"
QUOTA_STATE_PATH = PROFILE_DIR / "quota_state.json"

# Only antigravity-cli files — never touch standard Gemini CLI ~/.gemini/oauth_creds.json
TOKEN_FILE_CANDIDATES = [
    Path.home() / ".gemini" / "antigravity-cli" / "antigravity-oauth-token",
]
AUX_FILE_CANDIDATES = [
    Path.home() / ".gemini" / "antigravity-cli" / "cache" / "onboarding.json",
]


class FILETIME(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", wintypes.DWORD),
        ("dwHighDateTime", wintypes.DWORD),
    ]


class CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

_advapi32.CredReadW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.POINTER(ctypes.POINTER(CREDENTIALW)),
]
_advapi32.CredReadW.restype = wintypes.BOOL

_advapi32.CredWriteW.argtypes = [
    ctypes.POINTER(CREDENTIALW),
    wintypes.DWORD,
]
_advapi32.CredWriteW.restype = wintypes.BOOL

_advapi32.CredDeleteW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
]
_advapi32.CredDeleteW.restype = wintypes.BOOL

_advapi32.CredEnumerateW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(ctypes.POINTER(ctypes.POINTER(CREDENTIALW))),
]
_advapi32.CredEnumerateW.restype = wintypes.BOOL

_advapi32.CredFree.argtypes = [ctypes.c_void_p]
_advapi32.CredFree.restype = None


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp_path, path)


def _read_credential(target_name: str = DEFAULT_TARGET_NAME) -> dict[str, Any] | None:
    pcred = ctypes.POINTER(CREDENTIALW)()
    ok = _advapi32.CredReadW(target_name, CRED_TYPE_GENERIC, 0, ctypes.byref(pcred))
    if not ok:
        err = ctypes.get_last_error()
        if err == ERROR_NOT_FOUND:
            return None
        raise OSError(f"CredReadW({target_name!r}) failed with WinError {err}")
    try:
        cred = pcred.contents
        size = int(cred.CredentialBlobSize)
        blob = (
            ctypes.string_at(cred.CredentialBlob, size)
            if size > 0 and cred.CredentialBlob
            else b""
        )
        return {
            "target_name": cred.TargetName or target_name,
            "type": int(cred.Type),
            "user_name": cred.UserName,
            "comment": cred.Comment,
            "persist": int(cred.Persist) or CRED_PERSIST_LOCAL_MACHINE,
            "blob_b64": base64.b64encode(blob).decode("ascii"),
            "blob_sha256": hashlib.sha256(blob).hexdigest(),
            "blob_size": len(blob),
        }
    finally:
        _advapi32.CredFree(pcred)


def _write_credential(record: dict[str, Any]) -> None:
    blob = base64.b64decode(record["blob_b64"].encode("ascii"))
    blob_buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob) if blob else None

    cred = CREDENTIALW()
    cred.Flags = 0
    cred.Type = int(record.get("type") or CRED_TYPE_GENERIC)
    cred.TargetName = record.get("target_name") or DEFAULT_TARGET_NAME
    cred.Comment = record.get("comment")
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = blob_buf
    cred.Persist = int(record.get("persist") or CRED_PERSIST_LOCAL_MACHINE)
    cred.AttributeCount = 0
    cred.Attributes = None
    cred.TargetAlias = None
    cred.UserName = record.get("user_name")

    ok = _advapi32.CredWriteW(ctypes.byref(cred), 0)
    if not ok:
        err = ctypes.get_last_error()
        raise OSError(
            f"CredWriteW({cred.TargetName!r}) failed with WinError {err}"
        )

    verify = _read_credential(cred.TargetName)
    if not verify or verify["blob_sha256"] != record["blob_sha256"]:
        raise RuntimeError(
            f"Credential write verification mismatch for {cred.TargetName!r}"
        )


def _enumerate_matching_targets() -> list[str]:
    count = wintypes.DWORD(0)
    creds_ptr = ctypes.POINTER(ctypes.POINTER(CREDENTIALW))()
    ok = _advapi32.CredEnumerateW(None, 0, ctypes.byref(count), ctypes.byref(creds_ptr))
    if not ok:
        err = ctypes.get_last_error()
        if err == ERROR_NOT_FOUND:
            return []
        raise OSError(f"CredEnumerateW failed with WinError {err}")
    targets: list[str] = []
    try:
        for i in range(count.value):
            name = creds_ptr[i].contents.TargetName or ""
            lower = name.lower()
            if lower.startswith("gemini:antigravity"):
                targets.append(name)
    finally:
        _advapi32.CredFree(creds_ptr)
    return sorted(set(targets))


def _extract_email_and_refresh_from_bytes(raw: bytes) -> tuple[str | None, str | None]:
    email_found: str | None = None
    refresh_found: str | None = None

    candidates: list[bytes] = [raw]
    stripped = raw.strip()
    if stripped and len(stripped) % 4 == 0 and re.fullmatch(rb"[A-Za-z0-9+/=_-]+", stripped):
        try:
            decoded = base64.b64decode(stripped)
            if decoded:
                candidates.append(decoded)
        except ValueError:
            pass

    for buf in candidates:
        for encoding in ("utf-8", "utf-16-le"):
            try:
                text = buf.decode(encoding, errors="ignore")
            except UnicodeDecodeError:
                continue
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    rt = parsed.get("refresh_token") or parsed.get("refreshToken")
                    if isinstance(rt, str) and len(rt) >= 8 and refresh_found is None:
                        refresh_found = rt
                    for key in ("id_token_email", "email", "account", "user_email"):
                        val = parsed.get(key)
                        if isinstance(val, str) and "@" in val and email_found is None:
                            email_found = val
                    id_token = parsed.get("id_token") or parsed.get("idToken")
                    if (
                        isinstance(id_token, str)
                        and id_token.count(".") == 2
                        and email_found is None
                    ):
                        try:
                            payload_b64 = id_token.split(".")[1]
                            padding = "=" * (-len(payload_b64) % 4)
                            payload_raw = base64.urlsafe_b64decode(payload_b64 + padding)
                            payload = json.loads(payload_raw.decode("utf-8", errors="ignore"))
                            if isinstance(payload, dict):
                                val = payload.get("email")
                                if isinstance(val, str) and "@" in val:
                                    email_found = val
                        except (ValueError, TypeError, UnicodeDecodeError):
                            pass
            except (ValueError, TypeError):
                pass

            if email_found is None:
                match = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text)
                if match:
                    email_found = match.group(0)

    return email_found, refresh_found


def _snapshot_files(paths: list[Path]) -> dict[str, str | None]:
    snapshots: dict[str, str | None] = {}
    for path in paths:
        if path.exists() and path.is_file():
            snapshots[str(path)] = base64.b64encode(path.read_bytes()).decode("ascii")
        else:
            snapshots[str(path)] = None
    return snapshots


def _restore_files(snapshots: dict[str, str | None]) -> None:
    for path_str, content_b64 in snapshots.items():
        path = Path(path_str)
        if content_b64 is None:
            if path.exists():
                path.unlink()
        else:
            raw = base64.b64decode(content_b64.encode("ascii"))
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_bytes(raw)
            os.replace(tmp, path)
            if path.read_bytes() != raw:
                raise RuntimeError(f"File write verification failed for {path}")


def _compute_identity_and_hint(
    cred: dict[str, Any] | None,
    token_files: dict[str, str | None] | None,
) -> tuple[str | None, str | None, str]:
    """
    Returns (stable_identity_sha256, exact_fingerprint_sha256, display_hint).
    Computed strictly from Windows Credential Manager blob and antigravity token files.
    """
    exact_hasher = hashlib.sha256()
    has_data = False
    emails: list[str] = []
    refresh_tokens: list[str] = []

    if cred and cred.get("blob_b64"):
        has_data = True
        raw = base64.b64decode(cred["blob_b64"].encode("ascii"))
        exact_hasher.update(b"cred:")
        exact_hasher.update(hashlib.sha256(raw).hexdigest().encode("ascii"))
        exact_hasher.update(b"\n")
        em, rt = _extract_email_and_refresh_from_bytes(raw)
        if em:
            emails.append(em)
        if rt:
            refresh_tokens.append(rt)

    if isinstance(token_files, dict):
        for path_str in sorted(token_files.keys()):
            val = token_files[path_str]
            if val is not None:
                has_data = True
                raw = base64.b64decode(val.encode("ascii"))
                exact_hasher.update(b"file:")
                exact_hasher.update(path_str.lower().encode("utf-8"))
                exact_hasher.update(b":")
                exact_hasher.update(hashlib.sha256(raw).hexdigest().encode("ascii"))
                exact_hasher.update(b"\n")
                em, rt = _extract_email_and_refresh_from_bytes(raw)
                if em:
                    emails.append(em)
                if rt:
                    refresh_tokens.append(rt)

    if not has_data:
        return None, None, "<empty>"

    exact_fp = exact_hasher.hexdigest()
    if refresh_tokens:
        stable_id = hashlib.sha256(
            ("rt:" + "|".join(sorted(set(refresh_tokens)))).encode("utf-8")
        ).hexdigest()
    else:
        stable_id = exact_fp

    if emails:
        hint = emails[0]
    else:
        mode = "cred" if cred else "file"
        hint = f"<{mode}:{stable_id[:12]}>"

    return stable_id, exact_fp, hint


def _load_manifest() -> dict[str, Any]:
    if not MANIFEST_PATH.exists():
        return {"order": [], "active": None, "target_name": DEFAULT_TARGET_NAME}
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def _save_manifest(manifest: dict[str, Any]) -> None:
    _write_json_atomic(MANIFEST_PATH, manifest)


def _profile_path(name: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", name):
        raise ValueError("Profile name must match [A-Za-z0-9_-]{1,40}")
    return PROFILE_DIR / f"{name}.json"


def _resolve_target_name() -> str:
    manifest = _load_manifest()
    saved_target = manifest.get("target_name")
    candidates: list[str] = []
    if saved_target:
        candidates.append(saved_target)
    for t in PREFERRED_TARGETS:
        if t not in candidates:
            candidates.append(t)

    for t in candidates:
        if _read_credential(t) is not None:
            return t

    matches = _enumerate_matching_targets()
    if matches:
        return matches[0]
    return DEFAULT_TARGET_NAME


def get_ordered_accounts() -> list[str]:
    manifest = _load_manifest()
    return [
        name
        for name in manifest.get("order", [])
        if _profile_path(name).exists()
    ]


def load_quota_state() -> dict[str, dict[str, Any]]:
    if not QUOTA_STATE_PATH.exists():
        return {}
    try:
        data = json.loads(QUOTA_STATE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_quota_state(state: dict[str, dict[str, Any]]) -> None:
    _write_json_atomic(QUOTA_STATE_PATH, state)


def mark_account_quota_exhausted(
    name: str,
    retry_after_s: float,
    reason: str = "",
) -> float:
    now = time.time()
    next_check_at = now + max(1.0, float(retry_after_s))
    state = load_quota_state()
    state[name] = {
        "exhausted_at": now,
        "next_check_at": next_check_at,
        "retry_after_s": float(retry_after_s),
        "reason": reason[:300],
    }
    save_quota_state(state)
    return next_check_at


def clear_account_quota_exhausted(name: str) -> None:
    state = load_quota_state()
    if name in state:
        del state[name]
        save_quota_state(state)


def clear_all_quota_states() -> None:
    save_quota_state({})


def get_account_next_check_at(name: str) -> float | None:
    entry = load_quota_state().get(name)
    if not isinstance(entry, dict):
        return None
    val = entry.get("next_check_at")
    return float(val) if isinstance(val, (int, float)) else None


def is_account_in_quota_cooldown(name: str, now: float | None = None) -> bool:
    check_at = get_account_next_check_at(name)
    if check_at is None:
        return False
    current = time.time() if now is None else now
    return check_at > current


def sync_active_account() -> None:
    """Persist refreshed OAuth creds from Windows Credential Manager back to the active profile."""
    manifest = _load_manifest()
    active = manifest.get("active")
    if not active:
        return
    active_path = _profile_path(active)
    if not active_path.exists():
        return

    target_name = _resolve_target_name()
    live_cred = _read_credential(target_name)
    live_files = _snapshot_files(TOKEN_FILE_CANDIDATES)
    live_aux = _snapshot_files(AUX_FILE_CANDIDATES)
    live_id, live_fp, live_hint = _compute_identity_and_hint(live_cred, live_files)
    if not live_id:
        return

    for other_name in manifest.get("order", []):
        if other_name == active:
            continue
        other_path = _profile_path(other_name)
        if not other_path.exists():
            continue
        other_data = json.loads(other_path.read_text(encoding="utf-8"))
        other_id, other_fp, _ = _compute_identity_and_hint(
            other_data.get("credential"), other_data.get("token_files")
        )
        if other_id and (other_id == live_id or (other_fp and other_fp == live_fp)):
            return

    active_data = json.loads(active_path.read_text(encoding="utf-8"))
    active_data["credential"] = live_cred
    active_data["token_files"] = live_files
    active_data["aux_files"] = live_aux
    active_data["identity_sha256"] = live_id
    active_data["email_hint"] = live_hint
    _write_json_atomic(active_path, active_data)


def save_account(name: str, force: bool = False) -> dict[str, Any]:
    target_name = _resolve_target_name()
    cred = _read_credential(target_name)
    token_files = _snapshot_files(TOKEN_FILE_CANDIDATES)
    aux_files = _snapshot_files(AUX_FILE_CANDIDATES)
    live_id, live_fp, hint = _compute_identity_and_hint(cred, token_files)

    if live_id is None:
        found = _enumerate_matching_targets()
        raise RuntimeError(
            f"No live agy credential found at {target_name!r} "
            f"(matching targets={found}). Run 'agy login' first."
        )

    manifest = _load_manifest()
    if not force:
        for existing_name in manifest.get("order", []):
            if existing_name == name:
                continue
            p = _profile_path(existing_name)
            if p.exists():
                existing = json.loads(p.read_text(encoding="utf-8"))
                ex_id, ex_fp, _ = _compute_identity_and_hint(
                    existing.get("credential"), existing.get("token_files")
                )
                if ex_id and (ex_id == live_id or (ex_fp and ex_fp == live_fp)):
                    raise RuntimeError(
                        f"Current live login is IDENTICAL to already-saved profile "
                        f"'{existing_name}' ({hint}). Run 'agy logout' then 'agy login' "
                        f"with a different Google account before saving '{name}'."
                    )

    profile = {
        "name": name,
        "email_hint": hint,
        "identity_sha256": live_id,
        "credential": cred,
        "token_files": token_files,
        "aux_files": aux_files,
    }
    _write_json_atomic(_profile_path(name), profile)

    order: list[str] = list(manifest.get("order", []))
    if name not in order:
        order.append(name)
    manifest["order"] = order
    manifest["active"] = name
    manifest["target_name"] = target_name
    _save_manifest(manifest)
    clear_account_quota_exhausted(name)
    return profile


def list_accounts() -> list[dict[str, Any]]:
    manifest = _load_manifest()
    target_name = _resolve_target_name()
    live_cred = _read_credential(target_name)
    live_files = _snapshot_files(TOKEN_FILE_CANDIDATES)
    live_id, live_fp, _ = _compute_identity_and_hint(live_cred, live_files)
    quota_state = load_quota_state()
    now = time.time()

    rows: list[dict[str, Any]] = []
    any_matched = False

    for name in manifest.get("order", []):
        p = _profile_path(name)
        if not p.exists():
            continue
        data = json.loads(p.read_text(encoding="utf-8"))
        cred = data.get("credential")
        tfiles = data.get("token_files")
        prof_id, prof_fp, computed_hint = _compute_identity_and_hint(cred, tfiles)
        q_entry = quota_state.get(name) or {}
        next_check = q_entry.get("next_check_at")
        in_cooldown = isinstance(next_check, (int, float)) and next_check > now
        is_live = bool(
            live_id and prof_id and (prof_id == live_id or (live_fp and prof_fp == live_fp))
        )
        if is_live:
            any_matched = True
        storage_label = (
            cred.get("target_name", target_name)
            if isinstance(cred, dict)
            else "token-file"
        )
        rows.append(
            {
                "name": name,
                "email_hint": computed_hint,
                "identity_sha256": prof_id,
                "is_live": is_live,
                "target_name": storage_label,
                "in_cooldown": in_cooldown,
                "next_check_at": (
                    float(next_check) if isinstance(next_check, (int, float)) else None
                ),
            }
        )

    if not any_matched and manifest.get("active"):
        for row in rows:
            if row["name"] == manifest["active"]:
                row["is_live"] = True
                break

    return rows


def get_active_account_name() -> str | None:
    for row in list_accounts():
        if row["is_live"]:
            return row["name"]
    manifest = _load_manifest()
    return manifest.get("active")


def use_account(name: str, *, sync_current: bool = True) -> dict[str, Any]:
    p = _profile_path(name)
    if not p.exists():
        raise FileNotFoundError(f"Profile '{name}' does not exist in {PROFILE_DIR}")

    if sync_current:
        try:
            current = get_active_account_name()
            if current and current != name:
                sync_active_account()
        except Exception as exc:
            print(f"[WARN] sync_active_account failed before switching: {exc}", file=sys.stderr)

    profile = json.loads(p.read_text(encoding="utf-8"))

    cred = profile.get("credential")
    if cred is not None:
        _write_credential(cred)
    token_files = profile.get("token_files")
    if isinstance(token_files, dict):
        _restore_files(token_files)
    aux_files = profile.get("aux_files")
    if isinstance(aux_files, dict):
        _restore_files(aux_files)

    manifest = _load_manifest()
    manifest["active"] = name
    if isinstance(cred, dict) and cred.get("target_name"):
        manifest["target_name"] = cred["target_name"]
    _save_manifest(manifest)

    _, _, hint = _compute_identity_and_hint(cred, token_files)
    profile["email_hint"] = hint
    return profile


def rotate_to_ready_account(
    exclude: set[str] | None = None,
    now: float | None = None,
) -> str | None:
    order = get_ordered_accounts()
    if not order:
        return None

    current_time = time.time() if now is None else now
    excluded = set(exclude or ())
    active = get_active_account_name()

    if active in order:
        start = order.index(active)
        candidates = order[start + 1 :] + order[:start]
    else:
        candidates = order

    for candidate in candidates:
        if candidate in excluded:
            continue
        if is_account_in_quota_cooldown(candidate, now=current_time):
            continue
        use_account(candidate)
        return candidate

    return None


def get_due_or_earliest_quota_accounts(
    exclude: set[str] | None = None,
    now: float | None = None,
) -> tuple[list[str], float | None]:
    order = get_ordered_accounts()
    excluded = set(exclude or ())
    current_time = time.time() if now is None else now

    active = get_active_account_name()
    if active in order:
        start = order.index(active)
        ordered = order[start + 1 :] + order[: start + 1]
    else:
        ordered = order

    due: list[str] = []
    earliest_future: float | None = None

    for name in ordered:
        if name in excluded:
            continue
        next_check = get_account_next_check_at(name)
        if next_check is None or next_check <= current_time:
            due.append(name)
        else:
            if earliest_future is None or next_check < earliest_future:
                earliest_future = next_check

    return due, earliest_future


def rotate_account(tried: set[str] | None = None) -> str | None:
    excluded = set(tried or ())
    active = get_active_account_name()
    if active:
        excluded.add(active)
    return rotate_to_ready_account(exclude=excluded)


def verify_accounts(*, probe: bool = False, model: str = "gemini-4-hydrogen-low") -> int:
    rows = list_accounts()
    if not rows:
        print("FAIL: No saved accounts found.")
        return 1

    has_error = False
    seen_ids: dict[str, str] = {}
    for row in rows:
        ident = row.get("identity_sha256")
        if not ident:
            print(f"FAIL: Profile '{row['name']}' has empty credentials.")
            has_error = True
        elif ident in seen_ids:
            print(
                f"FAIL: Profile '{row['name']}' has the EXACT SAME login token as "
                f"'{seen_ids[ident]}' ({row['email_hint']}).\n"
                f"      Fix: run 'agy logout', 'agy login' with a different account, "
                f"then 'uv run python scripts/agy_accounts.py save {row['name']} --force'"
            )
            has_error = True
        else:
            seen_ids[ident] = row["name"]
            print(
                f"DISTINCT OK: {row['name']:<10}  {row['email_hint']:<32}  [{row['target_name']}]"
            )

    if has_error:
        return 2

    if not probe:
        print(f"VERIFIED: All {len(rows)} accounts are non-empty and distinct.")
        return 0

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from agy_error_guard import classify_agy_result

    original_active = get_active_account_name()
    first_ok: str | None = None
    auth_failures = 0

    for row in rows:
        name = row["name"]
        use_account(name, sync_current=False)
        cmd = [
            "agy",
            "--model",
            model,
            "--dangerously-skip-permissions",
            "--output-format",
            "json",
            "-p",
            "Reply with only the word OK.",
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
            )
            outcome = classify_agy_result(proc.returncode, proc.stdout, proc.stderr)
        except subprocess.TimeoutExpired:
            print(f"PROBE TIMEOUT: {name} ({row['email_hint']})")
            continue

        if outcome.kind == "OK":
            clear_account_quota_exhausted(name)
            sync_active_account()
            if first_ok is None:
                first_ok = name
            print(f"PROBE PASS:    {name:<10}  {row['email_hint']:<32} -> OK")
        elif outcome.kind == "QUOTA_EXCEEDED":
            print(
                f"PROBE QUOTA:   {name:<10}  {row['email_hint']:<32} "
                "-> currently exhausted (will auto-wait)"
            )
        elif outcome.kind == "AUTH_ERROR":
            auth_failures += 1
            print(
                f"PROBE AUTHERR: {name:<10}  {row['email_hint']:<32} "
                f"-> {outcome.error_summary[:180]}"
            )
        else:
            print(
                f"PROBE OTHER:   {name:<10}  {row['email_hint']:<32} "
                f"-> {outcome.kind}: {outcome.error_summary[:180]}"
            )

    restore_target = first_ok or original_active or rows[0]["name"]
    use_account(restore_target, sync_current=False)
    print(f"Active account set to '{restore_target}'.")

    if auth_failures > 0:
        print("FAIL: One or more accounts failed authentication. Re-login and re-save them.")
        return 3
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Manage multiple Google accounts for Antigravity CLI (agy) on Windows."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_save = sub.add_parser("save", help="Snapshot current agy login under a profile name")
    p_save.add_argument("name", help="Profile label, e.g. acc1, acc2, acc3")
    p_save.add_argument("--force", action="store_true", help="Allow overwriting/duplicate hash")

    sub.add_parser("list", help="List saved accounts, active login, and quota cooldown status")

    p_use = sub.add_parser("use", help="Activate a saved account profile")
    p_use.add_argument("name", help="Profile label to activate")

    p_rot = sub.add_parser("rotate", help="Switch to the next ready account profile")
    p_rot.add_argument("--tried", default="", help="Comma-separated profile names to skip")

    p_ver = sub.add_parser(
        "verify",
        help="Verify all saved accounts are distinct and optionally probe live auth",
    )
    p_ver.add_argument(
        "--probe",
        action="store_true",
        help="Run a live 1-word agy probe on every saved account",
    )
    p_ver.add_argument("--model", default="gemini-4-hydrogen-low", help="Model to use for --probe")

    sub.add_parser("reset-quota", help="Clear saved quota cooldown timers for all accounts")
    sub.add_parser("inspect", help="Inspect matching Windows Credential Manager targets")

    args = parser.parse_args()

    if args.cmd == "inspect":
        targets = _enumerate_matching_targets()
        print("Matching agy Credential Manager targets:", targets)
        for t in targets:
            rec = _read_credential(t)
            if rec:
                _, _, hint = _compute_identity_and_hint(rec, None)
                print(f"  - {t} (size={rec['blob_size']}B, hint={hint})")
        return 0

    if args.cmd == "save":
        prof = save_account(args.name, force=args.force)
        print(f"Saved profile '{prof['name']}' (hint={prof['email_hint']}) -> {PROFILE_DIR}")
        return 0

    if args.cmd == "list":
        rows = list_accounts()
        if not rows:
            print("No saved accounts yet. Run: uv run python scripts/agy_accounts.py save acc1")
            return 0
        for row in rows:
            marker = "* ACTIVE" if row["is_live"] else "        "
            if row["in_cooldown"] and row["next_check_at"]:
                dt_str = datetime.fromtimestamp(row["next_check_at"]).strftime("%Y-%m-%d %H:%M:%S")
                q_status = f"COOLDOWN until {dt_str}"
            else:
                q_status = "READY"
            print(
                f"{marker}  {row['name']:<10}  {q_status:<30}  "
                f"{row['email_hint']:<32}  [{row['target_name']}]"
            )
        return 0

    if args.cmd == "use":
        prof = use_account(args.name)
        print(f"Switched live agy account to '{prof['name']}' ({prof['email_hint']})")
        return 0

    if args.cmd == "rotate":
        tried = {x.strip() for x in args.tried.split(",") if x.strip()}
        nxt = rotate_account(tried)
        if nxt is None:
            print("No remaining ready accounts to rotate to.", file=sys.stderr)
            return 2
        print(f"Rotated live agy account to '{nxt}'")
        return 0

    if args.cmd == "verify":
        return verify_accounts(probe=args.probe, model=args.model)

    if args.cmd == "reset-quota":
        clear_all_quota_states()
        print("Cleared all saved quota cooldown timers.")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
