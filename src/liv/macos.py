"""macOS ``Liv.app`` droplet builder (SPEC §6.1).

Builds a ``.app`` bundle registered with ``LSHandlerRank = Alternate`` for ``.html`` / ``.htm``
(``public.html``) so double-clicking an ``.html`` deck continues opening the default browser to
present, while right-click **Open With → Liv** launches ``liv open <file>`` in the editor.
"""
from __future__ import annotations

import os
import plistlib
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BUNDLE_ID = "io.github.chenruidong.liv"


def stable_python_exe(python_exe: str | Path | None = None) -> str:
    """Return a version-stable Python path for persisted launchers.

    Under Homebrew, ``sys.executable`` resolves into a versioned Cellar path such as
    ``/opt/homebrew/Cellar/liv/0.2.1/libexec/bin/python`` which disappears on ``brew upgrade``.
    When the corresponding ``<prefix>/opt/<formula>/...`` symlink exists, rewrite to it
    (preferring ``python`` / ``python3`` over ``python3.X`` so Python minor-version bumps survive too).
    """
    raw = str(python_exe or sys.executable)
    parts = Path(raw).parts
    if "Cellar" in parts:
        idx = parts.index("Cellar")
        if len(parts) >= idx + 4:
            prefix = Path(*parts[:idx])
            formula = parts[idx + 1]
            rest = parts[idx + 3:]
            candidate = prefix / "opt" / formula / Path(*rest)
            candidates = (
                [candidate.with_name("python"), candidate.with_name("python3"), candidate]
                if candidate.name.startswith("python3.")
                else [candidate]
            )
            for c in candidates:
                if os.access(c, os.X_OK):
                    return str(c)
    return raw


def editable_src_dir(module_file: str | Path = __file__) -> Path | None:
    """Return the editable ``src/`` directory containing ``liv``, or ``None`` for site-packages installs."""
    raw_src = Path(module_file).resolve().parents[1]
    if any(part in ("site-packages", "dist-packages") for part in raw_src.parts):
        return None
    return raw_src

DOCUMENT_TYPES = [
    {
        "CFBundleTypeName": "HTML Document",
        "CFBundleTypeExtensions": ["html", "htm"],
        "LSItemContentTypes": ["public.html"],
        "CFBundleTypeRole": "Editor",
        "LSHandlerRank": "Alternate",
    }
]


def _applescript_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def applescript_source(python_exe: str, src_dir: str | Path | None = None) -> str:
    """Return the AppleScript droplet handling Finder ``on open`` and ``on run``."""
    env_prefix = f"PYTHONPATH={shlex.quote(str(src_dir))} " if src_dir else ""
    cmd_base = f"{env_prefix}{shlex.quote(python_exe)} -m liv open"
    escaped = _applescript_escape(cmd_base)
    return (
        "on open theFiles\n"
        "  repeat with f in theFiles\n"
        "    set p to POSIX path of f\n"
        f'    do shell script "{escaped} " & quoted form of p & " >/dev/null 2>&1 &"\n'
        "  end repeat\n"
        "end open\n\n"
        "on run\n"
        f'  do shell script "{escaped} >/dev/null 2>&1 &"\n'
        "end run\n"
    )


def _update_plist(plist_path: Path, app_name: str, executable: str) -> None:
    if plist_path.is_file():
        data = plistlib.loads(plist_path.read_bytes())
        if not isinstance(data, dict):
            data = {}
    else:
        data = {}
    data.setdefault("CFBundleInfoDictionaryVersion", "6.0")
    data.setdefault("CFBundleVersion", "2.0")
    data.setdefault("CFBundleShortVersionString", "2.0")
    data["CFBundleIdentifier"] = BUNDLE_ID
    data["CFBundleName"] = app_name
    data["CFBundleDisplayName"] = app_name
    data["CFBundleExecutable"] = executable
    data["CFBundlePackageType"] = "APPL"
    data["CFBundleDocumentTypes"] = [dict(entry) for entry in DOCUMENT_TYPES]
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    plist_path.write_bytes(plistlib.dumps(data))


def build_app(
    out_dir: Path | None = None,
    *,
    python_exe: str | None = None,
    app_name: str = "Liv",
    compile_script: bool = True,
) -> Path:
    """Build ``Liv.app`` in ``out_dir`` (default ``~/Applications``, or exact ``.app`` path)."""
    target = Path(out_dir).expanduser() if out_dir is not None else (Path.home() / "Applications")
    bundle_path = target if target.suffix.lower() == ".app" else (target / f"{app_name}.app")
    py_exe = stable_python_exe(python_exe)
    src_dir = editable_src_dir(__file__)
    script_text = applescript_source(py_exe, src_dir=src_dir)

    if bundle_path.exists():
        if bundle_path.is_dir():
            shutil.rmtree(bundle_path)
        else:
            bundle_path.unlink()
    bundle_path.parent.mkdir(parents=True, exist_ok=True)

    osacompile = shutil.which("osacompile") if (compile_script and sys.platform == "darwin") else None
    if osacompile:
        with tempfile.TemporaryDirectory(prefix="liv-app-") as tmp:
            scpt = Path(tmp) / "main.applescript"
            scpt.write_text(script_text, encoding="utf-8")
            subprocess.run(
                [osacompile, "-o", str(bundle_path), str(scpt)],
                check=True,
                capture_output=True,
                text=True,
            )
        macos_dir = bundle_path / "Contents" / "MacOS"
        macos_dir.mkdir(parents=True, exist_ok=True)
        droplet_bin = macos_dir / "droplet"
        target_bin = macos_dir / app_name
        if droplet_bin.is_file() and app_name != "droplet":
            droplet_bin.rename(target_bin)
        elif not target_bin.is_file():
            # Fallback if osacompile used another binary name in Contents/Info.plist
            plist_path = bundle_path / "Contents" / "Info.plist"
            existing_exec = None
            if plist_path.is_file():
                existing_exec = plistlib.loads(plist_path.read_bytes()).get("CFBundleExecutable")
            if existing_exec and (macos_dir / str(existing_exec)).is_file():
                (macos_dir / str(existing_exec)).rename(target_bin)
        target_bin.chmod(target_bin.stat().st_mode | 0o755)
        scripts_dir = bundle_path / "Contents" / "Resources" / "Scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        (scripts_dir / "main.applescript").write_text(script_text, encoding="utf-8")
        _update_plist(bundle_path / "Contents" / "Info.plist", app_name, app_name)
        codesign = shutil.which("codesign")
        if codesign:
            subprocess.run(
                [codesign, "--force", "--deep", "--sign", "-", str(bundle_path)],
                check=False,
                capture_output=True,
                text=True,
            )
        return bundle_path

    # Skeleton bundle for non-macOS or compile_script=False
    macos_dir = bundle_path / "Contents" / "MacOS"
    scripts_dir = bundle_path / "Contents" / "Resources" / "Scripts"
    macos_dir.mkdir(parents=True, exist_ok=True)
    scripts_dir.mkdir(parents=True, exist_ok=True)
    (scripts_dir / "main.applescript").write_text(script_text, encoding="utf-8")

    launcher = macos_dir / app_name
    env_line = f'PYTHONPATH={shlex.quote(str(src_dir))}"${{PYTHONPATH:+:$PYTHONPATH}}" ' if src_dir else ""
    launcher.write_text(
        "#!/bin/sh\n"
        f'{env_line}exec {shlex.quote(py_exe)} -m liv open "$@"\n',
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    _update_plist(bundle_path / "Contents" / "Info.plist", app_name, app_name)
    return bundle_path
