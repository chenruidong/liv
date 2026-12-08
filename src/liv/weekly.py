"""Weekly decks: a fresh deck that holds only the weekly-meeting template, with last week's agenda carried over.

    liv new --weekly projects/presentation/weekly/2026-10-15     # then: liv serve that folder

The deck starts with Last week (last week's This week items, when the folder next to it holds last week's deck),
This week (drawn from ``sections``, empty until the first section is added) and the template's example section,
hidden: an overview, a point slide that builds, a summary, each showing the template's guidance in the editor.  The
first real section replaces it (``remove_section example``).  The folder gets the weekly CLAUDE.md (the procedure
for a Claude session: figure paths in, cached, placed, written) with the orchestrator guide and the subagents
(guide.py), and a .claude/launch.json for the browser pane.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

from . import yamlio
from .httpbase import DEFAULT_PORT
from .macos import editable_src_dir, stable_python_exe
from .model import Deck, DeckError, sections_of

EXAMPLE = "example"
EXAMPLE_SECTION = {"id": EXAMPLE, "title": "Section", "example": True,
                   "points": [{"id": "point-1", "label": "Point #1",
                               "text": "One sentence per point: a specific result, attempt or question."}]}
REVIEW_HINT = ("A point's first slide may review what was covered last time: the figures shown at the last meeting, "
               "as refreshers (liv add . <last week's figures/<id>/figure.png> reuses their cache).")


class WeeklyError(Exception):
    pass


def find_previous(folder: Path) -> Path | None:
    """The newest weekly deck beside ``folder`` whose folder name sorts before it (folders named by date)."""
    folder = Path(folder).resolve()
    parent = folder.parent
    if not parent.is_dir():
        return None
    best = None
    for other in sorted(parent.iterdir()):
        if other == folder or not (other / "deck.yaml").is_file() or other.name >= folder.name or other.name.startswith(("_", ".")):
            continue
        try:
            if Deck.load(other).doc.get("kind") == "weekly":
                best = other
        except DeckError:
            continue
    return best


def carry_over(previous: Path) -> tuple[list, str]:
    """Last week's This week (each section, its points as sub-bullets) for the Last week slide, and its section
    summaries for the notes."""
    deck = Deck.load(previous)
    plain = deck.plain()
    body: list = []
    for section in sections_of(plain):
        if section["example"]:
            continue
        body.append(section["title"])
        body.extend({"text": p["label"], "level": 2} for p in section["points"])
    date = (plain.get("meta") or {}).get("date") or previous.name
    notes = [f"Carried over from {previous.name} ({date}); condense to what was decided."]
    for s in deck.resolved()["slides"]:
        if s["template"] == "summary" and not s["hidden"]:
            lines = [e["text"] for e in s["elements"] if e.get("bullet") and e.get("text")]
            if lines:
                notes.append(f"**{s['title']}**, summary:")
                notes.extend(f"- {line}" for line in lines)
    return body, "\n".join(notes) + "\n"


def new_deck(folder: Path, date: str | None = None, previous=None, title: str | None = None, port: int = DEFAULT_PORT) -> dict:
    """Write a weekly deck into ``folder`` (which must not hold one yet); ``previous`` is a deck folder, None to look
    beside it (find_previous), or False for none."""
    folder = Path(folder).expanduser().resolve()
    if (folder / "deck.yaml").exists():
        raise WeeklyError(f"{folder / 'deck.yaml'} exists already")
    if date is None:
        m = re.fullmatch(r"\d{4}-\d{2}-\d{2}", folder.name)
        date = m.group(0) if m else dt.date.today().isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    prev = find_previous(folder) if previous is None else (Path(previous).expanduser().resolve() if previous else None)
    last: dict = {"id": "last-week", "template": "last-week"}
    carried = 0
    if prev is not None:
        body, notes = carry_over(prev)
        if body:
            last["body"] = body
            carried = len(body)
        last["notes"] = notes
    meta = {"title": title or f"Weekly meeting {date}", "date": date}
    if prev is not None:
        meta["previous"] = os.path.relpath(prev, folder)
    doc = {
        "liv": 1, "kind": "weekly", "meta": meta,
        "sections": [EXAMPLE_SECTION],
        "slides": [
            last,
            {"id": "this-week", "template": "this-week"},
            {"id": "example-overview", "template": "overview", "section": EXAMPLE, "hidden": True},
            {"id": "example-review", "template": "point", "section": EXAMPLE, "point": "point-1", "hidden": True, "hint": REVIEW_HINT},
            {"id": "example-point", "template": "point", "section": EXAMPLE, "point": "point-1", "hidden": True},
            {"id": "example-summary", "template": "summary", "section": EXAMPLE, "hidden": True},
        ],
    }
    (folder / "deck.yaml").write_text(HEADER + yamlio.dumps(doc), encoding="utf-8")
    (folder / "figures").mkdir(exist_ok=True)
    from . import guide
    guide.install(folder, weekly=True)
    launch = write_launch(folder, port)
    write_wrapper(folder)
    Deck.load(folder)                                    # what was written loads
    return {"dir": str(folder), "date": date, "previous": str(prev) if prev else None, "carried": carried,
            "launch": str(launch) if launch else None}


def write_launch(folder: Path, port: int = DEFAULT_PORT, name: str | None = None) -> Path | None:
    """.claude/launch.json for the desktop app's browser pane: this deck served by this liv (unless one exists).
    ``name``: the configuration's name (``weekly-<folder>`` for a weekly deck; ``liv new`` gives ``deck-<folder>``)."""
    path = folder / ".claude" / "launch.json"
    if path.exists():
        return None
    py_exe = stable_python_exe()
    src = editable_src_dir(__file__)
    entry = {
        "name": name or f"weekly-{folder.name}", "runtimeExecutable": py_exe,
        "runtimeArgs": ["-m", "liv", "serve", str(folder), "--port", str(port), "--no-open"],
        "port": port,
    }
    if src is not None:
        entry["env"] = {"PYTHONPATH": str(src)}
    config = {"version": "0.0.1", "configurations": [entry]}
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    return path


def write_wrapper(folder: Path, made_by: str = "liv new --weekly") -> Path:
    """``ld``: this liv for this deck (the CLAUDE.md runs everything as ./ld), falling back to the standard clone
    ~/code/liv on a machine where the one that made the deck is not.  ``made_by``: the command named in its
    first comment (``liv new`` and ``liv guide`` write one into a deck of any kind)."""
    path = folder / "ld"
    src = editable_src_dir(__file__)
    path.write_text(
        WRAPPER.format(python=stable_python_exe(), src=str(src) if src is not None else "", made_by=made_by),
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


WRAPPER = """#!/bin/sh
# liv for this deck (written by `{made_by}`): ./ld add . PATH, ./ld serve ., ./ld lint . ...
PY="{python}"; SRC="{src}"
if [ ! -x "$PY" ] || [ -n "$SRC" -a ! -d "$SRC" ]; then PY="$HOME/code/liv/.venv/bin/python"; SRC="$HOME/code/liv/src"; fi
if [ -n "$SRC" ]; then PYTHONPATH="$SRC${{PYTHONPATH:+:$PYTHONPATH}}" exec "$PY" -m liv "$@"; fi
exec "$PY" -m liv "$@"
"""

HEADER = """\
# A weekly-meeting deck (liv, kind: weekly).  CLAUDE.md in this folder has the procedure; `liv serve .`
# shows it.  sections: drive This week, the overviews and every point slide's title and subtitle.
"""
