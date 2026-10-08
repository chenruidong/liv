"""Command line: ``livedeck serve | export | shot | show | fig | outline | lint | check | fmt | op | new | import | save | verify``.

Every command works on a deck folder (default: the current folder) and without a running editor; ``export`` and
``shot`` start a temporary server when none is running.  ``lint --json``, ``show --json`` and ``op`` are the
machine-readable surface for agents (docs/CONTRACT.md §6).  ``show``, ``shot`` and ``fig`` take a slide id or a page
number (``8``); ``fig`` redraws a figure through the deck's figure provider (figs.py, CONTRACT.md §8).
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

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
    """A slide of the resolved deck by id, page number or figure (figs.find_slide), or exit with the choices."""
    from . import figs
    try:
        return figs.find_slide(deck.resolved(), key)
    except figs.FigError as error:
        raise SystemExit(f"livedeck: {error}") from None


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
    prov, prov_error = None, None
    if use_provider:
        try:
            prov = figs.provider(deck)
        except figs.FigError as error:
            prov_error = str(error)
    out = []
    for el in figs.figures_of(slide):
        item = {"id": el["id"], "src": el.get("src"), "file": figs.file_info(deck, str(el.get("src") or ""), roots),
                "recipe": el.get("recipe"), "source": el.get("source")}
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
    info = fig.get("provider")
    if not info:
        return
    entry = info.get("entry") or {}
    if entry:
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
    print(f"    redraw    livedeck fig {here}{slide['number'] or slide['id']} --set KEY=VALUE   (--edit adds a setting, --undo goes back)")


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


def cmd_outline(a):
    deck = _deck(a.dir)
    resolved = deck.resolved()
    from . import lint
    findings = lint.lint(resolved, _measured(deck))
    rows = []
    for s in resolved["slides"]:
        els = {e["id"]: e for e in s["elements"]}
        rows.append({"n": s["number"], "id": s["id"], "template": s["template"], "steps": s["steps"], "title": s["title"],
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
        findings = [f for f in findings if f["slide"] == a.slide]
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
        deck.save()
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
    except ops.OpError as error:
        raise SystemExit(f"livedeck: refused: {error}") from None
    after = deck.dumps()
    if a.dry_run:
        sys.stdout.writelines(difflib.unified_diff(before.splitlines(True), after.splitlines(True), "deck.yaml", "deck.yaml (after)"))
        print("\n".join(summaries))
        return
    deck.save()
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
    """Redraw one figure through the deck's figure provider (figs.py), or copy its code to edit, or undo a redraw."""
    from . import figs, ops
    deck = _deck(a.dir)
    slide = _slide(deck, a.target)
    try:
        el = figs.pick_figure(slide, a.target, a.figure)
        roots = figs.protected_roots(deck)
        if a.undo:
            return _fig_undo(deck, slide, el, roots, a)
        prov = figs.provider(deck)
        if prov is None:
            raise figs.FigError("this deck has no `figure_provider` in deck.yaml, so livedeck cannot redraw its figures "
                                "(docs/CONTRACT.md §8 in the livedeck repo)")
        name = figs.provider_name(el)
        if a.edit is not None:
            if a.set or a.unset or a.reset or a.dry:
                raise figs.FigError("--edit only copies the drawing code; change it, then run fig again with --set")
            result = figs.call(prov, deck.dir, "edit", name, *([a.edit] if a.edit else []))
            if a.json:
                print(json.dumps(result, ensure_ascii=False))
                return
            where = f"{_rel(deck, result.get('path'))}" + (f":{result['line']}" if result.get("line") else "")
            origin = f" (copied from {_rel(deck, result['copied_from'])})" if result.get("copied_from") else " (already in the overlay)"
            print(f"edit {where}{origin}\nthen: livedeck fig {'' if a.dir == '.' else a.dir + ' '}{slide['number'] or slide['id']} --set KEY=VALUE")
            return
        recipe_seen = el.get("recipe") or None                  # as it is in deck.yaml: the op's expect, what undo restores
        recipe_before = recipe_seen if isinstance(recipe_seen, dict) else ({"note": recipe_seen} if recipe_seen else None)
        set_before = figs.recipe_settings(el)
        settings = {} if a.reset else dict(set_before)
        for key in a.unset:
            settings.pop(key, None)
        settings.update(figs.parse_settings(a.set))
        address = f"{slide['id']}/{el['id']}"
        if settings != set_before and not a.dry and ops.Target(deck, address).figure() is None:
            raise figs.FigError(f"figure {el['id']} comes from the slide {slide['id']} extends ({slide.get('extends')}); "
                                f"redraw it there, so its recipe can be kept")
        src = deck.dir / str(el["src"])
        work = figs.history_dir(deck.dir, el)
        work.mkdir(parents=True, exist_ok=True)
        box = figs.box_inches(el)

        def draw(values: dict, tag: str) -> Path:
            out = work / f".{tag}-{os.getpid()}{src.suffix}"
            figs.call(prov, deck.dir, "draw", name, str(out.resolve()), *(["--set", json.dumps(values)] if values else []),
                      *(["--box", *map(str, box)] if box else []))
            if not out.exists():
                raise figs.FigError(f"the provider reported success but wrote no file at {out}")
            return out

        started = time.time()
        drawn = draw(settings, "draw")
        seconds = round(time.time() - started, 1)
        current = src if src.exists() else None
        diff = figs.compare(current, drawn)
        # a control drawn here with the old settings separates what the settings changed from what this python, these
        # fonts or edited code change anyway (a figure drawn on another machine differs in its text antialiasing)
        control = draw(set_before, "control") if settings != set_before and not a.no_control else None
        effect = figs.compare(control, drawn) if control else None
        drift = figs.compare(current, control) if control and current else None
        shown = (control, effect) if control else (current, diff)
        sheet = figs.before_after(shown[0], drawn, shown[1].get("bbox"), work / "diff.png")
        report = {"slide": slide["id"], "page": slide["number"], "figure": el["id"], "src": el["src"], "name": name,
                  "seconds": seconds, "set": settings, "set_before": set_before, "diff": diff, "effect": effect,
                  "drift": drift, "before_after": str(sheet)}
        if a.dry:
            kept = work / f"dry{src.suffix}"
            os.replace(drawn, kept)
            report.update(dry=True, drawn=str(kept))
            return _fig_report(deck, report, a)
        recipe = dict(recipe_before or {})
        if settings:
            recipe["set"] = settings
        else:
            recipe.pop("set", None)
        changes = []
        if (recipe or None) != (recipe_before or None):
            changes = [{"op": "set_recipe", "at": address, "recipe": recipe or None, "expect": recipe_seen}]
        # deck.yaml as it is now, not as it was before the draw: an edit made meanwhile (the editor, an op, a hand
        # edit) is kept, and a recipe changed meanwhile makes `expect` refuse before the file moves
        deck = _deck(str(deck.dir)) if changes else deck
        summaries = ops.apply_all(deck, changes)
        record = figs.swap_in(deck, el, drawn, {"set": settings, "recipe_before": recipe_seen, "seconds": seconds,
                                                "changed": diff.get("changed")}, roots)
        if changes:
            try:
                deck.save()
            except Exception:
                figs.undo(deck, el, roots, force=True)          # deck.yaml unchanged, so the file goes back too
                raise
            _journal(deck, changes, summaries)
        report.update(replaced={"link": record["link"], "kept": record["n"]}, recipe=recipe or None)
        _fig_report(deck, report, a)
    except ops.OpError as error:
        raise SystemExit(f"livedeck: refused: {error}") from None
    except (figs.FigError, DeckError, OSError) as error:
        raise SystemExit(f"livedeck: {error}") from None
    finally:
        for tmp in (deck.dir / ".livedeck" / figs.HISTORY).glob(f"*/.*-{os.getpid()}.*"):
            tmp.unlink(missing_ok=True)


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


def _fig_report(deck: Deck, r: dict, a) -> None:
    if a.json:
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return
    what = ", ".join(f"{k}={json.dumps(v)}" for k, v in r["set"].items()) or "no settings"
    before = ", ".join(f"{k}={json.dumps(v)}" for k, v in r["set_before"].items()) or "none"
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
    print(f"  before | after: {_rel(deck, r['before_after'])}")
    if r.get("dry"):
        print(f"  drawn file: {_rel(deck, r['drawn'])}")
        return
    replaced = r["replaced"]
    kind = f"a link to {replaced['link']}" if replaced["link"] else "the previous file"
    here = "" if a.dir == "." else f"{a.dir} "
    print(f"  replaced {kind} (livedeck fig {here}{r['page'] or r['slide']} --undo puts it back)")
    print(f"  recipe: {json.dumps(r['recipe'], ensure_ascii=False) if r['recipe'] else 'none'}")


def _fig_undo(deck: Deck, slide: dict, el: dict, roots, a) -> None:
    from . import figs, ops
    current = el.get("recipe") or None
    folder = figs.history_dir(deck.dir, el)
    records = sorted(folder.glob("[0-9][0-9][0-9].json")) if folder.is_dir() else []
    restore = json.loads(records[-1].read_text(encoding="utf-8")).get("recipe_before") if records else None
    changes = []
    if records and (restore or None) != (current or None):
        changes = [{"op": "set_recipe", "at": f"{slide['id']}/{el['id']}", "recipe": restore or None, "expect": current}]
    summaries = ops.apply_all(deck, changes)
    record = figs.undo(deck, el, roots, force=a.force)
    if changes:
        try:
            deck.save()
        except DeckError as error:
            raise figs.FigError(f"{el['src']} is restored, but deck.yaml could not be written, so its recipe is still "
                                f"{json.dumps(current)}: {error}") from None
        _journal(deck, changes, summaries)
    if a.json:
        print(json.dumps({"restored": record, "recipe": restore}, ensure_ascii=False, indent=1))
        return
    kind = f"the link to {record['link']}" if record.get("link") else f"the file from before {record['at']}"
    print(f"{el['src']}: restored {kind}; recipe: {json.dumps(restore, ensure_ascii=False) if restore else 'none'}")


def cmd_new(a):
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
    (out / "CLAUDE.md").write_text(_claude_md(), encoding="utf-8")
    print(f"created {out / 'deck.yaml'} with {len(slides)} slides; edit it, or run: livedeck serve {out}")


def _claude_md() -> str:
    return (Path(__file__).parent / "web" / "CLAUDE_DECK.md").read_text(encoding="utf-8") if (Path(__file__).parent / "web" / "CLAUDE_DECK.md").exists() else "# Deck\n\nEdited with livedeck (`livedeck serve .`).\n"


def cmd_import(a):
    from . import importer
    out = Path(a.out).resolve()
    figures_dir = Path(a.figures) if a.figures else Path(a.slides_py).resolve().parent / "figures"
    path = importer.import_slides_py(Path(a.slides_py), out, figures_dir if figures_dir.exists() else None)
    if not (out / "CLAUDE.md").exists():
        (out / "CLAUDE.md").write_text(_claude_md(), encoding="utf-8")
    deck = Deck.load(out)
    print(f"wrote {path} with {len(deck.plain().get('slides') or [])} slides; {len(deck.findings)} finding(s)")
    for f in deck.findings:
        print(f"  {f.level}: {f.message}")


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
    s.add_argument("--port", type=int, default=8765); s.add_argument("--no-open", action="store_true"); s.add_argument("--present", action="store_true")
    s = add("export", cmd_export, "print the deck to PDF with headless Chrome")
    s.add_argument("-o", "--out"); s.add_argument("--final", action="store_true", help="only the last step of each slide")
    s.add_argument("--no-appendix", action="store_true"); s.add_argument("--handout", action="store_true"); s.add_argument("--json", action="store_true")
    s = add("shot", cmd_shot, "screenshot one slide")
    s.add_argument("slide"); s.add_argument("-o", "--out", required=True); s.add_argument("--step", type=int, default=1); s.add_argument("--scale", type=float, default=2.0)
    s = add("show", cmd_show, "one slide (id, page number or figure): elements, figure files and the code that draws them")
    s.add_argument("slide"); s.add_argument("--json", action="store_true")
    s.add_argument("--no-provider", action="store_true", help="do not ask the deck's figure provider (faster)")
    s = add("fig", cmd_fig, "redraw a figure through the deck's figure provider and swap it in")
    s.add_argument("target", help="page number, slide id or figure (id, file name or stem)")
    s.add_argument("--figure", help="which figure, when the slide has several")
    s.add_argument("--set", nargs="+", action="extend", default=[], metavar="KEY=VALUE", help="settings for this redraw (JSON values)")
    s.add_argument("--unset", nargs="+", action="extend", default=[], metavar="KEY", help="drop settings kept in recipe.set")
    s.add_argument("--reset", action="store_true", help="drop every setting kept in recipe.set")
    s.add_argument("--dry", action="store_true", help="draw and compare, replace nothing")
    s.add_argument("--no-control", action="store_true", help="skip the control redraw with the old settings")
    s.add_argument("--edit", nargs="?", const="", metavar="FILE", help="copy the drawing code (or FILE) into the deck's overlay")
    s.add_argument("--undo", action="store_true", help="put back what the last redraw replaced")
    s.add_argument("--force", action="store_true", help="with --undo: even if the file changed since the redraw")
    s.add_argument("--json", action="store_true")
    s = add("outline", cmd_outline, "titles, takeaways and lint per slide"); s.add_argument("--json", action="store_true")
    s = add("lint", cmd_lint, "communication lint (exit 1 on errors)")
    s.add_argument("--json", action="store_true"); s.add_argument("--measure", action="store_true", help="measure text in headless Chrome first"); s.add_argument("--slide")
    s = add("check", cmd_check, "schema and file checks"); s.add_argument("--json", action="store_true")
    s = add("fmt", cmd_fmt, "rewrite deck.yaml in canonical form"); s.add_argument("--check", action="store_true")
    s = add("op", cmd_op, "apply one op, a JSON list, or JSON lines from stdin (-)")
    s.add_argument("json_or_dash", nargs="?"); s.add_argument("--dry-run", action="store_true")
    s = add("new", cmd_new, "start a deck, one figure slide per image in --from")
    s.add_argument("--from", dest="from_dir"); s.add_argument("--title")
    s = add("import", cmd_import, "convert an old slides.py deck", dir_positional=False)
    s.add_argument("slides_py"); s.add_argument("-o", "--out", required=True); s.add_argument("--figures")
    s = add("save", cmd_save, "git commit the deck"); s.add_argument("-m", "--message")
    add("verify", cmd_verify, "export twice and compare bytes")
    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
