"""Import a .pptx (PowerPoint, Google Slides, Keynote or Claude Slides export) into a livedeck deck.

    livedeck import TALK.pptx -o DECK          (importer.import_file dispatches here by the file's suffix)

The file is read with the standard library alone (``zipfile`` + ``xml.etree``) and never executed: no macro, no
linked file, no DTD (a part that declares one is refused). :func:`read` gives a small description of the
presentation (slide size, order, hidden slides, sections, every shape with its box in pt, paragraphs with level and
size, pictures with their media part, crop and alt text, tables, speaker notes); :func:`build` maps it onto the
templates (docs/DESIGN.md decision 24):

- a cover (the first slide, with a title, short texts, no table and no picture but at most one small one) or a
  ``ctrTitle`` with a ``subTitle`` (and at most one picture) -> ``title``: title, subtitle (the subTitle placeholder,
  else the largest other text), byline (every other text, top to bottom); a picture that is not small is the hero, a
  small one stays a small image extra at its box;
- a title, one to three pictures side by side (:func:`one_row`), at most one other text of at most two paragraphs (the
  caption, which becomes the takeaway) and a ``Source:`` line (which becomes the cite) -> ``figure``;
- a title and one text (bullets; ``lvl`` becomes ``level: 2``...) -> ``text``;
- anything else -> ``free``: the title in the title band (a statement, a title of 40 pt or more that does not fit
  the band, keeps its own box and type: ``boxes.title``, ``styles.title``), every other element at its box converted to
  pt (pictures as pinned figures, texts as text extras with their size and line spacing, tables as one text extra per
  cell; thin and small pictures such as rules, connectors and icons, pictures marked decorative and a picture shown
  more than once on the slide as image extras), a ``Source:`` line as the cite.

Text is never shrunk (a recorded autofit is ignored) and never moved off the slide; the source's line spacing (exact
points, or a percentage of a single line) becomes the text's ``leading``: notes hold the speaker notes,
word for word, and nothing else, so too many words or too small a size shows up as an ordinary lint finding in
livedeck's renderer. Sizes are scaled with the page (``min(960 / width, 540 / height)``, the page centred).

Every picture that is not decoration (not thin, not small, not marked decorative, not repeated on its slide) becomes a figure in the **figure cache** (``figures/<id>/``, cache.py,
docs/CONTRACT.md §8): ``original.<ext>`` and ``figure.<ext>`` are the picture, ``figure.yaml`` records where it was
found (``source: {presentation, part, sha256, ...}``, no ``path``: it has no file of its own, so it is never stale)
and leaves ``code``, ``data`` and ``python`` empty, ``draw.py`` is the skeleton. Nothing looks for its code. A person
or an agent who knows the script fills those in, and ``livedeck fig`` then redraws the figure from code; until then
the figure is a plain image and the deck works without it.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import math
import os
import posixpath
import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from xml.parsers import expat
from dataclasses import dataclass, field
from pathlib import Path

from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarstring import LiteralScalarString

from . import layout
from .theme import DEFAULTS as THEME

NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    "p14": "http://schemas.microsoft.com/office/powerpoint/2010/main",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "adec": "http://schemas.microsoft.com/office/drawing/2017/decorative",
}
A, P = "{%s}" % NS["a"], "{%s}" % NS["p"]
R_ID, R_EMBED, R_LINK = ("{%s}%s" % (NS["r"], k) for k in ("id", "embed", "link"))
EMU_PT = 12700
PAGE = (960.0, 540.0)
MAX_PART = 64 << 20
"""An XML part larger than this is refused (no real slide comes close)."""
MAX_MEDIA = 256 << 20
"""A picture larger than this is not imported."""
THIN_PT = 12.0
"""A picture whose shorter side is under this (on the 960 pt page) is a rule, a connector or an arrow: decoration."""
SMALL_PT = 100.0
"""A picture whose longer side is under this (on the 960 pt page) is an icon or a glyph, not a figure: an image extra.
A deck's own illustrations (a person, a robot, 110 x 90 pt) stay figures."""
LINE_PCT = 1.2
"""A single line is about this many font sizes tall: what a ``spcPct`` line spacing is a percentage of."""
TITLE_BAND_BOTTOM = float(THEME["bands"]["title_bottom"])
STATEMENT_PT = 40.0
"""A title this large that does not fit livedeck's title band is a statement (a quote, a one-line slide): it keeps its
own box and type on a free slide, instead of moving to the top of an empty page."""
SOURCE_RE = re.compile(r"^\s*(sources?|(image |photo |figure )?credits?)\s*[:：]", re.I)
"""A one-paragraph text starting like this is the slide's source line: it becomes the cite."""
SHOWN = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")
CONVERT = (".tif", ".tiff", ".bmp")
"""Formats a browser cannot show that Pillow turns into PNG."""
RESERVED_IDS = frozenset({"title", "subtitle", "byline", "hero", "takeaway", "cite", "number", "body", "hint"})
SKIPPED_PH = ("sldNum", "dt", "ftr")
"""Placeholders the layout fills (page number, date, footer): livedeck numbers its own pages."""


class PptxError(Exception):
    """The file is not a presentation livedeck can read."""


# ============================================================================================ what is read ===
@dataclass
class Para:
    text: str
    level: int = 0
    size: float | None = None          # pt on the source page; None: nothing in the file says
    bold: bool = False
    italic: bool = False
    align: str | None = None           # left | center | right
    leading: float | None = None       # the line spacing as a multiple of the font size (a:lnSpc), None: not set


@dataclass
class Shape:
    kind: str                          # text | picture | table | other (not imported) | skip (the layout's number, date, footer)
    name: str = ""
    ph: str | None = None              # placeholder type (title, ctrTitle, subTitle, body, obj, pic, ...)
    box: list | None = None            # [x, y, w, h] pt on the source page
    paras: list = field(default_factory=list)
    inset: tuple = (7.2, 3.6, 7.2, 3.6)  # text inset left, top, right, bottom (pt)
    media: str | None = None           # picture: the zip part of its image
    crop: list | None = None           # picture: [l, t, r, b] fractions of the image kept
    alt: str = ""
    decorative: bool = False
    cells: list = field(default_factory=list)   # table: [{box, paras, inset}]
    what: str = ""                     # other: what it is (a chart, a line, a shape without text, ...)


@dataclass
class Slide:
    key: str                           # sldId
    order: int                         # 1-based position in the file
    part: str
    hidden: bool = False
    layout: str = ""
    shapes: list = field(default_factory=list)
    notes: str = ""
    builds: bool = False
    messages: list = field(default_factory=list)   # what the reader could not take (a video, ...)


@dataclass
class Presentation:
    path: Path
    page: tuple                        # (width, height) pt
    slides: list
    sections: list                     # [(name, [sldId, ...])]
    media: dict                        # zip part -> bytes, for every picture
    generator: str = ""


# ================================================================================================ reading ===
def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


class _Zip:
    def __init__(self, path: Path):
        try:
            self.z = zipfile.ZipFile(path)
        except (zipfile.BadZipFile, OSError) as error:
            raise PptxError(f"{path.name} is not a .pptx package ({error}); an encrypted or an old binary "
                            "PowerPoint file must be saved as .pptx first") from None
        self.names = set(self.z.namelist())

    def xml(self, name: str) -> ET.Element:
        try:
            info = self.z.getinfo(name)
        except KeyError:
            raise PptxError(f"the package has no {name}") from None
        if info.file_size > MAX_PART:
            raise PptxError(f"{name} is {info.file_size >> 20} MB; livedeck reads no part over {MAX_PART >> 20} MB")
        data = self.z.read(name)
        _refuse_dtd(name, data)
        try:
            return ET.fromstring(data)
        except ET.ParseError as error:
            raise PptxError(f"{name} is not well-formed XML: {error}") from None

    def rels(self, part: str) -> dict:
        """{rId: (kind, target part | None when it points outside the package)}"""
        d, b = posixpath.split(part)
        path = posixpath.join(d, "_rels", b + ".rels")
        if path not in self.names:
            return {}
        out = {}
        for r in self.xml(path).findall("rel:Relationship", NS):
            kind = (r.get("Type") or "").rsplit("/", 1)[-1]
            target = r.get("Target") or ""
            if r.get("TargetMode") == "External":
                out[r.get("Id")] = (kind, None)
            else:
                out[r.get("Id")] = (kind, target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(d, target)))
        return out

    def media(self, part: str) -> bytes | None:
        try:
            info = self.z.getinfo(part)
        except KeyError:
            return None
        if info.file_size > MAX_MEDIA:
            return None
        return self.z.read(part)


def _refuse_dtd(name: str, data: bytes) -> None:
    """Refuse a part that declares a DTD or an entity, in any encoding: expat reports the declaration before it reads
    a single entity, and nothing is expanded."""
    def refuse(*_args):
        raise PptxError(f"{name} declares a DTD or entities; livedeck reads none")
    parser = expat.ParserCreate()
    parser.StartDoctypeDeclHandler = refuse
    parser.EntityDeclHandler = refuse
    try:
        parser.Parse(data, True)
    except expat.ExpatError as error:
        raise PptxError(f"{name} is not well-formed XML: {error}") from None


def _emu(value, default=0) -> float:
    try:
        return int(value) / EMU_PT
    except (TypeError, ValueError):
        return default


class _Transform:
    """Child coordinates of a group to slide coordinates: X = ox + sx * x."""

    def __init__(self, sx=1.0, sy=1.0, ox=0.0, oy=0.0):
        self.sx, self.sy, self.ox, self.oy = sx, sy, ox, oy

    def box(self, x, y, w, h) -> list:
        return [self.ox + self.sx * x, self.oy + self.sy * y, self.sx * w, self.sy * h]

    def group(self, xfrm) -> "_Transform":
        if xfrm is None:
            return self
        off, ext = xfrm.find("a:off", NS), xfrm.find("a:ext", NS)
        choff, chext = xfrm.find("a:chOff", NS), xfrm.find("a:chExt", NS)
        if off is None or ext is None:
            return self
        x, y, w, h = _emu(off.get("x")), _emu(off.get("y")), _emu(ext.get("cx")), _emu(ext.get("cy"))
        cx, cy = (_emu(choff.get("x")), _emu(choff.get("y"))) if choff is not None else (x, y)
        cw, ch = (_emu(chext.get("cx")), _emu(chext.get("cy"))) if chext is not None else (w, h)
        gx, gy = (w / cw if cw else 1.0), (h / ch if ch else 1.0)
        # child point c -> group frame: x + (c - cx) * gx, then this transform
        return _Transform(self.sx * gx, self.sy * gy, self.ox + self.sx * (x - cx * gx), self.oy + self.sy * (y - cy * gy))


def _xfrm_box(xfrm, tf: _Transform) -> list | None:
    if xfrm is None:
        return None
    off, ext = xfrm.find("a:off", NS), xfrm.find("a:ext", NS)
    if off is None or ext is None:
        return None
    return tf.box(_emu(off.get("x")), _emu(off.get("y")), _emu(ext.get("cx")), _emu(ext.get("cy")))


def _lvl_sizes(lst) -> dict:
    """{level: size pt} from an a:lstStyle, p:titleStyle, p:bodyStyle, p:otherStyle or p:defaultTextStyle."""
    out = {}
    if lst is None:
        return out
    for k in range(1, 10):
        lv = lst.find(f"a:lvl{k}pPr", NS)
        d = lv.find("a:defRPr", NS) if lv is not None else None
        if d is not None and d.get("sz"):
            try:
                out[k - 1] = int(d.get("sz")) / 100
            except ValueError:
                pass
    return out


def _ph(el) -> tuple[str | None, str | None] | None:
    ph = el.find("./*/p:nvPr/p:ph", NS)
    if ph is None:
        return None
    return ph.get("type") or "obj", ph.get("idx")


ALIAS = {"ctrTitle": "title", "subTitle": "body", "obj": "body"}


class _Inherit:
    """The placeholders of a slide's layout and master: where a placeholder's box and text sizes come from when the
    slide does not say."""

    def __init__(self, layout, master, master_styles, defaults):
        self.layout = self._index(layout)
        self.master = self._index(master)
        self.styles = master_styles
        self.defaults = defaults

    @staticmethod
    def _index(tree) -> list:
        out = []
        if tree is None:
            return out
        for el in tree.iter():
            if _local(el.tag) in ("sp", "pic"):
                key = _ph(el)
                if key is not None:
                    out.append((key, el))
        return out

    def chain(self, key) -> list:
        """The layout's and the master's matching placeholder (by idx, else by type), nearest first."""
        if key is None:
            return []
        t, idx = key
        out = []
        layout = next((el for (lt, li), el in self.layout if idx is not None and li == idx), None) \
            or next((el for (lt, li), el in self.layout if lt == t or ALIAS.get(lt, lt) == ALIAS.get(t, t)), None)
        if layout is not None:
            out.append(layout)
            lt = _ph(layout)[0]
        else:
            lt = t
        base = ALIAS.get(lt, lt)
        master = next((el for (mt, _), el in self.master if ALIAS.get(mt, mt) == base), None)
        if master is not None:
            out.append(master)
        return out

    def box(self, key) -> list | None:
        for el in self.chain(key):
            box = _xfrm_box(el.find("p:spPr/a:xfrm", NS), _Transform())
            if box is not None:
                return box
        return None

    def sizes(self, key) -> list[dict]:
        out = []
        for el in self.chain(key):
            body = el.find("p:txBody", NS)
            out.append(_lvl_sizes(body.find("a:lstStyle", NS)) if body is not None else {})
        if key is None:
            out.append(self.styles.get("other", {}))
        else:
            out.append(self.styles.get("title" if key[0] in ("title", "ctrTitle") else "body", {}))
        out.append(self.defaults)
        return out


ESCAPE = re.compile(r"_x([0-9A-Fa-f]{4})_")
CONTROL = re.compile(r"[\x00-\x08\x0e-\x1f\x7f]")


def clean_text(text: str) -> str:
    """Text as it reads: OOXML escapes (``_x000B_``, a vertical tab: a line break) decoded, line breaks as ``\\n``,
    other control characters removed, spaces at the ends of lines dropped (they are no words)."""
    text = ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x0b", "\n").replace("\x0c", "\n")
    text = text.replace(" ", "\n").replace(" ", "\n")
    text = CONTROL.sub("", text)
    return "\n".join(line.rstrip() for line in text.split("\n"))


def _paras(body, chain_sizes: list[dict], notes: bool = False) -> list[Para]:
    """The paragraphs of an a:txBody / p:txBody with their level, size (the largest run's, else inherited), bold,
    italic and alignment.  Fields (slide numbers, dates) are skipped; a:br is a line break.  Audience text loses the
    spaces at the ends of its lines and its empty paragraphs; ``notes`` keeps indentation and empty paragraphs."""
    if body is None:
        return []
    own = _lvl_sizes(body.find("a:lstStyle", NS))
    out = []
    for p in body.findall("a:p", NS):
        ppr = p.find("a:pPr", NS)
        try:
            level = max(0, min(8, int(ppr.get("lvl", 0)))) if ppr is not None else 0
        except ValueError:
            level = 0
        parts, sizes, bold, italic = [], [], [], []
        for child in p:
            tag = _local(child.tag)
            if tag == "r":
                t = child.find("a:t", NS)
                text = (t.text or "") if t is not None else ""
                parts.append(text)
                rpr = child.find("a:rPr", NS)
                if text.strip():
                    if rpr is not None and rpr.get("sz"):
                        try:
                            sizes.append(int(rpr.get("sz")) / 100)
                        except ValueError:
                            pass
                    bold.append(rpr is not None and rpr.get("b") in ("1", "true"))
                    italic.append(rpr is not None and rpr.get("i") in ("1", "true"))
            elif tag == "br":
                parts.append("\n")
        text = clean_text("".join(parts))
        if not notes:
            text = "\n".join(line.strip() for line in text.split("\n")).strip("\n")
        if not text.strip():
            if notes:
                out.append(Para(text=""))
            continue
        size = max(sizes) if sizes else None
        if size is None:
            for chain in [own] + chain_sizes:
                if level in chain:
                    size = chain[level]
                    break
        algn = ppr.get("algn") if ppr is not None else None
        out.append(Para(text=text, level=level, size=size, bold=bool(bold) and all(bold), italic=bool(italic) and all(italic),
                        align={"ctr": "center", "r": "right"}.get(algn or "", None), leading=_leading(ppr, size)))
    return out


def _leading(ppr, size: float | None) -> float | None:
    """A paragraph's line spacing (``a:lnSpc``) as a multiple of its font size: exact points are divided by the size
    (``spcPts``), a percentage is a percentage of a single line (``spcPct``, :data:`LINE_PCT`).  None when the file
    sets none; never under 1 (lines do not overlap) or over 3."""
    node = ppr.find("a:lnSpc", NS) if ppr is not None else None
    if node is None:
        return None
    try:
        pts, pct = node.find("a:spcPts", NS), node.find("a:spcPct", NS)
        if pts is not None:
            value = int(pts.get("val")) / 100 / (size or 18.0)
        elif pct is not None:
            value = int(pct.get("val")) / 100000 * LINE_PCT
        else:
            return None
    except (TypeError, ValueError):
        return None
    return round(min(max(value, 1.0), 3.0), 2)


def _inset(body) -> tuple:
    pr = body.find("a:bodyPr", NS) if body is not None else None
    get = (lambda k, d: _emu(pr.get(k), d) if pr is not None and pr.get(k) is not None else d)
    return (get("lIns", 7.2), get("tIns", 3.6), get("rIns", 7.2), get("bIns", 3.6))


class _SlideReader:
    def __init__(self, z: _Zip, part: str, inherit: _Inherit, media: dict, messages: list):
        self.z, self.part, self.inherit, self.media_out, self.messages = z, part, inherit, media, messages
        self.rels = z.rels(part)

    def walk(self, tree, tf: _Transform, out: list) -> None:
        for el in tree:
            tag = _local(el.tag)
            if tag == "sp":
                out.append(self.shape(el, tf))
            elif tag == "pic":
                out.append(self.picture(el, tf))
            elif tag == "grpSp":
                self.walk(el, tf.group(el.find("p:grpSpPr/a:xfrm", NS)), out)
            elif tag == "graphicFrame":
                out.append(self.frame(el, tf))
            elif tag == "cxnSp":
                out.append(Shape("other", name=self.name(el), what="a connector line"))
            elif tag == "AlternateContent":
                choice = el.find("mc:Choice", NS)
                fallback = el.find("mc:Fallback", NS)
                found: list = []
                if choice is not None:
                    self.walk(choice, tf, found)
                if not [s for s in found if s.kind != "other"] and fallback is not None:
                    found = []
                    self.walk(fallback, tf, found)
                out.extend(found)
            elif tag == "contentPart":
                out.append(Shape("other", what="ink"))

    @staticmethod
    def name(el) -> str:
        c = el.find("./*/p:cNvPr", NS)
        return (c.get("name") or "") if c is not None else ""

    def box(self, el, tf: _Transform, key) -> list | None:
        box = _xfrm_box(el.find("p:spPr/a:xfrm", NS), tf)
        if box is None and key is not None:
            box = self.inherit.box(key)               # an empty spPr: the layout's (or master's) placeholder box
        return box

    def shape(self, el, tf: _Transform) -> Shape:
        key = _ph(el)
        name = self.name(el)
        if key is not None and key[0] in SKIPPED_PH:
            return Shape("skip", name=name, ph=key[0])
        if el.find("p:spPr/a:blipFill", NS) is not None:          # a shape filled with a picture
            pic = self.picture(el, tf, fill=el.find("p:spPr/a:blipFill", NS))
            if pic.kind == "picture":
                return pic
        body = el.find("p:txBody", NS)
        paras = _paras(body, self.inherit.sizes(key))
        if not paras and key is not None:                 # an empty placeholder shows nothing on the slide
            return Shape("skip", name=name, ph=key[0])
        if not paras:
            return Shape("other", name=name, what="a shape without text (a frame, fill or line)")
        return Shape("text", name=name, ph=key[0] if key else None, box=self.box(el, tf, key), paras=paras, inset=_inset(body))

    def picture(self, el, tf: _Transform, fill=None) -> Shape:
        key = _ph(el)
        name = self.name(el)
        cnv = el.find("./*/p:cNvPr", NS)
        alt = clean_text((cnv.get("descr") or "") if cnv is not None else "").strip()
        decorative = cnv is not None and any(d.get("val") in ("1", "true") for d in cnv.iter("{%s}decorative" % NS["adec"]))
        blipfill = fill if fill is not None else el.find("p:blipFill", NS)
        blip = blipfill.find("a:blip", NS) if blipfill is not None else None
        box = self.box(el, tf, key)
        nvpr = el.find("./*/p:nvPr", NS)
        if nvpr is not None and (nvpr.find("a:videoFile", NS) is not None or nvpr.find("a:audioFile", NS) is not None):
            what = "video" if nvpr.find("a:videoFile", NS) is not None else "audio"
            self.messages.append(f"a {what} ({name}): only its poster picture is imported")
        if blip is None:
            return Shape("other", name=name, what="a picture without an image")
        embed = blip.get(R_EMBED)
        kind, target = self.rels.get(embed, (None, None)) if embed else (None, None)
        if not embed or target is None:
            linked = blip.get(R_LINK) or embed
            return Shape("other", name=name, what="a linked picture (its file is outside the .pptx; livedeck follows no link)"
                         if linked else "a picture without an image")
        if target not in self.media_out:
            data = self.z.media(target)
            if data is None:
                return Shape("other", name=name, what=f"a picture whose image {target} is missing or over {MAX_MEDIA >> 20} MB")
            self.media_out[target] = data
        src = blipfill.find("a:srcRect", NS)
        crop = None
        if src is not None:
            g = {}
            for k in "ltrb":
                try:
                    g[k] = min(max(int(src.get(k, 0)) / 100000, 0.0), 1.0)
                except ValueError:
                    g[k] = 0.0
            if any(v > 0.0005 for v in g.values()) and g["l"] + g["r"] < 1 and g["t"] + g["b"] < 1:
                crop = [round(g["l"], 4), round(g["t"], 4), round(1 - g["r"], 4), round(1 - g["b"], 4)]
        return Shape("picture", name=name, ph=key[0] if key else None, box=box, media=target, crop=crop, alt=alt,
                     decorative=decorative)

    def frame(self, el, tf: _Transform) -> Shape:
        name = self.name(el)
        box = _xfrm_box(el.find("p:xfrm", NS), tf)
        data = el.find("a:graphic/a:graphicData", NS)
        uri = (data.get("uri") or "") if data is not None else ""
        tbl = data.find("a:tbl", NS) if data is not None else None
        if tbl is not None:
            return self.table(tbl, box, name)
        pic = data.find(".//p:pic", NS) if data is not None else None
        if pic is not None:                                      # an embedded object's picture
            shape = self.picture(pic, tf)
            if shape.kind == "picture":
                shape.box = box or shape.box
                return shape
        what = ("a chart" if "chart" in uri else "a SmartArt diagram" if "diagram" in uri else
                "an embedded object" if "ole" in uri.lower() else "a graphic frame")
        return Shape("other", name=name, what=what)

    def table(self, tbl, box: list | None, name: str) -> Shape:
        if box is None:
            return Shape("other", name=name, what="a table without a position")
        widths = [_emu(c.get("w")) for c in tbl.findall("a:tblGrid/a:gridCol", NS)]
        rows = tbl.findall("a:tr", NS)
        heights = [_emu(r.get("h")) for r in rows]
        sx = box[2] / sum(widths) if sum(widths) else 1.0
        cells = []
        y = box[1]
        sizes = [self.inherit.styles.get("other", {}), self.inherit.defaults]
        for i, row in enumerate(rows):
            x = box[0]
            for j, tc in enumerate(row.findall("a:tc", NS)):
                w = widths[j] * sx if j < len(widths) else 0
                if tc.get("hMerge") in ("1", "true") or tc.get("vMerge") in ("1", "true"):
                    x += w
                    continue
                span = int(tc.get("gridSpan") or 1)
                down = int(tc.get("rowSpan") or 1)
                cw = sum(widths[j:j + span]) * sx
                ch = sum(heights[i:i + down])
                pr = tc.find("a:tcPr", NS)
                inset = tuple(_emu(pr.get(k), d) if pr is not None and pr.get(k) is not None else d
                              for k, d in (("marL", 7.2), ("marT", 3.6), ("marR", 7.2), ("marB", 3.6)))
                paras = _paras(tc.find("a:txBody", NS), sizes)
                if paras:
                    cells.append({"box": [x, y, cw, ch], "paras": paras, "inset": inset, "row": i, "col": j})
                x += w
            y += heights[i]
        return Shape("table", name=name, box=box, cells=cells)


def _notes_text(z: _Zip, part: str | None) -> str:
    if not part or part not in z.names:
        return ""
    root = z.xml(part)
    lines: list[str] = []
    for sp in root.iter(P + "sp"):
        key = _ph(sp)
        if key is None or key[0] != "body":
            continue
        for para in _paras(sp.find("p:txBody", NS), [], notes=True):
            if para.text or (lines and lines[-1]):               # one blank line between paragraphs at most
                lines.append(para.text)
    return "\n".join(lines).strip("\n")


def read(path: Path) -> Presentation:
    """What the presentation holds (module docstring); raises PptxError when it is no presentation."""
    path = Path(path)
    z = _Zip(path)
    if "ppt/presentation.xml" not in z.names:
        raise PptxError(f"{path.name} has no ppt/presentation.xml: not a PowerPoint presentation")
    pres = z.xml("ppt/presentation.xml")
    prels = z.rels("ppt/presentation.xml")
    size = pres.find("p:sldSz", NS)
    page = (_emu(size.get("cx"), 720) if size is not None else 720.0, _emu(size.get("cy"), 540) if size is not None else 540.0)
    if page[0] <= 0 or page[1] <= 0:
        page = (720.0, 540.0)
    defaults = _lvl_sizes(pres.find("p:defaultTextStyle", NS))
    generator = ""
    if "docProps/app.xml" in z.names:
        app = z.xml("docProps/app.xml").find("{http://schemas.openxmlformats.org/officeDocument/2006/extended-properties}Application")
        generator = (app.text or "") if app is not None else ""
    masters: dict = {}
    layouts: dict = {}
    media: dict = {}
    slides = []
    for order, sid in enumerate(pres.findall("p:sldIdLst/p:sldId", NS), 1):
        rel = prels.get(sid.get(R_ID))
        if rel is None or rel[1] is None or rel[1] not in z.names:
            continue
        part = rel[1]
        root = z.xml(part)
        srels = z.rels(part)
        layout_part = next((t for kind, t in srels.values() if kind == "slideLayout" and t in z.names), None)
        if layout_part not in layouts:
            layout = z.xml(layout_part) if layout_part else None
            master_part = next((t for kind, t in z.rels(layout_part).values() if kind == "slideMaster" and t in z.names), None) \
                if layout_part else None
            if master_part not in masters:
                m = z.xml(master_part) if master_part else None
                tx = m.find("p:txStyles", NS) if m is not None else None
                masters[master_part] = (m, {k: _lvl_sizes(tx.find(f"p:{k}Style", NS)) if tx is not None else {}
                                            for k in ("title", "body", "other")})
            layouts[layout_part] = (layout, masters[master_part])
        layout, (master, styles) = layouts[layout_part]
        csld = layout.find("p:cSld", NS) if layout is not None else None
        messages: list[str] = []
        reader = _SlideReader(z, part, _Inherit(layout, master, styles, defaults), media, messages)
        shapes: list = []
        tree = root.find("p:cSld/p:spTree", NS)
        if tree is not None:
            reader.walk(tree, _Transform(), shapes)
        notes_part = next((t for kind, t in srels.values() if kind == "notesSlide"), None)
        timing = root.find("p:timing", NS)
        slide = Slide(key=str(sid.get("id")), order=order, part=part, hidden=root.get("show") in ("0", "false"),
                      layout=(csld.get("name") or "") if csld is not None else "", shapes=shapes,
                      notes=_notes_text(z, notes_part),
                      builds=timing is not None and timing.find(".//p:cTn[@presetClass]", NS) is not None,
                      messages=messages)
        slides.append(slide)
    sections = []
    for sec in pres.iter("{%s}section" % NS["p14"]):
        ids = [str(s.get("id")) for s in sec.iter("{%s}sldId" % NS["p14"])]
        sections.append((clean_text(sec.get("name") or "").strip(), ids))
    return Presentation(path=path, page=page, slides=slides, sections=sections, media=media, generator=generator)


# ============================================================================================= the mapping ===
def slug(text: str, words: int = 5, n: int = 40) -> str:
    """A lowercase id from free text: its first words, letters and digits joined by hyphens."""
    parts = re.findall(r"[A-Za-z0-9]+", text.lower())[:words]
    out = "-".join(parts)[:n].strip("-")
    return out


def _home(path: Path) -> str:
    text = str(Path(path).resolve())
    home = str(Path.home())
    return "~" + text[len(home):] if text == home or text.startswith(home + os.sep) else text


def _flow(values) -> CommentedSeq:
    seq = CommentedSeq(values)
    seq.fa.set_flow_style()
    return seq


def _fmap(**values) -> CommentedMap:
    m = CommentedMap(values)
    m.fa.set_flow_style()
    return m


def _scalar(text: str):
    return LiteralScalarString(text) if "\n" in text else text


def _r(v: float) -> float:
    v = round(float(v), 1)
    return int(v) if v == int(v) else v


class _Ids:
    def __init__(self, taken=()):
        self.taken = set(taken)

    def make(self, base: str, fallback: str) -> str:
        base = base or fallback
        if base.isdigit():                                     # a page number is a reference of its own
            base = f"s{base}"
        out, n = base, 2
        while out in self.taken:
            out, n = f"{base}-{n}", n + 1
        self.taken.add(out)
        return out


@dataclass
class _Build:
    pres: Presentation
    out_dir: Path
    k: float = 1.0
    ox: float = 0.0
    oy: float = 0.0
    figures: dict = field(default_factory=dict)       # media part -> cache record (or None when not importable)
    plain_files: dict = field(default_factory=dict)   # media part -> figures/<name> (hero, decoration)
    messages: list = field(default_factory=list)      # (slide id or None, text)
    counts: dict = field(default_factory=dict)
    dropped: dict = field(default_factory=dict)       # what was not imported -> how many
    tmp: Path | None = None

    def box(self, box: list, inset: tuple | None = None) -> CommentedSeq:
        """A box in pt on the 960 x 540 page.  A text's box starts inside its shape's insets (where its text started)
        and keeps the shape's whole height: livedeck sets lines a little taller than PowerPoint or Google Slides do,
        and the insets are the room the text had."""
        x, y, w, h = box
        if inset is not None:
            left, top, right, _bottom = inset
            if w - left - right > 4:
                x, y, w = x + left, y + top, w - left - right
        return _flow([_r(self.ox + x * self.k), _r(self.oy + y * self.k), _r(w * self.k), _r(h * self.k)])

    def say(self, sid: str | None, text: str) -> None:
        self.messages.append((sid, text))

    def count(self, key: str, n: int = 1) -> None:
        self.counts[key] = self.counts.get(key, 0) + n


def _text_of(shape: Shape) -> str:
    return "\n".join(p.text for p in shape.paras)


def _reading_order(shapes: list[Shape]) -> list[Shape]:
    return sorted(shapes, key=lambda s: ((s.box or [0, 0])[1], (s.box or [0, 0])[0]))


def _style(b: _Build, paras: list[Para]) -> CommentedMap:
    """An extra text's style: its size (the largest of its paragraphs, scaled with the page: nothing shrinks), and
    bold, italic and alignment when every paragraph has them, and the line spacing of its largest paragraph (the box
    was drawn for that spacing, not for livedeck's)."""
    sizes = [p.size for p in paras if p.size]
    style = CommentedMap()
    style["size"] = _r(max(sizes) * b.k) if sizes else _r(18 * b.k)
    if len({p.size for p in paras if p.size}) > 1:
        b.count("mixed_sizes")
    if paras and all(p.bold for p in paras):
        style["weight"] = "bold"
    if paras and all(p.italic for p in paras):
        style["italic"] = True
    if paras and paras[0].align and all(p.align == paras[0].align for p in paras):
        style["align"] = paras[0].align
    spaced = [p for p in paras if p.leading]
    if spaced:
        style["leading"] = max(spaced, key=lambda p: p.size or 0).leading
    style.fa.set_flow_style()
    return style


def _statement(b: _Build, title: Shape | None) -> bool:
    """A title of :data:`STATEMENT_PT` or more whose box runs below livedeck's title band: the slide is the sentence."""
    if title is None or title.box is None or not title.paras:
        return False
    size = max((p.size or 0) for p in title.paras) * b.k
    return size >= STATEMENT_PT and b.oy + (title.box[1] + title.box[3]) * b.k > TITLE_BAND_BOTTOM


def _title_style(b: _Build, paras: list[Para]) -> CommentedMap:
    """A statement's title keeps its size, line spacing, weight and alignment (the title role is centred and bold; the
    file's text is left-aligned and plain unless it says otherwise)."""
    style = _style(b, paras)
    style.setdefault("weight", "normal")
    style.setdefault("align", "left")
    return style


def _image_bytes(b: _Build, part: str) -> tuple[bytes, str] | None:
    """The picture's bytes and suffix as the browser can show them (TIFF and BMP become PNG); None when it cannot."""
    data = b.pres.media.get(part)
    suffix = posixpath.splitext(part)[1].lower()
    if data is None:
        return None
    from PIL import Image
    if suffix in CONVERT:
        try:
            with Image.open(io.BytesIO(data)) as im:
                buffer = io.BytesIO()
                im.save(buffer, "PNG")
                return buffer.getvalue(), ".png"
        except Exception:                                   # noqa: BLE001 - Pillow raises several kinds
            return None
    if suffix not in SHOWN:
        return None
    if suffix != ".svg":
        try:
            with Image.open(io.BytesIO(data)) as im:
                im.verify()
        except Exception:                                   # noqa: BLE001
            return None
    return data, suffix


def _tmp_file(b: _Build, name: str, data: bytes) -> Path:
    if b.tmp is None:
        b.tmp = Path(tempfile.mkdtemp(prefix="livedeck-import-"))
    path = b.tmp / name
    path.write_bytes(data)
    return path


def _figure(b: _Build, shape: Shape, sid: str, ids: _Ids) -> dict | None:
    """The cache folder of a picture's image (one per media part, shared by every slide that shows it)."""
    from . import cache
    part = shape.media
    if part in b.figures:
        return b.figures[part]
    got = _image_bytes(b, part)
    if got is None:
        b.figures[part] = None
        b.say(sid, f"picture {shape.name or part}: {posixpath.basename(part)} is a format a browser cannot show "
                   f"(EMF, WMF, ...) or is damaged; not imported: export it as PNG and add it")
        return None
    data, suffix = got
    stem = slug(posixpath.splitext(posixpath.basename(part))[0], words=8) or "picture"
    fid = ids.make(stem, "picture")
    path = _tmp_file(b, f"{fid}{suffix}", data)
    source = CommentedMap()
    source["presentation"] = _home(b.pres.path)
    source["part"] = part
    source["sha256"] = hashlib.sha256(data).hexdigest()
    source["bytes"] = len(data)
    info = cache.image_info(path)
    source.update(info)
    if shape.alt:
        source["alt"] = shape.alt
    record = cache.add_image(b.out_dir, path, fid, source)
    if record["id"] != fid:                                   # figures/<fid> was taken already
        ids.taken.add(record["id"])
    b.figures[part] = record
    b.count("figures")
    return record


def _plain_file(b: _Build, shape: Shape, sid: str) -> str | None:
    """A picture kept as a plain file under figures/ (a cover's hero, a rule, a connector, a decorative image)."""
    part = shape.media
    if part in b.plain_files:
        return b.plain_files[part]
    got = _image_bytes(b, part)
    if got is None:
        b.plain_files[part] = None
        b.say(sid, f"picture {shape.name or part}: {posixpath.basename(part)} is a format a browser cannot show; not imported")
        return None
    data, suffix = got
    root = b.out_dir / "figures"
    root.mkdir(parents=True, exist_ok=True)
    stem = slug(posixpath.splitext(posixpath.basename(part))[0], words=8) or "picture"
    name, n = f"{stem}{suffix}", 2
    while (root / name).exists():
        name, n = f"{stem}-{n}{suffix}", n + 1
    (root / name).write_bytes(data)
    b.plain_files[part] = f"figures/{name}"
    return b.plain_files[part]


def _is_page_number(b: _Build, shape: Shape, slide: Slide) -> bool:
    text = _text_of(shape).strip()
    return (text.isdigit() and int(text) == slide.order and shape.box is not None
            and shape.box[1] > 0.8 * b.pres.page[1])


def _sha(b: _Build, shape: Shape) -> str:
    """The digest of a picture's image (parts with other names but the same bytes are the same image)."""
    data = b.pres.media.get(shape.media)
    return hashlib.sha256(data).hexdigest() if data is not None else f"part:{shape.media}"


def _classify(b: _Build, slide: Slide) -> dict:
    texts, pictures, tables, other = [], [], [], []
    for s in slide.shapes:
        if s.kind == "text":
            if s.ph in SKIPPED_PH or _is_page_number(b, s, slide):
                continue
            texts.append(s)
        elif s.kind == "picture":
            pictures.append(s)
        elif s.kind == "table":
            tables.append(s)
        elif s.kind == "other":
            other.append(s)
    title = next((s for s in texts if s.ph in ("title", "ctrTitle")), None)
    rest = [s for s in texts if s is not title]
    subtitle = next((s for s in rest if s.ph == "subTitle"), None)
    cite = next((s for s in rest if len(s.paras) == 1 and SOURCE_RE.match(s.paras[0].text) and s is not subtitle), None)
    others = [s for s in rest if s is not cite]
    figs, decor = [], []
    shown: dict[str, int] = {}                               # the same image more than once on the slide: tiles, bullets
    for s in pictures:
        shown[_sha(b, s)] = shown.get(_sha(b, s), 0) + 1
    for s in pictures:
        thin = s.box is not None and min(s.box[2], s.box[3]) * b.k < THIN_PT
        small = s.box is not None and max(s.box[2], s.box[3]) * b.k < SMALL_PT
        (decor if (s.decorative or thin or small or shown[_sha(b, s)] > 1) else figs).append(s)
    return {"title": title, "subtitle": subtitle, "cite": cite, "others": others, "figs": figs, "decor": decor,
            "tables": tables, "other": other}


CAPTION_PARAS = 2
"""A caption (it becomes the takeaway) is one text of at most this many paragraphs."""


def one_row(boxes: list) -> bool:
    """Pictures the figure template can lay out side by side: every two of them share at least half the height of
    the shorter and do not overlap across (a strip under a plot, or a plot on top of another, is a composition the
    template would take apart)."""
    if any(b is None for b in boxes):
        return False
    for k, a in enumerate(boxes):
        for b in boxes[k + 1:]:
            shared = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
            across = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
            if shared < 0.5 * min(a[3], b[3]) or across > 0.05 * min(a[2], b[2]):
                return False
    return True


def _template(slide: Slide, index: int, c: dict) -> str:
    title, others = c["title"], c["others"]
    pictures = c["figs"] + c["decor"]
    short = all(len(s.paras) <= CAPTION_PARAS for s in others)       # a cover's lines, not a block of bullets
    if title is not None and not c["tables"] and (
            (title.ph == "ctrTitle" and c["subtitle"] is not None and len(pictures) <= 1)
            or (index == 0 and not c["figs"] and len(c["decor"]) <= 1 and short)):          # a cover: at most a small picture
        return "title"
    if title is not None and 1 <= len(c["figs"]) <= 3 and not c["decor"] and not c["tables"] and (
            not others or (len(others) == 1 and len(others[0].paras) <= CAPTION_PARAS)) and one_row([s.box for s in c["figs"]]):
        return "figure"
    if title is not None and not pictures and not c["tables"] and len(others) == 1 and c["cite"] is None:
        return "text"
    return "free"


def _slide(b: _Build, slide: Slide, index: int, sid: str, ids: _Ids, section: str | None) -> CommentedMap:
    c = _classify(b, slide)
    template = _template(slide, index, c)
    out = CommentedMap()
    out["id"] = sid
    out["template"] = template
    if section:
        out["section"] = section
    if slide.hidden:
        out["hidden"] = True
    title = _text_of(c["title"]) if c["title"] is not None else ""
    if template == "title":
        out["title"] = _scalar(title)
        rest = [s for s in c["others"] + ([c["cite"]] if c["cite"] else [])]
        sub = c["subtitle"] or max((s for s in rest if s is not c["subtitle"]),
                                   key=lambda s: max((p.size or 0) for p in s.paras), default=None)
        if sub is not None:
            out["subtitle"] = _scalar(_text_of(sub))
        byline = [_text_of(s) for s in _reading_order([s for s in rest if s is not sub])]
        if c["figs"]:                                          # a small picture is no hero: it stays small, as an extra
            hero = _plain_file(b, c["figs"][0], sid)
            if hero:
                out["hero"] = hero
        if byline:
            out["byline"] = _scalar("\n".join(byline))
        tall = _tall_title(title, "subtitle" in out, "hero" in out)
        if tall:
            out["boxes"] = tall
        extras = CommentedSeq()
        used = set(RESERVED_IDS)
        for shape in c["decor"]:
            _image_extra(b, shape, sid, extras, used)
        if extras:
            out["extras"] = extras
    else:
        if title:
            out["title"] = _scalar(title)
        figures = CommentedSeq()
        boxes = CommentedMap()
        used = set(RESERVED_IDS)
        shown = sorted(c["figs"], key=lambda s: s.box[0]) if template == "figure" else c["figs"]   # left to right in the row
        for shape in shown:
            record = _figure(b, shape, sid, ids)
            if record is None:
                continue
            fid, n = record["id"], 2
            while fid in used:
                fid, n = f"{record['id']}-{n}", n + 1
            used.add(fid)
            fig = CommentedMap()
            fig["id"] = fid
            fig["src"] = record["src"]
            if shape.crop:
                fig["crop"] = _flow(shape.crop)
            figures.append(fig)
            if template == "free" and shape.box is not None:
                boxes[fid] = b.box(shape.box)
        if template == "text":
            body = CommentedSeq()
            for p in c["others"][0].paras:
                body.append(_fmap(text=p.text, level=p.level + 1) if p.level > 0 else _scalar(p.text))
            out["body"] = body
            if any(p.level > 0 for p in c["others"][0].paras):
                b.count("levels")
        if figures:
            out["figures"] = figures
        if template == "figure" and c["others"]:
            out["takeaway"] = _scalar(_text_of(c["others"][0]))
        if c["cite"] is not None:
            out["cite"] = _scalar(" ".join(p.text for p in c["cite"].paras))
        extras = CommentedSeq()
        styles = CommentedMap()
        if template == "free":
            _free_extras(b, slide, sid, c, extras, used)
            if _statement(b, c["title"]):                       # the sentence is the slide: where it was, as big as it was
                boxes["title"] = b.box(c["title"].box, c["title"].inset)
                styles["title"] = _title_style(b, c["title"].paras)
                b.count("statements")
        if boxes:
            out["boxes"] = boxes
        if styles:
            out["styles"] = styles
        if extras:
            out["extras"] = extras
    if slide.notes.strip():
        out["notes"] = _scalar(slide.notes)
        b.count("notes")
    for s in c["other"]:
        b.dropped[s.what] = b.dropped.get(s.what, 0) + 1
    if slide.builds:
        b.say(sid, "its animations are not imported: every element shows from the start (add steps in livedeck)")
    for m in slide.messages:
        b.say(sid, m)
    b.count(template)
    return out


def _tall_title(title: str, has_subtitle: bool, has_hero: bool) -> CommentedMap | None:
    """The title template's title box holds two lines; a title of three or more (the file breaks its lines) gets a
    taller box and the subtitle moves down under it, so the two do not overlap (the lint still says to shorten it)."""
    lines = title.count("\n") + 1
    if lines <= 2 or has_hero:
        return None
    role = THEME["roles"]["display"]
    base = layout.title_slide_boxes(THEME, False)
    height = math.ceil(lines * role["size"] * role["leading"])
    boxes = CommentedMap()
    boxes["title"] = _flow([base["title"][0], base["title"][1], base["title"][2], height])
    if has_subtitle:
        boxes["subtitle"] = _flow([base["subtitle"][0], base["title"][1] + height, base["subtitle"][2], base["subtitle"][3]])
    return boxes


def _image_extra(b: _Build, shape: Shape, sid: str, extras: CommentedSeq, used: set) -> None:
    """A picture that is not a figure (a rule, a connector, an icon, a decoration) as an image extra at its box."""
    src = _plain_file(b, shape, sid)
    if src is None or shape.box is None:
        return
    n, out = 1, "pic1"
    while out in used:
        n += 1
        out = f"pic{n}"
    used.add(out)
    e = CommentedMap()
    e["id"] = out
    e["type"] = "image"
    e["src"] = src
    e["box"] = b.box(shape.box)
    if shape.crop:
        e["crop"] = _flow(shape.crop)
    extras.append(e)
    b.count("decorations")


def _free_extras(b: _Build, slide: Slide, sid: str, c: dict, extras: CommentedSeq, used: set) -> None:
    """A free slide's texts, tables and decorative pictures as extras at their boxes, in the slide's z-order."""
    keep = set(map(id, ([c["subtitle"]] if c["subtitle"] is not None else []) + c["others"] + c["decor"] + c["tables"]))
    n_text = n_table = 0

    def fresh(base: str) -> str:
        out, n = base, 2
        while out in used:
            out, n = f"{base}-{n}", n + 1
        used.add(out)
        return out

    for shape in slide.shapes:
        if id(shape) not in keep:
            continue
        if shape.kind == "text":
            if shape.box is None:
                b.say(sid, f"text {shape.name!r} has no position; it is placed in the content band")
                box = _flow([48, 116, 864, 312])
            else:
                box = b.box(shape.box, shape.inset)
            n_text += 1
            e = CommentedMap()
            e["id"] = fresh(f"text{n_text}")
            e["type"] = "text"
            e["text"] = _scalar(_text_of(shape))
            e["box"] = box
            e["style"] = _style(b, shape.paras)
            extras.append(e)
            if any(p.level > 0 for p in shape.paras):
                b.count("levels")
        elif shape.kind == "picture":
            _image_extra(b, shape, sid, extras, used)
        elif shape.kind == "table":
            n_table += 1
            b.count("tables")
            for cell in shape.cells:
                e = CommentedMap()
                e["id"] = fresh(f"table{n_table}-r{cell['row'] + 1}c{cell['col'] + 1}")
                e["type"] = "text"
                e["text"] = _scalar("\n".join(p.text for p in cell["paras"]))
                e["box"] = b.box(cell["box"], cell["inset"])
                e["style"] = _style(b, cell["paras"])
                extras.append(e)


def build(pres: Presentation, out_dir: Path) -> tuple[CommentedMap, dict]:
    """The deck document for a presentation, its figure cache folders and plain files written under
    ``out_dir/figures/``; returns (document, report)."""
    w, h = pres.page
    k = min(PAGE[0] / w, PAGE[1] / h)
    b = _Build(pres=pres, out_dir=Path(out_dir), k=k, ox=(PAGE[0] - w * k) / 2, oy=(PAGE[1] - h * k) / 2)
    doc = CommentedMap()
    doc["livedeck"] = 1
    first_title = next((_text_of(s) for sl in pres.slides for s in sl.shapes
                        if s.kind == "text" and s.ph in ("title", "ctrTitle")), None)
    meta = CommentedMap()
    meta["title"] = (first_title or pres.path.stem).replace("\n", " ")
    meta["imported_from"] = _home(pres.path)
    meta["imported"] = dt.date.today().isoformat()
    doc["meta"] = meta
    slide_ids = _Ids()
    sids = []
    for index, slide in enumerate(pres.slides):
        title = next((_text_of(s) for s in slide.shapes if s.kind == "text" and s.ph in ("title", "ctrTitle")), "")
        sids.append(slide_ids.make(slug(title), f"slide{slide.order}"))
    section_of: dict[str, str] = {}
    agenda = CommentedSeq()
    agenda_ids = _Ids(slide_ids.taken)
    for name, keys in pres.sections:
        if not any(sl.key in keys for sl in pres.slides):
            continue
        aid = agenda_ids.make(slug(name, words=4), "section")
        agenda.append(_fmap(id=aid, text=name or aid))
        for key in keys:
            section_of[key] = aid
    if agenda:
        doc["agenda"] = agenda
    ids = _Ids(slide_ids.taken | agenda_ids.taken | RESERVED_IDS)
    slides = CommentedSeq()
    try:
        for index, (slide, sid) in enumerate(zip(pres.slides, sids)):
            slides.append(_slide(b, slide, index, sid, ids, section_of.get(slide.key)))
    finally:
        if b.tmp is not None:
            import shutil
            shutil.rmtree(b.tmp, ignore_errors=True)
    doc["slides"] = slides
    report = {"slides": len(slides), "hidden": sum(1 for s in pres.slides if s.hidden), "sections": len(agenda),
              "page": [round(w, 1), round(h, 1)], "scale": round(k, 4), "counts": b.counts, "dropped": b.dropped,
              "figures": [r for r in b.figures.values() if r], "messages": b.messages, "generator": pres.generator}
    return doc, report
