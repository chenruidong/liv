"""Command line: ``livedeck serve | export | shot | show | outline | lint | check | fmt | op | new | import | save | verify``.

Every command works on a deck folder (default: the current folder) and without a running editor; ``export`` and
``shot`` start a temporary server when none is running.  ``lint --json``, ``show --json`` and ``op`` are the
machine-readable surface for agents (docs/CONTRACT.md §6).
"""
from __future__ import annotations

import argparse
import difflib
import json
import subprocess
import sys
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
    deck_dir = Path(a.dir).resolve()
    base, bg = _base_for(deck_dir)
    try:
        out = Path(a.out) if a.out else deck_dir / "build" / (deck_dir.name + ("-handout" if a.handout else "") + ".pdf")
        result = export.export_pdf(base, out, steps="final" if a.final else "all", appendix=not a.no_appendix, handout=a.handout)
        print(json.dumps(result) if a.json else f"wrote {result['pdf']} ({result.get('pages', '?')} pages, {result['bytes'] / 1e6:.1f} MB, {result['seconds']} s)")
    finally:
        if bg:
            bg.close()


def cmd_shot(a):
    from . import export
    deck_dir = Path(a.dir).resolve()
    base, bg = _base_for(deck_dir)
    try:
        out = export.shot(base, Path(a.out), a.slide, step=a.step, scale=a.scale)
        print(str(out))
    finally:
        if bg:
            bg.close()


def cmd_show(a):
    deck = _deck(a.dir)
    resolved = deck.resolved()
    slide = next((s for s in resolved["slides"] if s["id"] == a.slide), None)
    if slide is None:
        raise SystemExit(f"livedeck: no slide {a.slide!r}; slides: {', '.join(s['id'] for s in resolved['slides'])}")
    if a.json:
        from . import lint
        slide = dict(slide, lint=[f for f in lint.lint(resolved, _measured(deck)) if f["slide"] == slide["id"]])
        print(json.dumps(slide, ensure_ascii=False, indent=1))
        return
    print(f"{slide['id']}  ({slide['template']}, page {slide['number']}, {slide['steps']} step(s))")
    for el in slide["elements"]:
        box = " ".join(f"{v:7.1f}" for v in el["box"]) if el.get("box") else " " * 31
        extra = el.get("text", el.get("src", ""))
        step = f" step {el['step']}" if el.get("step", 1) != 1 else ""
        print(f"  {el['id']:<18} {el['kind']:<6} {box}{'*' if el.get('pinned') else ' '}{step}  {str(extra)[:70]}")
    if slide.get("notes"):
        print("  notes: " + slide["notes"].strip().replace("\n", "\n         ")[:400])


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
    state_dir = deck.dir / ".livedeck"
    state_dir.mkdir(exist_ok=True)
    import datetime as dt
    with (state_dir / "journal.jsonl").open("a", encoding="utf-8") as fh:
        for item, summary in zip(items, summaries):
            fh.write(json.dumps({"t": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "op": item, "summary": summary, "via": "cli"}) + "\n")
    print("\n".join(summaries))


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
    s = add("show", cmd_show, "one slide's resolved elements"); s.add_argument("slide"); s.add_argument("--json", action="store_true")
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
