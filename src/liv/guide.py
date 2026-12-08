"""The agent guides a deck folder carries for Claude Code.

``CLAUDE.md`` is the deck's guide (``web/CLAUDE_DECK.md``, or ``web/CLAUDE_WEEKLY.md`` for a weekly deck); it imports
``.claude/orchestrator.md`` (``web/CLAUDE_ORCHESTRATOR.md``: the main conversation routes every request to a background
subagent), and ``.claude/agents/`` holds those subagents (``web/agents/``: deck-edit, figure-cache, liv-dev).
``liv new`` and ``import`` write them; ``liv guide DIR`` brings an older deck's up to date and keeps every
file it replaces under ``.liv/guide-<time>/``.

The shared selection script runs ``liv sel DECK --hook``. Claude Code's ``.claude/settings.json`` and
Codex's ``.codex/hooks.json`` register it for UserPromptSubmit (plain stdout), and Antigravity's ``.agents/hooks.json``
registers it with ``--antigravity`` for PreInvocation (JSON ``injectSteps`` / ``{}``).
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import sys
from pathlib import Path

from .macos import editable_src_dir, stable_python_exe

WEB = Path(__file__).resolve().parent / "web"
HOOK = ".claude/hooks/liv-selection.sh"
SETTINGS = ".claude/settings.json"
HOOK_ENTRY = {"type": "command", "command": f'"$CLAUDE_PROJECT_DIR"/{HOOK}', "timeout": 10}
"""The hook in settings.json: Claude Code runs it from any working directory (``CLAUDE_PROJECT_DIR`` is the folder
the session started in, the deck), waits at most ``timeout`` seconds and adds what it prints to the prompt."""
CODEX_SETTINGS = ".codex/hooks.json"
# Codex runs project hooks in the session's working directory. Open the chat in the deck folder.
CODEX_HOOK_ENTRY = {"type": "command", "command": f"if [ -x ./{HOOK} ]; then ./{HOOK}; fi", "timeout": 10}
AGY_SETTINGS = ".agents/hooks.json"
AGY_HOOK_NAME = "liv-selection"
# Antigravity runs hooks.json commands with cwd set to the directory containing hooks.json (.agents/).
AGY_HOOK_ENTRY = {
    "type": "command",
    "command": f"if [ -x ../{HOOK} ]; then ../{HOOK} --antigravity; else printf '{{}}\\n'; fi",
    "timeout": 10,
}
HOOK_SCRIPT = """#!/bin/sh
# liv, for Claude Code, Codex and Antigravity (written by `liv new` and `liv guide`;
# .claude/settings.json, .codex/hooks.json and .agents/hooks.json run it with every prompt): one line saying
# what is selected in this deck's editor, which is what "this figure" in the prompt means.
# It prints nothing (or {{}} with --antigravity) when no editor of the deck is running, when nothing is selected or
# when anything goes wrong, and always exits 0, so it never holds up or blocks a prompt.
if [ "$1" = "--antigravity" ]; then
  DECK="$(cd "$(dirname "$0")/../.." 2>/dev/null && pwd)" || {{ printf '{{}}\\n'; exit 0; }}
  PY="{python}"; SRC="{src}"
  if [ ! -x "$PY" ] || [ -n "$SRC" -a ! -d "$SRC" ]; then PY="$HOME/code/liv/.venv/bin/python"; SRC="$HOME/code/liv/src"; fi
  if [ -x "$PY" ] && [ -z "$SRC" -o -d "$SRC" ] && [ -f "$DECK/deck.yaml" ]; then
    if [ -n "$SRC" ]; then
      OUT="$(PYTHONPATH="$SRC${{PYTHONPATH:+:$PYTHONPATH}}" "$PY" -m liv sel "$DECK" --hook --antigravity 2>/dev/null)"
    else
      OUT="$("$PY" -m liv sel "$DECK" --hook --antigravity 2>/dev/null)"
    fi
    if [ -n "$OUT" ]; then printf '%s\\n' "$OUT"; exit 0; fi
  fi
  printf '{{}}\\n'
  exit 0
fi
DECK="$(cd "$(dirname "$0")/../.." 2>/dev/null && pwd)" || exit 0
PY="{python}"; SRC="{src}"
if [ ! -x "$PY" ] || [ -n "$SRC" -a ! -d "$SRC" ]; then PY="$HOME/code/liv/.venv/bin/python"; SRC="$HOME/code/liv/src"; fi
[ -x "$PY" ] && [ -z "$SRC" -o -d "$SRC" ] && [ -f "$DECK/deck.yaml" ] || exit 0
if [ -n "$SRC" ]; then
  PYTHONPATH="$SRC${{PYTHONPATH:+:$PYTHONPATH}}" "$PY" -m liv sel "$DECK" --hook 2>/dev/null </dev/null
else
  "$PY" -m liv sel "$DECK" --hook 2>/dev/null </dev/null
fi
exit 0
"""


PRINTED = {"making": "CLAUDE_MAKING.md", "deck": "CLAUDE_DECK.md", "weekly": "CLAUDE_WEEKLY.md",
           "orchestrator": "CLAUDE_ORCHESTRATOR.md"}
"""The guides ``liv guide --print NAME`` prints, besides ``cache-brief`` (a section of the weekly guide)."""
BRIEF_HEADING = "## The brief for a cache subagent"


CONTRACT = Path(__file__).resolve().parents[2] / "docs" / "CONTRACT.md"
SECTIONS = {"ops": "## 2. ", "figures": "## 8. "}
"""Sections of docs/CONTRACT.md that ``guide --print`` prints too: every op with its fields, and the figure cache with
its card (what ``--help`` texts and the card's own comment point to)."""


def names() -> list[str]:
    return [*PRINTED, "cache-brief", *SECTIONS]


def _section(name: str) -> str:
    try:
        contract = CONTRACT.read_text(encoding="utf-8")
    except OSError:
        raise ValueError(f"docs/CONTRACT.md is not beside this liv ({CONTRACT}): `{name}` is its section "
                         f"{SECTIONS[name].strip('# ')} in the liv repository") from None
    start = contract.find("\n" + SECTIONS[name])
    if start < 0:
        raise ValueError(f"docs/CONTRACT.md has no section {SECTIONS[name].strip()}")
    end = contract.find("\n## ", start + 1)
    return contract[start + 1:end + 1 if end > 0 else len(contract)]


def text(name: str) -> str:
    """A guide's text, for a session that has no deck folder to read it from: ``making`` (how a deck folder is made
    from an analysis repository, or from an existing .pptx), ``cache-brief`` (how one figure's cache is built: the
    section of the weekly guide, which holds for a deck of any kind), ``deck``, ``weekly``, ``orchestrator``, and two
    sections of docs/CONTRACT.md: ``ops`` (every op with its fields) and ``figures`` (the figure cache and its card)."""
    if name == "cache-brief":
        weekly = (WEB / PRINTED["weekly"]).read_text(encoding="utf-8")
        start = weekly.find(BRIEF_HEADING)
        if start < 0:
            raise ValueError(f"{PRINTED['weekly']} has no section `{BRIEF_HEADING}`")
        end = weekly.find("\n## ", start + 1)
        return weekly[start:end + 1 if end > 0 else len(weekly)]
    if name in SECTIONS:
        return _section(name)
    if name not in PRINTED:
        raise ValueError(f"no guide named {name!r}: {', '.join(names())}")
    return (WEB / PRINTED[name]).read_text(encoding="utf-8")


def shipped(weekly: bool) -> dict[str, Path]:
    """{path in the deck folder: the file this liv ships}."""
    out = {"CLAUDE.md": WEB / ("CLAUDE_WEEKLY.md" if weekly else "CLAUDE_DECK.md"),
           ".claude/orchestrator.md": WEB / "CLAUDE_ORCHESTRATOR.md"}
    for path in sorted((WEB / "agents").glob("*.md")):
        out[f".claude/agents/{path.name}"] = path
    return out


def install(folder: Path, weekly: bool, replace: bool = True) -> list[tuple[str, str]]:
    """Write the guides into ``folder``.  A file that differs is replaced (its old text kept under
    ``.liv/guide-<time>/``) or, with ``replace=False``, left alone.  Returns [(path, what happened)]."""
    folder = Path(folder)
    keep = folder / ".liv" / f"guide-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}"
    out = []
    for rel, src in shipped(weekly).items():
        dest = folder / rel
        text = src.read_text(encoding="utf-8")
        old = dest.read_text(encoding="utf-8") if dest.is_file() else None
        if old == text:
            out.append((rel, "unchanged"))
            continue
        if old is not None and not replace:
            out.append((rel, "kept"))
            continue
        if old is not None:
            (keep / rel).parent.mkdir(parents=True, exist_ok=True)
            (keep / rel).write_text(old, encoding="utf-8")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
        out.append((rel, "written" if old is None else f"replaced (the old one: {(keep / rel).relative_to(folder)})"))
    return out + install_hook(folder, keep, replace)


def hook_script() -> str:
    """The hook script for this liv: its python and source folder, else the standard clone (as ``ld`` does)."""
    src = editable_src_dir(__file__)
    return HOOK_SCRIPT.format(python=stable_python_exe(), src=str(src) if src is not None else "")


def install_hook(folder: Path, keep: Path, replace: bool = True) -> list[tuple[str, str]]:
    """Write the shared script and register it in each agent's project hook settings."""
    folder = Path(folder)
    out = []
    script, text = folder / HOOK, hook_script()
    old = script.read_text(encoding="utf-8") if script.is_file() else None
    if old == text:
        out.append((HOOK, "unchanged"))
    elif old is not None and not replace:
        out.append((HOOK, "kept"))
    else:
        if old is not None:
            (keep / HOOK).parent.mkdir(parents=True, exist_ok=True)
            (keep / HOOK).write_text(old, encoding="utf-8")
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(text, encoding="utf-8")
        out.append((HOOK, "written" if old is None else f"replaced (the old one: {(keep / HOOK).relative_to(folder)})"))
    script.chmod(0o755)

    for settings, entry in ((SETTINGS, HOOK_ENTRY), (CODEX_SETTINGS, CODEX_HOOK_ENTRY)):
        out.append((settings, _register_hook(folder, keep, settings, entry)))
    out.append((AGY_SETTINGS, _register_agy_hook(folder, keep, AGY_SETTINGS, AGY_HOOK_NAME, AGY_HOOK_ENTRY)))
    return out


def _register_hook(folder: Path, keep: Path, settings: str, hook: dict) -> str:
    """Merge the selection hook into a settings file, backing up its previous contents."""
    path = folder / settings
    old = path.read_text(encoding="utf-8") if path.is_file() else None
    left = "kept as it is: {why}, so the selection hook is not in it (add it by hand under hooks.UserPromptSubmit)"
    try:
        before = json.loads(old) if old is not None and old.strip() else {}
    except ValueError:
        return left.format(why="it is not valid JSON")
    data = copy.deepcopy(before)
    hooks = data.setdefault("hooks", {}) if isinstance(data, dict) else None
    groups = hooks.setdefault("UserPromptSubmit", []) if isinstance(hooks, dict) else None
    if not isinstance(groups, list):
        return left.format(why="its hooks are not an object of lists")
    found = False
    for group in groups:
        entries = group.get("hooks") if isinstance(group, dict) else None
        for k, entry in enumerate(entries if isinstance(entries, list) else []):
            if not isinstance(entry, dict):
                continue
            command = entry.get("command", "")
            if command == hook["command"] or (settings == SETTINGS and "liv-selection" in str(command)):
                found = True
                entries[k] = {**entry, **hook}
    if not found:
        groups.append({"hooks": [dict(hook)]})
    if data == before:
        return "unchanged"
    if old is not None:
        (keep / settings).parent.mkdir(parents=True, exist_ok=True)
        (keep / settings).write_text(old, encoding="utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return "written" if old is None else f"selection hook added, the rest kept (the old one: {(keep / settings).relative_to(folder)})"


def _register_agy_hook(folder: Path, keep: Path, settings: str, name: str, hook: dict) -> str:
    """Merge the selection hook into Antigravity's .agents/hooks.json, backing up its previous contents."""
    path = folder / settings
    old = path.read_text(encoding="utf-8") if path.is_file() else None
    left = f"kept as it is: {{why}}, so the selection hook is not in it (add it by hand under {name}.PreInvocation)"
    try:
        before = json.loads(old) if old is not None and old.strip() else {}
    except ValueError:
        return left.format(why="it is not valid JSON")
    if not isinstance(before, dict):
        return left.format(why="it is not a JSON object")
    data = copy.deepcopy(before)
    spec = data.setdefault(name, {})
    if not isinstance(spec, dict):
        return left.format(why=f"{name} is not an object")
    entries = spec.setdefault("PreInvocation", [])
    if not isinstance(entries, list):
        return left.format(why=f"{name}.PreInvocation is not a list")
    found = False
    for k, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        command = entry.get("command", "")
        if command == hook["command"] or "liv-selection" in str(command):
            found = True
            entries[k] = {**entry, **hook}
    if not found:
        entries.append(dict(hook))
    if data == before:
        return "unchanged"
    if old is not None:
        (keep / settings).parent.mkdir(parents=True, exist_ok=True)
        (keep / settings).write_text(old, encoding="utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return "written" if old is None else f"selection hook added, the rest kept (the old one: {(keep / settings).relative_to(folder)})"
