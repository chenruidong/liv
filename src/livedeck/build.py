"""``livedeck build DECK``: make again, with no agent, everything a deck folder derives from its sources.

    sources (a person or Claude writes them)                derived (the build writes them)
    deck.py          prints the deck document        --->   deck.yaml          only in a deck that has a deck.py
    figures/<id>/    draw.py, code/, settings.json,  --->   figures/<id>/figure.<ext>
                     figure.yaml, data/
    theme.yaml                                              build/<name>.pdf

    livedeck build DECK [--pull] [--keep-edits | --discard-edits] [--python PY] [-o OUT.pdf] [--no-export] [--no-measure] [--json]
    livedeck build DECK --init          # give a deck that has only a deck.yaml its source: slides.json and deck.py

The steps, in this order (docs/CONTRACT.md §6):

1. With a ``deck.py``: a deck.yaml that is not the build's own unedited output is refused before anything is touched.
   ``--keep-edits`` (writeback.py) instead writes its edits into the file ``deck.py`` names as the fixed part of its
   slides (``# fixed: slides.json``), all of them or none, and deck.yaml from what ``deck.py`` then prints.
2. ``--pull``: the tables of every figure folder whose source file changed are copied again (cache.pull).
3. With a ``deck.py``: it is run, and deck.yaml is written from the document it prints, stamped with a hash of that
   document (``meta.built``).  A deck.yaml is replaced only when its contents still fit its stamp.
4. Every figure folder a slide shows is redrawn from its ``draw.py`` at its settings; a picture that comes out the
   same is left alone.
5. ``check``, then the lint (measured in headless Chrome unless ``--no-measure``), then the PDF; both through a
   server of the build's own, which reads the files as the build left them (never a running editor's copy).

A deck without a ``deck.py`` keeps deck.yaml as its source: the build never writes it, only steps 2, 4 and 5 run.
``--init`` (:func:`init`) turns such a deck into one with a source: the slides as they are go into ``slides.json``, a
minimal ``deck.py`` prints that file, and deck.yaml gets its stamp, so the next build has nothing to write.

deck.yaml is written through ``Deck.save()`` (the deck lock, and a refusal when the file changed since it was read),
like every other writer.  The build lays no text out and measures none: the script gives text and boxes, the browser
wraps the text, and what does not fit is a lint finding afterwards.  Lint findings never fail a build.
"""
from __future__ import annotations

import copy
import datetime as dt
import filecmp
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from ruamel.yaml.comments import CommentedMap, CommentedSeq

from . import cache, figs, htmldoc, model, trust, yamlio
from .model import Deck, DeckChanged, DeckError

SOURCE = "deck.py"
FIXED = "slides.json"                   # the fixed part of the slides, which the deck.py that --init writes prints
STATE = "build"                         # .livedeck/build/: last.yaml, and <time>/ with what a build replaced
LAST = "last.yaml"
PYTHON_LINE = re.compile(r"^#\s*python:\s*(\S.*?)\s*$")
SOURCE_TIMEOUT = 600.0
DIFFERENCES_SHOWN = 40                  # lines printed of a refusal's list when deck.yaml was not made by a build


class BuildError(Exception):
    pass


def keep_dir(deck_dir: Path) -> Path:
    """``.livedeck/build/<time>/`` for what this run replaces (made only when something is kept): a folder that is
    not there yet, so a run never reports another run's copies as its own."""
    base = Path(deck_dir) / ".livedeck" / STATE / dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    keep, n = base, 1
    while keep.exists():
        n += 1
        keep = base.with_name(f"{base.name}-{n}")
    return keep


# ------------------------------------------------------------------------------------------------- the stamp ---
def _canon(value):
    """A value as the hash sees it: mappings and lists as they are, a whole number as an int whether it was written
    ``64`` or ``64.0`` (a box moved and moved back comes out as an int), anything JSON has no type for as its text."""
    if isinstance(value, dict):
        return {str(k): _canon(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canon(v) for v in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def digest(document: dict) -> str:
    """The sha256 that ``meta.built.sha256`` holds: of the deck document as data, without ``meta.built`` itself (and
    without a ``meta`` left empty), as JSON with sorted keys.  It covers every key of deck.yaml and nothing else: not
    how the file is written (comments, quoting, key order, one line or several), not ``theme.yaml``, not a figure
    folder, not ``.livedeck/``.  So it changes with an edit of a slide and with nothing that leaves the deck's data as
    it was: a redraw, a setting kept in settings.json, an edit undone, ``fmt``, a lint, an export."""
    body = _canon(document)
    meta = body.get("meta")
    if isinstance(meta, dict):
        meta.pop("built", None)
    if not meta:
        body.pop("meta", None)
    text = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def stamp_of(document: dict) -> str | None:
    """``meta.built.sha256`` of a deck document; None when no build made it."""
    meta = document.get("meta") if isinstance(document, dict) else None
    built = meta.get("built") if isinstance(meta, dict) else None
    return str(built["sha256"]) if isinstance(built, dict) and built.get("sha256") else None


def fits(document: dict) -> bool:
    """True when the document is a build's output as the build left it."""
    stamp = stamp_of(document)
    return stamp is not None and stamp == digest(document)


def stamped(document: dict) -> dict:
    """The document with ``meta.built: {by: deck.py, sha256: <digest>}`` (``meta`` after ``livedeck`` and ``kind`` when
    the script printed none)."""
    built = {"by": SOURCE, "sha256": digest(document)}
    if isinstance(document.get("meta"), dict):
        out = copy.deepcopy(document)
        out["meta"].pop("built", None)
        out["meta"]["built"] = built
        return out
    out, placed = {}, False
    rest = {k: v for k, v in document.items() if k != "meta"}
    for key, value in rest.items():
        if not placed and key not in ("livedeck", "kind"):
            out["meta"], placed = {"built": built}, True
        out[key] = copy.deepcopy(value)
    if not placed:
        out["meta"] = {"built": built}
    return out


# ------------------------------------------------------------------------------------------------ the source ---
def source_python(source: Path, given: str | None = None) -> str:
    """The python that runs deck.py: ``given`` (``--python``), else the one a ``# python: PATH`` comment in its first
    five lines names (``~`` for home), else livedeck's own."""
    if given:
        return os.path.expanduser(str(given))
    try:
        with open(source, encoding="utf-8") as fh:
            for _, line in zip(range(5), fh):
                m = PYTHON_LINE.match(line)
                if m:
                    return os.path.expanduser(m.group(1))
    except OSError:
        pass
    return sys.executable


def run_source(deck_dir: Path, python: str | None = None, timeout: float = SOURCE_TIMEOUT) -> dict:
    """Run ``deck.py`` in the deck folder and return the deck document it prints: the last non-empty line of its
    stdout, one JSON object in deck.yaml's own format.  livedeck never imports the script."""
    deck_dir = Path(deck_dir)
    py = source_python(deck_dir / SOURCE, python)
    env = {**os.environ, "LIVEDECK_DECK": str(deck_dir), "MPLBACKEND": "Agg", "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        run = subprocess.run([py, SOURCE], cwd=deck_dir, capture_output=True, text=True, timeout=timeout, env=env)
    except FileNotFoundError:
        raise BuildError(f"{SOURCE}: python not found: {py} (its `# python:` line, or --python)") from None
    except subprocess.TimeoutExpired:
        raise BuildError(f"{SOURCE} took longer than {timeout:.0f} s") from None
    if run.returncode != 0:
        tail = "\n".join((run.stderr or run.stdout).strip().splitlines()[-12:])
        raise BuildError(f"{SOURCE} failed (exit {run.returncode}):\n{tail}")
    lines = [line for line in run.stdout.splitlines() if line.strip()]
    try:
        document = json.loads(lines[-1])
    except (IndexError, ValueError):
        raise BuildError(f"{SOURCE} printed no JSON on its last line (the deck document, as json.dumps writes it): "
                         f"{run.stdout.strip()[-200:]!r}") from None
    if not isinstance(document, dict) or not isinstance(document.get("slides"), list):
        raise BuildError(f"{SOURCE} must print the deck as one JSON object with a `slides` list (deck.yaml's format)")
    return document


# ----------------------------------------------------------------------------------------- writing deck.yaml ---
def _node(value):
    """A plain value as ruamel nodes: a short list of numbers ([x, y, w, h]) on one line, the rest in block style."""
    if isinstance(value, dict):
        node = CommentedMap()
        for key, item in value.items():
            node[str(key)] = _node(item)
        return node
    if isinstance(value, (list, tuple)):
        seq = CommentedSeq(_node(item) for item in value)
        if value and len(value) <= 4 and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value):
            seq.fa.set_flow_style()
        return seq
    return value


def to_text(document: dict) -> str:
    """deck.yaml's text for a (stamped) deck document; refuses one that would not read back as the same data."""
    node = _node(document)
    built = node.get("meta", {}).get("built") if isinstance(node.get("meta"), CommentedMap) else None
    if isinstance(built, CommentedMap):
        built.fa.set_flow_style()
    text = yamlio.dumps(node)
    if yamlio.plain(yamlio.loads(text)) != document:
        raise BuildError(f"the deck {SOURCE} printed would not read back from deck.yaml as the same data")
    return text


def _pending_pictures(deck_dir: Path, document: dict) -> set[str]:
    """The check messages for pictures that are not there yet but that this build draws (a figure folder with
    drawing code): they are no reason to refuse the document before the figures step."""
    out: set[str] = set()
    for slide in document.get("slides") or []:
        if not isinstance(slide, dict):
            continue
        figures = slide.get("figures") if isinstance(slide.get("figures"), list) else []
        if slide.get("figure"):
            figures = [slide["figure"], *figures]
        for fig in figures:
            src = fig.get("src") if isinstance(fig, dict) else fig
            if isinstance(src, str) and _drawn_here(deck_dir, src):
                out.add(f"missing figure file {src}")
        for extra in slide.get("extras") if isinstance(slide.get("extras"), list) else []:
            if isinstance(extra, dict) and extra.get("type") == "image" and isinstance(extra.get("src"), str) \
                    and _drawn_here(deck_dir, extra["src"]):
                out.add(f"extra {extra.get('id')}: missing image {extra['src']}")
    return out


def _drawn_here(deck_dir: Path, src: str) -> bool:
    folder = cache.folder_of(deck_dir, src)
    return folder is not None and cache.drawable(folder) and not (deck_dir / src).exists()


def _current(deck_dir: Path) -> dict:
    """deck.yaml as it is: {text, doc (plain data, None when it does not parse), error}."""
    path = Path(deck_dir) / "deck.yaml"
    text = path.read_text(encoding="utf-8")
    try:
        return {"text": text, "doc": Deck.from_text(text, path).plain(), "error": None}
    except DeckError as error:
        return {"text": text, "doc": None, "error": str(error)}


def _last(deck_dir: Path) -> dict | None:
    """The deck document the last build on this machine wrote (``.livedeck/build/last.yaml``), if it is kept."""
    try:
        return yamlio.plain(yamlio.load(Path(deck_dir) / ".livedeck" / STATE / LAST))
    except Exception:                                   # noqa: BLE001 - not there, or not YAML: no base to compare with
        return None


def _refusal(deck_dir: Path, state: dict, generated: dict) -> dict:
    """Why deck.yaml is not replaced, and which slides and elements differ, for the person who carries the edits into
    deck.py by hand (``fixed``: the file --keep-edits would write them into, when deck.py names one)."""
    from . import writeback
    refusal = _refused(deck_dir, state, generated)
    name = writeback.fixed_name(deck_dir)
    refusal["fixed"] = name if name and refusal["differs"] and (Path(deck_dir) / name).is_file() else None
    return refusal


def _refused(deck_dir: Path, state: dict, generated: dict) -> dict:
    now = state["doc"]
    if now is None:
        return {"status": "refused", "why": f"deck.yaml cannot be read ({state['error']})", "against": None, "differs": [],
                "stamped": False}
    stamp = stamp_of(now)
    last = _last(deck_dir) if stamp else None
    if stamp is None:
        why, base, against = "deck.yaml was not made by a build (it has no meta.built)", generated, f"what {SOURCE} generates now"
    elif last is not None and digest(last) == stamp:
        why, base, against = "deck.yaml has been edited since the last build", last, "the last build"
    else:
        why, base = "deck.yaml has been edited since the last build", generated
        against = (f"what {SOURCE} generates now (the last build's copy is not on this machine, so a change the source "
                   f"made since is listed too)")
    return {"status": "refused", "why": why, "against": against, "differs": differences(base, now), "stamped": stamp is not None}


def _write_slides(deck_dir: Path, generated: dict, discard: bool, keep: Path) -> dict:
    """deck.yaml from the document deck.py printed.  Created when there is none; replaced, through ``Deck.save()``,
    only when it still fits its stamp (or with ``discard``, the old file kept under ``keep``); left alone when the
    source generates it as it is (its stamp written when it had none or a stale one)."""
    path = deck_dir / "deck.yaml"
    document = stamped(generated)
    text = to_text(document)
    pending = _pending_pictures(deck_dir, document)
    try:
        candidate = Deck.from_text(text, path)
    except DeckError as error:
        raise BuildError(f"the deck {SOURCE} printed does not load: {error}") from None
    errors = [f for f in candidate.findings if f.level == "error" and f.message not in pending]
    if errors:
        lines = "\n".join(f"  {f.slide or '-'}: {f.message}" for f in errors)
        raise BuildError(f"the deck {SOURCE} printed has {len(errors)} error(s), so deck.yaml is left as it is:\n{lines}")
    slides = len(document["slides"])
    for _ in range(10):
        if not path.exists():
            try:
                candidate.save()                        # refuses when a deck.yaml appeared meanwhile with other text
            except DeckChanged:
                continue
            return {"status": "created", "slides": slides, "stamp": document["meta"]["built"]["sha256"]}
        state = _current(deck_dir)
        now = state["doc"]
        result = {"slides": slides, "stamp": document["meta"]["built"]["sha256"]}
        if now is not None and digest(now) == digest(generated):
            if fits(now):
                return dict(result, status="unchanged")
            result["status"] = "adopted"                # the source makes exactly this deck: only the stamp is new
        elif now is not None and fits(now):
            result.update(status="regenerated", changed=_changed_slides(now, generated))
        elif discard:
            kept = keep / "deck.yaml"
            kept.parent.mkdir(parents=True, exist_ok=True)
            kept.write_text(state["text"], encoding="utf-8")
            result.update(status="regenerated", changed=_changed_slides(now or {}, generated), kept=str(kept))
        else:
            return _refusal(deck_dir, state, generated)
        writer = Deck.from_text(text, path)
        writer.text = state["text"]                     # what was read: save() refuses if the file is no longer that
        try:
            writer.save()
        except DeckChanged:
            continue                                    # another writer meanwhile: look at what is there now
        return result
    raise BuildError("deck.yaml kept changing while the build wrote it (another writer): run the build again")


def _changed_slides(old: dict, new: dict) -> dict:
    a = {str(s.get("id")): s for s in old.get("slides") or [] if isinstance(s, dict)}
    b = {str(s.get("id")): s for s in new.get("slides") or [] if isinstance(s, dict)}
    return {"changed": [sid for sid in b if sid in a and _canon(a[sid]) != _canon(b[sid])],
            "new": [sid for sid in b if sid not in a], "gone": [sid for sid in a if sid not in b]}


def _remember(deck_dir: Path) -> None:
    """Keep the text of the deck.yaml a build wrote as ``.livedeck/build/last.yaml`` (when it is not that already), so
    a later refusal can say what was edited since."""
    text = (deck_dir / "deck.yaml").read_text(encoding="utf-8")
    last = deck_dir / ".livedeck" / STATE / LAST
    try:
        if last.read_text(encoding="utf-8") == text:
            return
    except OSError:
        pass
    last.parent.mkdir(parents=True, exist_ok=True)
    yamlio.write_atomic(last, text)


# ------------------------------------------------------------------------------- what an edited deck differs in ---
def _show(value, n: int = 60) -> str:
    if value is None:
        return "nothing"
    text = repr(value) if isinstance(value, str) else json.dumps(_canon(value), ensure_ascii=False)
    return text if len(text) <= n else text[: n - 1] + "…"


def differences(base: dict, now: dict) -> list[str]:
    """Where the deck document ``now`` (deck.yaml as it is) differs from ``base``, one line per edit and none left
    out, as ``pN slide/element: old -> new`` (``meta.built`` is not compared).  The lines are the ones --keep-edits
    prints for the same edits (writeback.listed), so the two lists can be compared."""
    from . import writeback
    return writeback.listed(base, now)


# ---------------------------------------------------------------------------------- a source for an existing deck ---
SOURCE_TEMPLATE = '''# fixed: {fixed}
"""The slides of this deck.  `livedeck build .` runs this file and writes deck.yaml from the JSON it prints.

{fixed} holds the slides as they were when `livedeck build --init` made this source: every slide, text, box
and note, in deck.yaml's own format.  Change a slide for good in that file (or below), then build.  An edit made in the
editor lasts until the next build, which lists it and stops; `livedeck build . --keep-edits` writes it into {fixed}
(the first line of this file says that is where the slides it does not compute live).

To compute a text from a table instead of typing it, set it between the two lines below, for example

    import csv
    rows = list(csv.DictReader(open(HERE / "figures" / "ID" / "data" / "TABLE.csv")))
    slides["SLIDE"]["title"] = f"{{len(rows)}} sessions"

A script that needs more than the standard library names its python in a comment on one of the first five lines:
# python: ~/miniconda/envs/NAME/bin/python
"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
deck = json.loads((HERE / "{fixed}").read_text(encoding="utf-8"))
slides = {{slide["id"]: slide for slide in deck["slides"]}}

print(json.dumps(deck))
'''


def _jsonable(value):
    """A deck document as JSON can hold it: every key and value as it is, a YAML date or other non-JSON scalar as its
    text (which is also how the stamp's hash reads it)."""
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def fixed_text(value, level: int = 0, width: int = 110) -> str:
    """JSON a person can edit: a mapping or list of plain values on one line while it fits (a box, a style), one entry
    per line otherwise.  ``json.loads`` reads it back as the same data."""
    flat = json.dumps(value, ensure_ascii=False)
    if not isinstance(value, (dict, list)) or not value:
        return flat
    items = value.values() if isinstance(value, dict) else value
    if all(not isinstance(v, (dict, list)) for v in items) and len(flat) + level <= width:
        return flat
    pad, end = " " * (level + 1), " " * level
    if isinstance(value, dict):
        lines = [f"{pad}{json.dumps(k, ensure_ascii=False)}: {fixed_text(v, level + 1, width)}" for k, v in value.items()]
        return "{\n" + ",\n".join(lines) + "\n" + end + "}"
    return "[\n" + ",\n".join(f"{pad}{fixed_text(v, level + 1, width)}" for v in value) + "\n" + end + "]"


def init(deck_dir: Path) -> dict:
    """Give a deck that has a deck.yaml and no ``deck.py`` its source (``livedeck build --init``), so that the next
    build goes through and has nothing to write: ``slides.json`` (the deck document as it is: every slide, id and key,
    the ones livedeck does not know included), a minimal ``deck.py`` that prints that file (its first line, ``# fixed:
    slides.json``, records where the fixed part of the slides lives), and ``meta.built`` in deck.yaml, written through
    ``Deck.save()``.  The script is run once to see that it prints this deck back; if it does not, nothing is kept.
    A file this replaces (deck.yaml before its stamp, a ``slides.json`` that was there) is first copied to
    ``.livedeck/build/<time>/``.  Returns {dir, source, fixed, slides, stamp, kept: folder | None}."""
    deck_dir = Path(deck_dir).resolve()
    source, fixed, path = deck_dir / SOURCE, deck_dir / FIXED, deck_dir / "deck.yaml"
    if not path.is_file():
        raise BuildError(f"{deck_dir} holds no deck.yaml: --init makes the source of a deck that exists")
    if source.exists():
        raise BuildError(f"{deck_dir.name} has a {SOURCE} already: its slides are generated; change that source and build")
    try:
        plain = Deck.load(deck_dir).plain()
    except DeckError as error:
        raise BuildError(f"deck.yaml does not load, so no source is made from it: {error}") from None
    document = _jsonable(plain)
    if isinstance(document.get("meta"), dict):
        document["meta"].pop("built", None)
    text = fixed_text(document) + "\n"
    if json.loads(text) != document or digest(document) != digest(plain):
        raise BuildError(f"this deck cannot be written to {FIXED} and read back as the same data")
    keep = keep_dir(deck_dir)
    had = fixed.read_bytes() if fixed.is_file() else None
    if had is not None:
        keep.mkdir(parents=True, exist_ok=True)
        (keep / FIXED).write_bytes(had)

    def take_back() -> None:
        source.unlink(missing_ok=True)
        if had is None:
            fixed.unlink(missing_ok=True)
        else:
            fixed.write_bytes(had)

    try:
        yamlio.write_atomic(fixed, text)
        yamlio.write_atomic(source, SOURCE_TEMPLATE.format(fixed=FIXED))
        if digest(run_source(deck_dir)) != digest(plain):
            raise BuildError(f"the {SOURCE} it wrote does not print this deck back")
        for _ in range(10):
            deck = Deck.load(deck_dir)
            now = deck.plain()
            if digest(now) != digest(plain):
                raise BuildError("deck.yaml changed while its source was written: run --init again")
            if fits(now):
                break
            meta = deck.doc.get("meta")
            if not isinstance(meta, CommentedMap):
                meta = CommentedMap()
                deck.doc.pop("meta", None)
                deck.doc.insert(sum(1 for key in ("livedeck", "kind") if key in deck.doc), "meta", meta)
            built = CommentedMap(by=SOURCE, sha256=digest(plain))
            built.fa.set_flow_style()
            meta["built"] = built
            keep.mkdir(parents=True, exist_ok=True)
            (keep / "deck.yaml").write_text(deck.text, encoding="utf-8")      # before the write: kept whenever it happens
            try:
                deck.save()                             # the deck lock; refuses if the file changed since it was read
            except DeckChanged:
                (keep / "deck.yaml").unlink(missing_ok=True)                 # nothing was replaced
                continue                                # an edit landed meanwhile: look again (it then differs: refused)
            break
        else:
            raise BuildError("deck.yaml kept changing while its stamp was written (another writer): run --init again")
    except BaseException as error:
        # whatever stopped it, the folder is left in one of two states: the deck as it was and no source (the stamp is
        # not in deck.yaml), or the stamped deck with its source (the write of the stamp went through)
        try:
            now = Deck.load(deck_dir).plain()
            stamped = fits(now) and digest(now) == digest(plain)
        except Exception:                               # noqa: BLE001 - deck.yaml unreadable now: it holds no stamp of ours
            stamped = False
        if not stamped:
            take_back()
            shutil.rmtree(keep, ignore_errors=True)     # this run's own folder: nothing was replaced
        if isinstance(error, (DeckError, OSError)):
            raise BuildError(f"no source was made: {error}") from None
        raise
    _remember(deck_dir)
    return {"dir": str(deck_dir), "source": SOURCE, "fixed": FIXED, "slides": len(plain.get("slides") or []),
            "stamp": digest(plain), "kept": str(keep) if keep.is_dir() else None}


# --------------------------------------------------------------------------------------------------- figures ---
def redraw_figures(deck_dir: Path) -> list[dict]:
    """Redraw every figure folder a slide shows, from its ``draw.py`` at its settings and for its box on the slide
    (the box of the first element that shows it, when two do),
    and replace ``figure.<ext>`` when the picture came out different (what was there goes into ``.livedeck/figs/`` as
    for ``livedeck fig``, so ``fig --undo`` works).  A picture that came out the same is left alone, with no history
    entry.  One row per folder: {figure, src, shown, status, seconds?, note?}; ``status`` is ``drawn`` (there was no
    picture), ``redrawn``, ``unchanged``, ``picture only`` (no drawing code), ``waits`` (its handed-over code has not
    been allowed to run: the picture it came with stays, and that is no failure), ``on no slide`` or ``failed``."""
    deck_dir = Path(deck_dir).resolve()
    deck = Deck.load(deck_dir)
    roots = figs.protected_roots(deck)
    paper = str((deck.theme.get("colors") or {}).get("paper", "#ffffff"))
    shown: dict[str, dict] = {}
    for slide in deck.resolved()["slides"]:
        for el in slide["elements"]:
            if el.get("kind") != "image" or not el.get("src"):
                continue
            folder = cache.folder_of(deck_dir, el["src"])
            if folder is None:
                continue
            row = shown.setdefault(str(el["src"]), {"folder": folder, "el": el, "at": []})
            row["at"].append(f"p{slide['number'] or '-'} {slide['id']}/{el['id']}")
    rows: list[dict] = []
    work = Path(tempfile.mkdtemp(prefix="livedeck-build-"))
    try:
        for src, item in shown.items():
            folder, el = item["folder"], item["el"]
            row = {"figure": folder.name, "src": src, "shown": item["at"]}
            if not cache.drawable(folder):
                rows.append(dict(row, status="picture only", note="no drawing code in its folder: left as it is"))
                continue
            if cache.waits(folder):                     # handed-over code: not run until a person gives the word
                rows.append(dict(row, status="waits", note=cache.wait_text(folder)))
                continue
            dest = deck_dir / src
            out = work / f"{folder.name}{dest.suffix}"
            settings = figs.recipe_settings(el)
            box = figs.box_inches(el)
            started = time.time()
            try:
                figs.call(dict(figs.BUILTIN), deck_dir, "draw", folder.name, str(out),
                          *(["--set", json.dumps(settings)] if settings else []),
                          *(["--box", *map(str, box)] if box else []), env={"LIVEDECK_PAPER": paper})
                if not out.exists():
                    raise figs.FigError(f"draw.py reported success but wrote no file at {out}")
                seconds = round(time.time() - started, 1)
                existed = dest.is_file()
                if existed and _same_picture(dest, out):
                    rows.append(dict(row, status="unchanged", seconds=seconds))
                    continue
                figs.swap_in(deck, el, out, {"set": settings, "recipe_before": el.get("recipe") or None, "seconds": seconds,
                                             "changed": None, "via": "build", "code": None}, roots)
                rows.append(dict(row, status="redrawn" if existed else "drawn", seconds=seconds))
            except (figs.FigError, cache.CacheError, OSError) as error:
                rows.append(dict(row, status="failed", note=str(error).strip()))
            finally:
                out.unlink(missing_ok=True)
        used = {item["folder"] for item in shown.values()}
        for folder in cache.folders(deck_dir):
            if folder not in used:
                rows.append({"figure": folder.name, "src": None, "shown": [], "status": "on no slide", "note": "left as it is"})
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return rows


def _same_picture(current: Path, drawn: Path) -> bool:
    """The same bytes, or the same pixels (a PNG written twice can differ in its bytes)."""
    if current.is_symlink():
        return False
    if filecmp.cmp(current, drawn, shallow=False):
        return True
    try:
        return figs.compare(current, drawn).get("changed") == 0
    except figs.FigError:
        return False


# -------------------------------------------------------------------------------------------------- the build ---
def _has_sidecar_code(deck_dir: Path) -> bool:
    if (deck_dir / SOURCE).is_file():
        return True
    figs_dir = deck_dir / "figures"
    return figs_dir.is_dir() and any(figs_dir.glob("*/draw.py"))


def _remote_profile_for_build(deck: Deck, public: bool, no_remote: bool) -> dict | None:
    if public or no_remote:
        return None
    from . import remote_cfg
    doc = getattr(deck, "doc", None)
    remote_opt = doc.get("remote") if isinstance(doc, dict) else None
    if remote_opt is False or (isinstance(remote_opt, dict) and remote_opt.get("enabled") is False):
        return {}
    return remote_cfg.defaults_for_deck(deck) or getattr(deck, "remote_defaults", None)


def _emit_html(deck: Deck, target: Path, *, sidecar_dir: Path | None, compact: bool, public: bool,
               no_remote: bool, strip_notes: bool, system_fonts: bool) -> dict:
    target = Path(target).resolve()
    figs.guard(deck.dir, figs.protected_roots(deck), target.parent / target.name, follow=True)
    if sidecar_dir is not None:
        rel = os.path.relpath(sidecar_dir, target.parent)
        deck.doc["sidecar"] = CommentedMap([("dir", rel)])
        deck.sidecar = sidecar_dir
    eff_remote = _remote_profile_for_build(deck, public, no_remote)
    html_text = htmldoc.save_html(
        deck,
        target,
        remote_profile=eff_remote,
        public=public,
        no_remote=no_remote,
        strip_notes=strip_notes,
        compact=compact,
        system_fonts=system_fonts,
    )
    if not public:
        saved_doc, _ = htmldoc.parse_html(html_text, name=target.name)
        trust.allow_file(target, saved_doc)
    return {
        "status": "wrote",
        "file": str(target),
        "bytes": len(html_text.encode("utf-8")),
        "leaks_checked": bool(public),
    }


def _build_html(html_path: Path, *, pull: bool = False, discard_edits: bool = False, keep_edits: bool = False,
                python: str | None = None, measure: bool = True, export: bool = True, out: Path | None = None,
                html_out: Path | None = None, compact: bool = False, public: bool = False,
                no_remote: bool = False, strip_notes: bool = False, system_fonts: bool = False, say=None) -> dict:
    say = say or (lambda step, text: None)
    html_path = Path(html_path).resolve()
    if not html_path.is_file():
        raise BuildError(f"no such html deck: {html_path}")
    deck = Deck.load(html_path)
    report: dict = {
        "dir": str(deck.sidecar or html_path.parent),
        "file": str(html_path),
        "source": False,
        "ok": False,
        "failed": [],
        "kept": None,
        "keep": None,
        "pulled": [],
        "slides": None,
        "figures": [],
        "check": None,
        "lint": None,
        "export": None,
        "html": None,
    }
    if deck.sidecar is not None:
        if not deck.sidecar.is_dir():
            raise BuildError(f"sidecar folder not found: {deck.sidecar}")
        sidecar_report = build(
            deck.sidecar,
            pull=pull,
            discard_edits=discard_edits,
            keep_edits=keep_edits,
            python=python,
            measure=False,
            export=False,
            say=say,
        )
        for k in ("source", "kept", "keep", "pulled", "slides", "figures"):
            report[k] = sidecar_report[k]
        report["failed"].extend(sidecar_report["failed"])
        if report["failed"]:
            say("not done", f"sidecar build failed; {html_path.name} was not updated")
            return report
        figs.refresh_html_assets(deck, base_dir=deck.sidecar)

    deck.findings = deck.check()
    errors = [f for f in deck.findings if f.level == "error"]
    report["check"] = {"errors": [f.as_dict() for f in errors]}
    say("check", f"{len(errors)} error(s)" + "".join(f"\n          {f.slide or '-'}: {f.message}" for f in errors))
    if errors:
        report["failed"].append("check found errors")

    target_html = Path(html_out).resolve() if html_out is not None else html_path
    if not report["failed"]:
        try:
            eff_remote = _remote_profile_for_build(deck, public, no_remote)
            html_text = htmldoc.save_html(
                deck,
                target_html,
                remote_profile=eff_remote,
                public=public,
                no_remote=no_remote,
                strip_notes=strip_notes,
                compact=compact,
                system_fonts=system_fonts,
            )
            if not public:
                saved_doc, _ = htmldoc.parse_html(html_text, name=target_html.name)
                trust.allow_file(target_html, saved_doc)
            report["html"] = {
                "status": "wrote",
                "file": str(target_html),
                "bytes": len(html_text.encode("utf-8")),
                "leaks_checked": bool(public),
            }
            say("html", f"wrote {target_html.name} ({len(html_text.encode('utf-8')) / 1e6:.2f} MB)")
        except (DeckError, figs.FigError, OSError) as error:
            report["html"] = {"status": "failed", "note": str(error)}
            report["failed"].append("the html build failed")
            say("html", f"failed: {error}")

    bg = None
    try:
        want_pdf = bool(export and out is not None and not report["failed"])
        serve_target = target_html if (not report["failed"] and target_html.is_file()) else html_path
        lint_deck = Deck.load(serve_target) if serve_target == target_html and not report["failed"] else deck
        if measure or want_pdf:
            from . import server
            bg = server.Background(serve_target, port=0)
        base = bg.base if bg is not None else None
        report["lint"] = _lint(serve_target, base if measure else None, deck=lint_deck)
        _say_lint(say, report["lint"])
        if want_pdf and not report["failed"]:
            try:
                report["export"] = _export(lint_deck, base, out)
                say("export", f"{report['export']['status']} {_rel(lint_deck.dir, report['export']['pdf'])} ({report['export'].get('pages') or '?'} pages)")
            except Exception as error:                  # noqa: BLE001
                report["export"] = {"status": "failed", "note": str(error)}
                report["failed"].append("the export failed")
                say("export", f"failed: {error}")
    finally:
        if bg is not None:
            bg.close()
    report["ok"] = not report["failed"]
    return report


def build(deck_dir: Path, *, pull: bool = False, discard_edits: bool = False, keep_edits: bool = False,
          python: str | None = None, measure: bool = True, export: bool = True, out: Path | None = None,
          html_out: Path | None = None, compact: bool = False, public: bool = False,
          no_remote: bool = False, strip_notes: bool = False, system_fonts: bool = False, say=None) -> dict:
    """Build the deck in ``deck_dir`` (the module docstring has the steps); ``say(step, text)`` is called with each
    line of progress.  Returns the report: {dir, source, ok, failed: [what], kept: folder | None, keep: the result of
    writeback.keep | None, pulled: [rows of cache.pull], slides: {status, ...} | None, figures: [rows of
    redraw_figures], check: {errors: [...]} | None, lint: {errors, warnings, info, measured, findings} | None, export:
    {pdf, pages?, status} | None, html?: {status, file, bytes, leaks_checked}}.  ``ok`` is false when something in
    ``failed`` kept the deck from being built; lint findings never do."""
    raw_target = Path(deck_dir)
    if raw_target.suffix.lower() in (".html", ".htm"):
        return _build_html(
            raw_target,
            pull=pull,
            discard_edits=discard_edits,
            keep_edits=keep_edits,
            python=python,
            measure=measure,
            export=export,
            out=out,
            html_out=html_out,
            compact=compact,
            public=public,
            no_remote=no_remote,
            strip_notes=strip_notes,
            system_fonts=system_fonts,
            say=say,
        )
    deck_dir = raw_target.resolve()
    say = say or (lambda step, text: None)
    source, path = deck_dir / SOURCE, deck_dir / "deck.yaml"
    if not deck_dir.is_dir():
        raise BuildError(f"no such folder: {deck_dir}")
    if not source.is_file() and not path.is_file():
        raise BuildError(f"{deck_dir} holds neither a deck.yaml nor a {SOURCE}")
    if keep_edits and discard_edits:
        raise BuildError("--keep-edits and --discard-edits answer the same question in opposite ways: give one of them")
    keep = keep_dir(deck_dir)
    report: dict = {"dir": str(deck_dir), "source": source.is_file(), "ok": False, "failed": [], "kept": None, "keep": None,
                    "pulled": [], "slides": None, "figures": [], "check": None, "lint": None, "export": None, "html": None}

    def finish(not_done: str | None = None) -> dict:
        if not_done:
            say("not done", not_done)
        report["kept"] = str(keep) if keep.is_dir() else None
        report["ok"] = not report["failed"]
        return report

    def stopped() -> str:
        pulled = any(row["status"] in ("copied", "refreshed") for row in report["pulled"])
        kept = (report["keep"] or {}).get("status") == "kept"
        return (("deck.yaml is as --keep-edits built it, with the edits in the source" if kept else "deck.yaml is as it was")
                + "; the figures were not redrawn, and check, lint and the export did not run"
                + ("; what --pull copied stays copied" if pulled else ""))

    # 1. an edited deck.yaml is refused before anything in the folder changes
    if source.is_file() and path.is_file() and not discard_edits:
        state = _current(deck_dir)
        if state["doc"] is None or not fits(state["doc"]):
            try:
                generated = run_source(deck_dir, python)
            except BuildError as error:
                report["slides"] = {"status": "failed", "note": str(error)}
                report["failed"].append(f"{SOURCE} failed")
                say("slides", str(error))
                return finish("nothing was changed")
            if state["doc"] is None or digest(generated) != digest(state["doc"]):
                if not keep_edits:
                    report["slides"] = _refusal(deck_dir, state, generated)
                    report["failed"].append("deck.yaml was not replaced")
                    _say_refusal(say, report["slides"])
                    return finish("nothing was changed")
                from . import writeback
                try:
                    report["keep"] = writeback.keep(deck_dir, keep, python, generated)
                except BuildError as error:
                    report["keep"] = {"status": "failed", "note": str(error)}
                    report["failed"].append("the edits were not kept")
                    say("keep", str(error))
                    return finish("nothing was changed")
                _say_keep(say, report["keep"], deck_dir)
                if report["keep"]["status"] != "kept":
                    report["failed"].append("the edits were not kept")
                    return finish("nothing was changed")
    if keep_edits and report["keep"] is None:
        report["keep"] = {"status": "nothing"}
        say("keep", "deck.yaml is this deck's source (it has no deck.py): every edit is kept as it is made" if not source.is_file()
            else "nothing to keep: deck.yaml holds no edit since the last build")

    # 2. new data
    if pull:
        report["pulled"] = cache.pull(deck_dir, keep)
        _say_pull(say, report["pulled"], deck_dir)
        if any(row["status"] == "failed" and row["what"] != "check" for row in report["pulled"]):
            report["failed"].append("a table or an original could not be pulled")

    # 3. the slides
    if source.is_file():
        try:
            result = _write_slides(deck_dir, run_source(deck_dir, python), discard_edits, keep)
        except (BuildError, DeckError) as error:
            report["slides"] = {"status": "failed", "note": str(error)}
            report["failed"].append("the slides were not written")
            say("slides", str(error))
            return finish(stopped())
        report["slides"] = result
        if result["status"] == "refused":               # edited between the first look and the write
            report["failed"].append("deck.yaml was not replaced")
            _say_refusal(say, result)
            return finish(stopped())
        _say_slides(say, result, deck_dir)
        _remember(deck_dir)

    # 4. the figures
    report["figures"] = redraw_figures(deck_dir)
    _say_figures(say, report["figures"], deck_dir)
    if any(row["status"] == "failed" for row in report["figures"]):
        report["failed"].append("a figure could not be drawn")

    # 5. check, lint, export
    deck = Deck.load(deck_dir)
    errors = [f for f in deck.findings if f.level == "error"]
    report["check"] = {"errors": [f.as_dict() for f in errors]}
    say("check", f"{len(errors)} error(s)" + "".join(f"\n          {f.slide or '-'}: {f.message}" for f in errors))
    if errors:
        report["failed"].append("check found errors")
    bg = None
    try:
        if measure or (export and not report["failed"]):
            # a server of the build's own, which reads the files as they are now.  Not a running editor of the deck: it
            # may still hold the deck as it was (its watcher polls), and after --discard-edits its copy carries the same
            # stamp as the file the build wrote, so nothing would tell the two apart
            from . import server
            bg = server.Background(deck_dir)
        base = bg.base if bg is not None else None
        report["lint"] = _lint(deck_dir, base if measure else None)
        _say_lint(say, report["lint"])
        if not export:
            pass
        elif report["failed"]:
            say("export", "not written: " + "; ".join(report["failed"]))
        else:
            try:
                report["export"] = _export(deck, base, out)
                say("export", f"{report['export']['status']} {_rel(deck_dir, report['export']['pdf'])} ({report['export'].get('pages') or '?'} pages)")
            except Exception as error:                  # noqa: BLE001 - Chrome missing, a protected target, a failed print
                report["export"] = {"status": "failed", "note": str(error)}
                report["failed"].append("the export failed")
                say("export", f"failed: {error}")
        if html_out is not None:
            if report["failed"]:
                say("html", "not written: " + "; ".join(report["failed"]))
            else:
                try:
                    sidecar_dir = deck_dir if _has_sidecar_code(deck_dir) else None
                    report["html"] = _emit_html(
                        deck,
                        Path(html_out),
                        sidecar_dir=sidecar_dir,
                        compact=compact,
                        public=public,
                        no_remote=no_remote,
                        strip_notes=strip_notes,
                        system_fonts=system_fonts,
                    )
                    say("html", f"wrote {_rel(deck_dir, report['html']['file'])} ({report['html']['bytes'] / 1e6:.2f} MB)")
                except Exception as error:              # noqa: BLE001
                    report["html"] = {"status": "failed", "note": str(error)}
                    report["failed"].append("the html export failed")
                    say("html", f"failed: {error}")
    finally:
        if bg is not None:
            bg.close()
    return finish()


def _lint(target: Path, base: str | None, *, deck: Deck | None = None) -> dict:
    """The lint of the deck as built: measured in headless Chrome through ``base`` when given (``measured``), else with
    the last measurement kept in ``state_dir/layout.json`` when there is one (``stored``).  Never a failure."""
    from . import lint
    deck = deck if deck is not None else Deck.load(target)
    state_dir = model.state_dir_for(target)
    layout = state_dir / "layout.json"
    measured, note = None, None
    if base is not None:
        try:
            from . import export
            measured = export.snapshot_layout(base)
            text = json.dumps(measured)
            if not layout.is_file() or layout.read_text(encoding="utf-8") != text:
                layout.parent.mkdir(parents=True, exist_ok=True)
                layout.write_text(text, encoding="utf-8")
        except Exception as error:                      # noqa: BLE001 - no Chrome, or the snapshot failed
            note = f"not measured: {str(error).splitlines()[0][:160] if str(error) else error.__class__.__name__}"
    now = measured is not None
    if measured is None:
        try:
            measured = json.loads(layout.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            measured = None
    if not now and note is None:
        label = ".livedeck/layout.json" if target.is_dir() else "layout.json"
        note = f"text not measured now: the last measurement ({label}) is used" if measured is not None else "not measured"
    findings = lint.lint(deck.resolved(), measured)
    return dict(lint.summary(findings), measured=now, stored=measured is not None and not now, note=note, findings=findings)


def _export(deck: Deck, base: str, out: Path | None) -> dict:
    """The PDF; a file that would come out byte for byte the same is left as it is."""
    from . import export
    target = Path(out) if out else deck.dir / "build" / f"{deck.dir.name}.pdf"
    figs.guard(deck.dir, figs.protected_roots(deck), target.resolve().parent / target.name, follow=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.livedeck-tmp")
    try:
        result = export.export_pdf(base, tmp)
        same = target.is_file() and filecmp.cmp(tmp, target, shallow=False)
        if not same:
            os.replace(tmp, target)
        return {"status": "unchanged" if same else "wrote", "pdf": str(target), "pages": result.get("pages"),
                "bytes": target.stat().st_size, "seconds": result.get("seconds")}
    finally:
        tmp.unlink(missing_ok=True)


# ------------------------------------------------------------------------------------------- what it prints ---
def _rel(deck_dir: Path, path) -> str:
    try:
        return os.path.relpath(str(path), deck_dir)
    except ValueError:
        return str(path)


def _say_refusal(say, refusal: dict) -> None:
    say("slides", f"refused: {refusal['why']}; nothing was written")
    differs = refusal.get("differs") or []
    if differs:
        # every edit of a deck a build made is printed (a --keep-edits would write these: none may go unseen); only the
        # comparison of a deck no build made with what the source generates is cut short, and says so
        shown = differs if refusal.get("stamped") else differs[:DIFFERENCES_SHOWN]
        say("", f"it differs from {refusal['against']} in:")
        for line in shown:
            say("", f"  {line}")
        if len(shown) < len(differs):
            say("", f"  ... and {len(differs) - len(shown)} more, not shown: `livedeck build --json` lists every one (slides.differs)")
    say("", f"Put these edits into the deck's source ({SOURCE} and the files it reads) and build again: a build goes "
            f"through once {SOURCE} generates this deck.")
    if refusal.get("fixed"):
        say("", f"Or run the build with --keep-edits: it writes these edits into {refusal['fixed']} (the file {SOURCE} names "
                f"as the fixed part of its slides) when every one of them can be carried, and builds.")
    say("", "Or run the build with --discard-edits: it replaces deck.yaml and keeps the one that is there now under "
            f".livedeck/{STATE}/<time>/deck.yaml.")


def _say_keep(say, result: dict, deck_dir: Path) -> None:
    fixed = result.get("fixed") or "the deck's source"
    if result["status"] == "kept":
        n = len(result["edits"])
        if n:
            say("keep", f"{n} edit{'s' if n != 1 else ''} written into {fixed}; {SOURCE} prints the deck with {'them' if n != 1 else 'it'}:")
            for line in result["edits"]:
                say("", f"  {line}")
        if result["already"]:
            say("" if n else "keep", f"{len(result['already'])} {'more ' if n else ''}edit{'s were' if len(result['already']) != 1 else ' was'} "
                                     f"in the source already:")
            for line in result["already"]:
                say("", f"  {line}")
        if result.get("kept"):
            say("", "what was there is kept: " + ", ".join(_rel(deck_dir, p) for p in result["kept"]))
        return
    say("keep", f"refused, nothing was changed: {result['why']}")
    if result["refused"]:
        say("", "cannot be kept:")
        for row in result["refused"]:
            say("", f"  {row['edit']}")
            say("", f"      {row['why']}")
    kept = result["edits"] + result["already"]
    if result.get("also"):
        say("", f"every edit is in the deck {SOURCE} then printed, but that deck also differs from the one wanted in:")
        for line in result["also"]:
            say("", f"  {line}")
        say("", "the edits:")
    elif kept:
        say("", "can be kept:")
    for line in kept:
        say("", f"  {line}")
    if result["refused"] or result.get("also"):
        say("", f"All the edits are kept or none. Undo the ones that cannot be kept in the editor, or carry them into {SOURCE} "
                f"(and the files it reads) by hand, and build with --keep-edits again.")
        say("", "Or run the build with --discard-edits: it replaces deck.yaml and keeps the one that is there now under "
                f".livedeck/{STATE}/<time>/deck.yaml.")


def _say_pull(say, rows: list[dict], deck_dir: Path) -> None:
    unchanged = sum(1 for row in rows if row["status"] == "unchanged")
    for row in rows:
        if row["status"] == "unchanged":
            continue
        text = f"{row['figure']}: {row['what']} {row['status']}"
        if row.get("from"):
            text += f" from {row['from']}"
        if row.get("kept"):
            text += f" (the old one: {_rel(deck_dir, row['kept'])})"
        if row.get("note"):
            text += f": {row['note']}" if row["status"] not in ("copied", "refreshed") else f"; {row['note']}"
        say("pull", text)
    if unchanged or not rows:
        say("pull", f"{unchanged} table(s) unchanged" if rows else "no figure folder names a table to pull")


def _say_slides(say, result: dict, deck_dir: Path) -> None:
    status, n = result["status"], result["slides"]
    if status == "created":
        say("slides", f"deck.yaml written from {SOURCE}: {n} slides")
    elif status == "unchanged":
        say("slides", f"deck.yaml unchanged: {SOURCE} generates it as it is ({n} slides)")
    elif status == "adopted":
        say("slides", f"{SOURCE} generates deck.yaml as it is ({n} slides): marked as built (meta.built)")
    else:
        parts = [f"{word}: {', '.join(ids)}" for word, ids in (result.get("changed") or {}).items() if ids]
        say("slides", f"deck.yaml regenerated from {SOURCE}: {n} slides" + (f" ({'; '.join(parts)})" if parts else ""))
        if result.get("kept"):
            say("", f"the deck.yaml that was there is kept: {_rel(deck_dir, result['kept'])}")


def _say_figures(say, rows: list[dict], deck_dir: Path) -> None:
    for row in rows:
        where = f" ({', '.join(row['shown'][:3])}{' ...' if len(row['shown']) > 3 else ''})" if row["shown"] else ""
        if row["status"] in ("drawn", "redrawn", "unchanged"):
            what = {"drawn": "drawn (there was no picture)", "redrawn": "redrawn", "unchanged": "drawn again, the same picture: left as it is"}[row["status"]]
            say("figure", f"{row['figure']}: {what}, {row.get('seconds')} s{where}")
        elif row["status"] == "failed":
            lines = str(row.get("note") or "").splitlines() or ["failed"]
            say("figure", f"{row['figure']}: FAILED, the picture is as it was{where}: {lines[0]}" + "".join(f"\n          {line}" for line in lines[1:][-8:]))
    waiting = [row["figure"] for row in rows if row["status"] == "waits"]
    if waiting:
        say("figure", f"{len(waiting)} wait{'s' if len(waiting) == 1 else ''} for the user's word: {', '.join(waiting)}. Their code "
                      f"was handed over with the deck and has not been run; the pictures they came with are shown.")
        say("", f"The word is the user's to give, after reading figures/<id>/draw.py and figures/<id>/code/: "
                f"{cache.allow_command(deck_dir, waiting)} (an agent never runs it)")
    for status, what in (("picture only", "no drawing code in the folder"), ("on no slide", "shown on no slide")):
        names = [row["figure"] for row in rows if row["status"] == status]
        if names:
            say("figure", f"{len(names)} left as {'it is' if len(names) == 1 else 'they are'} ({what}): "
                          f"{', '.join(names[:6])}{' ...' if len(names) > 6 else ''}")
    if not rows:
        say("figure", "the deck has no figure folder")


def _say_lint(say, result: dict) -> None:
    for f in result["findings"]:
        say("", f"{f['level']:<7} {f['slide'] or '-':<20} {(f['el'] or ''):<16} {f['rule']:<16} {f['message']}")
    tail = "" if result["measured"] else f"  ({result['note']})"
    say("lint", f"{result['errors']} error(s), {result['warnings']} warning(s), {result['info']} note(s){tail}")
