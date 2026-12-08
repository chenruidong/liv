"""Check and sync vendored ``src/liv/web/remote/`` against ``ptr`` (Phone To Remote)."""
from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

VENDOR_DIR = Path(__file__).resolve().parent / "web" / "remote"
DEFAULT_PTR_DIR = Path.home() / "code" / "ptr"
DEFAULT_SLIDES_REMOTE_DIR = DEFAULT_PTR_DIR
_LEGACY_SLIDES_REMOTE_DIR = Path.home() / "code" / "slides-remote"
_SENTINEL = object()


def resolve_ptr_dir() -> Path | None:
    """Find a local ``ptr`` checkout or Homebrew ``ptr`` installation containing ``remote.js``."""
    for candidate in (
        DEFAULT_PTR_DIR,
        Path("/opt/homebrew/opt/ptr/libexec"),
        Path("/opt/homebrew/opt/ptr/share/ptr"),
        Path("/usr/local/opt/ptr/libexec"),
        Path("/usr/local/opt/ptr/share/ptr"),
        _LEGACY_SLIDES_REMOTE_DIR,
    ):
        if (candidate / "remote.js").is_file():
            return candidate
    if ptr_bin := shutil.which("ptr"):
        try:
            res = subprocess.run(
                [ptr_bin, "path", "root"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                p = Path(res.stdout.strip())
                if (p / "remote.js").is_file():
                    return p
        except (OSError, subprocess.SubprocessError):
            pass
    return None


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_sync(
    slides_remote_dir: Path | str | None = _SENTINEL,  # type: ignore[assignment]
    vendor_dir: Path | str | None = None,
) -> dict:
    """Compare vendored ``remote.js`` (and ``LICENSE``) against ``ptr`` / ``slides_remote_dir``.

    Returns ``{"status": "missing", "in_sync": None, ...}`` gracefully when no source directory is found.
    """
    vdir = Path(vendor_dir) if vendor_dir is not None else VENDOR_DIR
    v_remote = vdir / "remote.js"
    v_license = vdir / "LICENSE"
    vendor_sha = _sha256(v_remote) if v_remote.is_file() else None

    resolved_src = resolve_ptr_dir() if slides_remote_dir is _SENTINEL else slides_remote_dir
    if resolved_src is None:
        return {
            "status": "missing",
            "in_sync": None,
            "vendor_sha256": vendor_sha,
            "source_sha256": None,
            "license_in_sync": None,
        }

    sdir = Path(resolved_src)
    s_remote = sdir / "remote.js"
    if not sdir.is_dir() or not s_remote.is_file():
        return {
            "status": "missing",
            "in_sync": None,
            "vendor_sha256": vendor_sha,
            "source_sha256": None,
            "license_in_sync": None,
        }

    source_sha = _sha256(s_remote)
    if vendor_sha is None:
        return {
            "status": "unvendored",
            "in_sync": False,
            "vendor_sha256": None,
            "source_sha256": source_sha,
            "license_in_sync": False,
        }

    remote_match = vendor_sha == source_sha
    s_license = sdir / "LICENSE"
    if s_license.is_file():
        license_match = v_license.is_file() and _sha256(v_license) == _sha256(s_license)
    else:
        license_match = True

    in_sync = remote_match and license_match
    return {
        "status": "ok" if in_sync else "out_of_sync",
        "in_sync": in_sync,
        "vendor_sha256": vendor_sha,
        "source_sha256": source_sha,
        "license_in_sync": license_match,
    }


def _git_meta(src_dir: Path) -> tuple[str, str, str]:
    def _run(*args: str) -> str:
        try:
            res = subprocess.run(
                ["git", "-C", str(src_dir), *args],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            return res.stdout.strip() if res.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError):
            return ""

    commit = _run("rev-parse", "HEAD") or "unknown"
    tag = _run("describe", "--tags", "--always") or (commit[:7] if commit != "unknown" else "unknown")
    date = _run("log", "-1", "--format=%ci") or "unknown"
    return commit, tag, date


def sync_from(src_dir: Path | str, vendor_dir: Path | str | None = None) -> dict:
    """Copy ``remote.js`` and ``LICENSE`` from ``src_dir`` into ``vendor_dir`` and write ``VERSION``."""
    sdir = Path(src_dir)
    s_remote = sdir / "remote.js"
    if not s_remote.is_file():
        raise FileNotFoundError(f"remote.js not found in {sdir}")

    vdir = Path(vendor_dir) if vendor_dir is not None else VENDOR_DIR
    vdir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(s_remote, vdir / "remote.js")

    s_license = sdir / "LICENSE"
    if s_license.is_file():
        shutil.copyfile(s_license, vdir / "LICENSE")

    sha = _sha256(vdir / "remote.js")
    commit, tag, date = _git_meta(sdir)
    version_text = (
        f"source: {sdir.name}\n"
        f"commit: {commit}\n"
        f"tag: {tag}\n"
        f"date: {date}\n"
        f"remote_js_sha256: {sha}\n"
    )
    (vdir / "VERSION").write_text(version_text, encoding="utf-8")
    return check_sync(sdir, vdir)
