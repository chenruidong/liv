"""Command line: ``livedeck serve | export | shot | show | fig | add | cache | py | outline | lint | check | fmt | op | new |
import | build | fill | allow | guide | save | verify | sel``.

Every command works on a deck folder (default: the current folder) and without a running editor; ``export`` and
``shot`` start a temporary server when none is running.  ``lint --json``, ``show --json`` and ``op`` are the
machine-readable surface for agents (docs/CONTRACT.md §6).  ``show``, ``shot`` and ``fig`` take a slide id or a page
number (``8``); ``fig`` redraws a figure through the deck's figure provider (figs.py, CONTRACT.md §8).  ``add`` puts
figures into the deck's figure cache, ``cache`` checks and lists it, ``py`` runs a quick analysis against a cached
figure's data (cache.py); ``new --weekly`` starts a deck from the weekly-meeting template.  ``sel`` says what the user
has selected in the editor (selection.py): what "this figure" means in a request.  ``import`` makes a deck from a .pptx
(pptx.py) or a v0 slides.py (importer.py).  ``build`` makes again, with no agent, what a deck folder derives from its
sources: deck.yaml from a ``deck.py``, every figure from its folder, the PDF (build.py).  ``fill`` fills figure folders
from the manifest of a handoff folder: the scripts and tables a deck generated elsewhere came with (handoff.py); such a
figure waits, and ``allow`` gives the word that lets its code run (cache.allow).
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path

from .httpbase import DEFAULT_PORT
from .model import Deck, DeckError


def _deck(path: str) -> Deck:
    try:
        return Deck.load(Path(path))
    except DeckError as error:
        raise SystemExit(f"livedeck: {error}") from None


def _base_for(deck_dir: Path):
    """(base url, background server or None): reuse a running editor for this deck, else start one."""
    from . import server
    running = server.find_running(deck_dir)
    if running:
        return running, None
    bg = server.Background(deck_dir)
    return bg.base, bg


def cmd_serve(a):
    from . import server
    server.run(Path(a.dir), port=a.port, open_browser=not a.no_open, present=a.present)


def cmd_export(a):
    from . import export
    from . import figs
    deck_dir = Path(a.dir).resolve()
    out = Path(a.out) if a.out else deck_dir / "build" / (deck_dir.name + ("-handout" if a.handout else "") + ".pdf")
    try:
        figs.guard(deck_dir, figs.protected_roots(_deck(a.dir)), out.resolve().parent / out.name, follow=True)
    except figs.FigError as error:
        raise SystemExit(f"livedeck: {error}") from None
    base, bg = _base_for(deck_dir)
    try:
        result = export.export_pdf(base, out, steps="final" if a.final else "all", appendix=not a.no_appendix, handout=a.handout)
        print(json.dumps(result) if a.json else f"wrote {result['pdf']} ({result.get('pages', '?')} pages, {result['bytes'] / 1e6:.1f} MB, {result['seconds']} s)")
    finally:
        if bg:
            bg.close()


def cmd_shot(a):
    from . import export
    from . import figs
    deck_dir = Path(a.dir).resolve()
    deck = _deck(a.dir)
    slide = _slide(deck, a.slide)["id"]
    try:
        figs.guard(deck_dir, figs.protected_roots(deck), Path(a.out).resolve().parent / Path(a.out).name, follow=True)
    except figs.FigError as error:
        raise SystemExit(f"livedeck: {error}") from None
    base, bg = _base_for(deck_dir)
    try:
        out = export.shot(base, Path(a.out), slide, step=a.step, scale=a.scale)
        print(str(out))
    finally:
        if bg:
            bg.close()


def _slide(deck: Deck, key: str) -> dict:
    """The slide a reference names (figs.resolve: a page number, a slide id, ``slide/element``, or a figure by its id on
    the slide or in the cache), or exit with the candidates when it names none or several."""
    from . import figs
    try:
        return figs.resolve(deck.resolved(), key, deck_dir=deck.dir).slide
    except figs.FigError as error:
        raise SystemExit(f"livedeck: {error}") from None


def _figure(deck: Deck, key: str, figure: str | None = None) -> tuple[dict, dict]:
    """(slide, figure) a reference names, ``figure`` (--figure) picking one figure of the slide; the same lookup."""
    from . import figs
    try:
        ref = figs.resolve(deck.resolved(), key, figure, want="figure", deck_dir=deck.dir)
    except figs.FigError as error:
        raise SystemExit(f"livedeck: {error}") from None
    return ref.slide, ref.el


def _fig_ref(slide: dict, figure_id: str) -> str:
    """What to give `fig` for a figure it has resolved: the page (else the slide id), and --figure when the slide has
    several figures."""
    from . import figs
    return f"{slide['number'] or slide['id']}" + (f" --figure {figure_id}" if len(figs.figures_of(slide)) > 1 else "")


def cmd_show(a):
    from . import figs
    deck = _deck(a.dir)
    slide = _slide(deck, a.slide)
    line = figs.slide_line(deck, slide)
    figures = _figure_details(deck, slide, use_provider=not a.no_provider)
    if a.json:
        from . import lint
        slide = dict(slide, line=line, figures=figures,
                     lint=[f for f in lint.lint(deck.resolved(), _measured(deck)) if f["slide"] == slide["id"]])
        print(json.dumps(slide, ensure_ascii=False, indent=1))
        return
    print(f"{slide['id']}  ({slide['template']}, page {slide['number'] or '-'}, {slide['steps']} step(s), deck.yaml line {line})")
    for el in slide["elements"]:
        box = " ".join(f"{v:7.1f}" for v in el["box"]) if el.get("box") else " " * 31
        extra = el.get("text", el.get("src", ""))
        step = f" step {el['step']}" if el.get("step", 1) != 1 else ""
        print(f"  {el['id']:<18} {el['kind']:<6} {box}{'*' if el.get('pinned') else ' '}{step}  {str(extra)[:70]}")
    for fig in figures:
        _print_figure(deck, slide, fig, a.dir)
    if slide.get("notes"):
        print("  notes: " + slide["notes"].strip().replace("\n", "\n         ")[:400])


def _figure_details(deck: Deck, slide: dict, use_provider: bool = True) -> list[dict]:
    """Per figure of the slide: its file on disk (link, protected), recipe, source and, from the deck's figure provider,
    the code that draws it and the settings it takes."""
    from . import figs
    roots = figs.protected_roots(deck)
    out = []
    for el in figs.figures_of(slide):
        prov, prov_error = None, None
        if use_provider:
            try:
                prov = figs.provider_for(deck, el)
            except figs.FigError as error:
                prov_error = str(error)
        item = {"id": el["id"], "src": el.get("src"), "file": figs.file_info(deck, str(el.get("src") or ""), roots),
                "recipe": el.get("recipe"), "source": el.get("source"), "cache": el.get("cache")}
        if prov is not None:
            try:
                item["provider"] = figs.call(prov, deck.dir, "info", figs.provider_name(el))
            except figs.FigError as error:
                item["provider_error"] = str(error)
        elif prov_error:
            item["provider_error"] = prov_error
        out.append(item)
    return out


def _rel(deck: Deck, path) -> str:
    """``path`` relative to the deck folder, or absolute when that would climb more than two folders."""
    if not path:
        return "?"
    rel = os.path.relpath(str(path), deck.dir)
    return str(path) if rel.startswith(os.path.join("..", "..", "..")) else rel


def _print_figure(deck: Deck, slide: dict, fig: dict, dir_arg: str) -> None:
    f = fig["file"]
    print(f"  figure {fig['id']}  {fig['src']}")
    if not f["exists"]:
        kind = "missing" + (f" (dangling link -> {f['link']})" if f["link"] else "")
    else:
        size = "x".join(str(v) for v in f["size"]) + " px, " if f.get("size") else ""
        kind = (f"link -> {f['link']}" if f["link"] else "real file") + f" ({size}{f['bytes'] / 1e3:.0f} kB)"
    print(f"    file      {kind}{'  [protected: livedeck will not write there]' if f['protected'] else ''}")
    if fig.get("recipe"):
        print(f"    recipe    {json.dumps(fig['recipe'], ensure_ascii=False)}")
    if fig.get("source"):
        print(f"    source    {str(fig['source'])[:150]}")
    if fig.get("provider_error"):
        print(f"    provider  {fig['provider_error'].splitlines()[0][:200]}")
    cache = fig.get("cache")
    if cache:
        check = cache.get("check") or {}
        state = ("redraws the original exactly" if check.get("ok") else f"redraw differs: {check.get('pixels_changed')} px"
                 if check.get("pixels_changed") is not None else f"check failed: {str(check.get('error', ''))[:80]}"
                 if check.get("error") else "not checked yet (livedeck cache check)")
        where = f"  from {cache['source']}" if cache.get("source") else ""
        print(f"    cache     {cache.get('dir')}/{where}  ({'built' if cache.get('built') else 'not built'}; {state})"
              + ("  [STALE: the original changed]" if cache.get("stale") else ""))
    info = fig.get("provider")
    if not info:
        return
    missing = _redraw_missing(deck, fig)      # an unlinked picture: draw.py is only the skeleton, as `sel` says
    entry = info.get("entry") or {}
    if entry and not missing:
        print(f"    entry     {_rel(deck, entry.get('file'))}:{entry.get('line', '?')}  {' '.join(str(entry.get('code', '')).split())[:150]}")
    chain = " -> ".join(f"{fn.get('name')} {_rel(deck, fn.get('file'))}:{fn.get('line', '?')}" for fn in info.get("functions") or [])
    if chain:
        print(f"    draws     {chain}")
    if info.get("data"):
        print(f"    data      {_rel(deck, info['data'])}")
    if info.get("overrides"):
        print(f"    overlay   {_rel(deck, info.get('overlay'))} replaces {', '.join(info['overrides'])}")
    recipe = fig.get("recipe") if isinstance(fig.get("recipe"), dict) else {}
    chosen = recipe.get("set") or {}
    settings = []
    for s in info.get("settings") or []:
        value = chosen.get(s["name"], s.get("value"))
        shown = json.dumps(value, ensure_ascii=False)
        shown = shown if len(shown) <= 40 else shown[:38] + "…"
        mark = "*" if s["name"] in chosen else ""
        default = f" (default {json.dumps(s['default'])})" if "default" in s and s["default"] != value else ""
        settings.append(f"{s['name']}={shown}{mark}{default}")
    if settings:
        print("    settings  " + "\n              ".join(_wrap(settings, 100)) + ("   (* = recipe.set)" if chosen else ""))
    here = "" if dir_arg in (".", "") else f"{dir_arg} "
    if missing:
        print(f"    redraw    not possible yet: {missing}")
    else:
        print(f"    redraw    livedeck fig {here}{_fig_ref(slide, fig['id'])} --set KEY=VALUE   (--edit adds a setting, --undo goes back)")


def _wrap(items: list[str], width: int) -> list[str]:
    lines, line = [], ""
    for item in items:
        if line and len(line) + 2 + len(item) > width:
            lines.append(line)
            line = item
        else:
            line = f"{line}  {item}" if line else item
    return lines + ([line] if line else [])


def _measured(deck: Deck) -> dict | None:
    try:
        return json.loads((deck.dir / ".livedeck" / "layout.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------------------------- the editor's selection ---
def cmd_sel(a):
    """What is selected in the editor (selection.py): the slide, the step and the element and, for a figure, its cache
    folder, draw.py line, data, settings and the command that redraws it.  Exit 0 only when an element is selected and
    the record is current; otherwise the candidates and exit 3 (a slide, no element), 4 (stale or gone) or 5 (nothing
    recorded).  ``--hook``: one line for Claude Code / Codex prompt hooks, or Antigravity PreInvocation JSON with
    ``--antigravity``; never fails."""
    if a.hook or a.antigravity:
        import signal
        timed = hasattr(signal, "setitimer") and threading.current_thread() is threading.main_thread()
        out = None
        try:
            if timed:                                   # a hook that hangs holds the prompt up: give up after 4 s
                before = signal.signal(signal.SIGALRM, _hook_timeout)
                signal.setitimer(signal.ITIMER_REAL, 4)
            out = _sel_hook(a)
        except BaseException:                           # noqa: BLE001 - a prompt hook must never fail or block a prompt
            out = None
        finally:
            if timed:
                signal.setitimer(signal.ITIMER_REAL, 0)
                signal.signal(signal.SIGALRM, before)
        if a.antigravity:
            payload = {"injectSteps": [{"systemMessage": {"systemMessage": out}}]} if out else {}
            print(json.dumps(payload, ensure_ascii=False))
        elif out:
            print(out)
        return
    from . import selection
    deck = _deck(a.dir)
    info = _selection(deck, a.dir, use_provider=not a.no_provider)
    if a.json:
        print(json.dumps(info, ensure_ascii=False, indent=1))
    else:
        print("\n".join(_sel_lines(info)))
    sys.exit(selection.EXIT[info["status"]])


def _hook_timeout(*_):
    raise TimeoutError("livedeck sel --hook took too long")


def _agy_should_inject() -> bool:
    """Antigravity PreInvocation fires before every model call in a turn; inject only on the user prompt (invocationNum == 0)."""
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return True
        raw = sys.stdin.read().strip()
        if not raw:
            return True
        data = json.loads(raw)
    except Exception:                                   # noqa: BLE001
        return True
    if isinstance(data, dict):
        inv = data.get("invocationNum")
        if inv is not None and inv != 0:
            return False
    return True


def _sel_hook(a) -> str | None:
    if getattr(a, "antigravity", False) and not _agy_should_inject():
        return None
    from . import selection
    deck = Deck.load(Path(a.dir))
    rec = selection.read(deck.dir)
    if not rec.get("editor"):                           # no editor running: nobody is looking at a selection
        return None
    return selection.line(selection.resolve(deck.resolved(), rec), f"{_program(deck, a.dir)} sel {shlex.quote(a.dir)}")


def _program(deck: Deck, dir_arg: str) -> str:
    """How to run livedeck for this deck, so that a command printed with it works as it stands, pasted into a shell
    (quoted: decks live under paths with spaces): the deck's ``ld`` wrapper when it has one (weekly decks), else
    ``livedeck`` when that is installed, else this python and source."""
    import shutil
    if (deck.dir / "ld").is_file():
        return shlex.quote(os.path.join(dir_arg, "ld"))
    if shutil.which("livedeck"):
        return "livedeck"
    return f"PYTHONPATH={shlex.quote(str(Path(__file__).resolve().parents[1]))} {shlex.quote(sys.executable)} -m livedeck"


def _selection(deck: Deck, dir_arg: str, use_provider: bool = True) -> dict:
    """selection.resolve for this deck, plus the slide's line in deck.yaml and, for a selected figure, ``figure``: its
    details as in ``show`` with ``redraw`` (the command, or None with ``redraw_missing`` saying what is missing)."""
    from . import figs, selection
    resolved = deck.resolved()
    info = selection.resolve(resolved, selection.read(deck.dir))
    if info["slide"]:
        slide = next(s for s in resolved["slides"] if s["id"] == info["slide"]["id"])
        info["slide"]["line"] = figs.slide_line(deck, slide)
        el = info["element"]
        if el and el.get("role") == "figure":
            one = dict(slide, elements=[e for e in slide["elements"] if e["id"] == el["id"]])
            fig = _figure_details(deck, one, use_provider=use_provider)[0]
            missing = _redraw_missing(deck, fig) if use_provider else None
            command = (f"{_program(deck, dir_arg)} fig {shlex.quote(dir_arg)} {shlex.quote(str(slide['number'] or slide['id']))} "
                       f"--figure {shlex.quote(el['id'])} --set KEY=VALUE")
            info["figure"] = dict(fig, redraw=None if missing or not use_provider else command, redraw_missing=missing)
    info["exit"] = selection.EXIT[info["status"]]
    return info


def _redraw_missing(deck: Deck, fig: dict) -> str | None:
    """Why ``livedeck fig`` cannot redraw this figure as things are (None when it can)."""
    from . import cache
    folder = cache.folder_of(deck.dir, fig.get("src"))
    if folder is not None:
        draw = folder / cache.DRAW
        text = draw.read_text(encoding="utf-8") if draw.is_file() else None
        if text is None or "draw.py is not filled in yet" in text:
            try:
                found = bool((cache.read_card(folder).get("source") or {}).get("path"))
            except cache.CacheError:
                found = True
            missing = f"{_rel(deck, draw)} is not {'there' if text is None else 'filled in'} yet (no drawing code in the cache): "
            if found:                       # added from a file (livedeck add): a cache builder starts from it
                return missing + (f"build it first (a figure-cache agent with DECK and ID {folder.name}; the deck's CLAUDE.md, "
                                  "'The figure cache')")
            # a picture from `livedeck import` has no file of its own to start from: only the user knows its code
            return missing + ("nothing links this imported picture to code; when the user wants that, link it with them "
                              "(the deck's CLAUDE.md, 'Linking a picture to its code')")
        return None
    if fig.get("provider_error"):
        return f"the deck's figure provider failed: {fig['provider_error'].splitlines()[0][:160]}"
    if not fig.get("provider"):
        return ("the figure is not in the figure cache and deck.yaml has no figure_provider "
                "(livedeck add DIR <the original's path> puts it in the cache)")
    return None


def _sel_lines(info: dict) -> list[str]:
    from . import selection
    out = []
    slide, el, status = info["slide"], info["element"], info["status"]
    els = info.get("elements") or ([el] if el else [])
    when = selection.age(info["age_s"])
    state = selection.live(info, address=True)
    step = f", step {info['step']} of {slide['steps']}" if slide and slide["steps"] > 1 else ""
    named = f" / {len(els)} elements: {', '.join(e['id'] for e in els)}" if len(els) > 1 else f" / {el['id']}" if el else ""
    spot = f"{selection.where(info)}{named}{step}" if slide else ""
    if status == "selected":
        out.append(f"selected   {spot}  ({when}; {state})")
    elif status == "slide":
        out.append(f"slide      {spot}: no element is selected  (recorded {when}; {state})")
    else:
        out.append(f"{status:<10} {info['why']}")
        if slide:
            out.append(f"last       {spot}  ({when}; {state})")
    if slide and status in ("selected", "slide"):
        out.append(f"           {slide['template']} slide{' ' + json.dumps(slide['title'], ensure_ascii=False) if slide['title'] else ''}, deck.yaml line {slide.get('line') or '?'}")
    if len(els) > 1 and status == "selected":                 # several: each with its op address
        for e in els:
            kind = "figure" if e.get("role") == "figure" else f"{e.get('kind')} ({e.get('role')})"
            text = f"  {json.dumps(e.get('text') or '', ensure_ascii=False)[:120]}" if e.get("kind") == "text" else ""
            out.append(f"element    {e['id']}: {kind}  {e.get('src') or ''}  op address {e['at']}{text}".replace("    op", "  op"))
    if el and status == "selected":
        kind = "figure" if el.get("role") == "figure" else f"{el.get('kind')} ({el.get('role')})"
        out.append(f"element    {kind}  {el.get('src') or ''}  op address {el['at']}".replace("    op", "  op"))
        if el.get("kind") == "text":
            out.append(f"text       {json.dumps(el.get('text') or '', ensure_ascii=False)[:300]}")
        if info.get("figure"):
            out += _sel_figure_lines(info["figure"])
    if status != "selected":
        cands = info["candidates"]
        head = "the figures on this slide" if info["candidates_from"] == "slide" else "the deck's figures"
        if not cands:
            out.append(f"candidates {head}: none")
        for k, c in enumerate(cands):
            place = "" if info["candidates_from"] == "slide" else f"p{c['page'] or '-'} {c['slide']} / "
            only = "   (the only figure on this slide)" if len(cands) == 1 and info["candidates_from"] == "slide" else ""
            out.append(f"{'candidates' if k == 0 else '          '} {place}{c['figure']}  {c['src']}{only}")
        if status != "slide":
            out.append("           " + ("ask the user whether they mean the last selection; do not assume it" if status == "stale"
                                        else "ask the user which one they mean; do not pick one"))
    return out


def _sel_figure_lines(fig: dict) -> list[str]:
    out = []
    cache = fig.get("cache")
    info = fig.get("provider") or {}
    if cache:
        check = cache.get("check") or {}
        state = ("redraws the original exactly" if check.get("ok") else f"redraw differs: {check.get('pixels_changed')} px"
                 if check.get("pixels_changed") is not None else "check failed" if check.get("error") else "not checked yet")
        out.append(f"cache      {cache.get('dir')}/  ({'built' if cache.get('built') else 'not built'}; {state})"
                   + ("  [STALE: the original changed]" if cache.get("stale") else ""))
    entry = info.get("entry") or {}
    if entry and not fig.get("redraw_missing"):
        out.append(f"draw       {_short(fig, entry.get('file'))}:{entry.get('line', '?')}")
    chain = " -> ".join(f"{fn.get('name')} {_short(fig, fn.get('file'))}:{fn.get('line', '?')}" for fn in info.get("functions") or [])
    if chain:
        out.append(f"draws      {chain}")
    if info.get("data"):
        out.append(f"data       {_short(fig, info['data'])}")
    recipe = fig.get("recipe") if isinstance(fig.get("recipe"), dict) else {}
    chosen = recipe.get("set") or {}
    settings = []
    for s in info.get("settings") or []:
        value = chosen.get(s["name"], s.get("value"))
        default = f" (default {json.dumps(s['default'])})" if "default" in s and s["default"] != value else ""
        settings.append(f"{s['name']}={json.dumps(value, ensure_ascii=False)[:40]}{default}")
    if settings:
        out.append("settings   " + "\n           ".join(_wrap(settings, 100)))
    if fig.get("redraw"):
        out.append(f"redraw     {fig['redraw']}   (--dry draws without replacing, --undo goes back)")
    elif fig.get("redraw_missing"):
        out.append(f"redraw     not possible yet: {fig['redraw_missing']}")
    return out


def _short(fig: dict, path) -> str:
    """A path inside the figure's cache folder as ``figures/<id>/...``; any other path as it is."""
    text, folder = str(path or "?"), (fig.get("cache") or {}).get("dir")
    mark = f"/{folder}/" if folder else None
    return text[text.index(mark) + 1:] if mark and mark in text else text


def cmd_outline(a):
    deck = _deck(a.dir)
    resolved = deck.resolved()
    from . import lint
    findings = lint.lint(resolved, _measured(deck))
    rows = []
    for s in resolved["slides"]:
        els = {e["id"]: e for e in s["elements"]}
        title = s["title"]
        if els.get("subtitle") and els["subtitle"].get("text") and s["template"] in ("overview", "point", "summary"):
            title = f"{title} / {els['subtitle']['text']}"
        rows.append({"n": s["number"], "id": s["id"], "template": s["template"], "steps": s["steps"], "title": title,
                     "takeaway": els.get("takeaway", {}).get("text", ""), "hidden": s["hidden"],
                     "lint": [f["rule"] for f in findings if f["slide"] == s["id"]]})
    if a.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return
    for r in rows:
        flag = "  (hidden)" if r["hidden"] else ""
        print(f"p{r['n'] or '-':<3} {r['id']:<22} {r['template']:<9} {r['title'][:60]}{flag}")
        if r["takeaway"]:
            print(f"      → {r['takeaway'][:80]}")
        if r["lint"]:
            print(f"      lint: {', '.join(r['lint'])}")


def cmd_lint(a):
    deck = _deck(a.dir)
    resolved = deck.resolved()
    from . import lint
    measured = _measured(deck)
    if a.measure:
        from . import export
        base, bg = _base_for(deck.dir)
        try:
            measured = export.snapshot_layout(base)
            (deck.dir / ".livedeck").mkdir(exist_ok=True)
            (deck.dir / ".livedeck" / "layout.json").write_text(json.dumps(measured))
        finally:
            if bg:
                bg.close()
    findings = lint.lint(resolved, measured)
    if a.slide:
        sid = _slide(deck, a.slide)["id"]
        findings = [f for f in findings if f["slide"] == sid]
    if a.json:
        print(json.dumps({"findings": findings, "summary": lint.summary(findings), "measured": measured is not None}, ensure_ascii=False, indent=1))
    else:
        for f in findings:
            print(f"{f['level']:<7} {f['slide'] or '-':<20} {(f['el'] or ''):<16} {f['rule']:<16} {f['message']}")
        s = lint.summary(findings)
        print(f"{s['errors']} error(s), {s['warnings']} warning(s), {s['info']} note(s)" + ("" if measured else "  (not measured: run with --measure for overflow)"))
    sys.exit(lint.exit_code(findings))


def cmd_check(a):
    try:
        deck = Deck.load(Path(a.dir))
    except DeckError as error:
        if a.json:
            print(json.dumps({"ok": False, "findings": [{"level": "error", "message": str(error)}]}))
        else:
            print(f"error   {error}")
        sys.exit(1)
    findings = [f.as_dict() for f in deck.findings]
    if a.json:
        print(json.dumps({"ok": not any(f["level"] == "error" for f in findings), "findings": findings}, ensure_ascii=False))
    else:
        for f in findings:
            print(f"{f['level']:<7} {(f['slide'] or '-'):<20} line {f['line'] or '?':<4} {f['message']}")
        print(f"{len(deck.plain().get('slides') or [])} slides, {len(findings)} finding(s)")
    sys.exit(1 if any(f["level"] == "error" for f in findings) else 0)


def cmd_fmt(a):
    deck = _deck(a.dir)
    before, after = deck.text, deck.dumps()
    if a.check:
        if before != after:
            sys.stdout.writelines(difflib.unified_diff(before.splitlines(True), after.splitlines(True), "deck.yaml", "deck.yaml (fmt)"))
            sys.exit(1)
        print("deck.yaml is formatted")
        return
    if before != after:
        try:
            deck.save()
        except DeckError as error:
            raise SystemExit(f"livedeck: {error}") from None
        print("deck.yaml reformatted")
    else:
        print("deck.yaml unchanged")


def cmd_op(a):
    from . import ops
    # `livedeck op '{...}'` without a folder: argparse gives the JSON to `dir`; move it over
    if a.json_or_dash is None or (not Path(a.dir).is_dir() and (a.dir.lstrip().startswith(("{", "[")) or a.dir == "-")):
        a.json_or_dash, a.dir = (a.dir, a.json_or_dash or ".") if a.json_or_dash is None or not Path(a.json_or_dash).is_dir() else (a.dir, a.json_or_dash)
    if a.json_or_dash is None:
        raise SystemExit("livedeck op: give one op as JSON, a JSON list, or - for JSON lines on stdin")
    deck = _deck(a.dir)
    if a.json_or_dash == "-":
        raw = [line for line in sys.stdin.read().splitlines() if line.strip()]
        items = [json.loads(line) for line in raw]
        if len(items) == 1 and isinstance(items[0], list):
            items = items[0]
    else:
        parsed = json.loads(a.json_or_dash)
        items = parsed if isinstance(parsed, list) else [parsed]
    before = deck.text
    try:
        summaries = ops.apply_all(deck, items)
        if a.dry_run:
            after = deck.dumps()
            sys.stdout.writelines(difflib.unified_diff(before.splitlines(True), after.splitlines(True), "deck.yaml", "deck.yaml (after)"))
            print("\n".join(summaries))
            return
        deck, summaries = ops.commit(deck, items, summaries)      # another writer meanwhile: applied again to theirs
    except ops.OpError as error:
        raise SystemExit(f"livedeck: refused: {error}") from None
    except DeckError as error:
        raise SystemExit(f"livedeck: {error}") from None
    _journal(deck, items, summaries)
    print("\n".join(summaries))


def _journal(deck: Deck, items: list[dict], summaries: list[str]) -> None:
    state_dir = deck.dir / ".livedeck"
    state_dir.mkdir(exist_ok=True)
    import datetime as dt
    with (state_dir / "journal.jsonl").open("a", encoding="utf-8") as fh:
        for item, summary in zip(items, summaries):
            fh.write(json.dumps({"t": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "op": item, "summary": summary, "via": "cli"}) + "\n")


def cmd_fig(a):
    """Redraw one figure through the deck's figure provider (figs.redraw), or copy its code to edit, or undo a redraw."""
    from . import figs, ops
    deck = _deck(a.dir)
    slide, el = _figure(deck, a.target, a.figure)
    try:
        if a.undo:
            return _fig_undo(deck, slide, el, a)
        prov = figs.provider_for(deck, el)
        if prov is None:
            raise figs.FigError("this figure is not in the figure cache (livedeck add) and the deck has no `figure_provider` "
                                "in deck.yaml, so livedeck cannot redraw it (docs/CONTRACT.md §8 in the livedeck repo)")
        if a.edit is not None:
            if a.set or a.unset or a.reset or a.dry:
                raise figs.FigError("--edit only copies the drawing code; change it, then run fig again with --set")
            result = figs.call(prov, deck.dir, "edit", figs.provider_name(el), *([a.edit] if a.edit else []))
            if a.json:
                print(json.dumps(result, ensure_ascii=False))
                return
            where = f"{_rel(deck, result.get('path'))}" + (f":{result['line']}" if result.get("line") else "")
            origin = f" (copied from {_rel(deck, result['copied_from'])})" if result.get("copied_from") else " (already in the overlay)"
            print(f"edit {where}{origin}\nthen: livedeck fig {'' if a.dir == '.' else a.dir + ' '}{_fig_ref(slide, el['id'])} --set KEY=VALUE")
            return
        report = figs.redraw(deck.dir, slide["id"], el["id"], settings_given=figs.parse_settings(a.set), unset=a.unset,
                             reset=a.reset, dry=a.dry, control=not a.no_control)
        _fig_report(deck, report, a, _fig_ref(slide, el["id"]))
    except ops.OpError as error:
        raise SystemExit(f"livedeck: refused: {error}") from None
    except (figs.FigError, DeckError, OSError) as error:
        raise SystemExit(f"livedeck: {error}") from None


def drawn_rect(el: dict) -> list[float]:
    """Where an image element draws inside its box (object-fit: contain, after its crop), in pt: render.js drawnRect."""
    x, y, w, h = el["box"]
    nat = el.get("natural")
    if not nat:
        return [x, y, w, h]
    crop = el.get("crop") if isinstance(el.get("crop"), list) and len(el["crop"]) == 4 else [0, 0, 1, 1]
    cw, ch = nat[0] * (crop[2] - crop[0]), nat[1] * (crop[3] - crop[1])
    if not (cw > 0 and ch > 0):
        return [x, y, w, h]
    s = min(w / cw, h / ch)
    return [x + (w - cw * s) / 2, y + (h - ch * s) / 2, cw * s, ch * s]


def cmd_callout(a):
    """A highlight over part of a figure, and a short annotation beside it (the template: call out the part of a
    figure you want to draw attention to), as extras of the slide."""
    from . import ops
    deck = _deck(a.dir)
    slide, el = _figure(deck, a.target, a.figure)
    if bool(a.frac) == bool(a.px):
        raise SystemExit("livedeck callout: give the region as --frac X0 Y0 X1 Y1 (fractions of the image) or --px X0 Y0 X1 Y1")
    nat = el.get("natural") or [1, 1]
    x0, y0, x1, y1 = a.frac if a.frac else [a.px[0] / nat[0], a.px[1] / nat[1], a.px[2] / nat[0], a.px[3] / nat[1]]
    crop = el.get("crop") if isinstance(el.get("crop"), list) and len(el["crop"]) == 4 else [0, 0, 1, 1]
    fx = lambda v: (v - crop[0]) / (crop[2] - crop[0])          # noqa: E731 - fractions of the whole file, then of the crop
    fy = lambda v: (v - crop[1]) / (crop[3] - crop[1])          # noqa: E731
    dx, dy, dw, dh = drawn_rect(el)
    pad = a.pad
    box = [round(dx + fx(x0) * dw - pad, 1), round(dy + fy(y0) * dh - pad, 1),
           round((fx(x1) - fx(x0)) * dw + 2 * pad, 1), round((fy(y1) - fy(y0)) * dh + 2 * pad, 1)]
    step = a.step or int(el.get("step") or 1)
    base = a.id or f"{el['id']}-callout"
    items = [{"op": "add_element", "slide": slide["id"], "element": {"id": base, "type": "rect", "box": box, "stroke": "callout",
                                                                    "width": 2, **({"step": step} if step > 1 else {})}}]
    if a.text:
        w, h = 132, 58
        x = box[0] + box[2] + 8 if box[0] + box[2] + 8 + w <= 952 else box[0] - 8 - w
        y = min(max(box[1] + box[3] / 2 - h / 2, 8), 532 - h)
        items.append({"op": "add_element", "slide": slide["id"], "element": {"id": f"{base}-note", "type": "text", "text": a.text,
                      "box": [round(x, 1), round(y, 1), w, h], "style": "annotation", **({"step": step} if step > 1 else {})}})
    try:
        deck, summaries = ops.commit(deck, items)
    except ops.OpError as error:
        raise SystemExit(f"livedeck: refused: {error}") from None
    except DeckError as error:
        raise SystemExit(f"livedeck: {error}") from None
    _journal(deck, items, summaries)
    print("\n".join(summaries) + f"\n  highlight {box} pt" + (f"; note at {items[-1]['element']['box']}" if a.text else "")
          + "  (move or resize them in the editor, or set_box)")


def _change(d: dict | None) -> str:
    """One line for a figs.compare result."""
    if d is None:
        return "-"
    if d.get("before") is None and "size_before" not in d:
        return f"new file, {d['size'][0]}x{d['size'][1]} px"
    if d.get("changed") is None:
        return f"size changed {d['size_before'][0]}x{d['size_before'][1]} -> {d['size'][0]}x{d['size'][1]} px; compare by eye"
    if not d["changed"]:
        return "no pixel changed"
    x0, y0, x1, y1 = d["bbox"]
    return (f"{d['changed']:,} of {d['pixels']:,} px changed ({100 * d['changed'] / d['pixels']:.1f}%), all inside "
            f"x {x0}-{x1 - 1}, y {y0}-{y1 - 1} of {d['size'][0]}x{d['size'][1]}")


def _fig_report(deck: Deck, r: dict, a, ref: str) -> None:
    if a.json:
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return
    what = ", ".join(f"{k}={json.dumps(v)}" for k, v in r["set"].items()) or "no settings"
    was = (r.get("code") or {}).get("before") if r.get("kept_in") == "code" else r["set_before"]
    before = ", ".join(f"{k}={json.dumps(v)}" for k, v in (was or {}).items()) or ("defaults" if r.get("code") else "none")
    print(f"p{r['page'] or '-'} {r['slide']} / {r['figure']}  {r['src']}" + ("   (dry run: nothing replaced)" if r.get("dry") else ""))
    print(f"  drawn in {r['seconds']} s with {what} (before: {before})")
    if r.get("effect") is not None:
        print(f"  the settings: {_change(r['effect'])}  (against a redraw with the old settings)")
        drift = r.get("drift")
        if drift is not None and drift.get("changed") != 0:
            print(f"  note: a redraw with the old settings already differs from the current file: {_change(drift)}"
                  f" (another python, matplotlib or fonts drew it, or its code changed)")
        print(f"  against the current file: {_change(r['diff'])}")
    else:
        print(f"  against the current file: {_change(r['diff'])}")
    if r.get("before_after"):
        print(f"  before | after: {_rel(deck, r['before_after'])}")
    if r.get("dry"):
        print(f"  drawn file: {_rel(deck, r['drawn'])}")
        return
    replaced = r["replaced"]
    kind = f"a link to {replaced['link']}" if replaced["link"] else "the previous file"
    here = "" if a.dir == "." else f"{a.dir} "
    print(f"  replaced {kind} (livedeck fig {here}{ref} --undo puts it back)")
    if r.get("code"):
        c = r["code"]
        at = f":{c['line']}" if c.get("line") else ""
        print(f"  code: {_rel(deck, c.get('file'))}{at}  {' '.join(str(c.get('code', '')).split())[:160]}")
    if r.get("recipe") or r.get("kept_in") != "code":
        print(f"  recipe: {json.dumps(r['recipe'], ensure_ascii=False) if r['recipe'] else 'none'}")


def _fig_undo(deck: Deck, slide: dict, el: dict, a) -> None:
    from . import figs
    out = figs.undo_redraw(deck.dir, slide["id"], el["id"], force=a.force)
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return
    record, restore = out["restored"], out["recipe"]
    kind = f"the link to {record['link']}" if record.get("link") else f"the file from before {record['at']}"
    code = out.get("code")
    tail = f"; settings back in {_rel(deck, code.get('file'))}: {code.get('code', '').strip()[:120]}" if code else ""
    print(f"{el['src']}: restored {kind}; recipe: {json.dumps(restore, ensure_ascii=False) if restore else 'none'}{tail}")


def cmd_new(a):
    if a.weekly:
        return _new_weekly(a)
    from .model import IMAGE_SUFFIXES
    out = Path(a.dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    figures = out / "figures"
    figures.mkdir(exist_ok=True)
    slides = []
    if a.from_dir:
        import shutil
        src_dir = Path(a.from_dir)
        files = sorted(p for p in src_dir.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)
        for p in files:
            target = figures / p.name
            if not target.exists() or target.read_bytes() != p.read_bytes():
                shutil.copy2(p, target)
            sid = p.stem.replace("_", "-").lower()
            slides.append({"id": sid, "template": "figure", "title": "Claim…", "figure": f"figures/{p.name}", "takeaway": "So what…",
                           "notes": f"Figure: {p.name}"})
    if not slides:
        slides = [{"id": "title", "template": "title", "title": a.title or out.name, "subtitle": "", "byline": ""},
                  {"id": "first", "template": "figure", "title": "Claim…", "takeaway": "So what…"}]
    else:
        slides.insert(0, {"id": "title", "template": "title", "title": a.title or out.name, "byline": ""})
    from . import yamlio
    doc = {"livedeck": 1, "meta": {"title": a.title or out.name}, "slides": slides}
    text = yamlio.dumps(doc)
    (out / "deck.yaml").write_text(text, encoding="utf-8")
    from . import guide, weekly
    guide.install(out, weekly=False)
    weekly.write_wrapper(out, made_by="livedeck new")        # ./ld: this livedeck from inside the deck, as a weekly deck has
    weekly.write_launch(out, a.port, name=f"deck-{out.name}")
    print(f"created {out / 'deck.yaml'} with {len(slides)} slides; edit it, or run: livedeck serve {out}")


def _new_weekly(a):
    from . import weekly
    if a.from_dir:
        raise SystemExit("livedeck new --weekly starts from the template; add figures with `livedeck add` afterwards")
    previous = False if a.previous == "none" else a.previous
    try:
        r = weekly.new_deck(Path(a.dir), date=a.date, previous=previous, title=a.title, port=a.port)
    except (weekly.WeeklyError, DeckError) as error:
        raise SystemExit(f"livedeck: {error}") from None
    carried = f"; Last week carries {r['carried']} line(s) from {r['previous']}" if r["previous"] else "; no earlier weekly deck beside it"
    print(f"created {r['dir']}/deck.yaml (weekly template, {r['date']}){carried}")
    print(f"  serve it:  livedeck serve {r['dir']}" + (f"   (browser pane: {r['launch']})" if r["launch"] else ""))
    print(f"  add figures: livedeck add {r['dir']} PATH...   (CLAUDE.md there has the procedure)")


def cmd_add(a):
    """Put figures into the deck's figure cache and print the leads to their code and data (cache.py)."""
    from . import cache
    items = list(a.items)
    deck_dir = "."
    if items and Path(items[0]).is_dir() and (Path(items[0]) / "deck.yaml").is_file():
        deck_dir = items.pop(0)
    if not items:
        raise SystemExit("livedeck add [DIR] PATH...: give the figure files")
    if a.id and len(items) > 1:
        raise SystemExit("livedeck add: --id names one figure")
    try:
        results = cache.add(Path(deck_dir), items, ids=[a.id] if a.id else None, leads=not a.no_leads)
    except cache.CacheError as error:
        raise SystemExit(f"livedeck: {error}") from None
    if a.json:
        print(json.dumps(results, ensure_ascii=False, indent=1))
        return
    for r in results:
        _print_added(r, deck_dir)


def _print_added(r: dict, deck_dir: str) -> None:
    src = r.get("source") or {}
    size = "x".join(str(v) for v in src.get("size") or []) + " px" if src.get("size") else ""
    dpi = f", {src['dpi']:g} dpi" if src.get("dpi") else ""
    print(f"{r['status']:<9} {r['dir']}/   from {src.get('path')}  ({size}{dpi})")
    print(f"  slide src  {r['src']}")
    repo = r.get("repo") or {}
    if repo:
        state = f"{repo.get('branch')}, {'dirty' if repo.get('dirty') else 'clean'}"
        print(f"  repo       {repo.get('path')} @ {str(repo.get('commit'))[:10]} ({state}); the figure is {repo.get('figure_path')}")
    if r.get("python"):
        print(f"  python     {r['python']}")
    leads = r.get("leads") or {}
    code = leads.get("code") or []
    for k, hit in enumerate(code[:4]):
        head = "code      " if k == 0 else "          "
        on = f" [{hit['ref']}]" if hit.get("ref") else ""
        print(f"  {head} {hit['file']}:{hit['line']}{on}  {hit['text'][:110]}")
    if not code and r.get("repo"):
        print("  code       nothing in the clone names it (all branches searched)")
    for s in (leads.get("scripts") or [])[:3]:
        mark = f" (names it: lines {', '.join(map(str, s['lines']))})" if s.get("names_figure") else ""
        print(f"  script     {s['path']}{mark}")
    if leads.get("missing_code"):
        print(f"  missing    named by a README but in no commit here: {', '.join(leads['missing_code'][:4])} (another machine or an unpushed branch?)")
    if len(code) > 4:
        print(f"             ... {len(code) - 4} more (git grep {leads.get('code_term')!r})")
    if leads.get("modules"):
        print(f"  modules    {', '.join(leads['modules'][:5])}")
    for readme in (leads.get("readme") or [])[:2]:
        print(f"  readme     {readme['path']}: {readme.get('heading', '')[:90]}")
        for line in (readme.get("commands") or [])[:2]:
            print(f"             $ {line[:120]}")
    tables = leads.get("tables") or []
    if tables:
        names = ", ".join(Path(t["path"]).name for t in tables[:5])
        print(f"  tables     {len(tables)} beside it: {names}{' ...' if len(tables) > 5 else ''}")
    for th in (leads.get("threads") or [])[:3]:
        print(f"  thread     {th['id']} ({th['mentions']} x {th.get('term')!r}): {str(th.get('latest') or '')[:90]}")
    if r["status"] in ("added", "refreshed"):
        here = "" if deck_dir in (".", "") else f"{deck_dir} "
        program = _program(_deck(deck_dir or "."), deck_dir or ".")
        print(f"  next       build the cache (its brief: {program} guide --print cache-brief), then: {program} cache check {here}{r['id']}")


def _deck_and_key(first: str | None, second: str | None) -> tuple[str, str | None]:
    """(deck folder, figure key) from `[DIR] KEY`: the first word is the folder when it holds a deck.yaml."""
    if first is not None and second is None and not (Path(first).is_dir() and (Path(first) / "deck.yaml").is_file()):
        return ".", first
    return first or ".", second


def cmd_cache(a):
    """The figure cache: ``list`` the cached figures, ``check`` that one redraws its original, ``show`` its card."""
    from . import cache
    deck_dir, key = _deck_and_key(a.dir, a.figure)
    try:
        if a.action == "list":
            rows = cache.listing(Path(deck_dir))
            if a.json:
                print(json.dumps(rows, ensure_ascii=False, indent=1))
                return
            if rows:
                print(f"{'cache id':<34} {'check':<12} {'page slide/element':<40} code")
            for r in rows:
                check = r.get("check") or {}
                state = "ok" if check.get("ok") else (f"{check.get('pixels_changed')} px differ" if check.get("pixels_changed") is not None
                                                     else "failed" if check.get("error") else "unchecked")
                entry = r.get("entry") or {}
                where = f"{entry.get('file')}:{entry.get('line')}" if entry else "not built"
                used = ", ".join(f"p{u['page'] or '-'} {u['at']}" for u in r.get("used") or []) or "(on no slide)"
                print(f"{r['id']:<34} {state:<12} {used:<40} {where}")
            print(f"{len(rows)} cached figure(s)" + ("; name one by its cache id or by the slide/element beside it" if rows else ""))
            return
        if key is None:
            raise SystemExit(f"livedeck cache {a.action} [DIR] FIGURE (a cache id, a page, a slide id or slide/element)")
        if a.action == "check":
            r = cache.check(Path(deck_dir), key, a.which)
            if a.json:
                print(json.dumps(r, ensure_ascii=False, indent=1))
            elif r.get("error"):
                print(f"{r['id']}: the redraw failed: {r['error']}")
            elif r.get("ok"):
                print(f"{r['id']}: redraws the original exactly ({r['of']:,} px, {r['seconds']} s, {r.get('python')})")
            else:
                print(f"{r['id']}: {r.get('pixels_changed')} of {r.get('of')} px differ (sizes {r.get('size')} vs {r.get('size_original')}, "
                      f"inside {r.get('bbox')}); old | new: {r.get('diff_png')}")
            if r.get("note"):
                print(f"  note: {r['note']}")
            sys.exit(0 if r.get("ok") else 1)
        if a.action == "show":
            folder = cache.resolve(Path(deck_dir), key, a.which)
            print((folder / cache.CARD).read_text(encoding="utf-8"))
            settings = cache.read_settings(folder)
            if settings:
                print("# settings.json\n" + json.dumps(settings, indent=1))
            return
    except cache.CacheError as error:
        raise SystemExit(f"livedeck: {error}") from None


def cmd_py(a):
    """Run python against a cached figure's data, in its folder and with its python (a quick analysis in the chat)."""
    from . import cache
    deck_dir, key = _deck_and_key(a.dir, a.figure)
    if key is None:
        raise SystemExit("livedeck py [DIR] FIGURE (-c CODE [--save NAME] | --script FILE) [--arg A ...]")
    if (a.code is None) == (a.script is None):
        raise SystemExit("livedeck py: give either -c CODE or --script FILE")
    try:
        code = cache.run_python(Path(deck_dir), key, code=a.code, script=a.script, args=a.arg, save=a.save, figure=a.which)
    except cache.CacheError as error:
        raise SystemExit(f"livedeck: {error}") from None
    sys.exit(code)


def cmd_import(a):
    """A .pptx (PowerPoint, Google Slides, Keynote, Claude Slides) or a v0 slides.py into a new deck folder."""
    from . import importer
    out = Path(a.out).resolve()
    source = Path(a.file).expanduser()
    figures_dir = Path(a.figures) if a.figures else source.resolve().parent / "figures"
    try:
        report = importer.import_file(source, out, figures_dir if figures_dir.exists() else None, mapping=a.map,
                                      stage=getattr(a, "stage", None), key=getattr(a, "key", None) or "ArrowRight")
    except DeckError as error:
        raise SystemExit(f"livedeck import: {error}") from None
    from . import guide
    guide.install(out, weekly=False, replace=False)
    deck = Deck.load(out)
    path = report["path"]
    if report["kind"] == "html":
        _print_html_report(report, deck, out)
        return
    if report["kind"] != "pptx":
        print(f"wrote {path} with {len(deck.plain().get('slides') or [])} slides; {len(deck.findings)} finding(s)")
        for f in deck.findings:
            print(f"  {f.level}: {f.message}")
        return
    _print_pptx_report(report, deck, out)


TEMPLATE_ORDER = ("title", "figure", "text", "free")


def _print_pptx_report(r: dict, deck: Deck, out: Path) -> None:
    counts = r["counts"]
    page = "x".join(f"{v:g}" for v in r["page"])
    by = ", ".join(f"{counts[t]} {t}" for t in TEMPLATE_ORDER if counts.get(t))
    faithful = r.get("faithful")
    hidden = f", {r['hidden']} hidden" if r["hidden"] else ""
    print(f"wrote {path_rel(path=r['path'])} from {r.get('generator') or 'a .pptx'} ({page} pt page, scaled {r['scale']:g}): "
          f"{r['slides']} slides ({by}){hidden}")
    figs = r["figures"]
    if faithful:
        shapes = sum(1 for s in deck.plain().get("slides") or [] for e in (s.get("extras") or []) if e.get("type") in ("rect", "path", "line", "arrow"))
        texts = sum(1 for s in deck.plain().get("slides") or [] for e in (s.get("extras") or []) if e.get("type") == "text")
        print(f"  kept       every slide as it is: {texts} texts, {shapes} shapes, theme.yaml (typefaces, palette, title band)")
        if r.get("fonts"):
            print(f"  fonts      embedded in the .pptx and written to fonts/: {', '.join(r['fonts'])}")
        if r.get("substituted"):
            print("  fonts      not embedded, drawn in a vendored face: " + ", ".join(f"{a} as {b}" for a, b in r["substituted"].items()))
        if r.get("preset_as_rect"):
            print(f"  not kept   shapes of these presets are drawn as rectangles: {', '.join(r['preset_as_rect'])}")
        if counts.get("mixed"):
            print(f"  not kept   {counts['mixed']} paragraphs mix typefaces, colours or weights inside a line: set in the first run's")
    print(f"  figures    {len(figs)} pictures as figures in the figure cache (figures/<id>/), none linked to code"
          + (f": {', '.join(f['id'] for f in figs[:6])}{' ...' if len(figs) > 6 else ''}" if figs else ""))
    n = lambda k, one, many: f"{k} {one if k == 1 else many}"                   # noqa: E731
    kept = [f"speaker notes of {n(counts['notes'], 'slide', 'slides')}" if counts.get("notes") else None,
            f"{n(r['sections'], 'section', 'sections')} as the agenda (slides carry `section`)" if r["sections"] else None,
            f"{n(counts['tables'], 'table', 'tables')} as one text per cell" if counts.get("tables") else None,
            f"{n(counts['decorations'], 'thin, small or decorative picture', 'thin, small or decorative pictures')} as image extras"
            if counts.get("decorations") else None,
            f"{n(counts['statements'], 'statement title', 'statement titles')} kept where and as large as they were"
            if counts.get("statements") else None,
            f"{n(counts['levels'], 'text', 'texts')} with sub-levels (written as `level`, which talk slides do not indent)"
            if counts.get("levels") else None,
            f"{n(counts['mixed_sizes'], 'text', 'texts')} of mixed sizes, set at the largest" if counts.get("mixed_sizes") else None]
    for line in filter(None, kept):
        print(f"  kept       {line}")
    dropped = r.get("dropped") or {}
    if dropped:
        print("  not kept   " + "; ".join(f"{v} x {k}" for k, v in sorted(dropped.items(), key=lambda kv: -kv[1])))
    for sid, message in r["messages"]:
        print(f"  {sid or '-':<11}{message}")
    errors = [f for f in deck.findings if f.level == "error"]
    print(f"  check      {len(deck.findings)} finding(s), {len(errors)} error(s); next: livedeck lint {out} --measure, "
          f"livedeck serve {out}")
    print("  link a figure to the code that draws it (optional): the deck's CLAUDE.md, 'Linking a picture to its code'")


def _print_html_report(r: dict, deck: Deck, out: Path) -> None:
    c, html = r["counts"], r["html"]
    n = lambda k, one, many: f"{k} {one if k == 1 else many}"                   # noqa: E731
    print(f"wrote {path_rel(path=r['path'])} from {r['generator']}: {n(r['slides'], 'slide', 'slides')} (all free), "
          f"{n(c.get('steps', 0), 'step', 'steps')} from {n(html['presses'], 'press', 'presses')}; every slide as the audience sees it "
          f"by default, run with no network")
    figs = r["figures"]
    print(f"  kept       {n(c.get('texts', 0), 'text', 'texts')}, {n(c.get('shapes', 0), 'shape', 'shapes')}, "
          f"{n(c.get('art', 0), 'SVG picture', 'SVG pictures')} and {n(c.get('images', 0), 'small or repeated image', 'small or repeated images')} "
          f"as extras; theme.yaml (ink, paper, title look, page number)")
    print(f"  figures    {n(len(figs), 'picture', 'pictures')} as figures in the figure cache (figures/<id>/), none linked to code"
          + (f": {', '.join(f['id'] for f in figs[:6])}{' ...' if len(figs) > 6 else ''}" if figs else ""))
    if r.get("substituted"):
        print("  fonts      drawn in a vendored face: " + ", ".join(f"{a} as {b}" for a, b in r["substituted"].items()))
    if c.get("mixed"):
        print(f"  not kept   {n(c['mixed'], 'text', 'texts')} mix weights, colours or sizes inside a line: set in the largest part's")
    if c.get("notes"):
        print(f"  kept       a note on {n(c['notes'], 'slide', 'slides')} that hold{'s' if c['notes'] == 1 else ''} a live part, naming what was lost")
    dropped = r.get("dropped") or {}
    if dropped:
        print("  not kept   " + "; ".join(f"{v} x {k}" for k, v in sorted(dropped.items(), key=lambda kv: -kv[1])))
    reached = n(len(html["refused"]), "address", "addresses") if html["refused"] else "no address"
    print(f"  sandbox    the page reached for {reached}, every request refused (nothing it ran left the browser)"
          + (f"; the page logged {n(len(html['page_messages']), 'error', 'errors')}" if html["page_messages"] else ""))
    for sid, message in r["messages"]:
        print(f"  slide      {sid}: {message}" if sid else f"  note       {message}")
    errors = [f for f in deck.findings if f.level == "error"]
    print(f"  check      {len(deck.findings)} finding(s), {len(errors)} error(s); next: livedeck lint {out} --measure, "
          f"livedeck serve {out}")


def path_rel(path: Path) -> str:
    try:
        return str(Path(path).resolve().relative_to(Path.cwd()))
    except ValueError:
        return str(path)


def cmd_build(a):
    """Make again what the deck folder derives from its sources (build.py): deck.yaml from deck.py when the deck has
    one, each figure from its folder, then check, lint and the PDF.  Exit 1 when the deck was not built (deck.py failed,
    an edited deck.yaml was refused, a figure did not draw, check found errors, the export failed); never for lint.
    ``--init`` builds nothing: it writes the source of a deck that has none (build.init)."""
    from . import build
    if a.init:
        if a.pull or a.discard_edits or a.keep_edits or a.python or a.out or a.no_export or a.no_measure:
            raise SystemExit("livedeck build --init only writes the deck's source; run `livedeck build` with its options afterwards")
        try:
            made = build.init(Path(a.dir))
        except (build.BuildError, DeckError) as error:
            raise SystemExit(f"livedeck build --init: {error}") from None
        if a.json:
            print(json.dumps(made, ensure_ascii=False, indent=1))
            return
        kept = f"; what it replaced is kept in {os.path.relpath(made['kept'], made['dir'])}" if made["kept"] else ""
        print(f"source    {made['source']} and {made['fixed']} written: {made['slides']} slides as they are, every id and key kept")
        print(f"stamp     deck.yaml marked as built (meta.built){kept}")
        print(f"next      `livedeck build` now goes through with nothing to write; change a slide for good in {made['fixed']} "
              f"(or compute it in {made['source']})")
        return
    lines: list[str] = []

    def say(step: str, text: str) -> None:
        line = f"{step:<9} {text}"
        lines.append(line)
        if not a.json:
            print(line, flush=True)

    try:
        report = build.build(Path(a.dir), pull=a.pull, discard_edits=a.discard_edits, keep_edits=a.keep_edits, python=a.python,
                             measure=not a.no_measure, export=not a.no_export, out=Path(a.out) if a.out else None, say=say)
    except (build.BuildError, DeckError) as error:
        raise SystemExit(f"livedeck build: {error}") from None
    if a.json:
        print(json.dumps(dict(report, lines=lines), ensure_ascii=False, indent=1))
    elif report["ok"]:
        print("built" + (f"; what it replaced is kept in {os.path.relpath(report['kept'], report['dir'])}" if report["kept"] else ""))
    else:
        print("NOT BUILT: " + "; ".join(report["failed"]))
    sys.exit(0 if report["ok"] else 1)


def cmd_fill(a):
    """Fill figure folders from a handoff folder's manifest.csv (handoff.py): for each row that names a script, the
    script and the modules beside it that it imports into code/, its tables into data/, the script's named options as
    settings, draw.py and the card.  Nothing that was handed over is run."""
    from . import handoff
    try:
        rows = handoff.fill(Path(a.dir), Path(a.handoff), python=a.python)
    except handoff.HandoffError as error:
        raise SystemExit(f"livedeck fill: {error}") from None
    count: dict[str, int] = {}
    for r in rows:
        count[r["status"]] = count.get(r["status"], 0) + 1
        if r["status"] == "no script":
            continue
        what = ""
        if r["status"] in ("filled", "copied"):
            what = f"code/ {', '.join(r['code'])}; data/ {', '.join(r['data']) or 'nothing'}"
            what += f"; {r['settings']} settings" if r["status"] == "filled" else ""
        tail = "; ".join(x for x in (what, r["note"]) if x)
        print(f"row {r['row']:<3} slide {r['slide_number']:<3} {r['slide_id'][:16]:<16} {r['status']:<10} {r['figure'] or '-':<14} {tail}")
    order = ("filled", "copied", "has code", "no match", "ambiguous", "refused", "no script")
    print(", ".join(f"{count[s]} {s}" for s in order if count.get(s)) + f" (of {len(rows)} rows); nothing that was handed over was run")
    filled = [r["figure"] for r in rows if r["status"] == "filled"]
    if filled:
        from . import cache
        python = "" if a.python else " (and name the python that has their packages: `python:` in each figure.yaml)"
        print(f"the filled figures wait for the user's word, and nothing draws them until it is given: the user reads "
              f"figures/<id>/draw.py and figures/<id>/code/{python}, then runs: {cache.allow_command(Path(a.dir), filled)} "
              f"(an agent never runs it)")
    copied = [r["figure"] for r in rows if r["status"] == "copied"]
    if copied:
        print(f"the copied figures have no draw() yet; once one is written they wait for the user's word as well: {' '.join(copied)}")


def cmd_allow(a):
    """Give the word for figures whose handed-over code waits (cache.allow): recorded in each card, after which `fig`,
    `build` and the editor run that code like any other figure's.  With no figure named it lists the ones that wait."""
    from . import cache
    deck_dir = Path(a.dir)
    try:
        if not a.figures and not a.all:
            waiting = [f.name for f in cache.folders(deck_dir.resolve()) if cache.waits(f)]
            if not waiting:
                print("no figure of this deck waits")
                return
            for name in waiting:
                print(cache.wait_text(deck_dir.resolve() / "figures" / name))
            raise SystemExit(f"livedeck allow: name the figures (or --all): {' '.join(waiting)}")
        rows = cache.allow(deck_dir, a.figures, everything=a.all)
    except cache.CacheError as error:
        raise SystemExit(f"livedeck: {error}") from None
    for r in rows:
        if r["status"] == "allowed":
            print(f"{r['figure']}: allowed by {r['by']} at {r['at']} (figures/{r['figure']}/figure.yaml, handoff.allowed); its code runs "
                  f"at the next fig or build")
        else:
            print(f"{r['figure']}: was allowed already, by {r.get('by')} at {r.get('at')}")
    if not rows:
        print("no figure of this deck waits")


def cmd_guide(a):
    """Bring a deck's agent guides (CLAUDE.md, .claude/orchestrator.md, .claude/agents/) and its selection hook
    (.claude/hooks/, .claude/settings.json) up to this livedeck's (guide.py), and give it an ``ld`` when it has none.
    ``--print NAME`` writes nothing and needs no deck: it prints a guide (the making guide, before a deck exists)."""
    from . import guide, weekly
    if a.print:
        try:
            sys.stdout.write(guide.text(a.print))
        except ValueError as error:
            raise SystemExit(f"livedeck guide: {error}") from None
        return
    deck = _deck(a.dir)
    for rel, what in guide.install(deck.dir, weekly=deck.doc.get("kind") == "weekly"):
        print(f"{rel}: {what}")
    if not (deck.dir / "ld").exists():
        weekly.write_wrapper(deck.dir, made_by="livedeck guide")
        print("ld: written")


def cmd_save(a):
    deck_dir = Path(a.dir).resolve()
    from . import server
    session = server.Session(deck_dir)
    try:
        result = session.save_git(a.message or "")
    except Exception as error:                        # noqa: BLE001
        raise SystemExit(f"livedeck: {getattr(error, 'args', [error])[0]}") from None
    print(f"committed {result['commit']}: {result['message'].splitlines()[0]}")


def cmd_verify(a):
    """Export twice and compare bytes (same host, same Chrome): the deck is reproducible when they match."""
    import hashlib
    import tempfile
    from . import export
    deck_dir = Path(a.dir).resolve()
    base, bg = _base_for(deck_dir)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            one, two = Path(tmp) / "one.pdf", Path(tmp) / "two.pdf"
            export.export_pdf(base, one)
            export.export_pdf(base, two)
            h1, h2 = hashlib.sha1(one.read_bytes()).hexdigest(), hashlib.sha1(two.read_bytes()).hexdigest()
            print(f"export 1 {h1}\nexport 2 {h2}\n{'identical' if h1 == h2 else 'DIFFERENT'} ({one.stat().st_size} bytes)")
            sys.exit(0 if h1 == h2 else 1)
    finally:
        if bg:
            bg.close()


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="livedeck", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_text, dir_positional=True):
        s = sub.add_parser(name, help=help_text)
        if dir_positional:
            s.add_argument("dir", nargs="?", default=".", help="deck folder (default: current)")
        s.set_defaults(fn=fn)
        return s

    s = add("serve", cmd_serve, "run the editor server")
    s.add_argument("--port", type=int, default=DEFAULT_PORT,
                   help="default %(default)s; when it is busy, the next free one, with a note on what holds it")
    s.add_argument("--no-open", action="store_true"); s.add_argument("--present", action="store_true")
    s = add("export", cmd_export, "print the deck to PDF with headless Chrome")
    s.add_argument("-o", "--out"); s.add_argument("--final", action="store_true", help="only the last step of each slide")
    s.add_argument("--no-appendix", action="store_true"); s.add_argument("--handout", action="store_true"); s.add_argument("--json", action="store_true")
    s = add("shot", cmd_shot, "screenshot one slide")
    s.add_argument("slide"); s.add_argument("-o", "--out", required=True); s.add_argument("--step", type=int, default=1); s.add_argument("--scale", type=float, default=2.0)
    s = add("show", cmd_show, "one slide (id, page number or figure): elements, figure files and the code that draws them")
    s.add_argument("slide"); s.add_argument("--json", action="store_true")
    s.add_argument("--no-provider", action="store_true", help="do not ask the deck's figure provider (faster)")
    s = add("fig", cmd_fig, "redraw a figure through the deck's figure provider and swap it in")
    s.add_argument("target", help="page number, slide id, slide/element, or the figure's id on its slide or in the cache")
    s.add_argument("--figure", help="which figure, when the slide has several: its id on the slide or its cache id")
    s.add_argument("--set", nargs="+", action="extend", default=[], metavar="KEY=VALUE", help="settings for this redraw (JSON values)")
    s.add_argument("--unset", nargs="+", action="extend", default=[], metavar="KEY", help="drop settings kept in recipe.set")
    s.add_argument("--reset", action="store_true", help="drop every setting kept in recipe.set")
    s.add_argument("--dry", action="store_true", help="draw and compare, replace nothing")
    s.add_argument("--no-control", action="store_true", help="skip the control redraw with the old settings")
    s.add_argument("--edit", nargs="?", const="", metavar="FILE", help="copy the drawing code (or FILE) into the deck's overlay")
    s.add_argument("--undo", action="store_true", help="put back what the last redraw replaced")
    s.add_argument("--force", action="store_true", help="with --undo: even if the file changed since the redraw")
    s.add_argument("--json", action="store_true")
    s = add("callout", cmd_callout, "highlight part of a figure on a slide, with an annotation beside it")
    s.add_argument("target", help="page number, slide id, slide/element or figure (as for fig)")
    s.add_argument("--figure", help="which figure, when the slide has several: its id on the slide or its cache id")
    s.add_argument("--frac", nargs=4, type=float, metavar=("X0", "Y0", "X1", "Y1"), help="the region in fractions of the image")
    s.add_argument("--px", nargs=4, type=float, metavar=("X0", "Y0", "X1", "Y1"), help="the region in pixels of the image file")
    s.add_argument("--text", help="the annotation (15.5 pt italic, beside the highlight)"); s.add_argument("--step", type=int)
    s.add_argument("--pad", type=float, default=3.0, help="pt around the region (default 3)"); s.add_argument("--id")
    s = add("outline", cmd_outline, "titles, takeaways and lint per slide"); s.add_argument("--json", action="store_true")
    s = add("lint", cmd_lint, "communication lint (exit 1 on errors)")
    s.add_argument("--json", action="store_true"); s.add_argument("--measure", action="store_true", help="measure text in headless Chrome first"); s.add_argument("--slide")
    s = add("check", cmd_check, "schema and file checks"); s.add_argument("--json", action="store_true")
    s = add("fmt", cmd_fmt, "rewrite deck.yaml in canonical form"); s.add_argument("--check", action="store_true")
    s = add("op", cmd_op, "apply one op, a JSON list, or JSON lines from stdin (-)")
    s.add_argument("json_or_dash", nargs="?"); s.add_argument("--dry-run", action="store_true")
    s = add("new", cmd_new, "start a deck, one figure slide per image in --from; --weekly: the weekly-meeting template")
    s.add_argument("--from", dest="from_dir"); s.add_argument("--title")
    s.add_argument("--weekly", action="store_true", help="a weekly-meeting deck holding only the template")
    s.add_argument("--date", help="--weekly: the meeting date (default: the folder name when it is a date, else today)")
    s.add_argument("--previous", help="--weekly: last week's deck folder (default: the newest weekly deck beside it; none: no carry-over)")
    s.add_argument("--port", type=int, default=DEFAULT_PORT, help="--weekly: the port in .claude/launch.json (default %(default)s)")
    s = add("add", cmd_add, "put figures into the deck's figure cache, with leads to their code and data", dir_positional=False)
    s.add_argument("items", nargs="+", metavar="[DIR] PATH", help="deck folder (optional), then the figure files")
    s.add_argument("--id", help="the cache id for one figure (default: from its file name)")
    s.add_argument("--no-leads", action="store_true", help="only copy; do not look for code, data and threads")
    s.add_argument("--json", action="store_true")
    s = add("cache", cmd_cache, "the figure cache: list | check FIGURE | show FIGURE", dir_positional=False)
    s.add_argument("action", choices=("list", "check", "show"))
    s.add_argument("dir", nargs="?", help="deck folder (default: current)"); s.add_argument("figure", nargs="?")
    s.add_argument("--figure", dest="which", help="which figure, when the slide has several"); s.add_argument("--json", action="store_true")
    s = add("py", cmd_py, "run python against a cached figure's data (in its folder, with its python)", dir_positional=False)
    s.add_argument("dir", nargs="?", help="deck folder (default: current)"); s.add_argument("figure", nargs="?")
    s.add_argument("-c", "--code"); s.add_argument("--script"); s.add_argument("--save", help="keep the code as analysis/NAME.py with its output")
    s.add_argument("--arg", action="append", default=[], help="an argument for the script (repeatable)")
    s.add_argument("--figure", dest="which", help="which figure, when the slide has several")
    s = add("import", cmd_import, "make a deck from a .pptx (PowerPoint, Google Slides, Keynote, Claude Slides), an HTML deck or a v0 slides.py",
            dir_positional=False)
    s.add_argument("file", help="the .pptx (also .pptm, .ppsx), the HTML deck (.html) or the v0 slides.py")
    s.add_argument("-o", "--out", required=True, help="the new deck folder")
    s.add_argument("--figures", help="slides.py only: the folder its figures are in (default: figures/ beside it)")
    s.add_argument("--map", action="store_true",
                   help=".pptx only: map the slides onto livedeck's templates (title, figure, text, free) instead of keeping "
                        "each slide as it is (the default: boxes, typefaces, colours, shapes, backgrounds)")
    s.add_argument("--stage", help="HTML only: a CSS selector for the box that shows one slide (default: the largest box with a "
                                   "slide's proportions)")
    s.add_argument("--key", default="ArrowRight",
                   help="HTML only: the key that advances the deck (default ArrowRight; also PageDown, Space, Enter)")
    s = add("build", cmd_build, "make again what the deck derives from its sources: deck.yaml from deck.py, the figures, the PDF")
    s.add_argument("--init", action="store_true",
                   help="for a deck with a deck.yaml and no deck.py: write its source (slides.json and a deck.py that prints it), build nothing")
    s.add_argument("--pull", action="store_true", help="first copy again every table whose source file changed (figure.yaml `data`, rule copied)")
    s.add_argument("--keep-edits", action="store_true",
                   help="write the edits made in deck.yaml since the last build into the file deck.py names as its fixed part "
                        "(`# fixed: slides.json`), all of them or none, then build")
    s.add_argument("--discard-edits", action="store_true",
                   help="replace a deck.yaml edited since the last build (it is kept under .livedeck/build/<time>/)")
    s.add_argument("--python", help="the python that runs deck.py (default: its `# python: PATH` line, else livedeck's)")
    s.add_argument("-o", "--out", help="the PDF (default: build/<folder name>.pdf)")
    s.add_argument("--no-export", action="store_true", help="do not write the PDF")
    s.add_argument("--no-measure", action="store_true", help="lint without measuring text in headless Chrome")
    s.add_argument("--json", action="store_true", help="print the report as JSON")
    s = add("fill", cmd_fill, "fill figure folders from a handoff folder's manifest.csv: scripts, tables, settings, the card; runs nothing",
            dir_positional=False)
    s.add_argument("dir", help="the deck folder")
    s.add_argument("handoff", help="the handoff folder: manifest.csv and the scripts and tables it names")
    s.add_argument("--python", help="the python that has the scripts' packages: written into the cards it fills (it does not give the word)")
    s = add("allow", cmd_allow, "give the word for figures whose handed-over code waits: from then on fig, build and the editor run it",
            dir_positional=False)
    s.add_argument("dir", help="the deck folder")
    s.add_argument("figures", nargs="*", metavar="FIGURE", help="the figures (cache id, page, slide/element); none: list the ones that wait")
    s.add_argument("--all", action="store_true", help="every figure of the deck that waits")
    s = add("guide", cmd_guide, "write this livedeck's agent guides into the deck: CLAUDE.md, .claude/orchestrator.md, .claude/agents/, "
                                "and the hook that tells Claude Code the editor's selection (.claude/hooks/, .claude/settings.json); "
                                "--print NAME: print a guide instead (no deck needed)")
    from .guide import names as _guide_names
    s.add_argument("--print", choices=_guide_names(), metavar="NAME",
                   help="print a guide and write nothing: making (a deck folder from an analysis repository, or from an existing "
                        ".pptx), cache-brief (building one figure's cache), ops (every op with its fields), figures (the figure "
                        "cache and its card), deck, weekly, orchestrator")
    s = add("save", cmd_save, "git commit the deck"); s.add_argument("-m", "--message")
    add("verify", cmd_verify, "export twice and compare bytes")
    s = add("sel", cmd_sel, "what is selected in the editor: slide, element and, for a figure, its code, data and redraw command")
    s.add_argument("--json", action="store_true")
    s.add_argument("--no-provider", action="store_true", help="do not ask the figure's provider for its code and settings")
    s.add_argument("--hook", action="store_true", help="one line for Claude Code / Codex prompt hooks, or nothing; always exit 0")
    s.add_argument("--antigravity", action="store_true",
                   help="Antigravity PreInvocation JSON output (injectSteps / {}); skips mid-turn invocationNum != 0")
    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
