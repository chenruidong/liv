"""Figures for agents: find one by page, never write into a protected folder, redraw it through the deck's provider.

    livedeck show . 8                         # page 8: its figures, their files and links, the code that draws them
    livedeck fig . 8 --set tick_w_scale=2     # redraw page 8's figure with one setting changed, swap it in, report
    livedeck fig . 8 --edit                   # copy the drawing code into the deck's overlay, to add a setting
    livedeck fig . 8 --undo                   # put back the file (or link) the last redraw replaced

``deck.yaml`` may declare, at the top level:

    protect: [../live]                        # folders livedeck never writes into, through a link or otherwise
    figure_provider: {python: ~/env/bin/python, script: figure_provider.py}

A provider is a script the deck owns, run with its own python (livedeck never imports it), that answers ``list``,
``info NAME``, ``draw NAME OUT [--set JSON] [--box W H]`` and ``edit NAME [FILE]`` with one JSON line on stdout
(docs/CONTRACT.md §8).  ``NAME`` is the figure's file name, or ``recipe.name`` when the figure sets one.  A redraw is
drawn into ``.livedeck/figs/``, compared with the current file pixel by pixel, then renamed over the figure's
directory entry: a link is replaced, its target is never written.  The settings it was drawn with are kept in the
figure's ``recipe.set``.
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
from pathlib import Path

from .model import Deck

HISTORY = "figs"                      # .livedeck/figs/<stem>-<hash>/: the files each redraw replaced (history_dir)


class FigError(Exception):
    pass


# --------------------------------------------------------------------------------------------- finding a figure ---
def figures_of(slide: dict) -> list[dict]:
    return [el for el in slide["elements"] if el.get("role") == "figure"]


def _names(el: dict) -> set[str]:
    src = Path(str(el.get("src") or ""))
    return {str(el["id"]), src.name, src.stem, str(el.get("src") or "")}


def find_slide(resolved: dict, key: str) -> dict:
    """A slide by id, by page number (``8`` or ``p8``), or by one of its figures (id, file name, stem or src)."""
    slides = resolved["slides"]
    k = str(key).strip()
    for s in slides:
        if s["id"] == k:
            return s
    m = re.fullmatch(r"[pP]?(\d+)", k)
    if m:
        for s in slides:
            if s["number"] == int(m.group(1)):
                return s
    hits = [s for s in slides if any(k in _names(el) for el in figures_of(s))]
    if hits:
        return hits[0]
    pages = max((s["number"] or 0 for s in slides), default=0)
    raise FigError(f"no slide, page or figure {k!r} (pages 1-{pages}; slides: {', '.join(s['id'] for s in slides)})")


def pick_figure(slide: dict, key: str, figure: str | None = None) -> dict:
    """The figure of ``slide`` that ``figure`` (or ``key``, when it named one) names; the only one when there is one."""
    figs = figures_of(slide)
    for wanted in ((figure,) if figure else (key,)):
        hit = [el for el in figs if str(wanted) in _names(el)]
        if hit:
            return hit[0]
    if figure:
        raise FigError(f"slide {slide['id']} has no figure {figure!r}; its figures: {', '.join(el['id'] for el in figs) or 'none'}")
    if len(figs) == 1:
        return figs[0]
    if not figs:
        raise FigError(f"slide {slide['id']} (page {slide['number']}) has no figure")
    raise FigError(f"slide {slide['id']} has {len(figs)} figures; pick one with --figure: {', '.join(el['id'] for el in figs)}")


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
    return {"python": os.path.expanduser(str(cfg.get("python") or sys.executable)), "script": script,
            "timeout": float(cfg.get("timeout") or 600)}


def call(prov: dict, deck_dir: Path, *args: str):
    """Run one provider command; returns the JSON value on the last line of its stdout."""
    command = [prov["python"], str(prov["script"]), *args]
    deck_dir = Path(deck_dir).resolve()                 # paths in ``args`` must be absolute: the provider's cwd moves
    try:
        run = subprocess.run(command, cwd=deck_dir, capture_output=True, text=True, timeout=prov["timeout"],
                             env={**os.environ, "LIVEDECK_DECK": str(deck_dir), "PYTHONDONTWRITEBYTECODE": "1"})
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
    """``.livedeck/figs/<stem>-<6 hex of the src>/``: one folder per figure file (``a/x.png`` and ``x.jpg`` differ)."""
    src = str(el["src"])
    return deck_dir / ".livedeck" / HISTORY / f"{Path(src).stem}-{hashlib.sha1(src.encode()).hexdigest()[:6]}"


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
        near = dest.with_name(f".{dest.name}.livedeck-tmp")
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
        tmp = dest.with_name(f".{dest.name}.livedeck-link")
        tmp.unlink(missing_ok=True)
        os.symlink(record["link"], tmp)
        os.replace(tmp, dest)
    elif saved.exists():
        tmp = deck.dir / ".livedeck" / HISTORY / f".{dest.name}.restore"
        shutil.copy2(saved, tmp)
        replace_entry(tmp, dest)
    elif not record.get("existed"):
        dest.unlink()
    else:
        raise FigError(f"history entry {rec_path.name} has neither a link nor a saved file; nothing restored")
    saved.unlink(missing_ok=True)
    rec_path.unlink()
    return record
