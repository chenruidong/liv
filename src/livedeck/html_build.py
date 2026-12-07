"""Write what ``html_read.read`` found as a deck folder: the builder half of ``livedeck import FILE.html``.

No browser here: the reader's scenes (items at boxes in pt, per press) become, as the faithful .pptx import writes
them (DESIGN 25), slides that are all ``free`` with every element where and as large as it was:

* a text becomes a ``text`` extra (a box with a fill and an outline is that one element: ``fill``, ``stroke``, ``radius``,
  ``shadow``, ``inset``), a box without text a ``rect``, a CSS arrow head a ``path``;
* a screenshot or a picture of a canvas becomes a figure in the figure cache (the code part empty, as the .pptx import
  leaves it), a small picture, a repeated one, and inline SVG art an image extra (a file under ``figures/``);
* a press that revealed or hid something becomes a step: an element carries ``step`` from the press that showed it and
  ``until`` from the one that hid it, and one that changed it carries two entries;
* the slide's heading becomes ``title`` (its box and look pinned where they differ from the theme's), the slide number the
  theme's page number, a box that covers the page the slide's ``background``.

Typefaces are the vendored ones (the page's sans stack as Liberation Sans, a serif as Liberation Serif, a monospace stack as
Liberation Mono: the style's ``family`` is ``sans``, ``serif`` or ``mono``), and the report names the stand-ins.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import shutil
import tempfile
from collections import Counter
from pathlib import Path

from ruamel.yaml.comments import CommentedMap, CommentedSeq

from . import cache, yamlio
from . import pptx as P
from .html_read import HtmlDeck

PAGE = (960.0, 540.0)
DEFAULT_FLOOR = 18.0
FULL_PAGE = 0.97
"""A box that covers this much of the page and sits under everything is the slide's background."""
LOOK_KEYS = ("fill", "stroke", "width", "dash", "radius", "shadow")


def _round(v: float) -> float | int:
    return P._r(v)


def _flow(values) -> CommentedSeq:
    return P._flow([_round(v) for v in values])


def _mode(values):
    values = [json.dumps(v, sort_keys=True) for v in values if v is not None]
    return json.loads(Counter(values).most_common(1)[0][0]) if values else None


# ------------------------------------------------------------------------------------------- merging presses ---
def _bare(item: dict) -> str:
    return json.dumps({k: v for k, v in item.items() if k not in ("path",)}, sort_keys=True)


def merge(states: list[dict]) -> list[dict]:
    """The slide's elements with the press that shows each (``step``, 1-based) and the one that hides it (``until``): an item
    that is the same in consecutive scenes is one entry; one that changed is two.  In document order."""
    n = len(states)
    rows: dict[str, list] = {}
    for si, scene in enumerate(states):
        for item in scene["items"]:
            rows.setdefault(item["key"], [None] * n)[si] = item
    entries = []
    for key, row in rows.items():
        i = 0
        while i < n:
            if row[i] is None:
                i += 1
                continue
            j = i
            while j + 1 < n and row[j + 1] is not None and _bare(row[j + 1]) == _bare(row[i]):
                j += 1
            entries.append({"item": row[i], "step": i + 1, "until": j + 2 if j < n - 1 else None})
            i = j + 1
    entries.sort(key=lambda e: (e["item"]["path"], e["step"]))
    return entries


# --------------------------------------------------------------------------------------------------- build ---
class _Slide:
    """What one slide needs while it is written: fresh ids, the pictures it holds."""

    def __init__(self, ids_taken: set):
        self.used = set(ids_taken)
        self.counters: dict = {}

    def fresh(self, base: str) -> str:
        self.counters[base] = self.counters.get(base, 0) + 1
        out = f"{base}{self.counters[base]}"
        while out in self.used:
            self.counters[base] += 1
            out = f"{base}{self.counters[base]}"
        self.used.add(out)
        return out


class Builder:
    def __init__(self, h: HtmlDeck, out_dir: Path):
        self.h = h
        self.out = Path(out_dir)
        self.messages: list = []
        self.counts: Counter = Counter()
        self.dropped: Counter = Counter()
        self.figures: dict = {}                 # sha -> cache record
        self.plain: dict = {}                   # sha -> figures/<name>
        self.substituted: dict = {}
        self.tmp: Path | None = None
        self.min_size: float | None = None
        self.number: dict = {}
        self.numbered = False

    def say(self, sid, text: str) -> None:
        self.messages.append([sid, text])

    # ------------------------------------------------------------------------------------------ files ---
    def _tmp(self, name: str, data: bytes) -> Path:
        if self.tmp is None:
            self.tmp = Path(tempfile.mkdtemp(prefix="livedeck-import-"))
        path = self.tmp / name
        path.write_bytes(data)
        return path

    def figure(self, sha: str, item: dict, sid: str, ids: P._Ids, slide_n: int) -> dict:
        if sha in self.figures:
            return self.figures[sha]
        suffix, data = self.h.files[sha]
        stem = P.slug(item.get("alt") or "", words=6) or ("canvas" if item["kind"] == "raster" else "picture")
        fid = ids.make(stem, "picture")
        path = self._tmp(f"{fid}{suffix}", data)
        source = CommentedMap()
        source["presentation"] = P._home(self.h.path)
        source["slide"] = slide_n
        source["element"] = item["element"] if item["kind"] == "raster" else "img"
        source["sha256"] = sha
        source["bytes"] = len(data)
        source.update(cache.image_info(path))
        if item.get("alt"):
            source["alt"] = item["alt"]
        record = cache.add_image(self.out, path, fid, source)
        if record["id"] != fid:
            ids.taken.add(record["id"])
        self.figures[sha] = record
        self.counts["figures"] += 1
        return record

    def plain_file(self, sha: str, item: dict) -> str:
        if sha in self.plain:
            return self.plain[sha]
        suffix, data = self.h.files[sha]
        root = self.out / "figures"
        root.mkdir(parents=True, exist_ok=True)
        stem = P.slug(item.get("alt") or item.get("text") or "", words=5) or ("art" if suffix == ".svg" else "picture")
        name, n = f"{stem}{suffix}", 2
        while (root / name).exists():
            name, n = f"{stem}-{n}{suffix}", n + 1
        (root / name).write_bytes(data)
        self.plain[sha] = f"figures/{name}"
        return self.plain[sha]

    # ----------------------------------------------------------------------------------------------- text ---
    def full_style(self, item: dict) -> dict:
        st = item["style"]
        kind = item["font"]["kind"]
        if kind == "mono":
            self.substituted[item["font"]["name"] or "monospace"] = "Liberation Mono"
        out = {"size": _round(st["size"]), "family": kind if kind in ("serif", "mono") else "sans", "weight": st["weight"],
               "italic": bool(st["italic"]), "align": st.get("align") or "left", "color": st["color"].lower(),
               "leading": round(st["leading"], 3)}
        if st.get("tracking"):
            out["tracking"] = st["tracking"]
        return out

    def style_of(self, item: dict, ink: str, base: dict | None = None) -> CommentedMap:
        """A text's style: what differs from ``base`` (a title's role in the theme) or, for an extra, from the theme's `extra` role
        (size and leading always written)."""
        full = self.full_style(item)
        default = base if base is not None else {"family": "sans", "weight": "normal", "italic": False, "align": "left", "color": ink.lower()}
        out = CommentedMap()
        out["size"] = full["size"]
        for key in ("family", "weight", "italic", "align", "color"):
            if full[key] != default.get(key):
                out[key] = full[key]
        out["leading"] = full["leading"]
        if full.get("tracking"):
            out["tracking"] = full["tracking"]
        if item.get("valign"):
            out["valign"] = item["valign"]
        if base is not None:
            for key in ("size", "leading", "tracking"):
                if key in out and key in base and base[key] == out[key]:
                    del out[key]
        out.fa.set_flow_style()
        self.min_size = item["style"]["size"] if self.min_size is None else min(self.min_size, item["style"]["size"])
        if item.get("mixed"):
            self.counts["mixed"] += 1
        return out

    def look(self, item: dict) -> CommentedMap:
        out = CommentedMap()
        look = item.get("look") or {}
        for key in LOOK_KEYS:
            if look.get(key) is None:
                continue
            v = look[key]
            if key == "radius":
                v = _round(v) if not isinstance(v, list) else _flow(v)
            elif key == "shadow":
                v = P._flow([_round(v[0]), _round(v[1]), _round(v[2]), v[3]])
            elif key == "width":
                v = _round(v)
            out[key] = v
        return out

    def text_extra(self, item: dict, slide: _Slide, ink: str) -> CommentedMap:
        e = CommentedMap()
        e["id"] = slide.fresh("text")
        e["type"] = "text"
        e["text"] = P._scalar(item["text"])
        e["box"] = _flow(item["box"])
        if item.get("shape"):
            for k, v in self.look(item).items():
                e[k] = v
            if item.get("inset"):
                e["inset"] = _flow(item["inset"])
        if item.get("rotate"):
            e["rotate"] = _round(item["rotate"])
        st = self.style_of(item, ink)
        box_w = item["box"][2] - (item["inset"][0] + item["inset"][2] if item.get("inset") else 0)
        if not item.get("soft") and item["textWidth"] >= 0.8 * box_w:
            st["nowrap"] = True                  # lines that are all the text's own, filling the box, must not wrap in another typeface
        e["style"] = st
        return e

    def rect_extra(self, item: dict, slide: _Slide) -> CommentedMap:
        e = CommentedMap()
        e["id"] = slide.fresh("rect")
        e["type"] = "rect"
        e["box"] = _flow(item["box"])
        for k, v in self.look(item).items():
            e[k] = v
        if item.get("rotate"):
            e["rotate"] = _round(item["rotate"])
        return e

    def path_extra(self, item: dict, slide: _Slide) -> CommentedMap:
        e = CommentedMap()
        e["id"] = slide.fresh("path")
        e["type"] = "path"
        e["box"] = _flow(item["box"])
        e["d"] = item["d"]
        e["view"] = _flow(item["view"])
        for k, v in self.look(item).items():
            e[k] = v
        return e

    def image_extra(self, item: dict, slide: _Slide) -> CommentedMap:
        e = CommentedMap()
        e["id"] = slide.fresh("pic")
        e["type"] = "image"
        e["src"] = self.plain_file(item["file"], item)
        e["box"] = _flow(item["box"])
        if item.get("crop"):
            e["crop"] = P._flow(item["crop"])
        self.picture_look(e, item)
        self.counts["images" if item["kind"] != "svg" else "art"] += 1
        return e

    def picture_look(self, e, item):
        look = self.look(item)
        for k in ("radius", "shadow"):
            if k in look:
                e[k] = look[k]
        if item.get("rotate"):
            e["rotate"] = _round(item["rotate"])
        if item.get("alpha") is not None and not item.get("raster"):
            e["opacity"] = item["alpha"]


def _overlap(a, c) -> bool:
    return a[0] < c[0] + c[2] and c[0] < a[0] + a[2] and a[1] < c[1] + c[3] and c[1] < a[1] + a[3]


def _covers_page(box) -> bool:
    return box[2] * box[3] >= FULL_PAGE * PAGE[0] * PAGE[1] and box[0] <= 2 and box[1] <= 2


def build(h: HtmlDeck, out_dir: Path) -> tuple[CommentedMap, dict]:
    """The deck document for ``h`` and its files (figure cache folders, pictures, theme.yaml) written under ``out_dir``;
    returns (document, report)."""
    b = Builder(h, out_dir)
    merged = [merge(s.states) for s in h.slides]
    # ---- what the deck shares: its ink (the colour that sets most text), its paper, its title look and box, its page number
    chars: Counter = Counter()
    for entries in merged:
        for e in entries:
            it = e["item"]
            if it["kind"] == "text":
                chars[it["style"]["color"].lower()] += len(it["text"])
    ink = chars.most_common(1)[0][0] if chars else "#111111"
    backgrounds = []
    for s, entries in zip(h.slides, merged):
        backgrounds.append(_background(s, entries)[0])
    paper = _mode([c for c in backgrounds if isinstance(c, str) and not c.startswith("linear") and not c.startswith("radial")]) or "#ffffff"
    titles = [_title(entries) for entries in merged]
    title_base = {}
    title_box = None
    probes = [t for t in titles if t is not None]
    if probes:
        probe = [b.full_style(t["item"]) for t in probes]
        for key in ("size", "leading", "family", "color", "weight", "align", "italic"):
            v = _mode([p.get(key) for p in probe])
            if v is not None:
                title_base[key] = v
        title_box = _mode([[_round(v) for v in t["item"]["box"]] for t in probes])
    doc = CommentedMap()
    doc["livedeck"] = 1
    meta = CommentedMap()
    first_title = next((t["item"]["text"] for t in titles if t), None)
    meta["title"] = (first_title or h.title or h.path.stem).replace("\n", " ")
    meta["imported_from"] = P._home(h.path)
    meta["imported"] = dt.date.today().isoformat()
    doc["meta"] = meta
    ids = P._Ids()
    sids = []
    for s, t in zip(h.slides, titles):
        sids.append(ids.make(P.slug(t["item"]["text"]) if t else "", f"slide{s.index}"))
    fig_ids = P._Ids(ids.taken | P.RESERVED_IDS)
    slides = CommentedSeq()
    try:
        for s, entries, sid, title in zip(h.slides, merged, sids, titles):
            slides.append(_slide(b, s, entries, sid, title, fig_ids, ink, paper, title_base, title_box))
    finally:
        if b.tmp is not None:
            shutil.rmtree(b.tmp, ignore_errors=True)
    doc.insert(2, "theme", "theme.yaml")
    doc["slides"] = slides
    theme = _theme(b, ink, paper, title_base, title_box)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "theme.yaml").write_text(yamlio.dumps(theme), encoding="utf-8")
    steps = sum(max(0, len(s.states) - 1) for s in h.slides)
    counts = dict(b.counts)
    counts.update({"free": len(slides), "steps": steps, "texts": counts.pop("texts", 0)})
    report = {"slides": len(slides), "hidden": 0, "sections": 0, "page": list(PAGE), "scale": merged_scale(h), "counts": counts,
              "dropped": dict(b.dropped), "figures": [r for r in b.figures.values() if r], "messages": b.messages,
              "generator": f"an HTML deck (stage {h.stage['tag']}{'#' + h.stage['id'] if h.stage['id'] else ''})", "faithful": True,
              "substituted": dict(b.substituted), "fonts": [], "preset_as_rect": [],
              "html": {"presses": h.presses, "dead_presses": h.dead_presses, "refused": h.refused, "page_messages": h.messages,
                       "stage": h.stage}}
    return doc, report


def merged_scale(h: HtmlDeck) -> float:
    for s in h.slides:
        for scene in s.states:
            return scene.get("scale", 1.0)
    return 1.0


def _background(slide, entries: list) -> tuple:
    """(the slide's background, the entries that paint it): the topmost box that covers the page and sits under everything
    else, else the stage's own colour."""
    covers = []
    for e in entries:
        it = e["item"]
        if it["kind"] == "rect" and e["step"] == 1 and e["until"] is None and _covers_page(it["box"]) and (it.get("look") or {}).get("fill") \
                and not (it.get("look") or {}).get("stroke") and not it.get("rotate"):
            covers.append(e)
        elif it["kind"] in ("text", "image", "svg", "raster", "path") or (it["kind"] == "rect" and not _covers_page(it["box"])):
            break
    if covers:
        return covers[-1]["item"]["look"]["fill"], covers
    return slide.states[0].get("bg") or "#ffffff", []


def _title(entries: list) -> dict | None:
    """The slide's heading: the first h1-h6 text that is there from the start, in the top half of the page."""
    for e in entries:
        it = e["item"]
        if it["kind"] == "text" and it.get("heading") and e["step"] == 1 and e["until"] is None and it["box"][1] < PAGE[1] / 2 \
                and not it.get("shape"):
            return e
    return None


def _slide(b: Builder, s, entries: list, sid: str, title: dict | None, ids: P._Ids, ink: str, paper: str, title_base: dict,
           title_box) -> CommentedMap:
    doc = CommentedMap()
    doc["id"] = sid
    doc["template"] = "free"
    if title is not None:
        doc["title"] = P._scalar(title["item"]["text"])
    background, covers = _background(s, entries)
    if isinstance(background, str) and background.lower() != paper.lower():
        doc["background"] = background
    skip = {id(e) for e in covers}
    if title is not None:
        skip.add(id(title))
        item = title["item"]
    slide = _Slide(P.RESERVED_IDS | ids.taken)
    figures, boxes, styles, extras = CommentedSeq(), CommentedMap(), CommentedMap(), CommentedSeq()
    if title is not None:
        box = [_round(v) for v in item["box"]]
        if title_box is None or box != title_box:
            boxes["title"] = _flow(item["box"])
        st = b.style_of(item, ink, title_base)
        if st:
            styles["title"] = st
    # a picture used twice on the slide is an image extra; so is a small or thin one, and SVG art
    uses = Counter(e["item"]["file"] for e in entries if e["item"].get("file") and e["item"]["kind"] in ("image", "raster"))
    built: list = []                                   # (extra | None, entry, figure id | None)
    number_items = []
    for e in entries:
        if id(e) in skip:
            continue
        it, kind = e["item"], e["item"]["kind"]
        extra = None
        fid = None
        if kind == "text":
            if _is_page_number(it, s.index):
                number_items.append(it)
                continue
            extra = b.text_extra(it, slide, ink)
            b.counts["texts"] += 1
        elif kind == "rect":
            if not any((it.get("look") or {}).get(k) for k in ("fill", "stroke", "shadow")):
                continue
            extra = b.rect_extra(it, slide)
            b.counts["shapes"] += 1
        elif kind == "path":
            extra = b.path_extra(it, slide)
            b.counts["shapes"] += 1
        elif kind in ("image", "raster"):
            w, hgt = it["box"][2], it["box"][3]
            if min(w, hgt) < P.THIN_PT or max(w, hgt) < P.SMALL_PT or uses[it["file"]] > 1:
                extra = b.image_extra(it, slide)
            else:
                record = b.figure(it["file"], it, sid, ids, s.index)
                fid, n = record["id"], 2
                while fid in slide.used:
                    fid, n = f"{record['id']}-{n}", n + 1
                slide.used.add(fid)
                fig = CommentedMap()
                fig["id"] = fid
                fig["src"] = record["src"]
                if it.get("crop"):
                    fig["crop"] = P._flow(it["crop"])
                _steps(fig, e)
                figures.append(fig)
                boxes[fid] = _flow(it["box"])
                b.picture_look(fig, it)
        elif kind == "svg":
            extra = b.image_extra(it, slide)
        built.append((extra, e, fid))
    fig_boxes = [(pos, e["item"]["box"]) for pos, (x, e, fid) in enumerate(built) if fid]
    for pos, (extra, e, fid) in enumerate(built):
        if extra is None:
            continue
        if any(fp > pos and _overlap(e["item"]["box"], fb) for fp, fb in fig_boxes):
            extra["z"] = -1                          # under a picture that is above it in the page
        _steps(extra, e)
        extras.append(extra)
    for it in number_items:
        b.numbered = True
        if not b.number:
            b.number = {"box": it["box"], "style": it["style"], "font": it["font"]}
    if figures:
        doc["figures"] = figures
    if boxes:
        doc["boxes"] = boxes
    if styles:
        doc["styles"] = styles
    if extras:
        doc["extras"] = extras
    notes = _notes(b, s, sid)
    if notes:
        doc["notes"] = P._scalar(notes)
        b.counts["notes"] += 1
    seen: dict = {}
    for scene in s.states:
        for what, n in (scene.get("dropped") or {}).items():
            seen[what] = max(seen.get(what, 0), n)
    for what, n in seen.items():
        b.dropped[what] += n
    if s.truncated:
        b.say(sid, "more presses than livedeck keeps as steps (60): the later ones are not imported")
    return doc


def _steps(target: CommentedMap, entry: dict) -> None:
    if entry["step"] > 1:
        target["step"] = entry["step"]
    if entry["until"]:
        target["until"] = entry["until"]


def _is_page_number(it: dict, index: int) -> bool:
    return it["text"].strip().isdigit() and int(it["text"].strip()) == index and it["box"][1] > 0.8 * PAGE[1]


def _notes(b: Builder, s, sid: str) -> str:
    lines = []
    for press, changed in s.live:
        said = "; ".join(f"“{t[:60]}”" for t in changed if t and len(t) < 200 and "/" not in t[:2])
        lines.append(f"- Live part: advancing (press {press} on this slide) changed what the slide says{': ' + said if said else ''}. "
                     "The slide shows how it opens; the behaviour behind it is not imported.")
        b.say(sid, "advancing changed text in place (a live demo, not a reveal): the slide shows its opening state; the behaviour is not "
                   "imported (see its notes)")
    rasters = {it["key"] for scene in s.states for it in scene["items"] if it["kind"] == "raster"}
    if rasters:
        lines.append(f"- {len(rasters)} picture(s) of live content (canvas, controls) as they first appear; they are pictures, "
                     "not the live element.")
    if not lines:
        return ""
    return "Imported from an interactive HTML deck.\n" + "\n".join(lines)


def _theme(b: Builder, ink: str, paper: str, title_base: dict, title_box) -> CommentedMap:
    theme = CommentedMap()
    colors = CommentedMap()
    colors["ink"] = ink
    colors["paper"] = paper
    theme["colors"] = colors
    roles = CommentedMap()
    if title_base:
        r = CommentedMap(**{k: v for k, v in title_base.items() if not (k == "color" and v == ink)})
        r.fa.set_flow_style()
        roles["title"] = r
    boxes = CommentedMap()
    if title_box:
        boxes["title"] = P._flow(list(title_box))
    if b.numbered and b.number.get("box"):
        x, y, w, h = b.number["box"]
        st = b.number["style"]
        boxes["number"] = P._flow([_round(x + w - 60), _round(y), 60, _round(h)])
        num = CommentedMap(size=_round(st["size"]), align="right" if st.get("align") != "center" else "center")
        if st["color"].lower() != ink:
            num["color"] = st["color"]
        num.fa.set_flow_style()
        roles["number"] = num
    if roles:
        theme["roles"] = roles
    if boxes:
        theme["boxes"] = boxes
        if boxes.get("title"):
            theme["margin"] = _round(boxes["title"][0])
    theme["page_numbers"] = bool(b.numbered)
    if b.min_size is not None and b.min_size < DEFAULT_FLOOR:
        theme["floor"] = _round(b.min_size)
    return theme
