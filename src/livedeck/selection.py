"""What the user has selected in the editor, for ``livedeck sel`` and the prompt hook (docs/CONTRACT.md §6).

"This figure" in a request means the element selected in the editor.  The editor records it when the user selects
something (``server.Session.set_state`` -> ``.livedeck/state.json``); ``read`` asks a running editor of the deck for
that record and for whether the page that made it is still open, and falls back to the file.  ``resolve`` checks the
record against the deck as it is now and says how far it can be trusted:

    selected   an element (or several: a drag across the stage, Shift-click) is selected, and the record is current
    slide      a slide is open and no element is selected (its figures are the candidates)
    gone       the recorded slide or element (any of several) is no longer in the deck
    stale      the page that made the record is closed (or no editor runs) and the selection is older than ``FRESH_S``
    none       nothing was ever recorded

A record is current while the editor page that made it is open, however old it is (that page shows it, in the chip
"Claude sees: ..."); without that page, only a selection made in the last ``FRESH_S`` seconds is.  ``line`` is the
one-line form the hook prints.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

FRESH_S = 600
"""With the page that made it closed, or no editor running, a selection made at most this long ago is current (s)."""
EXIT = {"selected": 0, "slide": 3, "gone": 4, "stale": 4, "none": 5}
"""``livedeck sel`` exit codes: 0 only when an element is selected and the record is current."""
MAX_CANDIDATES = 12


def read(deck_dir: Path, timeout: float = 0.5) -> dict:
    """The record and where it came from: ``{state, source: "editor"|"file", editor: base url|None, open, pages}``.
    ``open`` is whether the editor page that made the record is open now (None when no editor could say)."""
    from . import model, server
    target = Path(deck_dir).resolve()
    base = server.find_running(target)
    if base:
        import urllib.request
        try:
            with urllib.request.urlopen(base + "/api/state", timeout=timeout) as resp:
                info = json.loads(resp.read().decode("utf-8"))
            if isinstance(info, dict) and isinstance(info.get("state"), dict):
                return {"state": info["state"], "source": "editor", "editor": base, "open": bool(info.get("open")),
                        "pages": info.get("pages")}
        except Exception:                               # noqa: BLE001 - an older editor has no GET /api/state
            pass
    try:
        state_path = model.state_dir_for(target) / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    return {"state": state if isinstance(state, dict) else {}, "source": "file", "editor": base, "open": None, "pages": None}


def age(seconds: float | None) -> str:
    if seconds is None:
        return "at an unknown time"
    s = max(0, int(seconds))
    for size, unit in ((86400, "day"), (3600, "h"), (60, "min")):
        if s >= size:
            n = s // size
            return f"{n} {unit}{'s' if unit == 'day' and n > 1 else ''} ago"
    return f"{s} s ago"


def _figures(slide: dict) -> list[dict]:
    return [{"page": slide.get("number"), "slide": slide["id"], "figure": el["id"], "src": el.get("src")}
            for el in slide.get("elements") or [] if el.get("role") == "figure"]


def _slide_info(slide: dict) -> dict:
    return {"id": slide["id"], "page": slide.get("number"), "template": slide.get("template"),
            "steps": slide.get("steps") or 1, "title": slide.get("title") or "", "hidden": bool(slide.get("hidden"))}


def resolve(resolved: dict, rec: dict, now: dt.datetime | None = None) -> dict:
    """The record ``rec`` (from ``read``) against the resolved deck: ``{status, why, slide, step, element, elements, at,
    age_s, editor, open, source, candidates, candidates_from}`` (module docstring).  ``elements`` are the selected
    elements, each ``{id, kind, role, at: "slide/element", text?, src?}`` (several when the record's ``selections``
    names them); ``element`` is the one selected element, None when there are none or several; ``candidates`` are
    figures ``{page, slide, figure, src}``: the open slide's, or the deck's when no slide is known."""
    state = rec.get("state") or {}
    now = now or dt.datetime.now().astimezone()
    at, seconds = state.get("at"), None
    try:
        when = dt.datetime.fromisoformat(str(at))
        seconds = (now - (when if when.tzinfo else when.astimezone())).total_seconds()
    except (TypeError, ValueError):
        at = None
    slides = resolved.get("slides") or []
    out = {"status": "none", "why": None, "slide": None, "step": state.get("step") or 1, "element": None, "elements": [], "at": at,
           "age_s": None if seconds is None else round(seconds, 1), "editor": rec.get("editor"), "open": rec.get("open"),
           "source": rec.get("source"), "candidates": [], "candidates_from": "deck"}
    everywhere = [c for s in slides for c in _figures(s)]
    slide = next((s for s in slides if s["id"] == state.get("slide")), None)
    if not state.get("slide"):
        out.update(why="nothing has been selected in the editor of this deck yet", candidates=everywhere[:MAX_CANDIDATES])
        return out
    if slide is None:
        out.update(status="gone", why=f"the recorded slide {state['slide']!r} is no longer in the deck",
                   candidates=everywhere[:MAX_CANDIDATES])
        return out
    out.update(slide=_slide_info(slide), candidates=_figures(slide), candidates_from="slide")
    many = [str(x) for x in state["selections"]] if isinstance(state.get("selections"), list) else []
    wanted = many if len(many) > 1 else [str(state["selection"])] if state.get("selection") else []
    by_id = {e["id"]: e for e in slide.get("elements") or []}
    missing = [w for w in wanted if w not in by_id]
    if missing:
        what = f"element {missing[0]!r} is" if len(missing) == 1 else f"elements {', '.join(map(repr, missing))} are"
        out.update(status="gone", why=f"the recorded {what} no longer on slide {slide['id']}")
        return out
    out["elements"] = [_element(slide, by_id[w]) for w in wanted]
    if len(wanted) == 1:
        out["element"] = out["elements"][0]
    if rec.get("open") is not True and (seconds is None or seconds > FRESH_S):
        where = ("no editor of this deck is running" if not rec.get("editor")
                 else "the editor page that made it is closed" if rec.get("open") is False
                 else "the running editor is an older livedeck and cannot say whether its page is still open")
        out.update(status="stale", why=f"{where}, and the record is from {age(seconds)} (current for {FRESH_S // 60} min)")
        return out
    out["status"] = "selected" if out["elements"] else "slide"
    return out


def _element(slide: dict, el: dict) -> dict:
    return {"id": el["id"], "kind": el.get("kind"), "role": el.get("role"), "at": f"{slide['id']}/{el['id']}",
            **({"text": el["text"]} if el.get("kind") == "text" else {}),
            **({"src": el.get("src")} if el.get("kind") == "image" else {})}


def _what(el: dict) -> str:
    return f"figure, {el.get('src')}" if el.get("role") == "figure" else str(el.get("role") or el.get("kind"))


def where(info: dict) -> str:
    """``p6 slide-id`` (a hidden slide has no page)."""
    slide = info["slide"]
    return f"p{slide['page']} {slide['id']}" if slide.get("page") is not None else f"{slide['id']} (hidden, no page)"


def live(info: dict, address: bool = False) -> str:
    """Where the record stands: the editor page that made it is open or closed, or no editor runs."""
    url = f" ({info['editor']})" if address and info.get("editor") else ""
    if info.get("open"):
        return f"the editor page is open{url}"
    if not info.get("editor"):
        return "no editor of this deck is running now"
    if info.get("open") is False:
        return f"the editor runs{url} but the page that made the record is closed"
    return f"an older livedeck editor runs{url}"


def line(info: dict, command: str) -> str | None:
    """The hook's one line for a current record (None otherwise): what "this" means in the request it comes with."""
    if info["status"] not in ("selected", "slide"):
        return None
    step = f", step {info['step']} of {info['slide']['steps']}" if info["slide"]["steps"] > 1 else ""
    tail = f"{age(info['age_s'])}; {live(info)}. Details: {command}"
    els = info.get("elements") or []
    if len(els) > 1:
        listed = ", ".join(f"{el['id']} ({_what(el)})" for el in els)
        return f"livedeck selection: {where(info)} / {len(els)} elements: {listed}{step}, selected {tail}"
    el = info.get("element")
    if el:
        return f"livedeck selection: {where(info)} / {el['id']} ({_what(el)}){step}, selected {tail}"
    figures = ", ".join(c["figure"] for c in info["candidates"]) or "none"
    return f"livedeck selection: {where(info)}{step}, no element selected (figures on it: {figures}); recorded {tail}"
