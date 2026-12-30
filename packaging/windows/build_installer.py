"""Stage and build the unsigned Windows installer and portable bundle (`shell=False`)."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

FORBIDDEN_DIR_NAMES: frozenset[str] = frozenset(
    {
        "__pycache__",
        ".audit-sandbox",
        "data",
        "logs",
        "runs",
        ".git",
        ".venv",
        "node_modules",
    }
)
# Inside the isolated Python runtime, packages like espeakng_loader/tzdata ship
# legitimate asset directories named `data`. Still block all secrets/logs/DBs.
PYTHON_FORBIDDEN_DIR_NAMES: frozenset[str] = frozenset(
    {
        "__pycache__",
        ".audit-sandbox",
        "logs",
        "runs",
        ".git",
        ".venv",
        "node_modules",
    }
)
FORBIDDEN_FILE_NAMES: frozenset[str] = frozenset(
    {
        ".env",
        ".honeytoken.env",
        "sushi.db",
        "user.md",
        "honeytokens.json",
    }
)
FORBIDDEN_SUFFIXES: tuple[str, ...] = (
    ".pyc",
    ".pyo",
    ".db",
    ".db-shm",
    ".db-wal",
    ".sqlite",
    ".sqlite3",
    ".log",
    ".pdb",
    ".pem",
    ".key",
    ".pfx",
    ".p12",
)

CONFIG_BUNDLE_FILES: tuple[str, ...] = (
    "SOUL.md",
    "USER.md.template",
    "style_profile.md",
)
MODEL_BUNDLE_FILES: tuple[str, ...] = (
    "silero_vad.onnx",
    "en_US-lessac-low.onnx",
    "en_US-lessac-low.onnx.json",
)
PYTHON_STDLIB_EXCLUDES: frozenset[str] = frozenset(
    {
        "__pycache__",
        "site-packages",
        "test",
        "tests",
        "idlelib",
        "tkinter",
        "turtledemo",
        "ensurepip",
        "lib2to3",
        "pydoc_data",
    }
)
SITE_PKG_DEV_PREFIXES: tuple[str, ...] = (
    "pytest",
    "_pytest",
    "pluggy",
    "iniconfig",
    "mypy",
    "mypyc",
    "ruff",
    "maturin",
    "coverage",
    "cv2",
    "opencv_python_headless",
    "sushi-",
    "sushi.",
    "__editable__",
)
STANDALONE_YTDLP_MIN_BYTES = 1_000_000


def _read_project_version(repo_root: Path) -> str:
    """Read `[project].version` from `pyproject.toml`."""
    pyproject_path = repo_root / "pyproject.toml"
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    project = data.get("project", {})
    version = str(project.get("version", "2.0.0")).strip()
    return version or "2.0.0"


def _is_forbidden_path(name: str, *, is_dir: bool = False, in_python: bool = False) -> bool:
    """Return True if a file or directory name must never enter a release bundle."""
    lowered = name.lower()
    if is_dir:
        blocked = PYTHON_FORBIDDEN_DIR_NAMES if in_python else FORBIDDEN_DIR_NAMES
        return lowered in blocked
    if lowered == ".env.example":
        return False
    if lowered in FORBIDDEN_FILE_NAMES or lowered.startswith(".env."):
        return True
    return lowered.endswith(FORBIDDEN_SUFFIXES)


def _copy_ignore(_directory: str, names: list[str]) -> set[str]:
    """Ignore callback for `shutil.copytree` enforcing secret/artifact exclusions."""
    ignored: set[str] = set()
    directory_path = Path(_directory)
    for name in names:
        candidate = directory_path / name
        if _is_forbidden_path(name, is_dir=candidate.is_dir()):
            ignored.add(name)
    return ignored


def _copy_stdlib_ignore(directory: str, names: list[str]) -> set[str]:
    """Ignore callback for copying CPython `Lib/` without tests or GUI/dev bloat."""
    ignored: set[str] = set()
    dir_path = Path(directory)
    for name in names:
        lowered = name.lower()
        cand = dir_path / name
        if lowered in PYTHON_STDLIB_EXCLUDES or _is_forbidden_path(
            name, is_dir=cand.is_dir(), in_python=True
        ):
            ignored.add(name)
    return ignored


def _copy_site_packages_ignore(directory: str, names: list[str]) -> set[str]:
    """Ignore callback for `.venv/Lib/site-packages/` dropping dev/opt-in bloat."""
    ignored: set[str] = set()
    dir_path = Path(directory)
    is_top = dir_path.name.lower() == "site-packages"
    for name in names:
        lowered = name.lower()
        cand = dir_path / name
        if is_top and (
            lowered.startswith(SITE_PKG_DEV_PREFIXES) or lowered == "_sushi.pth"
        ):
            ignored.add(name)
            continue
        if _is_forbidden_path(name, is_dir=cand.is_dir(), in_python=True):
            ignored.add(name)
    return ignored


def assert_stage_clean(stage_dir: Path) -> None:
    """Fail closed if any secret, local DB, log, or audit sandbox artifact is staged."""
    violations: list[str] = []
    for item in stage_dir.rglob("*"):
        rel = item.relative_to(stage_dir)
        in_python = bool(rel.parts) and rel.parts[0].lower() == "python"
        if _is_forbidden_path(item.name, is_dir=item.is_dir(), in_python=in_python):
            violations.append(str(rel))
    if violations:
        preview = ", ".join(sorted(violations)[:10])
        raise RuntimeError(f"Refusing to package forbidden files in stage dir: {preview}")


def _resolve_venv_python_info(repo_root: Path) -> tuple[Path, Path, str]:
    """Return `(base_prefix, site_packages, major_minor)` for the repo's Python runtime."""
    venv_py = repo_root / ".venv" / "Scripts" / "python.exe"
    probe_exe = str(venv_py) if venv_py.is_file() else sys.executable
    proc = subprocess.run(
        [
            probe_exe,
            "-c",
            (
                "import json, sys, sysconfig; "
                "print(json.dumps({"
                "'base_prefix': sys.base_prefix, "
                "'purelib': sysconfig.get_path('purelib'), "
                "'xy': f'{sys.version_info.major}{sys.version_info.minor}'"
                "}))"
            ),
        ],
        capture_output=True,
        text=True,
        shell=False,
        check=True,
    )
    info = json.loads(proc.stdout.strip())
    return Path(info["base_prefix"]), Path(info["purelib"]), str(info["xy"])


def _stage_isolated_python(stage_dir: Path, repo_root: Path) -> Path:
    """Stage an isolated CPython runtime + production `.venv` packages into `stage/python`."""
    base_prefix, site_packages, xy = _resolve_venv_python_info(repo_root)
    py_dest = stage_dir / "python"
    py_dest.mkdir(parents=True, exist_ok=True)

    runtime_files = (
        "python.exe",
        "pythonw.exe",
        "python3.dll",
        f"python{xy}.dll",
        "vcruntime140.dll",
        "vcruntime140_1.dll",
        "LICENSE.txt",
    )
    for fname in runtime_files:
        src = base_prefix / fname
        if src.is_file():
            shutil.copy2(src, py_dest / fname)

    dlls_src = base_prefix / "DLLs"
    if dlls_src.is_dir():
        def _dll_ignore(directory: str, names: list[str]) -> set[str]:
            skip: set[str] = set()
            d = Path(directory)
            for n in names:
                nl = n.lower()
                if nl.startswith(("tcl", "tk", "_tkinter", "_test")) or _is_forbidden_path(
                    n, is_dir=(d / n).is_dir(), in_python=True
                ):
                    skip.add(n)
            return skip

        shutil.copytree(dlls_src, py_dest / "DLLs", ignore=_dll_ignore)

    lib_src = base_prefix / "Lib"
    if lib_src.is_dir():
        shutil.copytree(lib_src, py_dest / "Lib", ignore=_copy_stdlib_ignore)

    if site_packages.is_dir():
        shutil.copytree(
            site_packages,
            py_dest / "Lib" / "site-packages",
            ignore=_copy_site_packages_ignore,
        )

    # Remove any editable `.pth` files that point back at the builder's checkout
    sp_dest = py_dest / "Lib" / "site-packages"
    if sp_dest.is_dir():
        for pth in list(sp_dest.glob("*.pth")):
            text = pth.read_text(encoding="utf-8", errors="ignore")
            if str(repo_root).lower() in text.lower() or "sushi v2" in text.lower():
                pth.unlink()

    # Isolated `pythonXY._pth` locks module resolution to the bundled runtime + `../src`
    pth_file = py_dest / f"python{xy}._pth"
    pth_file.write_text(
        ".\nDLLs\nLib\nLib/site-packages\n../src\nimport site\n",
        encoding="utf-8",
    )
    print(f"[build_installer] Staged isolated Python {xy} runtime at {py_dest}")
    return py_dest


def _stage_config_and_models(stage_dir: Path, repo_root: Path) -> tuple[list[str], list[str]]:
    """Copy clean config templates and required ONNX voice/VAD models only."""
    cfg_src = repo_root / "config"
    cfg_dest = stage_dir / "config"
    cfg_dest.mkdir(parents=True, exist_ok=True)
    staged_cfg: list[str] = []
    for name in CONFIG_BUNDLE_FILES:
        src = cfg_src / name
        if src.is_file():
            shutil.copy2(src, cfg_dest / name)
            staged_cfg.append(name)
        else:
            print(f"[build_installer] WARN: missing config template {src}")

    models_src = repo_root / "data" / "models"
    models_dest = stage_dir / "models"
    models_dest.mkdir(parents=True, exist_ok=True)
    staged_models: list[str] = []
    for name in MODEL_BUNDLE_FILES:
        src = models_src / name
        if src.is_file():
            shutil.copy2(src, models_dest / name)
            staged_models.append(name)
        else:
            print(f"[build_installer] WARN: missing model asset {src}")
    return staged_cfg, staged_models


def _resolve_real_binary(name: str) -> Path | None:
    """Locate a binary on PATH and resolve Windows symlinks/reparse points."""
    hit = shutil.which(name) or shutil.which(f"{name}.exe")
    if not hit:
        return None
    p = Path(hit)
    try:
        resolved = p.resolve(strict=True)
        return resolved if resolved.is_file() else p
    except OSError:
        return p if p.is_file() else None


def _check_or_bundle_media_tools(stage_dir: Path, *, bundle: bool) -> None:
    """Check `ffmpeg.exe` & `yt-dlp.exe`; optionally bundle standalone binaries into `stage/bin`."""
    bin_dir = stage_dir / "bin"
    for tool in ("ffmpeg", "yt-dlp"):
        found = _resolve_real_binary(tool)
        if not found:
            print(
                f"[build_installer] Media tool '{tool}.exe' not found — "
                "Sushi will fall back gracefully (httpx captions / host PATH)."
            )
            continue
        size_mb = found.stat().st_size / (1024 * 1024)
        is_pip_shim = tool == "yt-dlp" and found.stat().st_size < STANDALONE_YTDLP_MIN_BYTES
        if is_pip_shim:
            print(
                f"[build_installer] Media tool '{tool}.exe' at {found} "
                f"({size_mb:.2f} MB) is a host Python pip shim — skipping copy "
                "(clean PCs use httpx captions or a standalone yt-dlp.exe on PATH)."
            )
            continue
        if bundle:
            bin_dir.mkdir(parents=True, exist_ok=True)
            dest = bin_dir / f"{tool}.exe"
            shutil.copy2(found, dest)
            print(f"[build_installer] Bundled {dest.name} ({size_mb:.2f} MB) from {found}")
        else:
            print(
                f"[build_installer] Detected optional '{tool}.exe' ({size_mb:.2f} MB) at {found}. "
                "Pass --bundle-media-tools to bundle it into bin/."
            )


def _find_iscc() -> str | None:
    """Locate Inno Setup 6 compiler (`ISCC.exe`) without invoking a shell."""
    found = shutil.which("iscc") or shutil.which("ISCC")
    if found:
        return found
    candidates = (
        Path.home() / "AppData" / "Local" / "Programs" / "Inno Setup 6" / "ISCC.exe",
        Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
        Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
        Path(r"C:\ProgramData\chocolatey\bin\ISCC.exe"),
        Path.home() / "scoop" / "apps" / "innosetup" / "current" / "ISCC.exe",
    )
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return None


def _sha256_hex(path: Path) -> str:
    """Compute lowercase SHA-256 hex digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _build_portable_zip(
    *,
    stage_dir: Path,
    installer_exe: Path,
    launcher_bin: Path,
    zip_path: Path,
) -> Path:
    """Create a clean portable release archive excluding all forbidden local data."""
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(
        zip_path, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
    ) as zf:
        if installer_exe.is_file():
            zf.write(installer_exe, arcname=installer_exe.name)
        if launcher_bin.is_file():
            zf.write(launcher_bin, arcname=launcher_bin.name)
        for item in sorted(stage_dir.rglob("*")):
            if not item.is_file():
                continue
            rel = item.relative_to(stage_dir)
            in_python = bool(rel.parts) and rel.parts[0].lower() == "python"
            blocked_dirs = PYTHON_FORBIDDEN_DIR_NAMES if in_python else FORBIDDEN_DIR_NAMES
            if any(
                _is_forbidden_path(part, is_dir=False, in_python=in_python)
                for part in rel.parts
            ):
                raise RuntimeError(
                    f"Refusing to add forbidden file to portable archive: {rel}"
                )
            if any(part.lower() in blocked_dirs for part in rel.parts[:-1]):
                raise RuntimeError(
                    f"Refusing to add forbidden directory entry to archive: {rel}"
                )
            zf.write(item, arcname=str(Path("stage") / rel))
    return zip_path


def _write_checksums(dist_dir: Path, artifacts: list[Path]) -> Path:
    """Write `SHA256SUMS.txt` covering all existing release artifacts."""
    sums_path = dist_dir / "SHA256SUMS.txt"
    lines = [
        f"{_sha256_hex(path)}  {path.name}"
        for path in artifacts
        if path.is_file()
    ]
    sums_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return sums_path


def stage_windows_bundle(
    *,
    repo_root: Path = REPO_ROOT,
    out_dir: Path | None = None,
    dry_run: bool = False,
    skip_python: bool = False,
    bundle_media_tools: bool = False,
) -> dict[str, Path]:
    """Compute or populate the Windows installer stage directory and release artifacts."""
    version = _read_project_version(repo_root)
    dist_dir = out_dir or (repo_root / "dist" / "windows")
    stage_dir = dist_dir / "stage"
    launcher_target = repo_root / "rust" / "sushi_launcher" / "target" / "release"
    launcher_bin = launcher_target / "sushi_launcher.exe"
    setup_bin = launcher_target / "sushi_setup.exe"
    installer_exe = dist_dir / "SushiSetup.exe"
    portable_zip = dist_dir / f"Sushi-{version}-win64-portable.zip"
    checksums_file = dist_dir / "SHA256SUMS.txt"

    plan = {
        "dist_dir": dist_dir,
        "stage_dir": stage_dir,
        "python_dir": stage_dir / "python",
        "config_dir": stage_dir / "config",
        "models_dir": stage_dir / "models",
        "launcher_bin": launcher_bin,
        "setup_bin": setup_bin,
        "installer_exe": installer_exe,
        "portable_zip": portable_zip,
        "checksums_file": checksums_file,
    }
    if dry_run:
        return plan

    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    stage_dir.mkdir(parents=True, exist_ok=True)

    if launcher_bin.is_file():
        shutil.copy2(launcher_bin, stage_dir / "sushi_launcher.exe")
    if setup_bin.is_file():
        shutil.copy2(setup_bin, stage_dir / "sushi_setup.exe")
    ico = repo_root / "src" / "sushi" / "server" / "static" / "sushi.ico"
    if ico.is_file():
        shutil.copy2(ico, stage_dir / "sushi.ico")

    scripts_dest = stage_dir / "scripts"
    scripts_dest.mkdir(parents=True, exist_ok=True)
    task_ps1 = repo_root / "scripts" / "install_session1_task.ps1"
    if task_ps1.is_file():
        shutil.copy2(task_ps1, scripts_dest / "install_session1_task.ps1")

    if not skip_python:
        _stage_isolated_python(stage_dir, repo_root)

    src_dest = stage_dir / "src" / "sushi"
    shutil.copytree(
        repo_root / "src" / "sushi",
        src_dest,
        ignore=_copy_ignore,
    )

    native_pkg = repo_root / "rust" / "sushi_native" / "python" / "sushi_native"
    if native_pkg.is_dir():
        shutil.copytree(
            native_pkg,
            stage_dir / "src" / "sushi_native",
            ignore=_copy_ignore,
        )

    _stage_config_and_models(stage_dir, repo_root)
    _check_or_bundle_media_tools(stage_dir, bundle=bundle_media_tools)

    for doc_name in ("pyproject.toml", ".env.example", "LICENSE", "README.md", "CHANGELOG.md"):
        src_file = repo_root / doc_name
        if src_file.is_file():
            shutil.copy2(src_file, stage_dir / doc_name)

    assert_stage_clean(stage_dir)

    iscc = _find_iscc()
    iss_path = repo_root / "packaging" / "windows" / "SushiSetup.iss"
    if iscc and iss_path.is_file():
        proc = subprocess.run(
            [iscc, f"/DMyAppVersion={version}", str(iss_path)],
            cwd=repo_root,
            shell=False,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Inno Setup failed with exit code {proc.returncode}")
    elif setup_bin.is_file():
        print(
            "[build_installer] Inno Setup (ISCC.exe) not found; "
            "using native sushi_setup.exe bootstrapper + complete portable zip archive."
        )
        shutil.copy2(setup_bin, installer_exe)

    _build_portable_zip(
        stage_dir=stage_dir,
        installer_exe=installer_exe,
        launcher_bin=launcher_bin,
        zip_path=portable_zip,
    )
    _write_checksums(dist_dir, [installer_exe, portable_zip, launcher_bin])

    return plan


def main(argv: list[str] | None = None) -> int:
    """Build or dry-run the unsigned Windows `.exe` installer and portable release pipeline."""
    parser = argparse.ArgumentParser(
        description="Build unsigned Windows SushiSetup.exe and portable release archive"
    )
    parser.add_argument("--dry-run", action="store_true", help="Print build plan without building.")
    parser.add_argument("--skip-cargo", action="store_true", help="Skip cargo release build.")
    parser.add_argument(
        "--skip-python",
        action="store_true",
        help="Skip bundling the isolated CPython runtime and site-packages.",
    )
    parser.add_argument(
        "--bundle-media-tools",
        action="store_true",
        help="Bundle resolved ffmpeg.exe (and standalone yt-dlp.exe) into stage/bin/.",
    )
    args = parser.parse_args(argv)

    if not args.dry_run and not args.skip_cargo:
        cargo = shutil.which("cargo")
        if not cargo:
            raise RuntimeError("cargo is required to build rust/sushi_launcher.")
        manifest = REPO_ROOT / "rust" / "sushi_launcher" / "Cargo.toml"
        proc = subprocess.run(
            [cargo, "build", "--release", "--manifest-path", str(manifest)],
            cwd=REPO_ROOT,
            shell=False,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"cargo build failed with exit code {proc.returncode}")

    plan = stage_windows_bundle(
        dry_run=bool(args.dry_run),
        skip_python=bool(args.skip_python),
        bundle_media_tools=bool(args.bundle_media_tools),
    )
    for k, v in plan.items():
        print(f"{k}={v}")

    if not args.dry_run:
        sums_path = plan["checksums_file"]
        if sums_path.is_file():
            print("\nSHA256SUMS.txt:")
            print(sums_path.read_text(encoding="utf-8").strip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
