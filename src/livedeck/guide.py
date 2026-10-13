"""The agent guides a deck folder carries for Claude Code.

``CLAUDE.md`` is the deck's guide (``web/CLAUDE_DECK.md``, or ``web/CLAUDE_WEEKLY.md`` for a weekly deck); it imports
``.claude/orchestrator.md`` (``web/CLAUDE_ORCHESTRATOR.md``: the main conversation routes every request to a background
subagent), and ``.claude/agents/`` holds those subagents (``web/agents/``: deck-edit, figure-cache, livedeck-dev).
``livedeck new`` and ``import`` write them; ``livedeck guide DIR`` brings an older deck's up to date and keeps every
file it replaces under ``.livedeck/guide-<time>/``.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

WEB = Path(__file__).resolve().parent / "web"


def shipped(weekly: bool) -> dict[str, Path]:
    """{path in the deck folder: the file this livedeck ships}."""
    out = {"CLAUDE.md": WEB / ("CLAUDE_WEEKLY.md" if weekly else "CLAUDE_DECK.md"),
           ".claude/orchestrator.md": WEB / "CLAUDE_ORCHESTRATOR.md"}
    for path in sorted((WEB / "agents").glob("*.md")):
        out[f".claude/agents/{path.name}"] = path
    return out


def install(folder: Path, weekly: bool, replace: bool = True) -> list[tuple[str, str]]:
    """Write the guides into ``folder``.  A file that differs is replaced (its old text kept under
    ``.livedeck/guide-<time>/``) or, with ``replace=False``, left alone.  Returns [(path, what happened)]."""
    folder = Path(folder)
    keep = folder / ".livedeck" / f"guide-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}"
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
    return out
