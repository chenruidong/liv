"""``livedeck fill DECK HANDOFF``: fill the figure folders of a deck from the manifest of a handoff folder.

A deck that was generated elsewhere (a chat that cannot run livedeck) arrives as a .pptx plus a handoff folder: the
scripts that drew its plots, the tables they read, and ``manifest.csv``, which says which picture on which slide came
from which script.  ``livedeck import`` gives every picture a figure folder with an empty code part; this command
fills that part for the rows of the manifest that name a script (docs/CONTRACT.md §6, §8)::

    manifest.csv   one row per picture: slide_number, alt_text, script_file, data_files, options (and slide_id,
                   order_on_slide, kind, how_made, upload_file_name, upload_origin, source, notes, which are kept
                   in the card or ignored)

It only reads the manifest, copies files and writes the card: it **runs nothing that was handed over**, and neither
does anything else until a person has given the word for the figure (``livedeck allow``, cache.allow): the card's
``handoff`` record makes the folder wait, and every path that would start its code refuses (cache.require_word).
``fill`` never gives that word, not with ``--python`` either.  A row is matched
to one figure by its slide number and its alt text, both as the import kept them, exactly; nothing is searched and no
similar text is taken.  The manifest and the files it names are data from outside: a path that leaves the handoff
folder is refused, and a figure folder that already has drawing code is left as it is.
"""
from __future__ import annotations

import ast
import csv
import os
import shutil
from pathlib import Path

from . import cache
from .model import Deck, DeckError

MANIFEST = "manifest.csv"
NEEDED = ("slide_number", "alt_text", "script_file")
KEPT = ("slide_number", "slide_id", "order_on_slide", "kind", "how_made", "options", "upload_file_name", "upload_origin")


class HandoffError(Exception):
    pass


def _squash(text) -> str:
    return " ".join(str(text or "").split())


def _parts(text) -> list[str]:
    """The paths of a manifest cell: separated by ``;`` (or a line break)."""
    return [part.strip() for part in str(text or "").replace("\n", ";").split(";") if part.strip()]


def _inside(handoff: Path, rel: str) -> Path:
    """The file a manifest path names, which must be a file inside the handoff folder (through links too)."""
    path = Path(os.path.expanduser(rel))
    real = (path if path.is_absolute() else handoff / path).resolve()
    if handoff != real and handoff not in real.parents:
        raise HandoffError(f"{rel} leaves the handoff folder")
    if not real.is_file():
        raise HandoffError(f"{rel} is not a file in the handoff folder")
    return real


def _copy(real: Path, dest: Path) -> None:
    """The file's content into the figure folder, replacing what is there in one step.  Not its mode: an upload
    handed over read-only must not leave a file in the deck that the next fill or pull cannot replace."""
    dest.parent.mkdir(exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.livedeck-tmp")
    try:
        shutil.copyfile(real, tmp)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def _local_imports(script: Path, handoff: Path, seen: dict[str, Path]) -> None:
    """Add to ``seen`` (file name -> path) the modules beside ``script`` that it imports, and theirs.  The scripts
    are parsed, never run; one that does not parse is copied alone."""
    try:
        tree = ast.parse(script.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError, OSError):
        return
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module.split(".")[0])
    for name in sorted(names):
        beside = script.parent / f"{name}.py"
        if beside.is_file() and beside.name not in seen:
            real = beside.resolve()
            if handoff in real.parents:
                seen[beside.name] = real
                _local_imports(real, handoff, seen)


def draw_options(script: Path) -> tuple[dict, int] | None:
    """The named options of the script's ``draw(data, out, *, option=default, ...)`` with their defaults, and the line
    of that function; None when the script has no such function (two positional parameters, then keyword-only
    options whose defaults are literals).  Read from the source, not by importing it."""
    try:
        tree = ast.parse(script.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError, OSError):
        return None
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "draw"), None)
    if fn is None or len(fn.args.posonlyargs) + len(fn.args.args) != 2 or fn.args.vararg or fn.args.kwarg:
        return None
    options: dict = {}
    for arg, default in zip(fn.args.kwonlyargs, fn.args.kw_defaults):
        try:
            value = ast.literal_eval(default) if default is not None else None
        except (ValueError, SyntaxError):
            return None
        if default is None or not isinstance(value, (bool, int, float, str, tuple, list)):
            return None
        options[arg.arg] = list(value) if isinstance(value, tuple) else value
    return options, fn.lineno


def _convert(text: str, default):
    """A manifest option's text as the type of the option's default."""
    text = text.strip()
    if isinstance(default, bool):
        return text.lower() in ("1", "true", "yes", "on")
    if isinstance(default, list):
        kind = type(default[0]) if default else float
        return [kind(part.strip()) for part in text.split(",") if part.strip()]
    if isinstance(default, int):
        number = float(text)
        return int(number) if number == int(number) else number
    if isinstance(default, float):
        return float(text)
    return text.strip("'\"")


def row_options(cell: str, options: dict) -> tuple[dict, list[str]]:
    """The ``name=value`` parts of a manifest's options cell that name an option of draw(), converted; and the notes
    for those that do not or that cannot be read as the option's type (``out=...`` is never an option: it is where
    the chat saved the picture)."""
    given, notes = {}, []
    for part in _parts(cell):
        name, sep, value = part.partition("=")
        name = name.strip()
        if not sep or not name.isidentifier() or name == "out":
            continue
        if name not in options:
            notes.append(f"option {name} is not an option of draw(): ignored")
            continue
        try:
            given[name] = _convert(value, options[name])
        except ValueError:
            notes.append(f"option {name}={value.strip()} is not a {type(options[name]).__name__}: its default is kept")
    return given, notes


DRAW_BODY = '''def draw(out: Path, s: dict, box) -> None:
    """The handed-over script, unchanged (the file in code/ named below): every named option of its draw() is a
    setting here (written by `livedeck fill` from the handoff manifest).  Under `fit_slot` it is called inside
    slide_style(), which reaches a script only as far as it leaves sizes to matplotlib's defaults."""
    import importlib.util
    import inspect
    spec = importlib.util.spec_from_file_location("handed_over_script", HERE / "code" / {name!r})
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    names = [k for k, p in inspect.signature(script.draw).parameters.items() if p.kind is p.KEYWORD_ONLY]
    with slide_style(s, box):
        script.draw(DATA / {table!r}, out, **{{k: s[k] for k in names if k in s}})
'''


def _draw_py(name: str, table: str) -> str:
    """draw.py for a filled folder.  The two file names come from the manifest, so they go in as Python string
    literals (repr) and nowhere else: a quote, a backslash or a line break in a name cannot change what the file
    does."""
    text = cache.DRAW_SKELETON
    start, end = text.index("def draw(out: Path, s: dict, box) -> None:"), text.index("def main() -> None:")
    return text[:start] + DRAW_BODY.format(name=str(name), table=str(table)) + "\n\n" + text[end:]


def _figures(deck: Deck) -> dict[int, list[tuple[Path, str]]]:
    """slide position (1 = the first slide of deck.yaml, hidden ones counted) -> [(figure folder, its alt text)]."""
    out: dict[int, list[tuple[Path, str]]] = {}
    for position, slide in enumerate(deck.resolved()["slides"], 1):
        seen: set[Path] = set()
        for el in slide["elements"]:
            folder = cache.folder_of(deck.dir, el.get("src")) if el.get("kind") == "image" else None
            if folder is None or folder in seen:
                continue
            seen.add(folder)
            try:
                source = cache.read_card(folder).get("source")
            except cache.CacheError:
                source = None
            out.setdefault(position, []).append((folder, _squash(source.get("alt") if isinstance(source, dict) else "")))
    return out


def fill(deck_dir: Path, handoff_dir: Path, python: str | None = None) -> list[dict]:
    """Fill figure folders of the deck from ``<handoff_dir>/manifest.csv`` (the module docstring has the rules).
    ``python`` (``--python``) is written into the card of every folder it fills or copies into, as the python that
    runs its code once the word is given; it must be an executable file.
    Returns one row per manifest row: {row (its line in the file), slide_number, slide_id, alt_text, status, figure:
    folder name | None, note, code: [files], data: [files], settings: n}.  ``status`` is ``filled`` (code, data,
    settings, draw.py and the card are written: the figure can be redrawn), ``copied`` (code, data and the card, but
    the script has no ``draw(data, out, *, options)``, so draw.py is still to write), ``no script`` (the row names
    none), ``no match``, ``ambiguous`` (several figures of that slide have that alt text, or two rows name one
    figure), ``has code`` (the figure folder already has drawing code, or the word was given for it: left as it
    is, so code a person allowed is never replaced) or ``refused`` (a path of the
    row leaves the handoff folder or is not a file there, two of its files have one name, or a file could not be
    copied)."""
    deck_dir = Path(deck_dir).resolve()
    handoff = Path(os.path.expanduser(str(handoff_dir))).resolve()
    manifest = handoff / MANIFEST
    if not manifest.is_file():
        raise HandoffError(f"no {MANIFEST} in {handoff}")
    if python is not None:
        named = Path(os.path.expanduser(str(python)))
        if not (named.is_file() and os.access(named, os.X_OK)):
            raise HandoffError(f"--python {python}: no such python")
        python = cache._home(named if named.is_absolute() else Path.cwd() / named)
    try:
        deck = Deck.load(deck_dir)
    except DeckError as error:
        raise HandoffError(str(error)) from None
    with open(manifest, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        missing = [name for name in NEEDED if name not in (reader.fieldnames or [])]
        if missing:
            raise HandoffError(f"{MANIFEST} has no column {', '.join(missing)} (it needs {', '.join(NEEDED)})")
        rows = list(reader)
    figures = _figures(deck)
    taken: dict[Path, int] = {}
    out = []
    for line, row in enumerate(rows, 2):                # line 1 is the header
        report = {"row": line, "slide_number": _squash(row.get("slide_number")), "slide_id": _squash(row.get("slide_id")),
                  "alt_text": _squash(row.get("alt_text")), "status": None, "figure": None, "note": None, "code": [], "data": [],
                  "settings": 0}
        out.append(report)
        scripts = _parts(row.get("script_file"))
        if not scripts:
            report["status"] = "no script"
            continue
        try:
            position = int(report["slide_number"])
        except ValueError:
            report.update(status="no match", note=f"slide_number {report['slide_number']!r} is not a number")
            continue
        if not report["alt_text"]:
            report.update(status="no match", note="the row has no alt text: a row is matched by slide number and alt text only")
            continue
        found = [folder for folder, alt in figures.get(position, []) if alt == report["alt_text"]]
        if not found:
            there = [alt for _, alt in figures.get(position, []) if alt]
            report.update(status="no match", note=(f"no figure of slide {position} has this alt text"
                                                   + (f" (its figures: {'; '.join(a[:50] for a in there)})" if there else
                                                      f" (slide {position} has no figure folder with an alt text)")))
            continue
        if len(found) > 1:
            report.update(status="ambiguous", note="several figures of that slide have this alt text: " + ", ".join(f.name for f in found))
            continue
        folder = found[0]
        report["figure"] = folder.name
        if folder in taken:
            report.update(status="ambiguous", note=f"row {taken[folder]} names the same figure")
            continue
        if cache.drawable(folder):
            report.update(status="has code", note="its folder has drawing code already: left as it is")
            continue
        try:
            given = (cache.read_card(folder).get("handoff") or {}).get("allowed")
        except (cache.CacheError, AttributeError):
            given = None
        if given:
            report.update(status="has code", note="the word was given for its code: left as it is")
            continue
        try:
            code: dict[str, Path] = {}
            for rel in scripts:
                real = _inside(handoff, rel)
                if code.get(real.name, real) != real:
                    raise HandoffError(f"two scripts are called {real.name}")
                code[real.name] = real
                _local_imports(real, handoff, code)
            data: dict[str, Path] = {}
            for rel in _parts(row.get("data_files")):
                real = _inside(handoff, rel)
                if data.get(real.name, real) != real:
                    raise HandoffError(f"two data files are called {real.name}")
                data[real.name] = real
        except HandoffError as error:
            report.update(status="refused", note=str(error))
            continue
        taken[folder] = line
        entry = _inside(handoff, scripts[0])
        found_draw = draw_options(entry)
        notes = []
        try:
            for name, real in code.items():
                _copy(real, folder / "code" / name)
            for name, real in data.items():
                _copy(real, folder / "data" / name)
        except OSError as error:
            report.update(status="refused", note=f"could not copy into {folder.name}: {error}")
            continue
        where = lambda real: cache._home(real)          # noqa: E731 - ~ for home, as every path in a card
        fillable = bool(found_draw and data)
        # `entry` says what draw.py calls: nothing yet in a folder that is only copied (the card reads "not built")
        card_code = {"entry": {"file": where(entry), "function": "draw", "line": found_draw[1]} if fillable else None,
                     "files": [{"path": f"code/{name}", "from": where(real),
                                "lines": f"1-{len(real.read_text(encoding='utf-8', errors='replace').splitlines())}"}
                               for name, real in code.items()],
                     "command": _squash(f"{scripts[0]} {row.get('options') or ''}")}
        card_data = [{"file": f"data/{name}", "from": where(real), "sha256": cache._sha256(real), "rule": "copied (from the handoff folder)"}
                     for name, real in data.items()]
        if fillable:
            options, _ = found_draw
            given, notes = row_options(row.get("options") or "", options)
            settings = dict(cache.DEFAULT_SETTINGS)
            for name, default in options.items():
                value = given.get(name, default)
                settings[name] = {"value": value, "default": value}
            cache.write_settings(folder, settings)
            (folder / cache.DRAW).write_text(_draw_py(entry.name, next(iter(data))), encoding="utf-8")
            report.update(status="filled", settings=len(options))
        else:
            why = ("its script has no draw(data, out, *, options) to call" if not found_draw else "the row names no data file")
            notes.append(f"{why}: write draw() in {folder.name}/draw.py by hand")
            report["status"] = "copied"
        context = {"what": report["alt_text"], "expect": "not recorded", "found": "not recorded",
                   "caveats": _squash(row.get("notes")) or None}
        cache.update_card(folder, code=card_code, data=card_data or None, context=context, **({"python": python} if python else {}),
                          handoff={"folder": where(handoff), "row": line, **{k: _squash(row.get(k)) for k in KEPT if _squash(row.get(k))}})
        report.update(code=sorted(code), data=sorted(data), note="; ".join(notes) or None)
    return out
