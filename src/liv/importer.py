"""Import a presentation into a liv folder: :func:`import_file` takes a .pptx (pptx.py reads it) or a v0
``slides.py`` deck (``SLIDES = [dict(...), ...]``, below) by the file's suffix and refuses anything else.  An import
makes a new deck: a folder that holds a deck.yaml already is refused for either kind, before anything runs or is copied.

The old format (``build_pdf.py`` beside it) described each page as a dict with ``kind`` title | figure | text, a figure
or a list of figures with optional crops, a reading guide (``heading`` + ``bullets``) next to the figure and, for text
pages, ``panels`` of paragraphs.  The new deck shows one figure (or a labelled row of up to three) per slide and keeps
the dense material in the speaker notes, so the import demotes every reading guide to ``notes`` and never invents a
takeaway: the lint asks for one.

Mapping
    kind title   -> template ``title``: title, subtitle; the footer becomes the byline when short, else a note
    kind figure  -> template ``figure``: one entry per figure ``{id: <file-stem slug>, src: figures/<basename>, crop,
                    source}``; the old ``source`` footer goes on the first figure only; heading + bullets -> notes as
                    Markdown (``**heading**`` then ``- bullet`` lines)
    kind text    -> template ``appendix``: body = every paragraph of every panel in order; notes = the panel headings
                    as a Markdown list (and the footer, if any)

``layout``, ``columns`` and ``style`` were presentation hints of the old renderer and have no counterpart; ``grid`` is
mentioned in the notes when it had more than one row.  Slide ids are kept.

Crops: ``(l, t, r, b)`` fractions are kept as ``crop: [l, t, r, b]``; ``"cols k/n"`` / ``"rows k/n"`` are converted
to fractions by white-gutter detection with Pillow alone (``panel_crop``: a column or row is empty when at most 0.4 %
of its pixels are non-white; the n-1 widest inner gutters that leave every panel at least 12 % of the length are the
cuts) and fall back to an equal k/n split, saying so in the notes.

Figure files are resolved by basename in ``figures_dir`` (then relative to the slides.py and its parent) and copied
into ``<out_dir>/figures/``; a destination that is already byte-identical is left alone.  Unresolved files keep their
``figures/<basename>`` reference, and the final ``Deck.load`` reports them as errors.
"""
from __future__ import annotations

import ast
import datetime as dt
import filecmp
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarstring import LiteralScalarString

from . import htmldoc, remote_cfg, trust, yamlio
from .model import Deck, DeckError

EMPTY_COVERAGE = 0.004
"""A column/row is a gutter when at most this fraction of its pixels is non-white."""
MIN_PANEL = 0.12
"""Every panel keeps at least this fraction of the image's length (an axis label's gap is never taken for a gutter)."""
BYLINE_MAX_CHARS = 90
"""A title-slide footer up to this long becomes the byline; a longer one goes to the notes."""
RESERVED_IDS = frozenset({"title", "subtitle", "byline", "hero", "takeaway", "cite", "number", "body"})
"""Template element ids a figure id must not shadow."""
PANEL_SPEC = re.compile(r"^\s*(cols|rows)\s+(\d+)\s*/\s*(\d+)\s*$")


class ImportFailed(DeckError):
    """The old deck could not be read, or the written deck.yaml does not load cleanly."""


# ------------------------------------------------------------------------------------------- which file is it ---
PPTX_SUFFIXES = (".pptx", ".pptm", ".ppsx")
"""PowerPoint packages (the same parts; a macro is never run): read by pptx.py."""
KEYNOTE_SUFFIXES = (".key",)
"""Keynote presentations (single-file archives or macOS package bundles): exported via Keynote.app on macOS."""
HTML_SUFFIXES = (".html", ".htm")
"""A deck that is a web page: run in a sandbox and read as an audience sees it (html_read.py, html_build.py)."""
MIN_AUTO_IMPORT_SLIDES = 2
"""Minimum slides a foreign HTML page must yield to qualify for automatic import on open."""
REFUSED = {
    ".pdf": "a PDF holds pictures of the slides, not their text and figures: import the .pptx it was made from "
            "(PowerPoint, Google Slides: File > Download > .pptx; Keynote: File > Export To > PowerPoint)",
    ".ppt": "an old binary PowerPoint file: open it in PowerPoint and save it as .pptx, then import that",
    ".pps": "an old binary PowerPoint file: open it in PowerPoint and save it as .pptx, then import that",
    ".odp": "an OpenDocument presentation: save it as .pptx (LibreOffice: File > Save As > PowerPoint), then import that",
}


def import_file(path: Path, out_dir: Path, figures_dir: Path | None = None, mapping: bool = False, stage: str | None = None,
                key: str = "ArrowRight") -> dict:
    """Import a presentation into ``out_dir`` (a folder or a native ``.html`` file) by the input file's type: a .pptx
    (also .pptm, .ppsx) through pptx.py, a Keynote ``.key`` deck (single file or package bundle) through Keynote.app on
    macOS, a v0 ``slides.py`` through :func:`import_slides_py`, an HTML deck (.html, .htm) through :func:`import_html`;
    anything else is refused with what to do instead.  Nothing in a .pptx or a slides.py
    is executed except the slides.py itself; an HTML deck is a program and is run, but only in a sandbox that reaches
    nothing (htmlrender.py).  A .pptx keeps every slide as it is (pptx_faithful.py) unless ``mapping`` is set, which
    maps slides onto liv's templates.  Every kind makes a new deck: an ``out_dir`` that holds a deck.yaml already,
    or an existing ``.html`` output file, is refused before anything runs or is copied.  Returns the report:
    {path, kind, ...} (pptx and html: the counts and messages of the build)."""
    path = Path(path).expanduser()
    out_path = Path(out_dir).expanduser()
    if not path.exists():
        raise ImportFailed(f"no such file: {path}")
    suffix = path.suffix.lower()
    if path.is_dir() and suffix not in KEYNOTE_SUFFIXES:
        raise ImportFailed(f"{path} is a folder; liv import reads a .pptx, a Keynote deck (.key), an HTML deck (.html) or a v0 slides.py file")
    if suffix not in PPTX_SUFFIXES and suffix not in KEYNOTE_SUFFIXES and suffix not in HTML_SUFFIXES and suffix != ".py":
        why = REFUSED.get(suffix, f"liv import reads a .pptx (PowerPoint, Google Slides, Keynote and Claude Slides "
                                  f"export one), a Keynote deck (.key on macOS), an HTML deck (.html) or a v0 slides.py, "
                                  f"not {suffix or 'a file without a suffix'}")
        raise ImportFailed(f"{path.name}: {why}")

    if out_path.suffix.lower() in HTML_SUFFIXES:
        if out_path.exists():
            raise ImportFailed(f"{out_path} already exists; import into a new .html file")
        with tempfile.TemporaryDirectory(prefix="liv-import-") as tmp:
            stage_dir = Path(tmp) / "deck"
            if suffix in PPTX_SUFFIXES:
                report = import_pptx(path, stage_dir, mapping=mapping)
            elif suffix in KEYNOTE_SUFFIXES:
                report = import_keynote(path, stage_dir, mapping=mapping)
            elif suffix in HTML_SUFFIXES:
                report = import_html(path, stage_dir, stage=stage, key=key)
            else:
                report = {"path": import_slides_py(path, stage_dir, figures_dir), "kind": "slides.py"}
            deck = Deck.load(stage_dir)
            remote_profile = _resolve_import_remote(deck, path if suffix in HTML_SUFFIXES else None)
            out_resolved = out_path.resolve()
            htmldoc.save_html(deck, out_resolved, remote_profile=remote_profile)
            trust.allow_file(out_resolved, deck)
            return dict(report, path=out_resolved)

    if suffix in PPTX_SUFFIXES:
        return import_pptx(path, out_path, mapping=mapping)
    if suffix in KEYNOTE_SUFFIXES:
        return import_keynote(path, out_path, mapping=mapping)
    if suffix in HTML_SUFFIXES:
        return import_html(path, out_path, stage=stage, key=key)
    return {"path": import_slides_py(path, out_path, figures_dir), "kind": "slides.py"}


def _refuse_existing_deck(out_dir: Path) -> None:
    """An import makes a new deck and never replaces one: a folder that holds a deck.yaml is refused, whatever is
    being imported.  The deck there may have been edited since an earlier import, or be another deck altogether, and
    importing again into an edited deck is not supported.  Call this before anything is read, run or copied."""
    if (Path(out_dir) / "deck.yaml").exists():
        raise ImportFailed(f"{out_dir} holds a deck already; import into a new folder")


def _stage_keynote_copy(src: Path, dst: Path) -> None:
    """Copy a .key file or package bundle into a scratch location without touching the original."""
    if src.is_dir():
        shutil.copytree(src, dst)
        return
    if sys.platform == "darwin":
        res = subprocess.run(["cp", "-c", str(src), str(dst)], capture_output=True)
        if res.returncode == 0 and dst.exists():
            return
    shutil.copy2(src, dst)


def export_keynote_to_pptx(path: Path, out_pptx: Path, timeout: float | None = None) -> Path:
    """Export a Keynote ``.key`` file (or package bundle) to ``out_pptx`` via macOS Keynote.app.

    Always works on a temporary copy so the original file is never touched or upgraded in place, and closes only the
    opened document without quitting Keynote.  Raises :class:`ImportFailed` with actionable guidance when Keynote is
    unavailable, macOS Automation permission is missing, or Keynote blocks on a dialog.
    """
    path = Path(path).resolve()
    out_pptx = Path(out_pptx).resolve()
    manual = f"export it in Keynote (File > Export To > PowerPoint), then import the .pptx"
    if sys.platform != "darwin":
        raise ImportFailed(f"{path.name}: automatic Keynote import requires macOS with Keynote installed; {manual}")
    keynote_app = Path(os.environ.get("LIV_KEYNOTE_APP") or "/Applications/Keynote.app")
    if not keynote_app.exists():
        raise ImportFailed(f"{path.name}: Keynote.app was not found at {keynote_app}; {manual}")
    if timeout is None:
        try:
            timeout = float(os.environ.get("LIV_KEYNOTE_TIMEOUT") or 90)
        except ValueError:
            timeout = 90.0
    timeout = max(5.0, timeout)
    with tempfile.TemporaryDirectory(prefix="liv-keynote-") as tmp:
        staged = Path(tmp) / path.name
        _stage_keynote_copy(path, staged)
        script = (
            "on run argv\n"
            "  set inPath to POSIX file (item 1 of argv)\n"
            "  set pptxPath to POSIX file (item 2 of argv)\n"
            f"  with timeout of {int(timeout)} seconds\n"
            '    tell application "Keynote"\n'
            "      set doc to open inPath\n"
            "      export doc to pptxPath as Microsoft PowerPoint\n"
            "      close doc saving no\n"
            "    end tell\n"
            "  end timeout\n"
            "end run\n"
        )
        try:
            res = subprocess.run(
                ["osascript", "-", str(staged), str(out_pptx)],
                input=script,
                capture_output=True,
                text=True,
                timeout=timeout + 10.0,
            )
        except subprocess.TimeoutExpired:
            raise ImportFailed(
                f"{path.name}: Keynote export timed out after {int(timeout)}s (Keynote may be waiting on a macOS "
                f"Automation permission prompt or an open dialog like Welcome/Missing Fonts). Dismiss any Keynote "
                f"dialog or approve Automation under System Settings > Privacy & Security > Automation, or {manual}"
            ) from None
        except OSError as error:
            raise ImportFailed(f"{path.name}: could not run osascript ({error}); {manual}") from None
        if res.returncode != 0 or not out_pptx.is_file() or out_pptx.stat().st_size == 0:
            err = (res.stderr or res.stdout or "").strip()
            if "-1743" in err:
                raise ImportFailed(
                    f"{path.name}: macOS denied Automation access to Keynote (-1743). Allow access under "
                    f"System Settings > Privacy & Security > Automation > Keynote, or {manual}"
                )
            if "-1712" in err:
                raise ImportFailed(
                    f"{path.name}: Keynote did not respond in time (-1712; check for a macOS Automation prompt or "
                    f"a modal Keynote dialog such as Welcome/Missing Fonts), or {manual}"
                )
            detail = f" ({err.splitlines()[-1]})" if err else ""
            raise ImportFailed(f"{path.name}: Keynote could not export to PowerPoint{detail}; {manual}")
    return out_pptx


def import_keynote(path: Path, out_dir: Path, mapping: bool = False) -> dict:
    """Export a Keynote ``.key`` file to a temporary ``.pptx`` via Keynote.app and import it into ``out_dir``."""
    path = Path(path).resolve()
    out_dir = Path(out_dir)
    _refuse_existing_deck(out_dir)
    with tempfile.TemporaryDirectory(prefix="liv-key-pptx-") as tmp:
        tmp_pptx = Path(tmp) / f"{path.stem}.pptx"
        export_keynote_to_pptx(path, tmp_pptx)
        report = import_pptx(tmp_pptx, out_dir, mapping=mapping, source_path=path)
        if not report.get("generator"):
            report["generator"] = "Keynote"
        return report


def import_pptx(path: Path, out_dir: Path, mapping: bool = False, source_path: Path | None = None) -> dict:
    """Convert a .pptx into ``<out_dir>/deck.yaml`` and its figures (pptx.py); refuses a folder that holds a deck
    already (importing again into an edited deck is not supported).  The written file is round-trip checked and
    loaded with ``Deck.load``; an error finding raises ImportFailed."""
    from . import pptx
    path, out_dir = Path(path).resolve(), Path(out_dir)
    _refuse_existing_deck(out_dir)
    try:
        pres = pptx.read(path)
    except pptx.PptxError as error:
        raise ImportFailed(f"{path.name}: {error}") from None
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError, RuntimeError, NotImplementedError, ValueError,
            KeyError) as error:                          # a damaged or encrypted member of the package
        raise ImportFailed(f"{path.name} could not be read: {error.__class__.__name__}: {error}") from None
    if not pres.slides:
        raise ImportFailed(f"{path.name} has no slides")
    made_dir = not out_dir.exists()
    figures = out_dir / "figures"
    before = set(os.listdir(figures)) if figures.is_dir() else None
    out_dir.mkdir(parents=True, exist_ok=True)
    deck_path = out_dir / "deck.yaml"
    try:
        doc, report = pptx.build(pres, out_dir, faithful=not mapping, source_path=source_path)
        text = yamlio.dumps(doc)
        if yamlio.plain(yamlio.loads(text)) != yamlio.plain(doc):
            raise ImportFailed("the generated deck.yaml would not reload to the same deck")
        yamlio.write_atomic(deck_path, text)
        deck = Deck.load(out_dir)
        errors = [f for f in deck.findings if f.level == "error"]
        if errors:
            lines = "\n".join(f"  {f.slide or '-'}: {f.message}" for f in errors)
            raise ImportFailed(f"the deck.yaml it made has {len(errors)} error(s):\n{lines}")
    except Exception as error:                           # noqa: BLE001 - leave the folder as it was, whatever failed
        _undo_import(out_dir, made_dir, figures, before)
        if isinstance(error, ImportFailed):
            raise
        raise ImportFailed(f"{path.name}: the import failed: {error.__class__.__name__}: {error}") from error
    return dict(report, path=deck_path, kind="pptx")


def _source_remote_defaults(path: Path | None) -> dict | None:
    """Extract non-public ``window.SLIDE_REMOTE_DEFAULTS`` from a foreign HTML deck, if present."""
    if path is None:
        return None
    try:
        raw = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    defaults = htmldoc.parse_remote_defaults(raw)
    if not isinstance(defaults, dict) or not defaults or defaults.get("publicMode"):
        return None
    return defaults


def _resolve_import_remote(deck: Deck, src_html: Path | None) -> dict | None:
    """Prefer local ``remote_cfg`` defaults; fall back to non-public defaults embedded in an imported HTML source."""
    local = remote_cfg.defaults_for_deck(deck)
    if local:
        return local
    return _source_remote_defaults(src_html)


def sibling_liv_html_path(src: Path) -> Path:
    """Return a non-colliding sibling ``<stem>.liv.html`` path next to ``src``.

    A trailing ``.standalone`` (or ``.liv``) suffix on ``src.stem`` is stripped so
    ``talk.v12b.standalone.html`` becomes ``talk.v12b.liv.html``.  Never overwrites an
    existing file: if taken, appends ``-2``, ``-3``, … before ``.html``.
    """
    src = Path(src).expanduser().resolve()
    stem = src.stem or "deck"
    for suffix in (".standalone", ".liv"):
        if stem.lower().endswith(suffix) and len(stem) > len(suffix):
            stem = stem[:-len(suffix)]
            break
    candidate = src.parent / f"{stem}.liv.html"
    if not candidate.exists():
        return candidate
    idx = 2
    while True:
        candidate = src.parent / f"{stem}.liv-{idx}.html"
        if not candidate.exists():
            return candidate
        idx += 1


def _build_html_deck(read, path: Path, out_dir: Path) -> dict:
    """Write a deck folder from an already-read :class:`html_read.HtmlDeck` and verify round-trip."""
    from . import html_build
    out_dir = Path(out_dir)
    _refuse_existing_deck(out_dir)
    if not read.slides:
        raise ImportFailed(f"{path.name} has no slides")
    made_dir = not out_dir.exists()
    figures = out_dir / "figures"
    before = set(os.listdir(figures)) if figures.is_dir() else None
    out_dir.mkdir(parents=True, exist_ok=True)
    deck_path = out_dir / "deck.yaml"
    theme_path = out_dir / "theme.yaml"
    old_theme = theme_path.read_bytes() if theme_path.is_file() else None
    try:
        doc, report = html_build.build(read, out_dir)
        text = yamlio.dumps(doc)
        if yamlio.plain(yamlio.loads(text)) != yamlio.plain(doc):
            raise ImportFailed("the generated deck.yaml would not reload to the same deck")
        yamlio.write_atomic(deck_path, text)
        deck = Deck.load(out_dir)
        errors = [f for f in deck.findings if f.level == "error"]
        if errors:
            lines = "\n".join(f"  {f.slide or '-'}: {f.message}" for f in errors)
            raise ImportFailed(f"the deck.yaml it made has {len(errors)} error(s):\n{lines}")
    except Exception as error:                           # noqa: BLE001 - leave the folder as it was, whatever failed
        _undo_import(out_dir, made_dir, figures, before)
        if not made_dir:                                 # the theme.yaml the build wrote: gone, or the one that was there
            theme_path.unlink(missing_ok=True)
            if old_theme is not None:
                theme_path.write_bytes(old_theme)
        if isinstance(error, ImportFailed):
            raise
        raise ImportFailed(f"{path.name}: the import failed: {error.__class__.__name__}: {error}") from error
    return dict(report, path=deck_path, kind="html")


def import_html(path: Path, out_dir: Path, stage: str | None = None, key: str = "ArrowRight", log=None) -> dict:
    """Convert an HTML deck into ``<out_dir>/deck.yaml`` and its figures.  The page is run in a sandbox that reaches nothing
    (htmlrender.py: its own made-up origin, every request refused and counted, no window, no download), advanced with ``key``
    until presses change nothing, and read as the audience sees it (html_read.py); html_build.py writes the deck.  Refuses
    a folder that holds a deck already; a failed import takes back what it wrote; the written file is round-trip checked and
    loaded with ``Deck.load`` (an error finding raises ImportFailed)."""
    from . import html_read
    path, out_dir = Path(path).resolve(), Path(out_dir)
    _refuse_existing_deck(out_dir)
    try:
        read = html_read.read(path, stage=stage, key=key, log=log)
    except html_read.ReadFailed as error:
        raise ImportFailed(f"{path.name}: {error}") from None
    except OSError as error:
        raise ImportFailed(f"{path.name} could not be read: {error}") from None
    return _build_html_deck(read, path, out_dir)


def auto_import_html(
    path: Path,
    *,
    min_slides: int = MIN_AUTO_IMPORT_SLIDES,
    stage: str | None = None,
    key: str = "ArrowRight",
    log=None,
) -> tuple[Path, dict]:
    """Automatically import an eligible foreign HTML presentation into a sibling ``<name>.liv.html``.

    Runs strictly inside ``htmlrender.Sandbox`` (never executes foreign HTML in the editor pane).
    Requires at least ``min_slides`` extracted slides so non-deck HTML pages (such as side-by-side
    comparison viewers or regular web pages) are refused cleanly instead of creating junk decks.
    """
    from . import html_read
    src = Path(path).expanduser().resolve()
    if not src.is_file():
        raise ImportFailed(f"no such file: {src}")
    if src.suffix.lower() not in HTML_SUFFIXES:
        raise ImportFailed(f"{src.name} is not an HTML file")
    try:
        read = html_read.read(src, stage=stage, key=key, log=log)
    except html_read.ReadFailed as error:
        raise ImportFailed(f"{src.name}: {error}") from None
    except OSError as error:
        raise ImportFailed(f"{src.name} could not be read: {error}") from None
    n_slides = len(read.slides)
    if n_slides < min_slides:
        noun = "slide" if n_slides == 1 else "slides"
        raise ImportFailed(
            f"{src.name} does not look like a multi-slide HTML presentation "
            f"(found {n_slides} {noun}); run `liv import {src.name} -o out.html` to import it anyway"
        )
    out_path = sibling_liv_html_path(src)
    with tempfile.TemporaryDirectory(prefix="liv-auto-import-") as tmp:
        stage_dir = Path(tmp) / "deck"
        report = _build_html_deck(read, src, stage_dir)
        deck = Deck.load(stage_dir)
        remote_profile = _resolve_import_remote(deck, src)
        htmldoc.save_html(deck, out_path, remote_profile=remote_profile)
        trust.allow_file(out_path, deck)
    return out_path, dict(report, path=out_path, source=src, slides=n_slides)


def _undo_import(out_dir: Path, made_dir: bool, figures: Path, before: set | None) -> None:
    """Take back what a failed import wrote: the folder when it made it, else deck.yaml and the new figure entries."""
    if made_dir:
        shutil.rmtree(out_dir, ignore_errors=True)
        return
    (out_dir / "deck.yaml").unlink(missing_ok=True)
    if before is None:
        shutil.rmtree(figures, ignore_errors=True)
        return
    for name in set(os.listdir(figures)) - before if figures.is_dir() else ():
        target = figures / name
        shutil.rmtree(target, ignore_errors=True) if target.is_dir() else target.unlink(missing_ok=True)


# -------------------------------------------------------------------------------------------- reading the old deck ---
def load_slides(slides_py: Path) -> list[dict]:
    """The ``SLIDES`` list of a v0 ``slides.py``, read by executing the file in its own namespace.  The file must be
    Python that assigns ``SLIDES`` at its top level (checked by parsing it first); anything else is refused before
    anything runs."""
    slides_py = Path(slides_py)
    if not slides_py.exists():
        raise ImportFailed(f"no such file: {slides_py}")
    if slides_py.suffix.lower() != ".py":
        raise ImportFailed(f"{slides_py.name} is not a slides.py")
    try:
        source = slides_py.read_text(encoding="utf-8")
        tree = ast.parse(source, str(slides_py))
    except (UnicodeDecodeError, SyntaxError, ValueError) as error:
        raise ImportFailed(f"{slides_py.name} is not a v0 slides.py (Python defining SLIDES = [dict(...), ...]): "
                           f"{error.__class__.__name__}") from None
    if not any(isinstance(node, (ast.Assign, ast.AnnAssign)) and any(
            isinstance(t, ast.Name) and t.id == "SLIDES" for t in (node.targets if isinstance(node, ast.Assign) else [node.target]))
            for node in tree.body):
        raise ImportFailed(f"{slides_py.name} does not assign SLIDES at its top level: not a v0 slides.py")
    namespace: dict[str, Any] = {"__name__": "liv_import_slides", "__file__": str(slides_py)}
    code = compile(tree, str(slides_py), "exec")
    try:
        exec(code, namespace)                                   # noqa: S102 - the user's own deck description
    except Exception as error:                                  # noqa: BLE001
        raise ImportFailed(f"{slides_py.name}: {error.__class__.__name__}: {error}") from error
    slides = namespace.get("SLIDES")
    if not isinstance(slides, (list, tuple)) or not all(isinstance(s, dict) for s in slides):
        raise ImportFailed(f"{slides_py.name} must define SLIDES = [dict(...), ...]")
    return [dict(s) for s in slides]


# ------------------------------------------------------------------------------------------------ gutter detection ---
def content_mask(image: Image.Image) -> Image.Image:
    """An ``L`` image, 255 where the pixel is content: opaque (alpha > 16) and not white (min(R, G, B) < 240)."""
    r, g, b, a = image.convert("RGBA").split()
    darkest = ImageChops.darker(ImageChops.darker(r, g), b)
    ink = darkest.point(lambda v: 255 if v < 240 else 0)
    opaque = a.point(lambda v: 255 if v > 16 else 0)
    return ImageChops.darker(ink, opaque)


def coverage(mask: Image.Image, axis: str) -> list[float]:
    """The fraction of content pixels in each column (``axis="cols"``) or row (``"rows"``) of a content mask."""
    if axis == "cols":
        mask = mask.transpose(Image.Transpose.TRANSPOSE)     # columns become rows
    width, height = mask.size
    data = mask.tobytes()
    return [data[y * width:(y + 1) * width].count(255) / width for y in range(height)]


def gutters(cover: list[float], empty_at: float = EMPTY_COVERAGE) -> list[tuple[int, int]]:
    """Inner runs ``(start, stop)`` of empty columns/rows in a coverage profile, widest first."""
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for i, value in enumerate(cover + [1.0]):
        empty = value <= empty_at
        if empty and start is None:
            start = i
        elif not empty and start is not None:
            if start > 0 and i < len(cover):
                runs.append((start, i))
            start = None
    return sorted(runs, key=lambda run: run[1] - run[0], reverse=True)


def choose_cuts(runs: list[tuple[int, int]], length: int, n: int, min_panel: float = MIN_PANEL) -> list[int] | None:
    """``n - 1`` cut positions: the widest gutters that leave every panel at least ``min_panel`` of the length; None
    when there are not enough such gutters."""
    cuts: list[int] = []
    for a, b in runs:
        if len(cuts) == n - 1:
            break
        edges = sorted(cuts + [(a + b) // 2])
        if all(hi - lo >= min_panel * length for lo, hi in zip([0] + edges, edges + [length])):
            cuts = edges
    return cuts if len(cuts) == n - 1 else None


def parse_panel_spec(spec: str) -> tuple[str, int, int]:
    """``"cols k/n"`` or ``"rows k/n"`` -> ``(axis, k, n)`` with ``1 <= k <= n``."""
    m = PANEL_SPEC.match(spec)
    if not m:
        raise ImportFailed(f"crop {spec!r}: use (left, top, right, bottom) fractions, 'cols k/n' or 'rows k/n'")
    axis, k, n = m.group(1), int(m.group(2)), int(m.group(3))
    if not 1 <= k <= n:
        raise ImportFailed(f"crop {spec!r}: the panel index must be between 1 and {n}")
    return axis, k, n


def equal_crop(axis: str, k: int, n: int) -> list[float]:
    """The k-th of n equal panels as ``[l, t, r, b]`` fractions."""
    lo, hi = (k - 1) / n, k / n
    return [lo, 0.0, hi, 1.0] if axis == "cols" else [0.0, lo, 1.0, hi]


def panel_crop(image: Image.Image, axis: str, k: int, n: int) -> list[float] | None:
    """The k-th of n panels of ``image`` cut at its widest white gutters, as ``[l, t, r, b]`` fractions; None when
    the gutters cannot be found."""
    length = image.width if axis == "cols" else image.height
    cuts = choose_cuts(gutters(coverage(content_mask(image), axis)), length, n)
    if cuts is None:
        return None
    edges = [0] + cuts + [length]
    lo, hi = edges[k - 1] / length, edges[k] / length
    return [lo, 0.0, hi, 1.0] if axis == "cols" else [0.0, lo, 1.0, hi]


# ------------------------------------------------------------------------------------------------- figure files ---
def resolve_figure(old_path: str, slides_py: Path, figures_dir: Path | None) -> Path | None:
    """Where the old figure lives now: its basename in ``figures_dir``, else the old path as written, relative to the
    slides.py folder or to its parent (the old deck root); None when nothing exists."""
    old = Path(old_path).expanduser()
    candidates: list[Path] = []
    if figures_dir is not None:
        candidates.append(Path(figures_dir) / old.name)
    if old.is_absolute():
        candidates.append(old)
    else:
        base = Path(slides_py).resolve().parent
        candidates += [base / old, base.parent / old]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def copy_figure(source: Path, out_dir: Path) -> Path:
    """Copy ``source`` into ``<out_dir>/figures/`` by basename; an identical file already there is left alone."""
    dest_dir = Path(out_dir) / "figures"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / source.name
    if dest.exists() and filecmp.cmp(source, dest, shallow=False):
        return dest
    shutil.copy2(source, dest)
    return dest


def slug(text: str, fallback: str = "figure") -> str:
    """A slide/element id from free text: letters, digits, ``- _ .``, starting with a letter or digit."""
    out = re.sub(r"[^A-Za-z0-9_.-]+", "-", text.strip()).strip("-.")
    out = re.sub(r"-{2,}", "-", out)
    return out if out and re.match(r"[A-Za-z0-9]", out) else fallback


# --------------------------------------------------------------------------------------------------- the mapping ---
@dataclass
class _Context:
    slides_py: Path
    out_dir: Path
    figures_dir: Path | None
    copy_figures: bool
    messages: list[str] = field(default_factory=list)


def _flow(values: list) -> CommentedSeq:
    seq = CommentedSeq(values)
    seq.fa.set_flow_style()
    return seq


def _scalar(text: str) -> str:
    """A block scalar when the text spans lines, so notes and bylines stay readable in the file."""
    return LiteralScalarString(text) if "\n" in text else text


def _clean(value: Any) -> str:
    """Imported prose as one clean string: stripped, runs of blanks collapsed (the old footers used ``  ·  ``; a run
    of spaces at a YAML fold point would not survive the round trip), newlines kept."""
    text = "" if value is None else str(value)
    return "\n".join(re.sub(r"[ \t]{2,}", " ", line).strip() for line in text.strip().split("\n"))


def _notes(*parts: str | None) -> str | None:
    joined = "\n\n".join(p.strip("\n") for p in parts if p and p.strip())
    return joined + "\n" if joined else None


def _bullets(heading: str | None, bullets: list | None) -> str | None:
    lines = [f"**{_clean(heading)}**"] if heading and str(heading).strip() else []
    lines += [f"- {_clean(b)}" for b in (bullets or []) if str(b).strip()]
    return "\n".join(lines) if lines else None


def _figure_entries(old: dict, sid: str) -> list[tuple[str, Any]]:
    """``(path, crop)`` for every figure of an old slide; ``figure`` is a path, a list, or dicts with ``path``/``crop``.

    Every entry must name a file: an empty path would become ``src: figures/``, which points at a folder and so
    would slip past the missing-file check."""
    value = old.get("figure")
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple)) else [value]
    out = []
    for k, item in enumerate(items):
        if isinstance(item, dict):
            path, crop = item.get("path"), item.get("crop")
        else:
            path, crop = item, None
        if path is None or not str(path).strip() or not Path(str(path)).name:
            raise ImportFailed(f"slide {sid}: figure {k + 1} has no path (use a path or dict(path=..., crop=...))")
        out.append((str(path), crop))
    return out


def _convert_crop(crop: Any, image_path: Path | None, label: str, ctx: _Context) -> tuple[CommentedSeq | None, str | None]:
    """The new ``crop`` list for an old crop value and, for a fallback, the note explaining it."""
    if crop is None:
        return None, None
    if isinstance(crop, (list, tuple)):
        if len(crop) != 4:
            raise ImportFailed(f"{label}: a crop needs four fractions (left, top, right, bottom)")
        return _flow([float(v) for v in crop]), None
    axis, k, n = parse_panel_spec(str(crop))
    if image_path is not None:
        with Image.open(image_path) as image:
            image.load()
            found = panel_crop(image, axis, k, n)
        if found is not None:
            return _flow([round(v, 4) for v in found]), None
        why = f"no {n - 1} white gutter{'s' if n > 2 else ''} leaving every panel {MIN_PANEL:.0%} of the {'width' if axis == 'cols' else 'height'}"
    else:
        why = "the image file was not found"
    note = f"Crop '{crop}' of {Path(image_path).name if image_path else label}: {why}; an equal {k}/{n} split is used."
    ctx.messages.append(note)
    return _flow(equal_crop(axis, k, n)), note


def _title_slide(old: dict, sid: str) -> CommentedMap:
    slide = CommentedMap(id=sid, template="title", title=_clean(old.get("title")))
    if old.get("subtitle"):
        slide["subtitle"] = _clean(old["subtitle"])
    footer = _clean(old.get("footer"))
    notes: list[str | None] = []
    if footer and len(footer) <= BYLINE_MAX_CHARS:
        slide["byline"] = _scalar(footer)
    elif footer:
        notes.append(footer)
    if old.get("source"):
        notes.append(f"Source: {_clean(old['source'])}")
    text = _notes(*notes)
    if text:
        slide["notes"] = _scalar(text)
    return slide


def _figure_slide(old: dict, sid: str, ctx: _Context) -> CommentedMap:
    slide = CommentedMap(id=sid, template="figure", title=_clean(old.get("title")))
    figures = CommentedSeq()
    used: set[str] = set(RESERVED_IDS)
    crop_notes: list[str] = []
    for k, (old_path, crop) in enumerate(_figure_entries(old, sid)):
        source_file = resolve_figure(old_path, ctx.slides_py, ctx.figures_dir)
        basename = Path(old_path).name
        if source_file is not None and ctx.copy_figures:
            source_file = copy_figure(source_file, ctx.out_dir)
        fid = base = slug(Path(basename).stem)
        suffix = 2
        while fid in used:
            fid, suffix = f"{base}-{suffix}", suffix + 1
        used.add(fid)
        fig = CommentedMap(id=fid, src=f"figures/{basename}")
        new_crop, note = _convert_crop(crop, source_file, f"{sid}: figure {basename}", ctx)
        if new_crop is not None:
            fig["crop"] = new_crop
        if note:
            crop_notes.append(note)
        if k == 0 and old.get("source"):
            fig["source"] = _clean(old["source"])
        figures.append(fig)
    if figures:
        slide["figures"] = figures
    grid = old.get("grid")
    grid_note = None
    if isinstance(grid, (list, tuple)) and len(grid) == 2 and int(grid[0]) > 1:
        grid_note = f"Old layout: a {grid[0]} x {grid[1]} grid of figures; the figure template shows one row."
    text = _notes(_bullets(old.get("heading"), old.get("bullets")), *crop_notes, grid_note)
    if text:
        slide["notes"] = _scalar(text)
    return slide


def _text_slide(old: dict, sid: str) -> CommentedMap:
    slide = CommentedMap(id=sid, template="appendix", title=_clean(old.get("title")))
    body: list[str] = []
    headings: list[str] = []
    for panel in old.get("panels") or []:
        heading, paragraphs = (panel[0], panel[1]) if isinstance(panel, (list, tuple)) else (panel.get("heading"), panel.get("paragraphs"))
        if heading and str(heading).strip():
            headings.append(f"- {_clean(heading)}")
        body += [_clean(p) for p in (paragraphs or []) if str(p).strip()]
    if body:
        slide["body"] = CommentedSeq(body)
    source = f"Source: {_clean(old['source'])}" if old.get("source") else None
    text = _notes("\n".join(headings) if headings else None, source)
    if text:
        slide["notes"] = _scalar(text)
    return slide


def build_deck(slides: list[dict], ctx: _Context) -> CommentedMap:
    """The new deck document (a ruamel mapping) for the old ``SLIDES`` list."""
    doc = CommentedMap()
    doc["liv"] = 1
    titles = [s for s in slides if s.get("kind") == "title" and s.get("title")]
    first = titles[0] if titles else next((s for s in slides if s.get("title")), None)
    doc["meta"] = CommentedMap(
        title=_clean(first["title"]) if first else ctx.slides_py.stem,
        imported_from=str(ctx.slides_py),
        imported=dt.date.today().isoformat(),
    )
    out = CommentedSeq()
    used: set[str] = set()
    for k, old in enumerate(slides):
        sid = base = slug(str(old.get("id") or f"slide{k + 1}"), fallback=f"slide{k + 1}")
        suffix = 2
        while sid in used:
            sid, suffix = f"{base}-{suffix}", suffix + 1
        used.add(sid)
        kind = old.get("kind", "figure" if old.get("figure") else "text")
        if kind == "title":
            out.append(_title_slide(old, sid))
        elif kind == "figure":
            out.append(_figure_slide(old, sid, ctx))
        elif kind == "text":
            out.append(_text_slide(old, sid))
        else:
            raise ImportFailed(f"slide {sid}: unknown kind {kind!r} (title, figure or text)")
    doc["slides"] = out
    return doc


# ---------------------------------------------------------------------------------------------------- entry point ---
def import_slides_py(slides_py: Path, out_dir: Path, figures_dir: Path | None = None, copy_figures: bool = True) -> Path:
    """Convert a v0 ``slides.py`` into ``<out_dir>/deck.yaml`` and return that path.

    Refuses a folder that holds a deck.yaml already, as the .pptx import does, before the slides.py runs and before
    a figure is copied (the deck there may have been edited, and its figures redrawn, since it was imported).  Figures
    referenced by the old deck are looked up by basename in ``figures_dir`` (then next to the slides.py) and, with
    ``copy_figures``, copied into ``<out_dir>/figures/``.  The written file is round-trip checked and then loaded with
    ``Deck.load``; any error finding (a missing figure file, for instance) raises ``ImportFailed`` listing them.  That
    deck.yaml stays, for inspection, so importing again then needs it removed, or a new folder.
    """
    slides_py = Path(slides_py).resolve()
    out_dir = Path(out_dir)
    _refuse_existing_deck(out_dir)
    ctx = _Context(slides_py=slides_py, out_dir=out_dir, figures_dir=Path(figures_dir) if figures_dir else None,
                   copy_figures=copy_figures)
    doc = build_deck(load_slides(slides_py), ctx)
    text = yamlio.dumps(doc)
    if yamlio.plain(yamlio.loads(text)) != yamlio.plain(doc):
        raise ImportFailed("the generated deck.yaml would not reload to the same deck")
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "deck.yaml"
    yamlio.write_atomic(path, text)
    deck = Deck.load(out_dir)
    errors = [f for f in deck.findings if f.level == "error"]
    if errors:
        lines = "\n".join(f"  {f.slide or '-'}: {f.message}" for f in errors)
        raise ImportFailed(f"wrote {path} but it has {len(errors)} error(s):\n{lines}\n"
                           "  it is kept for inspection: remove it, or name a new folder, before importing again")
    return path
