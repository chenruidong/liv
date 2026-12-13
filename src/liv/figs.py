"""Figures for agents: find one by page, never write into a protected folder, redraw it through the deck's provider.

    liv show . 8                         # page 8: its figures, their files and links, the code that draws them
    liv fig . 8 --set tick_w_scale=2     # redraw page 8's figure with one setting changed, swap it in, report
    liv fig . 8 --edit                   # copy the drawing code into the deck's overlay, to add a setting
    liv fig . 8 --undo                   # put back the file (or link) the last redraw replaced

``deck.yaml`` may declare, at the top level:

    protect: [../live]                        # folders liv never writes into, through a link or otherwise
    figure_provider: {python: ~/env/bin/python, script: figure_provider.py}

A provider is a script the deck owns, run with its own python (liv never imports it), that answers ``list``,
``info NAME``, ``draw NAME OUT [--set JSON] [--box W H]`` and ``edit NAME [FILE]`` with one JSON line on stdout
(docs/CONTRACT.md §8).  ``NAME`` is the figure's file name, or ``recipe.name`` when the figure sets one.  A redraw is
drawn into ``.liv/figs/``, compared with the current file pixel by pixel, then renamed over the figure's
directory entry: a link is replaced, its target is never written.  The settings it was drawn with are kept in the
figure's ``recipe.set``, or, with ``figure_provider: {..., settings: code}``, written into the drawing code by the
provider's ``set NAME --set JSON [--unset JSON]``.  ``redraw`` serves both ``liv fig`` and the editor.
"""
from __future__ import annotations

import datetime as dt
import errno
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import NamedTuple

from .model import Deck

HISTORY = "figs"                      # .liv/figs/<stem>-<hash>/: the files each redraw replaced (history_dir)


class FigError(Exception):
    pass


# --------------------------------------------------------------------------------------------- finding a figure ---
def figures_of(slide: dict) -> list[dict]:
    return [el for el in slide["elements"] if el.get("role") == "figure"]


def _cache_of(el: dict) -> dict:
    return el["cache"] if isinstance(el.get("cache"), dict) else {}


def _names(el: dict) -> set[str]:
    """Every name a figure answers to: its id on the slide, its cache id and cache folder (``figures/<id>``, when it
    is cached), its src, file name and stem.  A name is compared exactly, never by similarity: on one slide the
    element ``selectivity`` may be drawn from the cache ``ordinal-tuning-summary`` while ``figures/selectivity-windows/``
    is the other figure."""
    src = str(el.get("src") or "")
    cache = _cache_of(el)
    names = {str(el["id"]), src, Path(src).name, Path(src).stem, str(cache.get("id") or ""), str(cache.get("dir") or "")}
    return names - {""}


class Ref(NamedTuple):
    """What a reference names: the slide, the figure on it (None when a slide was asked for and the reference names no
    single figure of it) and, for ``want="cache"``, the cache folder (then slide and figure are None when the cached
    figure is on no slide, or on several)."""
    slide: dict | None
    el: dict | None
    folder: Path | None = None


def _page(k: str) -> int | None:
    m = re.fullmatch(r"[pP]?(\d+)", k)
    return int(m.group(1)) if m else None


def _slides_named(slides: list, k: str) -> list[dict]:
    """The slides ``k`` names as a slide id or as a page number (``8`` or ``p8``; a hidden slide has none)."""
    page = _page(k)
    return [s for s in slides if s["id"] == k or (page is not None and s["number"] == page)]


def _addressed(slides: list, k: str) -> list[tuple[dict, dict]]:
    """``slide/element``, an op's ``at``, as [(slide, element)].  Before the slash: a slide id, or a page number when no
    slide has that id.  After it: an element id, or, when the slide has no such element, another name of one of its
    figures (``4/learning-curve``: the figure of page 4 drawn from that cache)."""
    left, sep, right = k.partition("/")
    if not (sep and left and right):
        return []
    owners = [s for s in slides if s["id"] == left]
    if not owners and _page(left) is not None:
        owners = [s for s in slides if s["number"] == _page(left)]
    out = []
    for s in owners:
        hit = [el for el in s["elements"] if el["id"] == right] or [el for el in figures_of(s) if right in _names(el)]
        out += [(s, el) for el in hit]
    return out


def cache_folder(deck_dir: Path | None, key: str) -> Path | None:
    """The cache folder ``key`` names by its id (``figures/<id>/`` holds a figure.yaml) or by a path in it (absolute,
    or from the deck folder), whether or not a slide shows it; None otherwise."""
    from . import cache
    k = str(key if key is not None else "").strip()
    if deck_dir is None or not k:
        return None
    deck_dir = Path(deck_dir)
    if not re.search(r"[/\\]", k) and k not in (".", "..") and (deck_dir / "figures" / k / cache.CARD).is_file():
        return deck_dir / "figures" / k
    path = Path(os.path.expanduser(k))
    path = Path(os.path.abspath(path if path.is_absolute() else deck_dir / path))
    bases = {Path(os.path.abspath(deck_dir)), Path(os.path.realpath(deck_dir))}
    for folder in (path, *path.parents):
        if folder in bases or not any(base in folder.parents for base in bases):
            return None
        if (folder / cache.CARD).is_file():
            return folder
    return None


def _folder_of(deck_dir: Path | None, el: dict) -> Path | None:
    """The cache folder of a cached figure."""
    rel = _cache_of(el).get("dir")
    return Path(deck_dir) / str(rel) if deck_dir is not None and rel else None


def _same_folder(a: Path | None, b: Path | None) -> bool:
    return a is not None and b is not None and os.path.realpath(a) == os.path.realpath(b)


def _unique(pairs: list) -> list[tuple[dict, dict]]:
    """(slide, element) pairs once each, in the deck's order."""
    seen, out = set(), []
    for s, el in sorted(pairs, key=lambda p: p[0]["index"]):
        if (s["index"], el["id"]) not in seen:
            seen.add((s["index"], el["id"]))
            out.append((s, el))
    return out


def _matches(slides: list, k: str, deck_dir: Path | None) -> tuple[list, list, list, Path | None]:
    """Everything ``k`` names: (the slides it names as an id or a page, the figures [(slide, el)] it names by address
    or by one of their names, the other elements it addresses, the cache folder it names by id or path).  The address
    of an element names only that element."""
    addressed = _addressed(slides, k)
    if addressed:
        return ([], _unique([p for p in addressed if p[1].get("role") == "figure"]),
                _unique([p for p in addressed if p[1].get("role") != "figure"]), None)
    folder = cache_folder(deck_dir, k)
    figures = [(s, el) for s in slides for el in figures_of(s)
               if k in _names(el) or _same_folder(folder, _folder_of(deck_dir, el))]
    return _slides_named(slides, k), _unique(figures), [], folder


def _owners(named: list, *pairs: list) -> list[dict]:
    """The slides a reference names, directly or through an element on them, once each, in the deck's order."""
    by_index = {s["index"]: s for s in [*named, *(s for group in pairs for s, _ in group)]}
    return [by_index[i] for i in sorted(by_index)]


def _figure_names(slide: dict) -> str:
    """``curve (cache learning-curve), time``: the figures of a slide, each with its cache id when that differs."""
    return ", ".join(el["id"] + (f" (cache {_cache_of(el)['id']})" if _cache_of(el).get("id") not in (None, el["id"]) else "")
                     for el in figures_of(slide)) or "none"


def _slide_address(resolved: dict, slide: dict, deck_dir: Path | None) -> str:
    """A reference that names only this slide: its page, else its id, else the address of one of its elements."""
    first = slide["elements"][0]["id"] if slide["elements"] else None
    forms = ([f"p{slide['number']}"] if slide["number"] else []) + [slide["id"]] + ([f"{slide['id']}/{first}"] if first else [])
    for form in forms:
        named, figures, others, _ = _matches(resolved["slides"], form, deck_dir)
        if [s["index"] for s in _owners(named, figures, others)] == [slide["index"]]:
            return form
    return slide["id"]


def _table(rows: list[tuple]) -> str:
    """Candidates, one per line, in aligned columns; the first column is what to give instead."""
    widths = [max(len(r[k]) for r in rows) for k in range(len(rows[0]))]
    return "\n".join("  " + "  ".join(cell.ljust(w) for cell, w in zip(r, widths)).rstrip() for r in rows)


def _figure_rows(pairs: list) -> list[tuple]:
    return [(f"{s['id']}/{el['id']}", f"page {s['number'] or '-'}", str(el.get("src") or ""),
             f"(cache {_cache_of(el)['id']})" if _cache_of(el).get("id") else "") for s, el in pairs]


def _not_found(slides: list, k: str, deck_dir: Path | None, want: str) -> FigError:
    left, sep, right = k.partition("/")
    owner = next((s for s in slides if s["id"] == left), None) or \
        next((s for s in slides if _page(left) is not None and s["number"] == _page(left)), None)
    if sep and right and owner is not None:                 # slide/element with a slide that exists
        return FigError(f"slide {owner['id']} has no element {right!r}; its figures: {_figure_names(owner)}; "
                        f"its elements: {', '.join(el['id'] for el in owner['elements'])}")
    pages = max((s["number"] or 0 for s in slides), default=0)
    text = f"no slide, page or figure {k!r} (pages 1-{pages}; slides: {', '.join(s['id'] for s in slides)})"
    if want == "cache" and deck_dir is not None:
        from . import cache
        text += f"; cached figures: {', '.join(p.name for p in cache.folders(Path(deck_dir))) or 'none yet'}"
    return FigError(text)


def _on_no_slide(folder: Path, deck_dir: Path | None) -> FigError:
    rel = os.path.relpath(folder, deck_dir) if deck_dir is not None else str(folder)
    image = next((p.name for p in sorted(Path(folder).glob("figure.*")) if p.suffix.lower() != ".yaml"), "figure.png")
    return FigError(f"the cached figure {folder.name} ({rel}/) is on no slide yet: put it on one first "
                    f"(op add_figure with src {rel}/{image}), or use `liv cache` and `liv py`, which need no slide")


def resolve(resolved: dict, key: str, figure: str | None = None, *, want: str = "slide", deck_dir: Path | None = None) -> Ref:
    """The one lookup behind every command that takes a slide or a figure (show, shot, lint --slide, fig, callout,
    cache, py).  ``key`` is

    - a page number (``8`` or ``p8``) or a slide id;
    - ``slide/element``, the address ops use (:func:`_addressed`);
    - a figure's name: its id on the slide, its cache id or cache folder, its src, file name or stem (:func:`_names`);
    - with ``deck_dir``, a path inside a cache folder.

    ``want`` says what the command takes: a ``slide``, a ``figure`` (the slide and the figure on it) or a ``cache``
    folder; ``figure`` (``--figure``) names one figure of the slide ``key`` leads to.  Every match counts and none wins
    over another: a reference that names more than one slide, figure or cache folder raises FigError listing each
    candidate with a reference that names only it.  A slide named by id or page stands for its figures, unless the
    reference also names one of them (slide ``auc`` whose figure is ``auc``)."""
    slides = resolved["slides"]
    k = str(key if key is not None else "").strip()
    k = k.rstrip("/") or k
    named, figures, others, folder = _matches(slides, k, deck_dir)
    owners = _owners(named, figures, others)

    def one_slide() -> dict:
        if len(owners) == 1:
            return owners[0]
        if not owners:
            raise _on_no_slide(folder, deck_dir) if folder is not None else _not_found(slides, k, deck_dir, want)
        rows = []
        for s in owners:
            on_it = [f"{o['id']}/{el['id']}" for o, el in [*figures, *others] if o["index"] == s["index"]]
            why = (["the slide itself"] if any(n["index"] == s["index"] for n in named) else []) + \
                  ([f"its figure{'s' if len(on_it) > 1 else ''} " + ", ".join(on_it)] if on_it else [])
            rows.append((_slide_address(resolved, s, deck_dir), f"slide {s['id']}", f"({'; '.join(why)})"))
        raise FigError(f"{k!r} names {len(owners)} slides; give one of\n{_table(rows)}")

    if want == "slide":
        slide = one_slide()
        return Ref(slide, figures[0][1] if len(figures) == 1 else None)
    if figure:                                              # --figure: `key` only leads to the slide
        slide = one_slide()
        candidates, folder = [(slide, _named_figure(slide, str(figure)))], None
    else:
        direct = {s["index"] for s, _ in figures}
        candidates = _unique(figures + [(s, el) for s in named if s["index"] not in direct for el in figures_of(s)])
    if not candidates and not (want == "cache" and folder is not None):
        if others:
            s, el = others[0]
            raise FigError(f"{s['id']}/{el['id']} is not a figure (it is the slide's {el.get('role') or el.get('kind')}); "
                           f"the figures of {s['id']}: {_figure_names(s)}")
        if named:
            raise FigError(f"slide {named[0]['id']} (page {named[0]['number']}) has no figure")
        raise _on_no_slide(folder, deck_dir) if folder is not None else _not_found(slides, k, deck_dir, want)
    if want == "cache":
        cached = [(s, el) for s, el in candidates if _folder_of(deck_dir, el) is not None]
        found = [folder] if folder is not None else []
        for _, el in cached:
            if not any(_same_folder(f, _folder_of(deck_dir, el)) for f in found):
                found.append(_folder_of(deck_dir, el))
        if len(found) == 1:
            return Ref(*(cached[0] if len(cached) == 1 else (None, None)), found[0])
        if not found:
            s, el = candidates[0]
            rest = ", ".join(f"{o['id']}/{e['id']}" for o, e in candidates[1:])
            raise FigError(f"{el.get('src')} (slide {s['id']}) is not in the figure cache{f' (nor {rest})' if rest else ''}: "
                           f"liv add . <its path>")
        rows = []
        for f in found:
            users = [f"{s['id']}/{el['id']} (page {s['number'] or '-'})" for s in slides for el in figures_of(s)
                     if _same_folder(f, _folder_of(deck_dir, el))]
            rows.append((os.path.relpath(f, deck_dir), "shown by " + ", ".join(users) if users else "on no slide"))
        raise FigError(f"{k!r} names {len(found)} cached figures; give one of\n{_table(rows)}")
    if len(candidates) == 1:
        return Ref(*candidates[0])
    if len(named) == 1 and not figures:
        raise FigError(f"slide {named[0]['id']} has {len(candidates)} figures; add --figure ID, or give one of\n"
                       f"{_table(_figure_rows(candidates))}")
    raise FigError(f"{k!r} names {len(candidates)} figures; give one of\n{_table(_figure_rows(candidates))}")


def _named_figure(slide: dict, name: str) -> dict:
    """The figure of ``slide`` called ``name`` (``--figure``): by its id on the slide, else by another of its names
    (its cache id; :func:`_names`), else by its address ``slide/element``.  Two figures answering to the name is an
    error that lists both, never the first."""
    figs = figures_of(slide)
    hit = [el for el in figs if el["id"] == name] or [el for el in figs if name in _names(el)] \
        or [el for s, el in _addressed([slide], name) if el.get("role") == "figure"]
    if len(hit) == 1:
        return hit[0]
    if not hit:
        raise FigError(f"slide {slide['id']} has no figure {name!r}; its figures: {_figure_names(slide)}")
    raise FigError(f"{name!r} names {len(hit)} figures of slide {slide['id']}; give one of\n{_table(_figure_rows([(slide, el) for el in hit]))}")


def find_slide(resolved: dict, key: str) -> dict:
    """For a caller that holds a slide id (the editor's requests, a redraw the CLI has resolved): that slide.  Any
    other reference goes through :func:`resolve`, which is what a command given a reference by the user calls."""
    k = str(key).strip()
    for s in resolved["slides"]:
        if s["id"] == k:
            return s
    return resolve(resolved, k).slide


def pick_figure(slide: dict, key: str, figure: str | None = None) -> dict:
    """For a caller that holds the slide: its figure called ``figure`` (or ``key``, when that names one of them); the
    only one when there is one."""
    figs = figures_of(slide)
    if figure:
        return _named_figure(slide, str(figure))
    try:
        return _named_figure(slide, str(key))
    except FigError:
        if any(str(key) in _names(el) for el in figs):          # it names several of them
            raise
    if len(figs) == 1:
        return figs[0]
    if not figs:
        raise FigError(f"slide {slide['id']} (page {slide['number']}) has no figure")
    raise FigError(f"slide {slide['id']} has {len(figs)} figures; pick one with --figure: {_figure_names(slide)}")


def slide_line(deck: Deck, slide: dict) -> int | None:
    """The line of ``deck.yaml`` where the slide starts."""
    try:
        lc = deck.doc["slides"][slide["index"]].lc
        return lc.line + 1
    except (KeyError, IndexError, AttributeError, TypeError):
        return None


# ------------------------------------------------------------------------------------------- protected folders ---
def protected_roots(deck: Deck) -> list[Path]:
    value = deck.plain().get("protect") or []
    items = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    return [Path(os.path.realpath(deck.dir / os.path.expanduser(str(p)))) for p in items if isinstance(p, str) and p.strip()]


def _inside(path: Path, roots: list[Path]) -> Path | None:
    """The protected root that ``path`` resolves into, if any.  Folders are compared by device and inode, so a root
    spelled ``../Live`` still holds ``live/x.png`` on a case-insensitive volume."""
    real = Path(os.path.realpath(path))
    chain = [real, *real.parents]
    for root in roots:
        try:
            want = root.stat()
        except OSError:
            if real == root or root in real.parents:
                return root
            continue
        for folder in chain:
            try:
                st = folder.stat()
            except OSError:
                continue
            if (st.st_dev, st.st_ino) == (want.st_dev, want.st_ino):
                return root
    return None


def guard(deck_dir: Path, roots: list[Path], path: Path, follow: bool = False) -> None:
    """Refuse a write to ``path`` that would land in a protected folder: its folder resolves into one (a linked
    ``figures/``), or, with ``follow`` (a write that goes through a link), the file itself does."""
    path = Path(path)
    for probe in [path.parent] + ([path] if follow else []):
        root = _inside(probe, roots)
        if root is not None:
            rel = os.path.relpath(path, deck_dir)
            raise FigError(f"refusing to write {rel}: it resolves into the protected folder {root} (deck.yaml `protect`)")


def file_info(deck: Deck, src: str, roots: list[Path] | None = None) -> dict:
    """What the figure's ``src`` is on disk: a real file or a link (and where to), its size, whether it is protected."""
    roots = protected_roots(deck) if roots is None else roots
    path = deck.dir / src
    link = os.readlink(path) if path.is_symlink() else None
    out = {"src": src, "exists": path.exists(), "link": link, "resolved": os.path.realpath(path),
           "protected": _inside(path, roots) is not None if path.exists() else False}
    if path.exists():
        out["bytes"] = path.stat().st_size
        out["size"] = _pixels(path)
    return out


def _pixels(path: Path) -> list[int] | None:
    try:
        from PIL import Image
        with Image.open(path) as im:
            return [im.width, im.height]
    except Exception:                                   # noqa: BLE001 - an SVG or a broken file
        return None


# ------------------------------------------------------------------------------------------------- the provider ---
def provider(deck: Deck) -> dict | None:
    """``figure_provider`` from deck.yaml as {python, script, timeout}; None when the deck has none."""
    cfg = deck.plain().get("figure_provider")
    if not cfg:
        return None
    if isinstance(cfg, str):
        cfg = {"script": cfg}
    if not isinstance(cfg, dict) or not cfg.get("script"):
        raise FigError("deck.yaml `figure_provider` needs `script` (and usually `python`)")
    script = (deck.dir / os.path.expanduser(str(cfg["script"]))).resolve()     # the provider runs in the deck folder
    if not script.exists():
        raise FigError(f"figure provider script not found: {script}")
    where = str(cfg.get("settings") or "recipe")
    if where not in ("recipe", "code"):
        raise FigError(f"deck.yaml `figure_provider.settings` is `recipe` (the default) or `code`, not {where!r}")
    return {"python": os.path.expanduser(str(cfg.get("python") or sys.executable)), "script": script,
            "timeout": float(cfg.get("timeout") or 600), "settings": where}


#: The built-in provider of the figure cache (cache.py): answered in-process, settings kept in the figure's code.
BUILTIN = {"python": sys.executable, "script": "(liv figure cache)", "timeout": 900.0, "settings": "code", "builtin": True}


def provider_for(deck: Deck, el: dict | None) -> dict | None:
    """The provider that redraws ``el``: the figure cache's for a cached figure (its file sits in a cache folder),
    else the deck's ``figure_provider`` (None when it has none)."""
    from . import cache
    if el is not None and cache.folder_of(deck.dir, el.get("src")) is not None:
        return dict(BUILTIN)
    return provider(deck)


def call(prov: dict, deck_dir: Path, *args: str, env: dict | None = None):
    """Run one provider command; returns the JSON value on the last line of its stdout (the built-in provider of the
    figure cache answers in-process).  ``env`` adds variables (``LIV_PAPER``: the slide's paper colour)."""
    deck_dir = Path(deck_dir).resolve()                 # paths in ``args`` must be absolute: the provider's cwd moves
    if prov.get("builtin"):
        from . import cache
        try:
            return cache.provider_command(deck_dir, list(args), env)
        except (cache.CacheError, ValueError, OSError) as error:
            raise FigError(f"figure cache `{args[0] if args else '?'}`: {error}") from None
    command = [prov["python"], str(prov["script"]), *args]
    try:
        run = subprocess.run(command, cwd=deck_dir, capture_output=True, text=True, timeout=prov["timeout"],
                             env={**os.environ, "LIV_DECK": str(deck_dir), "PYTHONDONTWRITEBYTECODE": "1", **(env or {})})
    except FileNotFoundError:
        raise FigError(f"figure provider python not found: {prov['python']}") from None
    except subprocess.TimeoutExpired:
        raise FigError(f"figure provider {args[0]} took longer than {prov['timeout']:.0f} s") from None
    if run.returncode != 0:
        tail = "\n".join((run.stderr or run.stdout).strip().splitlines()[-12:])
        raise FigError(f"figure provider `{args[0]}` failed (exit {run.returncode}):\n{tail}")
    lines = [line for line in run.stdout.splitlines() if line.strip()]
    try:
        return json.loads(lines[-1])
    except (IndexError, ValueError):
        raise FigError(f"figure provider `{args[0]}` printed no JSON line: {run.stdout.strip()[-300:]!r}") from None


def provider_name(el: dict) -> str:
    """The figure's name for its provider: its cache id for a cached figure, else ``recipe.name`` or its file name."""
    cache = el.get("cache") if isinstance(el.get("cache"), dict) else None
    if cache and cache.get("id"):
        return str(cache["id"])
    recipe = el.get("recipe") if isinstance(el.get("recipe"), dict) else {}
    return str(recipe.get("name") or Path(str(el.get("src") or "")).name)


def recipe_settings(el: dict) -> dict:
    recipe = el.get("recipe") if isinstance(el.get("recipe"), dict) else {}
    return dict(recipe.get("set") or {})


def parse_settings(pairs: list[str]) -> dict:
    """``["tick_w_scale=2", "state.win=[-2,1]", "title=Unit 315"]`` -> values as JSON where they parse, else strings."""
    out = {}
    for pair in pairs:
        key, sep, raw = pair.partition("=")
        if not sep or not key.strip():
            raise FigError(f"--set takes KEY=VALUE, not {pair!r}")
        try:
            out[key.strip()] = json.loads(raw)
        except ValueError:
            out[key.strip()] = raw
    return out


def box_inches(el: dict) -> tuple[float, float] | None:
    """The figure's box on the slide in inches (pt / 72), for a provider that sizes text by its printed size."""
    box = el.get("box")
    return (round(box[2] / 72, 3), round(box[3] / 72, 3)) if box else None


# ---------------------------------------------------------------------------------------------- comparing images ---
EIGHT_BIT = {"1", "L", "LA", "P", "PA", "RGB", "RGBA", "RGBX", "CMYK", "YCbCr", "LAB", "HSV"}


def _open(path: Path | None):
    """The image at ``path`` fully loaded, or None when there is none or it cannot be read (empty, corrupt, SVG)."""
    from PIL import Image
    if path is None or not Path(path).exists():
        return None
    try:
        with Image.open(path) as im:
            im.load()
            return im.copy()
    except Exception:                                   # noqa: BLE001 - PIL raises several kinds
        return None


def compare(before: Path | None, after: Path) -> dict:
    """Pixels that differ between two images: count, bounding box [x0, y0, x1, y1] (exclusive), sizes.  ``before``
    None, missing or unreadable gives ``before: None`` (treated as a new file)."""
    from PIL import ImageChops
    new = _open(after)
    if new is None:
        raise FigError(f"cannot read the drawn image {after}")
    out = {"size": [new.width, new.height], "pixels": new.width * new.height}
    old = _open(before)
    if old is None:
        return dict(out, before=None)
    out["size_before"] = [old.width, old.height]
    if old.size != new.size:
        return dict(out, changed=None, bbox=None)
    if old.mode not in EIGHT_BIT or new.mode not in EIGHT_BIT:      # 16-bit or float: converting would clip values
        changed, xs, ys = 0, [], []
        flat = lambda im: getattr(im, "get_flattened_data", im.getdata)()      # noqa: E731 - getdata goes in Pillow 14
        for k, (p, q) in enumerate(zip(flat(old), flat(new))):
            if p != q:
                changed += 1
                xs.append(k % new.width)
                ys.append(k // new.width)
        return dict(out, changed=changed, bbox=[min(xs), min(ys), max(xs) + 1, max(ys) + 1] if changed else None)
    bands = ImageChops.difference(old.convert("RGBA"), new.convert("RGBA")).split()
    any_band = bands[0]
    for band in bands[1:]:
        any_band = ImageChops.lighter(any_band, band)
    mask = any_band.point(lambda v: 255 if v else 0)
    bbox = mask.getbbox()
    return dict(out, changed=mask.histogram()[255], bbox=list(bbox) if bbox else None)


def _rgb(im):
    """For the before|after sheet: 8-bit as is, a 16-bit or float image stretched to its own range."""
    if im.mode in EIGHT_BIT:
        return im.convert("RGB")
    im = im.convert("I") if im.mode.startswith("I;16") else im
    lo, hi = im.getextrema()
    scale = 255 / (hi - lo) if hi > lo else 1.0
    return im.point(lambda v: v * scale + (-lo * scale)).convert("L").convert("RGB")


def before_after(before: Path | None, after: Path, bbox: list | None, out: Path, pad: int = 24, max_w: int = 2000) -> Path:
    """The changed region of both images side by side (old left, new right), downscaled to at most ``max_w`` wide."""
    from PIL import Image
    new = _rgb(_open(after))
    old = _open(before)
    old = _rgb(old) if old is not None else None
    if bbox and old is not None and old.size == new.size:
        x0, y0, x1, y1 = bbox
        box = (max(0, x0 - pad), max(0, y0 - pad), min(new.width, x1 + pad), min(new.height, y1 + pad))
        old, new = old.crop(box), new.crop(box)
    panels = [im for im in (old, new) if im is not None]
    gap = 16
    height = max(im.height for im in panels)
    sheet = Image.new("RGB", (sum(im.width for im in panels) + gap * (len(panels) - 1), height), (150, 150, 150))
    x = 0
    for im in panels:
        sheet.paste(im, (x, 0))
        x += im.width + gap
    if sheet.width > max_w:
        sheet = sheet.resize((max_w, max(1, round(sheet.height * max_w / sheet.width))), Image.LANCZOS)
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
    return out


# ------------------------------------------------------------------------------------------ swapping and history ---
def _sha1(path: Path) -> str:
    return hashlib.sha1(Path(path).read_bytes()).hexdigest()


def history_dir(deck_dir: Path, el: dict) -> Path:
    """``.liv/figs/<stem>-<6 hex of the src>/``: one folder per figure file (``a/x.png`` and ``x.jpg`` differ)."""
    src = str(el["src"])
    return deck_dir / ".liv" / HISTORY / f"{Path(src).stem}-{hashlib.sha1(src.encode()).hexdigest()[:6]}"


def _records(folder: Path) -> list[Path]:
    return sorted(folder.glob("[0-9][0-9][0-9].json")) if folder.is_dir() else []


def replace_entry(tmp: Path, dest: Path) -> None:
    """Rename ``tmp`` over the directory entry ``dest`` (a link included, never its target); copies first when the two
    are on different volumes, so the final step is still one rename in dest's folder."""
    try:
        os.replace(tmp, dest)
    except OSError as error:
        if error.errno != errno.EXDEV:                  # another volume
            raise
        near = dest.with_name(f".{dest.name}.{os.getpid()}-{threading.get_ident()}.liv-tmp")
        shutil.copy2(tmp, near)
        os.replace(near, dest)
        Path(tmp).unlink(missing_ok=True)


def swap_in(deck: Deck, el: dict, new_file: Path, record: dict, roots: list[Path]) -> dict:
    """Keep what ``el``'s src is now (a link, or the file's bytes) as the next history entry, then rename the new file
    over it.  Returns the history record."""
    dest = deck.dir / str(el["src"])
    guard(deck.dir, roots, dest)
    folder = history_dir(deck.dir, el)
    folder.mkdir(parents=True, exist_ok=True)
    n = int(_records(folder)[-1].stem) + 1 if _records(folder) else 1
    keep = dest.exists() and not dest.is_symlink()
    record = dict(record, n=n, at=dt.datetime.now().astimezone().isoformat(timespec="seconds"), src=str(el["src"]),
                  link=os.readlink(dest) if dest.is_symlink() else None, existed=dest.exists() or dest.is_symlink(),
                  saved=f"{n:03d}{dest.suffix}" if keep else None, after_sha1=_sha1(new_file))
    entry = folder / f"{n:03d}.json"
    try:
        if keep:
            shutil.copy2(dest, folder / record["saved"])
        entry.write_text(json.dumps(record, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        replace_entry(new_file, dest)
    except OSError as error:                            # nothing replaced: no history entry either
        entry.unlink(missing_ok=True)
        if keep:
            (folder / record["saved"]).unlink(missing_ok=True)
        raise FigError(f"could not replace {el['src']}: {error}") from None
    return record


def undo(deck: Deck, el: dict, roots: list[Path], force: bool = False) -> dict:
    """Put back what the last redraw of ``el`` replaced (the link or the old file); returns that history record."""
    folder = history_dir(deck.dir, el)
    records = _records(folder)
    if not records:
        raise FigError(f"nothing to undo for {el['src']}: no redraw recorded in {os.path.relpath(folder, deck.dir)}")
    rec_path = records[-1]
    record = json.loads(rec_path.read_text(encoding="utf-8"))
    if record.get("src") != str(el["src"]):
        raise FigError(f"history entry {os.path.relpath(rec_path, deck.dir)} is for {record.get('src')}, not {el['src']}")
    dest = deck.dir / str(el["src"])
    guard(deck.dir, roots, dest)
    if not force and (dest.is_symlink() or not dest.exists() or _sha1(dest) != record.get("after_sha1")):
        raise FigError(f"{el['src']} changed since the redraw of {record.get('at')}, so undo would overwrite that change "
                       f"(--force to undo anyway)")
    saved = folder / record["saved"] if record.get("saved") else rec_path.with_suffix(".none")
    if record.get("link"):
        tmp = dest.with_name(f".{dest.name}.liv-link")
        tmp.unlink(missing_ok=True)
        os.symlink(record["link"], tmp)
        os.replace(tmp, dest)
    elif saved.exists():
        tmp = deck.dir / ".liv" / HISTORY / f".{dest.name}.restore"
        shutil.copy2(saved, tmp)
        replace_entry(tmp, dest)
    elif not record.get("existed"):
        dest.unlink()
    else:
        raise FigError(f"history entry {rec_path.name} has neither a link nor a saved file; nothing restored")
    saved.unlink(missing_ok=True)
    rec_path.unlink()
    return record


def previous_file(deck: Deck, el: dict) -> Path | None:
    """The file the last redraw of ``el`` replaced (its saved copy, or the old link's target), for a before/after view."""
    records = _records(history_dir(deck.dir, el))
    if not records:
        return None
    record = json.loads(records[-1].read_text(encoding="utf-8"))
    if record.get("saved"):
        path = records[-1].parent / record["saved"]
    elif record.get("link"):
        path = (deck.dir / str(el["src"])).parent / record["link"]
    else:
        return None
    return path if path.is_file() else None


def history_count(deck: Deck, el: dict) -> int:
    return len(_records(history_dir(deck.dir, el)))


# ---------------------------------------------------------------------------------------- redraw (CLI and editor) ---
def journal(deck_dir: Path, items: list[dict], summaries: list[str], via: str) -> None:
    state_dir = Path(deck_dir) / ".liv"
    state_dir.mkdir(exist_ok=True)
    with (state_dir / "journal.jsonl").open("a", encoding="utf-8") as fh:
        for item, summary in zip(items, summaries):
            fh.write(json.dumps({"t": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "op": item,
                                 "summary": summary, "via": via}, ensure_ascii=False) + "\n")


def _code_back(prov: dict, deck_dir: Path, name: str, code: dict) -> dict:
    """Undo one provider ``set``: the keys it wrote back to what they were (``before``), the new ones removed."""
    before = dict(code.get("before") or {})
    added = [k for k in code.get("set") or {} if k not in before]
    return call(prov, deck_dir, "set", name, *(["--set", json.dumps(before)] if before else []),
                *(["--unset", json.dumps(added)] if added else []))


def _replace_asset_key_in_doc(doc, old_key: str, new_key: str) -> None:
    if not isinstance(doc, dict) or not old_key or old_key == new_key:
        return
    theme = doc.get("theme")
    if isinstance(theme, dict):
        for cf in theme.get("font_faces") or []:
            if isinstance(cf, dict) and cf.get("src") == old_key:
                cf["src"] = new_key
    for slide in doc.get("slides") or []:
        if not isinstance(slide, dict):
            continue
        if slide.get("hero") == old_key:
            slide["hero"] = new_key
        bg = slide.get("background")
        if isinstance(bg, dict) and bg.get("image") == old_key:
            bg["image"] = new_key
        if slide.get("figure") == old_key:
            slide["figure"] = new_key
        elif isinstance(slide.get("figure"), dict) and slide["figure"].get("src") == old_key:
            slide["figure"]["src"] = new_key
        for k, fig in enumerate(slide.get("figures") or []):
            if fig == old_key:
                slide["figures"][k] = new_key
            elif isinstance(fig, dict) and fig.get("src") == old_key:
                fig["src"] = new_key
        for ex in slide.get("extras") or []:
            if not isinstance(ex, dict):
                continue
            if ex.get("src") == old_key:
                ex["src"] = new_key
            if ex.get("poster") == old_key:
                ex["poster"] = new_key


def _candidate_asset_srcs(deck: Deck) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []

    def add(val) -> None:
        if not isinstance(val, str):
            return
        s = val.strip()
        if not s or s.startswith(("sha256:", "data:")):
            return
        if s not in seen:
            seen.add(s)
            out.append(s)

    for k in (deck.asset_index or {}):
        add(k)
    plain = deck.plain()
    theme = plain.get("theme")
    if isinstance(theme, dict):
        for cf in theme.get("font_faces") or []:
            if isinstance(cf, dict):
                add(cf.get("src"))
    for slide in plain.get("slides") or []:
        if not isinstance(slide, dict):
            continue
        add(slide.get("hero"))
        bg = slide.get("background")
        if isinstance(bg, dict):
            add(bg.get("image"))
        fig = slide.get("figure")
        if isinstance(fig, str):
            add(fig)
        elif isinstance(fig, dict):
            add(fig.get("src"))
        for f in slide.get("figures") or []:
            if isinstance(f, str):
                add(f)
            elif isinstance(f, dict):
                add(f.get("src"))
        for ex in slide.get("extras") or []:
            if isinstance(ex, dict):
                add(ex.get("src"))
                add(ex.get("poster"))
    return out


def refresh_html_assets(deck: Deck, srcs: list[str] | None = None, *, base_dir: Path | None = None) -> list[str]:
    """Reload updated asset bytes from ``base_dir`` (default: ``deck.sidecar or deck.dir``) into ``deck.assets``
    and ``deck.asset_index``. Returns the list of relative ``src`` paths whose bytes changed or were added."""
    from . import bundle
    root = Path(base_dir).resolve() if base_dir is not None else (deck.sidecar or deck.dir).resolve()
    if not root.is_dir():
        return []
    if srcs is None:
        candidates = _candidate_asset_srcs(deck)
    else:
        candidates = [str(s) for s in srcs if isinstance(s, str) and s.strip() and not str(s).startswith(("sha256:", "data:"))]
    updated: list[str] = []
    for rel in candidates:
        file_path = Path(os.path.abspath(root / rel))
        if root not in file_path.parents or not file_path.is_file():
            continue
        raw = file_path.read_bytes()
        mime = bundle._guess_mime(file_path, raw)
        new_key = "sha256:" + hashlib.sha256(raw).hexdigest()
        old_key = deck.asset_index.get(rel)
        if old_key != new_key or new_key not in deck.assets:
            deck.add_asset_bytes(raw, mime, name=rel)
            if old_key and old_key != new_key:
                _replace_asset_key_in_doc(deck.doc, old_key, new_key)
            updated.append(rel)
    return updated


def _sync_html_recipe(deck: Deck, slide_id: str, figure_id: str, recipe) -> None:
    from . import ops
    try:
        ops.apply_all(deck, [{"op": "set_recipe", "at": f"{slide_id}/{figure_id}", "recipe": recipe}])
    except ops.OpError:
        pass


def redraw(deck_dir: Path, key: str, figure: str | None = None, *, settings_given: dict | None = None,
           unset: list[str] | tuple = (), reset: bool = False, dry: bool = False, control: bool = True,
           sheet: bool = True, via: str = "cli") -> dict:
    """Redraw one figure through the deck's provider with settings changed, swap it in and keep the settings: in the
    figure's ``recipe.set`` (deck.yaml), or, with ``figure_provider.settings: code``, in the drawing code itself (the
    provider's ``set``).  Returns the report (docs/CONTRACT.md §8)."""
    from . import export as export_mod, htmldoc, ops, trust
    target_path = htmldoc.resolve_source_target(Path(deck_dir))
    if target_path.suffix.lower() in (".html", ".htm"):
        html_deck = Deck.load(target_path)
        if html_deck.sidecar is None or not html_deck.sidecar.is_dir():
            raise FigError(f"{html_deck.path.name} has no linked sidecar deck folder, so figures cannot be redrawn")
        report = redraw(html_deck.sidecar, key, figure, settings_given=settings_given, unset=unset, reset=reset,
                        dry=dry, control=control, sheet=sheet, via=via)
        if not dry:
            html_deck = Deck.load(target_path)
            refresh_html_assets(html_deck, [report["src"]], base_dir=html_deck.sidecar)
            if report.get("kept_in") == "recipe":
                _sync_html_recipe(html_deck, report["slide"], report["figure"], report.get("recipe"))
            html_deck.findings = html_deck.check()
            htmldoc.save_html(html_deck, html_deck.path)
            trust.allow_file(html_deck.path, html_deck)
        return report
    deck = Deck.load(target_path)
    slide = find_slide(deck.resolved(), key)
    el = pick_figure(slide, key, figure)
    roots = protected_roots(deck)
    prov = provider_for(deck, el)
    if prov is None:
        raise FigError("this figure is not in the figure cache (liv add) and the deck has no `figure_provider` in "
                       "deck.yaml, so liv cannot redraw it (docs/CONTRACT.md §8 in the liv repo)")
    if prov.get("builtin"):                             # a handed-over figure that waits: refused before any setting
        from . import cache                             # is written (cache.draw refuses too: it is where code is run)
        try:
            cache.require_word(cache.folder_of(deck.dir, el.get("src")))
        except cache.CacheError as error:
            raise FigError(str(error)) from None
    name = provider_name(el)
    in_code = prov["settings"] == "code"
    recipe_seen = el.get("recipe") or None              # as it is in deck.yaml: the op's expect, what undo restores
    recipe_before = recipe_seen if isinstance(recipe_seen, dict) else ({"note": recipe_seen} if recipe_seen else None)
    recipe_set = recipe_settings(el)
    delta = dict(settings_given or {})
    if in_code:
        if reset or unset:
            raise FigError("this deck keeps settings in the code (figure_provider.settings: code): set a value back with "
                           "--set KEY=VALUE, or --undo the redraw")
        set_before, settings = recipe_set, {**recipe_set, **delta}
    else:
        set_before = recipe_set
        settings = {} if reset else dict(set_before)
        for k in unset:
            settings.pop(k, None)
        settings.update(delta)
    address = f"{slide['id']}/{el['id']}"
    if not in_code and settings != set_before and not dry and ops.Target(deck, address).figure() is None:
        raise FigError(f"figure {el['id']} comes from the slide {slide['id']} extends ({slide.get('extends')}); "
                       f"redraw it there, so its recipe can be kept")
    src = deck.dir / str(el["src"])
    work = history_dir(deck.dir, el)
    work.mkdir(parents=True, exist_ok=True)
    box = box_inches(el)

    def draw(values: dict, tag: str) -> Path:
        out = work / f".{tag}-{os.getpid()}-{threading.get_ident()}{src.suffix}"
        call(prov, deck.dir, "draw", name, str(out.resolve()), *(["--set", json.dumps(values)] if values else []),
             *(["--box", *map(str, box)] if box else []), env={"LIV_PAPER": str((deck.theme.get("colors") or {}).get("paper", "#ffffff"))})
        if not out.exists():
            raise FigError(f"the provider reported success but wrote no file at {out}")
        return out

    temps: list[Path] = []
    # without a control draw (the editor), the code is written while the figure draws: the draw applies the same
    # settings itself, so it does not matter which version of the code it reads; a failed draw takes the code back
    early: dict = {}
    writer, swapped = None, False
    if in_code and delta and not dry and not control:
        def write_code():
            try:
                early["code"] = call(prov, deck.dir, "set", name, "--set", json.dumps(delta))
            except FigError as error:
                early["error"] = error
        writer = threading.Thread(target=write_code, daemon=True)
        writer.start()
    try:
        started = time.time()
        drawn = draw(settings, "draw")
        temps.append(drawn)
        seconds = round(time.time() - started, 1)
        current = src if src.exists() else None
        diff = compare(current, drawn)
        # a control drawn here with the old settings separates what the settings changed from what this python, these
        # fonts or edited code change anyway (a figure drawn on another machine differs in its text antialiasing)
        ctrl = draw(set_before, "control") if settings != set_before and control else None
        if ctrl:
            temps.append(ctrl)
        effect = compare(ctrl, drawn) if ctrl else None
        drift = compare(current, ctrl) if ctrl and current else None
        shown = (ctrl, effect) if ctrl else (current, diff)
        made = before_after(shown[0], drawn, shown[1].get("bbox"), work / "diff.png") if sheet else None
        report = {"slide": slide["id"], "page": slide["number"], "figure": el["id"], "src": el["src"], "name": name,
                  "seconds": seconds, "set": delta if in_code else settings, "set_before": set_before, "diff": diff,
                  "effect": effect, "drift": drift, "before_after": str(made) if made else None, "kept_in": prov["settings"]}
        if dry:
            kept = work / f"dry{src.suffix}"
            os.replace(drawn, kept)
            report.update(dry=True, drawn=str(kept))
            return report
        code = None
        recipe = dict(recipe_before or {})
        if in_code:
            if writer is not None:
                writer.join()
                if early.get("error"):
                    raise early["error"]
                code = early["code"]
            elif delta:
                code = call(prov, deck.dir, "set", name, "--set", json.dumps(delta))
            if code:
                report["code"] = {k: code.get(k) for k in ("file", "line", "code", "before")}
            left = {k: v for k, v in recipe_set.items() if k not in delta}       # the code holds those keys now
            if left != recipe_set:
                recipe["set"] = left
        elif settings:
            recipe["set"] = settings
        else:
            recipe.pop("set", None)
        if not recipe.get("set", True):
            recipe.pop("set")
        changes = []
        if (recipe or None) != (recipe_before or None):
            changes = [{"op": "set_recipe", "at": address, "recipe": recipe or None, "expect": recipe_seen}]
        try:
            # deck.yaml as it is now, not as it was before the draw: an edit made meanwhile (the editor, an op, a hand
            # edit) is kept, and a recipe changed meanwhile makes `expect` refuse before the file moves
            deck = Deck.load(deck.dir) if changes else deck
            summaries = ops.apply_all(deck, changes)
            record = swap_in(deck, el, drawn, {"set": settings, "recipe_before": recipe_seen, "seconds": seconds,
                                               "changed": diff.get("changed"), "via": via,
                                               "code": {"set": delta, "before": code.get("before") or {},
                                                        "file": code.get("file")} if code else None}, roots)
        except Exception:
            if code:
                _code_back(prov, deck.dir, name, code)
                writer = None                                # taken back already
            raise
        swapped = True
        if changes:
            try:
                deck, summaries = ops.commit(deck, changes, summaries)    # an edit meanwhile: the recipe goes onto it
            except Exception:
                undo_redraw(deck.dir, slide["id"], el["id"], force=True, via=via)   # file and code go back too
                raise
            journal(deck.dir, changes, summaries, via)
        if code:
            journal(deck.dir, [{"op": "fig_set", "at": address, "set": delta, "file": code.get("file")}],
                    [f"p{slide['number'] or '-'} {el['id']}: {', '.join(f'{k}={json.dumps(v)}' for k, v in delta.items())} "
                     f"written into {Path(str(code.get('file'))).name}"], via)
        report.update(replaced={"link": record["link"], "kept": record["n"]}, recipe=recipe or None)
        export_mod.sync_folder_html_safe(deck.dir, reload=True)
        return report
    except BaseException:
        if writer is not None and not swapped:          # the draw (or what follows it) failed: the code goes back
            writer.join()
            if early.get("code"):
                _code_back(prov, deck.dir, name, early["code"])
        raise
    finally:
        for tmp in temps:
            tmp.unlink(missing_ok=True)


def undo_redraw(deck_dir: Path, key: str, figure: str | None = None, force: bool = False, via: str = "cli") -> dict:
    """Put back what the last redraw replaced: the file (or link), the recipe, and the settings it wrote into the code."""
    from . import export as export_mod, htmldoc, ops, trust
    target_path = htmldoc.resolve_source_target(Path(deck_dir))
    if target_path.suffix.lower() in (".html", ".htm"):
        html_deck = Deck.load(target_path)
        if html_deck.sidecar is None or not html_deck.sidecar.is_dir():
            raise FigError(f"{html_deck.path.name} has no linked sidecar deck folder, so redraws cannot be undone")
        out = undo_redraw(html_deck.sidecar, key, figure, force=force, via=via)
        html_deck = Deck.load(target_path)
        src = (out.get("restored") or {}).get("src")
        if src:
            refresh_html_assets(html_deck, [src], base_dir=html_deck.sidecar)
        _sync_html_recipe(html_deck, out["slide"], out["figure"], out.get("recipe"))
        html_deck.findings = html_deck.check()
        htmldoc.save_html(html_deck, html_deck.path)
        trust.allow_file(html_deck.path, html_deck)
        return out
    deck = Deck.load(target_path)
    slide = find_slide(deck.resolved(), key)
    el = pick_figure(slide, key, figure)
    roots = protected_roots(deck)
    current = el.get("recipe") or None
    records = _records(history_dir(deck.dir, el))
    last = json.loads(records[-1].read_text(encoding="utf-8")) if records else {}
    restore = last.get("recipe_before")
    changes = []
    if records and (restore or None) != (current or None):
        changes = [{"op": "set_recipe", "at": f"{slide['id']}/{el['id']}", "recipe": restore or None, "expect": current}]
    summaries = ops.apply_all(deck, changes)
    record = undo(deck, el, roots, force=force)
    out = {"restored": record, "recipe": restore, "slide": slide["id"], "page": slide["number"], "figure": el["id"]}
    if changes:
        try:
            deck, summaries = ops.commit(deck, changes, summaries)
        except Exception as error:                      # noqa: BLE001 - DeckError, OpError or OSError
            raise FigError(f"{el['src']} is restored, but deck.yaml could not be written, so its recipe is still "
                           f"{json.dumps(current)}: {error}") from None
        journal(deck.dir, changes, summaries, via)
    if record.get("code"):
        prov = provider_for(deck, el)
        try:
            out["code"] = _code_back(prov, deck.dir, provider_name(el), record["code"])
        except FigError as error:
            raise FigError(f"{el['src']} is restored, but its settings could not be put back into the code "
                           f"({json.dumps(record['code'].get('before'))}): {error}") from None
        journal(deck.dir, [{"op": "fig_undo", "at": f"{slide['id']}/{el['id']}", "set": record["code"].get("before")}],
                [f"p{slide['number'] or '-'} {el['id']}: undo, settings back in {Path(str(record['code'].get('file'))).name}"], via)
    export_mod.sync_folder_html_safe(deck.dir, reload=True)
    return out
