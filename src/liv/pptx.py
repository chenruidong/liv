"""Import a .pptx (PowerPoint, Google Slides, Keynote or Claude Slides export) into a liv deck.

    liv import TALK.pptx -o DECK [--map]   (importer.import_file dispatches here by the file's suffix)

The file is read with the standard library alone (``zipfile`` + ``xml.etree``) and never executed: no macro, no
linked file, no DTD (a part that declares one is refused). :func:`read` gives a description of the presentation: slide
size, order, hidden slides, sections, every shape with its box in pt, its geometry (preset, corners, a custom path),
fill (solid, gradient), outline (colour, width, dash, arrow heads), shadow, rotation and style references; text
paragraphs with level, size, weight, typeface, colour, alignment, line spacing, bullets, margins and spacing, each from the
run, the paragraph, the shape, the layout's and the master's placeholders, the master's text styles and the default text
style, through the master's colour map; pictures with their media part, crop and alt text, tables with their cell
fills, speaker notes, each slide's background (its own, the layout's, the master's), what the layout and master draw on
every slide, the typefaces the file embeds (EOT decoded to TrueType) and the theme's colours, typefaces and line and effect
styles. :func:`build` writes the deck:

- by default every slide as it is (pptx_faithful.py, DESIGN 25): ``free`` slides whose texts, shapes and pictures sit at
  their boxes in the file's z-order, ``theme.yaml`` with the typefaces, palette, title band and page number;
- with ``faithful=False`` (``--map``) the slides are mapped onto the templates (DESIGN 24):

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

Sizes are scaled with the page (``min(960 / width, 540 / height)``, the page centred). Text is never shrunk (a recorded
autofit is ignored); the source's line spacing (exact points, or a percentage of a single line) becomes the text's
``leading``; notes hold the speaker notes, word for word.

Every picture that is not decoration (not thin, not small, not marked decorative, not repeated on its slide) becomes a figure in the **figure cache** (``figures/<id>/``, cache.py,
docs/CONTRACT.md §8): ``original.<ext>`` and ``figure.<ext>`` are the picture, ``figure.yaml`` records where it was
found (``source: {presentation, part, sha256, ...}``, no ``path``: it has no file of its own, so it is never stale)
and leaves ``code``, ``data`` and ``python`` empty, ``draw.py`` is the skeleton. Nothing looks for its code. A person
or an agent who knows the script fills those in, and ``liv fig`` then redraws the figure from code; until then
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
import shutil
import subprocess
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
    "asvg": "http://schemas.microsoft.com/office/drawing/2016/SVG/main",
    "dgm": "http://schemas.openxmlformats.org/drawingml/2006/diagram",
    "dsp": "http://schemas.microsoft.com/office/drawing/2008/diagram",
}
A, P = "{%s}" % NS["a"], "{%s}" % NS["p"]
DSP = "{%s}" % NS["dsp"]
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
"""A title this large that does not fit liv's title band is a statement (a quote, a one-line slide): it keeps its
own box and type on a free slide, instead of moving to the top of an empty page."""
SOURCE_RE = re.compile(r"^\s*(sources?|(image |photo |figure )?credits?)\s*[:：]", re.I)
"""A one-paragraph text starting like this is the slide's source line: it becomes the cite."""
SHOWN = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")
CONVERT = (".tif", ".tiff", ".bmp")
"""Formats a browser cannot show that Pillow turns into PNG."""
VECTOR_CONVERT = (".emf", ".wmf", ".pdf")
"""Vector formats converted to PNG when LibreOffice (soffice) or pdftoppm is available."""
RESERVED_IDS = frozenset({"title", "subtitle", "byline", "hero", "takeaway", "cite", "number", "body", "hint"})
SKIPPED_PH = ("sldNum", "dt", "ftr")
"""Placeholders the layout fills (page number, date, footer): liv numbers its own pages."""


class PptxError(Exception):
    """The file is not a presentation liv can read."""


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
    font: str | None = None            # the first run's typeface (a:latin), None: nothing says
    color: str | None = None           # the first run's solid colour, "#rrggbb", None: nothing says
    spacing: float | None = None       # letter spacing in pt (rPr spc), None: not set
    mixed: bool = False                # runs of this paragraph differ in colour, font, weight or size
    bullet: str | None = None          # the bullet's text ("•", "1.", ...); "" when the file says none; None: nothing says
    marl: float | None = None          # left margin of the paragraph (pt), None: nothing says
    indent: float | None = None        # first line's offset from it (pt, negative: a hanging bullet)
    before: float | None = None        # space above (pt)
    after: float | None = None         # space below (pt)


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
    geom: str | None = None            # preset geometry (rect, roundRect, ellipse, line, ...)
    radius: float = 0.0                # roundRect: corner radius as a fraction of the shorter side
    fill: str | None = None            # solid fill, "#rrggbb" or "rgba(...)", None: no fill
    line: tuple | None = None          # (colour, width pt) of the outline, None: none
    anchor: str | None = None          # text anchor: t | ctr | b
    nowrap: bool = False               # bodyPr wrap="none"
    rot: float = 0.0
    flip: tuple = (False, False)
    path: tuple | None = None          # custGeom: (SVG path data, path width, path height) of its first path
    shadow: list | None = None         # outer shadow [dx, dy, blur, colour] (pt)
    adj: dict = field(default_factory=dict)        # the preset geometry's adjustments {adj: 16667, adj1: ...} (guide values)
    decor: bool = False                # drawn by the slide's layout or master, not by the slide
    defaults: dict = field(default_factory=dict)   # skip: the style a placeholder's text would have (page number)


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
    background: dict | None = None     # {"fill": css colour or gradient | None, "image": media part | None}
    decor: list = field(default_factory=list)      # shapes of the layout and master that show on this slide, bottom first


@dataclass
class Presentation:
    path: Path
    page: tuple                        # (width, height) pt
    slides: list
    sections: list                     # [(name, [sldId, ...])]
    media: dict                        # zip part -> bytes, for every picture
    generator: str = ""
    fonts: list = field(default_factory=list)   # embedded typefaces: [{family, weight, italic, data}] (TrueType bytes)
    scheme: dict = field(default_factory=dict)  # the theme's colours {dk1: "#rrggbb", ...}
    theme: dict = field(default_factory=dict)   # theme_info(): colors, fonts {major, minor}, line_widths, shadows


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
            raise PptxError(f"{name} is {info.file_size >> 20} MB; liv reads no part over {MAX_PART >> 20} MB")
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
        raise PptxError(f"{name} declares a DTD or entities; liv reads none")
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

    def __init__(self, layout, master, master_styles, defaults, style_els: dict | None = None, default_el=None):
        self.layout = self._index(layout)
        self.master = self._index(master)
        self.styles = master_styles
        self.defaults = defaults
        self.style_els = style_els or {}
        self.default_el = default_el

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
        layout = next((el for (lt, li), el in self.layout if idx is not None and li == idx), None)
        if layout is None:
            layout = next((el for (lt, li), el in self.layout if lt == t or ALIAS.get(lt, lt) == ALIAS.get(t, t)), None)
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

    def lists(self, key) -> list:
        """The style lists a text inherits from, nearest first: the layout's and the master's placeholder (lstStyle), the
        master's text style for this kind of text (title, body, other), the presentation's default text style."""
        out = []
        for el in self.chain(key):
            body = el.find("p:txBody", NS)
            out.append(body.find("a:lstStyle", NS) if body is not None else None)
        kind = "other" if key is None else "title" if key[0] in ("title", "ctrTitle") else "body"
        out.append(self.style_els.get(kind))
        out.append(self.default_el)
        return out

    def bodyprs(self, key) -> list:
        out = []
        for el in self.chain(key):
            body = el.find("p:txBody", NS)
            if body is not None and body.find("a:bodyPr", NS) is not None:
                out.append(body.find("a:bodyPr", NS))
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


AUTONUM = {"arabicPeriod": "{n}.", "arabicParenR": "{n})", "arabicParenBoth": "({n})", "arabicPlain": "{n}",
           "alphaLcPeriod": "{a}.", "alphaUcPeriod": "{A}.", "alphaLcParenR": "{a})", "romanLcPeriod": "{i}.", "romanUcPeriod": "{I}."}


def _roman(n: int) -> str:
    out = ""
    for value, sym in ((1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"), (50, "l"), (40, "xl"),
                       (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")):
        while n >= value:
            out, n = out + sym, n - value
    return out


def _numbered(kind: str, n: int) -> str:
    letter = chr(ord("a") + (n - 1) % 26)
    return AUTONUM.get(kind, "{n}.").format(n=n, a=letter, A=letter.upper(), i=_roman(n), I=_roman(n).upper())


def _inherited(ppr, lists: list, level: int, getter):
    """The first value ``getter`` finds on the paragraph's own properties, then on each style list's level."""
    if ppr is not None:
        v = getter(ppr)
        if v is not None:
            return v
    for lst in lists:
        lv = lst.find(f"a:lvl{level + 1}pPr", NS) if lst is not None else None
        if lv is not None:
            v = getter(lv)
            if v is not None:
                return v
    return None


def _bullet_of(ppr):
    if ppr.find("a:buNone", NS) is not None:
        return ""
    ch = ppr.find("a:buChar", NS)
    if ch is not None and ch.get("char"):
        return ch.get("char")
    an = ppr.find("a:buAutoNum", NS)
    if an is not None:
        return f"auto:{an.get('type') or 'arabicPeriod'}:{an.get('startAt') or 1}"
    return None


def _spacing_of(tag: str, ppr, size: float | None):
    node = ppr.find(f"a:{tag}", NS)
    if node is None:
        return None
    try:
        pts, pct = node.find("a:spcPts", NS), node.find("a:spcPct", NS)
        if pts is not None:
            return int(pts.get("val")) / 100
        if pct is not None:
            return int(pct.get("val")) / 100000 * (size or 18.0)         # of the text size (ECMA-376 21.1.2.2.10)
    except (TypeError, ValueError):
        return None
    return None


def _paras(body, chain_sizes: list[dict], notes: bool = False, scheme: dict | None = None, fonts: dict | None = None,
           lists: list | None = None) -> list[Para]:
    """The paragraphs of an a:txBody / p:txBody with their level, size (the largest run's, else inherited), bold,
    italic, alignment, typeface, colour, bullet, margins and spacing, each from the paragraph or run, else from the
    layout's and master's text styles (``lists``).  Fields (slide numbers, dates) are skipped; a:br is a line break.
    Audience text loses the spaces at the ends of its lines and its empty paragraphs; ``notes`` keeps indentation
    and empty paragraphs."""
    if body is None:
        return []
    scheme, fonts = scheme or {}, fonts or {}
    own_list = body.find("a:lstStyle", NS)
    own = _lvl_sizes(own_list)
    chain = [own_list] + list(lists or [])
    out = []
    counters: dict[int, int] = {}
    pending_gap = 0.0

    def face(f):
        return fonts.get("minor" if f == "+mn-lt" else "major") if f in ("+mn-lt", "+mj-lt") else f

    def ps_style(f: str | None) -> tuple[bool, bool]:
        if not f or "-" not in f:
            return False, False
        suf = f.rsplit("-", 1)[1].lower()
        return ("bold" in suf or "black" in suf or "heavy" in suf), ("italic" in suf or "oblique" in suf)

    def rdef(level, getter):
        for lst in chain:
            lv = lst.find(f"a:lvl{level + 1}pPr/a:defRPr", NS) if lst is not None else None
            if lv is not None:
                v = getter(lv)
                if v is not None:
                    return v
        return None

    for p in body.findall("a:p", NS):
        ppr = p.find("a:pPr", NS)
        try:
            level = max(0, min(8, int(ppr.get("lvl", 0)))) if ppr is not None else 0
        except ValueError:
            level = 0
        parts, sizes, bold, italic = [], [], [], []
        runfonts, runcolors, runspc = [], [], []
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
                    b = rpr.get("b") if rpr is not None else None
                    i_ = rpr.get("i") if rpr is not None else None
                    lat = rpr.find("a:latin", NS) if rpr is not None else None
                    f = lat.get("typeface") if lat is not None else None
                    resolved_font = face(f or rdef(level, lambda d: (d.find("a:latin", NS).get("typeface")
                                                                     if d.find("a:latin", NS) is not None else None)))
                    runfonts.append(resolved_font)
                    ps_b, ps_i = ps_style(f)
                    b_eff = b if b is not None else rdef(level, lambda d: d.get("b"))
                    i_eff = i_ if i_ is not None else rdef(level, lambda d: d.get("i"))
                    bold.append((b_eff in ("1", "true")) if b_eff is not None else ps_b)
                    italic.append((i_eff in ("1", "true")) if i_eff is not None else ps_i)
                    col = solid_color(rpr, scheme) if rpr is not None else None
                    runcolors.append(col or rdef(level, lambda d: solid_color(d, scheme)))
                    try:
                        runspc.append(int(rpr.get("spc")) / 100 if rpr is not None and rpr.get("spc") else None)
                    except ValueError:
                        runspc.append(None)
            elif tag == "br":
                parts.append("\n")
        text = clean_text("".join(parts))
        if not notes:
            text = "\n".join(line.strip() for line in text.split("\n")).strip("\n")
        if not text.strip():
            if notes:
                out.append(Para(text=""))
            elif out and lists is not None:
                # Preserve intentional blank paragraphs between non-empty paragraphs as vertical space before the next line.
                end_pr = p.find("a:endParaRPr", NS)
                esize = None
                if end_pr is not None and end_pr.get("sz"):
                    try:
                        esize = int(end_pr.get("sz")) / 100
                    except ValueError:
                        esize = None
                if esize is None:
                    for c in [own] + chain_sizes:
                        if level in c:
                            esize = c[level]
                            break
                if esize is None:
                    esize = out[-1].size or 18.0
                eleading = _leading(ppr, esize, chain, level) or LINE_PCT
                ebef = _inherited(ppr, chain, level, lambda lv: _spacing_of("spcBef", lv, esize)) or 0.0
                eaft = _inherited(ppr, chain, level, lambda lv: _spacing_of("spcAft", lv, esize)) or 0.0
                pending_gap += esize * eleading + ebef + eaft
            continue
        size = max(sizes) if sizes else None
        if size is None:
            for c in [own] + chain_sizes:
                if level in c:
                    size = c[level]
                    break
        algn = _inherited(ppr, chain, level, lambda lv: lv.get("algn")) if lists is not None else (ppr.get("algn") if ppr is not None else None)
        para = Para(text=text, level=level, size=size, bold=bool(bold) and all(bold), italic=bool(italic) and all(italic),
                    align={"ctr": "center", "r": "right"}.get(algn or "", None), leading=_leading(ppr, size, chain, level),
                    font=next((f for f in runfonts if f), None), color=next((c for c in runcolors if c), None),
                    spacing=next((v for v in runspc if v), None),
                    mixed=len(set(runfonts)) > 1 or len(set(runcolors)) > 1 or len(set(bold)) > 1 or len(set(italic)) > 1
                    or len(set(sizes)) > 1)
        if lists is not None and not notes:
            bullet = _inherited(ppr, chain, level, _bullet_of)
            if bullet and bullet.startswith("auto:"):
                _, kind, start = bullet.split(":")
                n = counters.get(level, int(start) - 1) + 1
                counters[level] = n
                bullet = _numbered(kind, n)
            else:
                counters.pop(level, None)
            for deeper in [k for k in counters if k > level]:
                counters.pop(deeper)
            para.bullet = bullet
            marl = _inherited(ppr, chain, level, lambda lv: lv.get("marL"))
            ind = _inherited(ppr, chain, level, lambda lv: lv.get("indent"))
            para.marl = _emu(marl) if marl is not None else None
            para.indent = _emu(ind) if ind is not None else None
            para.before = _inherited(ppr, chain, level, lambda lv: _spacing_of("spcBef", lv, size))
            if pending_gap > 0:
                para.before = (para.before or 0.0) + pending_gap
                pending_gap = 0.0
            para.after = _inherited(ppr, chain, level, lambda lv: _spacing_of("spcAft", lv, size))
        out.append(para)
    return out


def _leading(ppr, size: float | None, chain: list | None = None, level: int = 0) -> float | None:
    """A paragraph's line spacing (``a:lnSpc``) as a multiple of its font size: exact points are divided by the size
    (``spcPts``), a percentage is a percentage of a single line (``spcPct``, :data:`LINE_PCT`).  From the paragraph,
    else from the style lists (``chain``).  None when the file sets none; never under 1 (lines do not overlap) or over 3."""
    def of(node):
        if node is None:
            return None
        pts, pct = node.find("a:spcPts", NS), node.find("a:spcPct", NS)
        if pts is not None:
            return int(pts.get("val")) / 100 / (size or 18.0)
        if pct is not None:
            return int(pct.get("val")) / 100000 * LINE_PCT
        return None
    try:
        value = _inherited(ppr, chain or [], level, lambda lv: of(lv.find("a:lnSpc", NS)))
    except (TypeError, ValueError):
        return None
    return None if value is None else round(min(max(value, 1.0), 3.0), 2)


def _inset(body, inherited: list | None = None) -> tuple:
    """A text's insets (l, t, r, b in pt): its bodyPr, else the layout's and the master's placeholder, else the defaults."""
    prs = [body.find("a:bodyPr", NS) if body is not None else None] + list(inherited or [])

    def get(k, d):
        for pr in prs:
            if pr is not None and pr.get(k) is not None:
                return _emu(pr.get(k), d)
        return d
    return (get("lIns", 7.2), get("tIns", 3.6), get("rIns", 7.2), get("bIns", 3.6))


SCHEME = {"tx1": "dk1", "bg1": "lt1", "tx2": "dk2", "bg2": "lt2"}
PRESET_COLORS = {"black": "#000000", "white": "#ffffff", "red": "#ff0000", "green": "#008000", "blue": "#0000ff",
                 "yellow": "#ffff00", "gray": "#808080", "grey": "#808080", "orange": "#ffa500"}
COLOR_TAGS = ("srgbClr", "schemeClr", "sysClr", "prstClr", "scrgbClr", "hslClr")


def theme_info(z: "_Zip", part: str | None = None) -> dict:
    """What a theme part (or the first theme part when ``part`` is None) gives: ``colors`` (dk1 ... accent6 as "#rrggbb"),
    ``fonts`` ({major, minor} typefaces), ``line_widths`` (pt, one per line style) and ``shadows`` (one per effect style:
    [dx, dy, blur, colour] or None)."""
    info: dict = {"colors": {}, "fonts": {}, "line_widths": [], "shadows": []}
    name = part if (part and part in z.names) else next(
        (n for n in sorted(z.names) if n.startswith("ppt/theme/theme") and n.endswith(".xml")), None)
    if name is None:
        return info
    root = z.xml(name)
    scheme = root.find(".//a:clrScheme", NS)
    if scheme is not None:
        for el in scheme:
            c = el[0] if len(el) else None
            if c is not None:
                info["colors"][_local(el.tag)] = "#" + (c.get("val") if _local(c.tag) == "srgbClr" else c.get("lastClr") or "000000")
    for kind in ("major", "minor"):
        lat = root.find(f".//a:fontScheme/a:{kind}Font/a:latin", NS)
        if lat is not None and lat.get("typeface"):
            info["fonts"][kind] = lat.get("typeface")
    for ln in root.findall(".//a:fmtScheme/a:lnStyleLst/a:ln", NS):
        info["line_widths"].append(_emu(ln.get("w"), 1.0))
    for st in root.findall(".//a:fmtScheme/a:effectStyleLst/a:effectStyle", NS):
        info["shadows"].append(shadow_of(st.find("a:effectLst", NS), info["colors"]))
    return info


CLR_ALIASES = ("bg1", "tx1", "bg2", "tx2")


def with_clrmap(colors: dict, mapping: dict | None) -> dict:
    """The theme's colours plus bg1, tx1, bg2, tx2 as a colour map (``p:clrMap`` of the master, ``a:overrideClrMapping`` of
    a layout or slide) says: a dark master maps tx1 to lt1 and bg1 to dk1."""
    out = dict(colors)
    for alias in CLR_ALIASES:
        target = (mapping or {}).get(alias) or SCHEME.get(alias)
        if colors.get(target):
            out[alias] = colors[target]
    return out


def css_color(c, scheme: dict, ph: str | None = None) -> str | None:
    """A colour choice element (srgbClr, schemeClr, sysClr, prstClr) with its transforms (lumMod, lumOff, satMod, tint,
    shade, alpha) as "#rrggbb" or "rgba(r, g, b, a)"; ``ph`` is the colour a ``phClr`` stands for."""
    import colorsys
    kind = _local(c.tag)
    if kind == "srgbClr":
        base = "#" + (c.get("val") or "000000")
    elif kind == "schemeClr":
        key = c.get("val") or ""
        base = ph if key == "phClr" and ph else scheme.get(key) or scheme.get(SCHEME.get(key, key))
    elif kind == "sysClr":
        base = "#" + (c.get("lastClr") or "000000")
    elif kind == "prstClr":
        base = PRESET_COLORS.get((c.get("val") or "").lower())
    else:
        base = None
    if not base or len(base) != 7:
        return None
    try:
        r, g, b = (int(base[k:k + 2], 16) for k in (1, 3, 5))
    except ValueError:
        return None
    alpha = 1.0
    for mod in c:
        tag, raw = _local(mod.tag), mod.get("val")
        try:
            v = int(raw) / 100000
        except (TypeError, ValueError):
            continue
        if tag in ("lumMod", "lumOff", "satMod", "satOff"):
            h, l, sat = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
            if tag == "lumMod":
                l *= v
            elif tag == "lumOff":
                l += v
            elif tag == "satMod":
                sat *= v
            else:
                sat += v
            r, g, b = (round(max(0, min(1, x)) * 255) for x in colorsys.hls_to_rgb(h, max(0, min(1, l)), max(0, min(1, sat))))
        elif tag in ("tint", "shade"):                    # PowerPoint mixes with white or black in linear light
            def lin(x):
                x /= 255
                return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4

            def srgb(x):
                x = max(0.0, min(1.0, x))
                return round(255 * (x * 12.92 if x <= 0.0031308 else 1.055 * x ** (1 / 2.4) - 0.055))
            r, g, b = (srgb(lin(x) * v + (1 - v) if tag == "tint" else lin(x) * v) for x in (r, g, b))
        elif tag == "alpha":
            alpha = v
    if alpha < 0.999:
        return f"rgba({r}, {g}, {b}, {alpha:.3f})"
    return f"#{r:02x}{g:02x}{b:02x}"


def _color_child(parent):
    return next((c for c in parent if _local(c.tag) in COLOR_TAGS), None) if parent is not None else None


def solid_color(parent, scheme: dict) -> str | None:
    """The colour of an element's solidFill child, else None."""
    sf = parent.find("a:solidFill", NS) if parent is not None else None
    c = _color_child(sf)
    return css_color(c, scheme) if c is not None else None


def gradient_css(grad, scheme: dict, ph: str | None = None) -> str | None:
    """A gradFill as a CSS gradient: linear (OOXML 0 deg runs left to right, clockwise; CSS 90 deg does) or radial."""
    stops = []
    for gs in grad.findall("a:gsLst/a:gs", NS):
        c = _color_child(gs)
        col = css_color(c, scheme, ph) if c is not None else None
        try:
            pos = int(gs.get("pos")) / 1000
        except (TypeError, ValueError):
            continue
        if col:
            stops.append((pos, col))
    if len(stops) < 2:
        return stops[0][1] if stops else None
    stops.sort()
    body = ", ".join(f"{col} {pos:g}%" for pos, col in stops)
    path = grad.find("a:path", NS)
    if path is not None and path.get("path") in ("circle", "rect", "shape"):
        return f"radial-gradient(circle at center, {body})"
    lin = grad.find("a:lin", NS)
    try:
        ang = int(lin.get("ang")) / 60000 if lin is not None and lin.get("ang") else 0.0
    except ValueError:
        ang = 0.0
    return f"linear-gradient({(ang + 90) % 360:g}deg, {body})"


def fill_of(sp, scheme: dict, ph: str | None = None) -> tuple[str, str | None]:
    """How a shape properties element fills: ("none", None), ("set", css) or ("unset", None) when it says nothing."""
    if sp is None:
        return "unset", None
    if sp.find("a:noFill", NS) is not None:
        return "none", None
    sf = sp.find("a:solidFill", NS)
    if sf is not None:
        c = _color_child(sf)
        return "set", css_color(c, scheme, ph) if c is not None else None
    gf = sp.find("a:gradFill", NS)
    if gf is not None:
        return "set", gradient_css(gf, scheme, ph)
    pf = sp.find("a:pattFill", NS)
    if pf is not None:
        c = _color_child(pf.find("a:fgClr", NS))
        return "set", css_color(c, scheme, ph) if c is not None else None
    if sp.find("a:blipFill", NS) is not None:
        return "set", None
    return "unset", None


def shadow_of(effects, scheme: dict, ph: str | None = None) -> list | None:
    """The outer shadow of an effectLst as [dx, dy, blur, colour] (pt), else None."""
    sh = effects.find("a:outerShdw", NS) if effects is not None else None
    if sh is None:
        return None
    c = _color_child(sh)
    col = css_color(c, scheme, ph) if c is not None else None
    if not col:
        return None
    try:
        dist, ang = _emu(sh.get("dist")), int(sh.get("dir") or 0) / 60000
    except ValueError:
        return None
    blur = _emu(sh.get("blurRad"))
    return [round(dist * math.cos(math.radians(ang)), 2), round(dist * math.sin(math.radians(ang)), 2), round(blur, 2), col]


def _cust_path(cust) -> tuple | None:
    """A custom geometry's first path as SVG path data in the path's own units: (d, w, h).  moveTo, lnTo, cubicBezTo,
    quadBezTo, arcTo (as an SVG elliptical arc) and close; None when it holds anything else or nothing."""
    path = cust.find("a:pathLst/a:path", NS)
    if path is None:
        return None
    try:
        w, h = float(path.get("w") or 0), float(path.get("h") or 0)
    except ValueError:
        return None
    if w <= 0 or h <= 0:
        return None
    d: list[str] = []
    cur = (0.0, 0.0)

    def pt(el):
        return float(el.get("x")), float(el.get("y"))

    try:
        for cmd in path:
            tag = _local(cmd.tag)
            pts = [pt(e) for e in cmd.findall("a:pt", NS)]
            if tag == "moveTo":
                cur = pts[0]
                d.append("M%g %g" % cur)
            elif tag == "lnTo":
                cur = pts[0]
                d.append("L%g %g" % cur)
            elif tag == "cubicBezTo":
                d.append("C%g %g %g %g %g %g" % (*pts[0], *pts[1], *pts[2]))
                cur = pts[2]
            elif tag == "quadBezTo":
                d.append("Q%g %g %g %g" % (*pts[0], *pts[1]))
                cur = pts[1]
            elif tag == "arcTo":
                wr, hr = float(cmd.get("wR")), float(cmd.get("hR"))
                st, sw = float(cmd.get("stAng")) / 60000, float(cmd.get("swAng")) / 60000
                cx, cy = cur[0] - wr * math.cos(math.radians(st)), cur[1] - hr * math.sin(math.radians(st))
                end = (cx + wr * math.cos(math.radians(st + sw)), cy + hr * math.sin(math.radians(st + sw)))
                d.append("A%g %g 0 %d %d %.3f %.3f" % (wr, hr, 1 if abs(sw) > 180 else 0, 1 if sw > 0 else 0, *end))
                cur = end
            elif tag == "close":
                d.append("Z")
            else:
                return None
    except (TypeError, ValueError, IndexError):
        return None
    return (" ".join(d), w, h) if d else None


class _SlideReader:
    def __init__(self, z: _Zip, part: str, inherit: _Inherit, media: dict, messages: list, tinfo: dict | None = None,
                 decor: bool = False):
        self.z, self.part, self.inherit, self.media_out, self.messages = z, part, inherit, media, messages
        self.tinfo = tinfo or {}
        self.scheme, self.fonts = self.tinfo.get("colors", {}), self.tinfo.get("fonts", {})
        self.decor = decor                  # reading a layout or master: its placeholders are prompts, not shapes of the page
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
                res = self.frame(el, tf)
                if isinstance(res, list):
                    out.extend(res)
                else:
                    out.append(res)
            elif tag == "cxnSp":
                out.append(self.connector(el, tf))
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

    def defaults(self, key, own_list=None) -> dict:
        """The style a placeholder's text has when it says nothing: size, typeface, colour, alignment (page numbers)."""
        lists = [own_list] + self.inherit.lists(key)
        size = None
        for c in self.inherit.sizes(key):
            if 0 in c:
                size = c[0]
                break
        face = _inherited(None, lists, 0, lambda lv: lv.find("a:defRPr/a:latin", NS).get("typeface")
                          if lv.find("a:defRPr/a:latin", NS) is not None else None)
        face = self.fonts.get("minor" if face == "+mn-lt" else "major") if face in ("+mn-lt", "+mj-lt") else face
        color = _inherited(None, lists, 0, lambda lv: solid_color(lv.find("a:defRPr", NS), self.scheme)
                           if lv.find("a:defRPr", NS) is not None else None)
        algn = _inherited(None, lists, 0, lambda lv: lv.get("algn"))
        return {"size": size, "font": face or self.fonts.get("minor"), "color": color, "align": algn}

    def shape(self, el, tf: _Transform) -> Shape:
        key = _ph(el)
        name = self.name(el)
        if key is not None and key[0] in SKIPPED_PH:
            body = el.find("p:txBody", NS)
            return Shape("skip", name=name, ph=key[0], box=self.box(el, tf, key),
                         defaults=self.defaults(key, body.find("a:lstStyle", NS) if body is not None else None))
        if self.decor and key is not None:
            return Shape("skip", name=name, ph=key[0])
        if el.find("p:spPr/a:blipFill", NS) is not None:          # a shape filled with a picture
            pic = self.picture(el, tf, fill=el.find("p:spPr/a:blipFill", NS))
            if pic.kind == "picture":
                return pic
        body = el.find("p:txBody", NS)
        paras = _paras(body, self.inherit.sizes(key), scheme=self.scheme, fonts=self.fonts, lists=self.inherit.lists(key))
        if not paras and key is not None:                 # an empty placeholder shows nothing on the slide
            return Shape("skip", name=name, ph=key[0])
        look = self.look(el, tf, body, key)
        if not paras:
            return Shape("other", name=name, what="a shape without text (a frame, fill or line)", box=self.box(el, tf, key), **look)
        ref = el.find("p:style/a:fontRef", NS)
        ref_color = css_color(_color_child(ref), self.scheme) if ref is not None and _color_child(ref) is not None else None
        for para in paras:
            if para.color is None and ref_color:
                para.color = ref_color
        return Shape("text", name=name, ph=key[0] if key else None, box=self.box(el, tf, key), paras=paras,
                     inset=_inset(body, self.inherit.bodyprs(key)), **look)

    def connector(self, el, tf: _Transform) -> Shape:
        box = _xfrm_box(el.find("p:spPr/a:xfrm", NS), tf)
        look = self.look(el, tf, None, None)
        if box is not None and look.get("line"):
            look["geom"] = "line"
            return Shape("other", name=self.name(el), what="a connector line", box=box, **look)
        ln = el.find("p:spPr/a:ln", NS)
        if ln is not None and ln.find("a:noFill", NS) is not None:
            return Shape("skip", name=self.name(el))
        return Shape("other", name=self.name(el), what="a connector line")

    def look(self, el, tf: _Transform, body, key) -> dict:
        """The drawing of a shape: preset geometry, corner radius, fill (a colour or a gradient, else the style's
        ``fillRef``), outline (colour, width, dash, arrow heads, else the style's ``lnRef``), shadow, text anchor,
        wrapping, rotation, flips."""
        sp = el.find("p:spPr", NS)
        st = el.find("p:style", NS)
        out: dict = {}
        if sp is None:
            return out
        geom = sp.find("a:prstGeom", NS)
        if geom is not None:
            out["geom"] = geom.get("prst")
            adj = {}
            for gd in geom.findall("a:avLst/a:gd", NS):
                try:
                    adj[gd.get("name")] = int((gd.get("fmla") or "").split()[1])
                except (ValueError, IndexError):
                    pass
            out["adj"] = adj
            if out["geom"] == "roundRect":
                out["radius"] = adj.get("adj", 16667) / 100000
        elif sp.find("a:custGeom", NS) is not None:
            out["geom"] = "custGeom"
            out["path"] = _cust_path(sp.find("a:custGeom", NS))
        state, css = fill_of(sp, self.scheme)
        ref_color = None
        if st is not None:
            for tag in ("fillRef", "lnRef", "effectRef"):
                r = st.find(f"a:{tag}", NS)
                if r is not None and _color_child(r) is not None and tag == "fillRef" and int(r.get("idx") or 0) > 0:
                    ref_color = css_color(_color_child(r), self.scheme)
        if state == "unset" and ref_color:
            state, css = "set", ref_color
        out["fill"] = css if state == "set" else None
        ln = sp.find("a:ln", NS)
        line_color = width = dash = head = tail = None
        no_line = ln is not None and ln.find("a:noFill", NS) is not None
        if ln is not None and not no_line:
            line_color = solid_color(ln, self.scheme)
            if line_color is None and ln.find("a:gradFill", NS) is not None:
                first = _color_child(ln.find("a:gradFill/a:gsLst/a:gs", NS))
                line_color = css_color(first, self.scheme) if first is not None else None
            if ln.get("w"):
                w_pt = _emu(ln.get("w"))
                width = w_pt if w_pt > 0 else 0.75
            pd = ln.find("a:prstDash", NS)
            kind = (pd.get("val") if pd is not None else "solid") or "solid"
            dash = "dotted" if kind in ("sysDot", "dot") else "dashed" if kind != "solid" else None
            he, te = ln.find("a:headEnd", NS), ln.find("a:tailEnd", NS)
            head = he.get("type") if he is not None and he.get("type") not in (None, "none") else None
            tail = te.get("type") if te is not None and te.get("type") not in (None, "none") else None
        if line_color is None and not no_line and st is not None:
            r = st.find("a:lnRef", NS)
            idx = int(r.get("idx") or 0) if r is not None else 0
            if idx > 0 and _color_child(r) is not None:
                line_color = css_color(_color_child(r), self.scheme)
                widths = self.tinfo.get("line_widths") or []
                width = width if width is not None else (widths[idx - 1] if idx - 1 < len(widths) else 0.75)
        if line_color:
            out["line"] = (line_color, width if width is not None else 0.75, dash, head, tail)
        shadow = shadow_of(sp.find("a:effectLst", NS), self.scheme)
        if shadow is None and st is not None and sp.find("a:effectLst", NS) is None:
            r = st.find("a:effectRef", NS)
            idx = int(r.get("idx") or 0) if r is not None else 0
            shadows = self.tinfo.get("shadows") or []
            if idx > 0 and idx - 1 < len(shadows) and shadows[idx - 1]:
                shadow = shadows[idx - 1]
        out["shadow"] = shadow
        xfrm = sp.find("a:xfrm", NS)
        if xfrm is not None:
            out["flip"] = (xfrm.get("flipH") in ("1", "true"), xfrm.get("flipV") in ("1", "true"))
            try:
                out["rot"] = int(xfrm.get("rot") or 0) / 60000
            except ValueError:
                pass
        prs = ([body.find("a:bodyPr", NS)] if body is not None else []) + (self.inherit.bodyprs(key) if key else [])
        for pr in prs:
            if pr is not None and pr.get("anchor") and "anchor" not in out:
                out["anchor"] = pr.get("anchor")
            if pr is not None and pr.get("wrap") and "nowrap" not in out:
                out["nowrap"] = pr.get("wrap") == "none"
        return out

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
        svg_blip = blip.find(".//asvg:svgBlip", NS)
        svg_embed = svg_blip.get(R_EMBED) if svg_blip is not None else None
        embed = None
        target = None
        if svg_embed:
            _, svg_target = self.rels.get(svg_embed, (None, None))
            if svg_target and svg_target in self.z.names and posixpath.splitext(svg_target)[1].lower() == ".svg":
                embed, target = svg_embed, svg_target
        if not target:
            embed = blip.get(R_EMBED)
            _, target = self.rels.get(embed, (None, None)) if embed else (None, None)
        if not embed or target is None:
            linked = blip.get(R_LINK) or embed
            return Shape("other", name=name, what="a linked picture (its file is outside the .pptx; liv follows no link)"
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
        look = self.look(el, tf, None, None)
        return Shape("picture", name=name, ph=key[0] if key else None, box=box, media=target, crop=crop, alt=alt,
                     decorative=decorative, geom=look.get("geom"), radius=look.get("radius", 0.0), rot=look.get("rot", 0.0),
                     flip=look.get("flip", (False, False)), shadow=look.get("shadow"))

    def _smartart_shapes(self, data_el, box: list | None, tf: _Transform) -> list[Shape] | None:
        """Read a SmartArt diagram's cached ``diagrams/drawing*.xml`` as regular shapes + text."""
        if box is None:
            return None
        drawing_part = None
        rel_ids = data_el.find("dgm:relIds", NS)
        if rel_ids is not None:
            dm_rid = rel_ids.get("{%s}dm" % NS["r"])
            _, dm_part = self.rels.get(dm_rid, (None, None)) if dm_rid else (None, None)
            if dm_part and dm_part in self.z.names:
                dm_root = self.z.xml(dm_part)
                ext = dm_root.find(".//dsp:dataModelExt", NS)
                if ext is not None and ext.get("relId"):
                    _, cand = self.rels.get(ext.get("relId"), (None, None))
                    if cand and cand in self.z.names:
                        drawing_part = cand
        if drawing_part is None:
            cands = [t for kind, t in self.rels.values() if kind == "diagramDrawing" and t in self.z.names]
            if len(cands) == 1:
                drawing_part = cands[0]
        if drawing_part is None:
            return None
        root = self.z.xml(drawing_part)
        # SmartArt drawing XML mirrors PresentationML (<dsp:sp>, <dsp:spPr>, <dsp:txBody>, ...).
        for node in root.iter():
            if node.tag.startswith(DSP):
                node.tag = P + node.tag[len(DSP):]
        sp_tree = root.find("p:spTree", NS)
        if sp_tree is None:
            return None
        sub = _SlideReader(self.z, drawing_part, self.inherit, self.media_out, self.messages, self.tinfo, decor=self.decor)
        found: list[Shape] = []
        sub.walk(sp_tree, _Transform(tf.sx, tf.sy, box[0], box[1]), found)
        return found or None

    def frame(self, el, tf: _Transform) -> Shape | list[Shape]:
        name = self.name(el)
        box = _xfrm_box(el.find("p:xfrm", NS), tf)
        data = el.find("a:graphic/a:graphicData", NS)
        uri = (data.get("uri") or "") if data is not None else ""
        tbl = data.find("a:tbl", NS) if data is not None else None
        if tbl is not None:
            return self.table(tbl, box, name)
        if "diagram" in uri and data is not None:
            smart = self._smartart_shapes(data, box, tf)
            if smart:
                return smart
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
        lists = [self.inherit.style_els.get("other"), self.inherit.default_el]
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
                paras = _paras(tc.find("a:txBody", NS), sizes, scheme=self.scheme, fonts=self.fonts, lists=lists)
                state, css = fill_of(pr, self.scheme) if pr is not None else ("unset", None)
                border = None
                for side in ("lnB", "lnT", "lnL", "lnR"):
                    ln = pr.find(f"a:{side}", NS) if pr is not None else None
                    col = solid_color(ln, self.scheme) if ln is not None and ln.find("a:noFill", NS) is None else None
                    if col:
                        raw_w = _emu(ln.get("w"), 1.0) if ln.get("w") is not None else 1.0
                        border = (col, raw_w if raw_w > 0 else 0.75, None, None, None)
                        break
                if paras or css or border:
                    cells.append({"box": [x, y, cw, ch], "paras": paras, "inset": inset, "row": i, "col": j,
                                  "fill": css if state == "set" else None, "line": border,
                                  "anchor": pr.get("anchor") if pr is not None else None})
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


def eot_to_ttf(data: bytes) -> bytes | None:
    """The font inside an Embedded OpenType file (what PowerPoint stores in ppt/fonts/*.fntdata), or None when it is
    MicroType-compressed (flag 0x4) or not an EOT.  Uncompressed data may be XOR-obfuscated with 0x50 (flag 0x10000000)."""
    import struct
    if len(data) < 82:
        return None
    eot_size, font_size, _version, flags = struct.unpack("<IIII", data[:16])
    if flags & 0x4 or font_size <= 0 or font_size > len(data):
        return None
    body = data[min(eot_size, len(data)) - font_size:min(eot_size, len(data))]
    if flags & 0x10000000:
        body = bytes(b ^ 0x50 for b in body)
    return body if body[:4] in (b"\x00\x01\x00\x00", b"true", b"OTTO") else None


def embedded_fonts(z: _Zip, pres_root, prels: dict) -> list:
    out = []
    for ef in pres_root.findall("p:embeddedFontLst/p:embeddedFont", NS):
        font = ef.find("p:font", NS)
        family = font.get("typeface") if font is not None else None
        if not family:
            continue
        for tag, weight, italic in (("regular", 400, False), ("bold", 700, False), ("italic", 400, True), ("boldItalic", 700, True)):
            el = ef.find(f"p:{tag}", NS)
            rel = prels.get(el.get(R_ID)) if el is not None else None
            if rel is None or rel[1] is None or rel[1] not in z.names:
                continue
            data = z.media(rel[1])
            ttf = eot_to_ttf(data) if data else None
            if ttf:
                out.append({"family": family, "weight": weight, "italic": italic, "data": ttf})
    return out


def _read_bg(z: _Zip, root, part: str | None, tinfo: dict, media: dict) -> dict | None:
    """A slide's, layout's or master's background: {"fill": css colour or gradient | None, "image": media part | None}."""
    bg = root.find("p:cSld/p:bg", NS) if root is not None else None
    if bg is None or part is None:
        return None
    pr = bg.find("p:bgPr", NS)
    if pr is not None:
        state, css = fill_of(pr, tinfo.get("colors", {}))
        if state == "set" and css:
            return {"fill": css, "image": None}
        blip = pr.find("a:blipFill/a:blip", NS)
        if blip is not None and blip.get(R_EMBED):
            kind, target = z.rels(part).get(blip.get(R_EMBED), (None, None))
            data = z.media(target) if target else None
            if data is not None:
                media[target] = data
                return {"fill": None, "image": target}
        return None
    ref = bg.find("p:bgRef", NS)
    c = _color_child(ref) if ref is not None else None
    css = css_color(c, tinfo.get("colors", {})) if c is not None else None
    return {"fill": css, "image": None} if css else None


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
    default_el = pres.find("p:defaultTextStyle", NS)
    defaults = _lvl_sizes(default_el)
    generator = ""
    if "docProps/app.xml" in z.names:
        app = z.xml("docProps/app.xml").find("{http://schemas.openxmlformats.org/officeDocument/2006/extended-properties}Application")
        generator = (app.text or "") if app is not None else ""
    masters: dict = {}
    layouts: dict = {}
    media: dict = {}
    default_tinfo = theme_info(z)
    themes: dict[str | None, dict] = {}
    shared: dict = {}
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
                theme_part = next((t for kind, t in z.rels(master_part).values() if kind == "theme" and t in z.names), None) \
                    if master_part else None
                if theme_part not in themes:
                    themes[theme_part] = theme_info(z, theme_part) if theme_part else default_tinfo
                m_tinfo = themes[theme_part]
                masters[master_part] = (m, {k: _lvl_sizes(tx.find(f"p:{k}Style", NS)) if tx is not None else {}
                                            for k in ("title", "body", "other")},
                                        {k: tx.find(f"p:{k}Style", NS) if tx is not None else None for k in ("title", "body", "other")},
                                        master_part, m_tinfo)
            m, styles, style_els, master_part, m_tinfo = masters[master_part]
            cm = m.find("p:clrMap", NS) if m is not None else None
            map_m = dict(cm.attrib) if cm is not None else {}
            ov = layout.find("p:clrMapOvr/a:overrideClrMapping", NS) if layout is not None else None
            map_l = {**map_m, **(dict(ov.attrib) if ov is not None else {})}
            tinfo_m = {**m_tinfo, "colors": with_clrmap(m_tinfo["colors"], map_m)}
            tinfo_l = {**m_tinfo, "colors": with_clrmap(m_tinfo["colors"], map_l)}
            if "master" not in shared:
                shared["master"] = tinfo_m["colors"]
                shared["theme"] = m_tinfo
            inherit = _Inherit(layout, m, styles, defaults, style_els, default_el)
            # what the layout and the master draw on every slide that uses them: their shapes that are not placeholders
            decor_shapes: dict = {}
            if m is not None:
                found: list = []
                tree = m.find("p:cSld/p:spTree", NS)
                if tree is not None:
                    _SlideReader(z, master_part, _Inherit(None, m, styles, defaults, style_els, default_el), media, [], tinfo_m,
                                 decor=True).walk(tree, _Transform(), found)
                decor_shapes["master"] = found
            if layout is not None:
                found = []
                tree = layout.find("p:cSld/p:spTree", NS)
                if tree is not None:
                    _SlideReader(z, layout_part, inherit, media, [], tinfo_l, decor=True).walk(tree, _Transform(), found)
                decor_shapes["layout"] = found
            bg = (_read_bg(z, layout, layout_part, tinfo_l, media) if layout is not None else None) \
                or _read_bg(z, m, master_part, tinfo_m, media)
            layouts[layout_part] = (layout, inherit, decor_shapes, bg, layout.get("showMasterSp") if layout is not None else None,
                                    map_l, tinfo_l, m_tinfo)
        layout, inherit, decor_shapes, layout_bg, layout_show_master, map_l, tinfo_l, m_tinfo = layouts[layout_part]
        so = root.find("p:clrMapOvr/a:overrideClrMapping", NS)
        tinfo_s = {**m_tinfo, "colors": with_clrmap(m_tinfo["colors"], {**map_l, **(dict(so.attrib) if so is not None else {})})} \
            if so is not None else tinfo_l
        csld = layout.find("p:cSld", NS) if layout is not None else None
        messages: list[str] = []
        reader = _SlideReader(z, part, inherit, media, messages, tinfo_s)
        shapes: list = []
        tree = root.find("p:cSld/p:spTree", NS)
        if tree is not None:
            reader.walk(tree, _Transform(), shapes)
        notes_part = next((t for kind, t in srels.values() if kind == "notesSlide"), None)
        timing = root.find("p:timing", NS)
        decor: list = []
        if root.get("showMasterSp") not in ("0", "false"):
            if layout_show_master not in ("0", "false"):
                decor += decor_shapes.get("master", [])
            decor += decor_shapes.get("layout", [])
        for d in decor:
            d.decor = True
        slide = Slide(key=str(sid.get("id")), order=order, part=part, hidden=root.get("show") in ("0", "false"),
                      layout=(csld.get("name") or "") if csld is not None else "", shapes=shapes,
                      notes=_notes_text(z, notes_part),
                      builds=timing is not None and timing.find(".//p:cTn[@presetClass]", NS) is not None,
                      messages=messages, background=_read_bg(z, root, part, tinfo_s, media) or layout_bg, decor=decor)
        slides.append(slide)
    sections = []
    for sec in pres.iter("{%s}section" % NS["p14"]):
        ids = [str(s.get("id")) for s in sec.iter("{%s}sldId" % NS["p14"])]
        sections.append((clean_text(sec.get("name") or "").strip(), ids))
    pres_tinfo = shared.get("theme") or default_tinfo
    return Presentation(path=path, page=page, slides=slides, sections=sections, media=media, generator=generator,
                        fonts=embedded_fonts(z, pres, prels), scheme=shared.get("master") or with_clrmap(pres_tinfo["colors"], None),
                        theme=pres_tinfo)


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
    source_path: Path | None = None                   # original file path recorded in meta/figure.yaml (e.g. .key)
    figures: dict = field(default_factory=dict)       # media part -> cache record (or None when not importable)
    plain_files: dict = field(default_factory=dict)   # media part -> figures/<name> (hero, decoration)
    messages: list = field(default_factory=list)      # (slide id or None, text)
    counts: dict = field(default_factory=dict)
    dropped: dict = field(default_factory=dict)       # what was not imported -> how many
    tmp: Path | None = None
    faithful: bool = True                             # the faithful import (pptx_faithful.py), else the template mapping
    preset_missing: set = field(default_factory=set)  # preset geometries drawn as rectangles (no path for them yet)
    faithful_state: object = None                     # pptx_faithful.Faithful after the slides are built (typefaces, counts)
    converted_vectors: dict = field(default_factory=dict)  # media part -> PNG bytes for converted EMF/WMF/PDF

    def box(self, box: list, inset: tuple | None = None) -> CommentedSeq:
        """A box in pt on the 960 x 540 page.  A text's box starts inside its shape's insets (where its text started)
        and keeps the shape's whole height: liv sets lines a little taller than PowerPoint or Google Slides do,
        and the insets are the room the text had."""
        x, y, w, h = box
        if inset is not None:
            left, top, right, _bottom = inset
            if w - left - right > 4:
                x, y, w = x + left, y + top, w - left - right
        return _flow([_r(self.ox + x * self.k), _r(self.oy + y * self.k), _r(w * self.k), _r(h * self.k)])

    def pt_box(self, box: list, inset: tuple | None = None) -> list:
        """:meth:`box` as a plain list (the page's pt, one decimal)."""
        return [float(v) for v in self.box(box, inset)]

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
    was drawn for that spacing, not for liv's)."""
    sizes = [p.size for p in paras if p.size]
    style = CommentedMap()
    style["size"] = _r(max(sizes) * b.k) if sizes else _r(18 * b.k)
    if not b.faithful and len({p.size for p in paras if p.size}) > 1:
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
    """A title of :data:`STATEMENT_PT` or more whose box runs below liv's title band: the slide is the sentence."""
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


def _is_valid_vector(suffix: str, data: bytes) -> bool:
    if suffix == ".emf":
        return len(data) >= 88 and data[:4] == b"\x01\x00\x00\x00" and data[40:44] == b" EMF"
    if suffix == ".wmf":
        return len(data) >= 22 and data[:4] in (b"\xd7\xcd\xc6\x9a", b"\x01\x00\x09\x00", b"\x02\x00\x09\x00")
    if suffix == ".pdf":
        return data.lstrip()[:5] == b"%PDF-"
    return False


def _trim_page_png(png_bytes: bytes, pad: int = 2) -> bytes:
    """Trim uniform outer page margins that LibreOffice adds when converting standalone EMF/WMF graphics."""
    from PIL import Image, ImageChops
    with Image.open(io.BytesIO(png_bytes)) as raw:
        im = raw.convert("RGBA")
        rgb = im.convert("RGB")
        bg = Image.new("RGB", rgb.size, rgb.getpixel((0, 0)))
        bbox = ImageChops.difference(rgb, bg).getbbox()
        if not bbox:
            return png_bytes
        l, t, r, bt = bbox
        l, t = max(0, l - pad), max(0, t - pad)
        r, bt = min(im.width, r + pad), min(im.height, bt + pad)
        if (l, t, r, bt) == (0, 0, im.width, im.height):
            return png_bytes
        buf = io.BytesIO()
        im.crop((l, t, r, bt)).save(buf, "PNG")
        return buf.getvalue()


def _convert_vectors(media: dict[str, bytes]) -> dict[str, bytes]:
    """Batch-convert valid EMF, WMF and embedded PDF media parts into PNG bytes using soffice/pdftoppm when available."""
    if os.environ.get("LIV_NO_VECTOR_CONVERT") == "1":
        return {}
    emf_wmf: list[tuple[str, str, bytes]] = []
    pdfs: list[tuple[str, bytes]] = []
    for part, data in media.items():
        suf = posixpath.splitext(part)[1].lower()
        if suf in (".emf", ".wmf") and _is_valid_vector(suf, data):
            emf_wmf.append((part, suf, data))
        elif suf == ".pdf" and _is_valid_vector(suf, data):
            pdfs.append((part, data))
    if not emf_wmf and not pdfs:
        return {}
    soffice = shutil.which("soffice")
    pdftoppm = shutil.which("pdftoppm")
    sips = shutil.which("sips")
    out: dict[str, bytes] = {}
    with tempfile.TemporaryDirectory(prefix="liv-vec-") as tmp:
        td = Path(tmp)
        pdf_jobs: list[tuple[str, Path, bool]] = []      # (part, pdf_path, needs_trim)
        if emf_wmf and soffice:
            in_files: list[tuple[str, Path]] = []
            for idx, (part, suf, data) in enumerate(emf_wmf):
                fp = td / f"vec_{idx:04d}{suf}"
                fp.write_bytes(data)
                in_files.append((part, fp))
            profile = (td / "lo_profile").as_uri()
            target_fmt = "pdf" if (pdftoppm or sips) else "png"
            try:
                subprocess.run(
                    [soffice, "--headless", f"-env:UserInstallation={profile}", "--convert-to", target_fmt,
                     "--outdir", str(td), *[str(fp) for _, fp in in_files]],
                    capture_output=True, text=True, timeout=90,
                )
            except (OSError, subprocess.SubprocessError):
                pass
            for part, fp in in_files:
                if target_fmt == "pdf":
                    pdf_p = td / (fp.stem + ".pdf")
                    if pdf_p.is_file() and pdf_p.stat().st_size > 0:
                        pdf_jobs.append((part, pdf_p, True))
                else:
                    png_p = td / (fp.stem + ".png")
                    if png_p.is_file() and png_p.stat().st_size > 0:
                        try:
                            out[part] = _trim_page_png(png_p.read_bytes())
                        except Exception:                   # noqa: BLE001
                            pass
        for idx, (part, data) in enumerate(pdfs):
            pdf_p = td / f"pdf_{idx:04d}.pdf"
            pdf_p.write_bytes(data)
            pdf_jobs.append((part, pdf_p, False))
        for part, pdf_p, needs_trim in pdf_jobs:
            png_p = td / (pdf_p.stem + ".png")
            rendered = False
            if pdftoppm:
                try:
                    res = subprocess.run(
                        [pdftoppm, "-png", "-r", "250", "-f", "1", "-l", "1", "-singlefile", str(pdf_p), str(td / pdf_p.stem)],
                        capture_output=True, text=True, timeout=30,
                    )
                    rendered = res.returncode == 0 and png_p.is_file() and png_p.stat().st_size > 0
                except (OSError, subprocess.SubprocessError):
                    rendered = False
            if not rendered and sips:
                try:
                    res = subprocess.run(
                        [sips, "-s", "format", "png", str(pdf_p), "--out", str(png_p)],
                        capture_output=True, text=True, timeout=30,
                    )
                    rendered = res.returncode == 0 and png_p.is_file() and png_p.stat().st_size > 0
                except (OSError, subprocess.SubprocessError):
                    rendered = False
            if rendered:
                try:
                    raw = png_p.read_bytes()
                    out[part] = _trim_page_png(raw) if needs_trim else raw
                except Exception:                           # noqa: BLE001
                    pass
    return out


def _flip_crop(crop: list | None, flip: tuple[bool, bool]) -> list | None:
    if not crop or flip == (False, False):
        return crop
    l, t, r, bt = crop
    if flip[0]:
        l, r = round(1 - r, 4), round(1 - l, 4)
    if flip[1]:
        t, bt = round(1 - bt, 4), round(1 - t, 4)
    return [l, t, r, bt]


def _image_bytes(b: _Build, part: str, flip: tuple[bool, bool] = (False, False)) -> tuple[bytes, str] | None:
    """The picture's bytes and suffix as the browser can show them (TIFF, BMP and supported EMF/WMF/PDF become PNG);
    applies ``flip`` (flipH, flipV) to raster images when set; None when it cannot be shown."""
    data = b.pres.media.get(part)
    suffix = posixpath.splitext(part)[1].lower()
    if data is None:
        return None
    from PIL import Image
    converted = b.converted_vectors.get(part)
    if converted is not None:
        data, suffix = converted, ".png"
    elif suffix in CONVERT:
        try:
            with Image.open(io.BytesIO(data)) as im:
                buffer = io.BytesIO()
                im.save(buffer, "PNG")
                data, suffix = buffer.getvalue(), ".png"
        except Exception:                                   # noqa: BLE001 - Pillow raises several kinds
            return None
    elif suffix not in SHOWN:
        return None
    if suffix != ".svg":
        try:
            if flip != (False, False):
                with Image.open(io.BytesIO(data)) as im:
                    out_im = im.copy()
                    if flip[0]:
                        out_im = out_im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                    if flip[1]:
                        out_im = out_im.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
                    buffer = io.BytesIO()
                    out_im.save(buffer, "PNG")
                    return buffer.getvalue(), ".png"
            with Image.open(io.BytesIO(data)) as im:
                im.verify()
        except Exception:                                   # noqa: BLE001
            return None
    return data, suffix


def _tmp_file(b: _Build, name: str, data: bytes) -> Path:
    if b.tmp is None:
        b.tmp = Path(tempfile.mkdtemp(prefix="liv-import-"))
    path = b.tmp / name
    path.write_bytes(data)
    return path


def _figure(b: _Build, shape: Shape, sid: str, ids: _Ids) -> dict | None:
    """The cache folder of a picture's image (one per media part + flip, shared by every slide that shows it)."""
    from . import cache
    part = shape.media
    flip = shape.flip if shape.flip else (False, False)
    key = (part, flip)
    if key in b.figures:
        return b.figures[key]
    got = _image_bytes(b, part, flip=flip)
    if got is None:
        b.figures[key] = None
        b.say(sid, f"picture {shape.name or part}: {posixpath.basename(part)} is a format a browser cannot show "
                   f"(EMF, WMF, ...) or is damaged; not imported: export it as PNG and add it")
        return None
    data, suffix = got
    stem = slug(posixpath.splitext(posixpath.basename(part))[0], words=8) or "picture"
    fid = ids.make(stem, "picture")
    path = _tmp_file(b, f"{fid}{suffix}", data)
    source = CommentedMap()
    source["presentation"] = _home(b.source_path or b.pres.path)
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
    b.figures[key] = record
    b.count("figures")
    return record


def _plain_file(b: _Build, shape: Shape, sid: str) -> str | None:
    """A picture kept as a plain file under figures/ (a cover's hero, a rule, a connector, a decorative image)."""
    part = shape.media
    flip = shape.flip if shape.flip else (False, False)
    key = (part, flip)
    if key in b.plain_files:
        return b.plain_files[key]
    got = _image_bytes(b, part, flip=flip)
    if got is None:
        b.plain_files[key] = None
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
    b.plain_files[key] = f"figures/{name}"
    return b.plain_files[key]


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
    shown: dict[tuple, int] = {}                              # identical uncropped image repeated on a slide: tiles, bullets
    for s in pictures:
        ckey = (_sha(b, s), tuple(s.crop or ()), s.flip)
        shown[ckey] = shown.get(ckey, 0) + 1
    for s in pictures:
        ckey = (_sha(b, s), tuple(s.crop or ()), s.flip)
        thin = s.box is not None and min(s.box[2], s.box[3]) * b.k < THIN_PT
        small = s.box is not None and max(s.box[2], s.box[3]) * b.k < SMALL_PT
        (decor if (s.decorative or thin or small or shown[ckey] > 1) else figs).append(s)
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
        b.say(sid, "its animations are not imported: every element shows from the start (add steps in liv)")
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
    crop = _flip_crop(shape.crop, shape.flip)
    if crop:
        e["crop"] = _flow(crop)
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
                if not cell["paras"]:
                    continue
                e = CommentedMap()
                e["id"] = fresh(f"table{n_table}-r{cell['row'] + 1}c{cell['col'] + 1}")
                e["type"] = "text"
                e["text"] = _scalar("\n".join(p.text for p in cell["paras"]))
                e["box"] = b.box(cell["box"], cell["inset"])
                e["style"] = _style(b, cell["paras"])
                extras.append(e)


def build(pres: Presentation, out_dir: Path, faithful: bool = True, source_path: Path | None = None) -> tuple[CommentedMap, dict]:
    """The deck document for a presentation, its figure cache folders and plain files written under
    ``out_dir/figures/`` (and, faithful, its fonts and theme.yaml); returns (document, report).  ``faithful`` (the default)
    keeps every slide as it is (pptx_faithful.py); ``faithful=False`` maps slides onto liv's templates."""
    w, h = pres.page
    k = min(PAGE[0] / w, PAGE[1] / h)
    display_path = Path(source_path) if source_path is not None else pres.path
    b = _Build(pres=pres, out_dir=Path(out_dir), k=k, ox=(PAGE[0] - w * k) / 2, oy=(PAGE[1] - h * k) / 2,
               source_path=display_path, faithful=faithful, converted_vectors=_convert_vectors(pres.media))
    doc = CommentedMap()
    doc["liv"] = 1
    first_title = next((_text_of(s) for sl in pres.slides for s in sl.shapes
                        if s.kind == "text" and s.ph in ("title", "ctrTitle")), None)
    meta = CommentedMap()
    meta["title"] = (first_title or display_path.stem).replace("\n", " ")
    meta["imported_from"] = _home(display_path)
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
        if b.faithful:
            from . import pptx_faithful
            slides, theme = pptx_faithful.slides(b, sids, section_of, ids.taken)
            if theme:
                from . import yamlio
                Path(out_dir).mkdir(parents=True, exist_ok=True)
                (Path(out_dir) / "theme.yaml").write_text(yamlio.dumps(theme), encoding="utf-8")
                doc.insert(2, "theme", "theme.yaml")
        else:
            for index, (slide, sid) in enumerate(zip(pres.slides, sids)):
                slides.append(_slide(b, slide, index, sid, ids, section_of.get(slide.key)))
    finally:
        if b.tmp is not None:
            import shutil
            shutil.rmtree(b.tmp, ignore_errors=True)
    doc["slides"] = slides
    report = {"slides": len(slides), "hidden": sum(1 for s in pres.slides if s.hidden), "sections": len(agenda),
              "page": [round(w, 1), round(h, 1)], "scale": round(k, 4), "counts": b.counts, "dropped": b.dropped,
              "figures": [r for r in b.figures.values() if r], "messages": b.messages, "generator": pres.generator,
              "faithful": b.faithful}
    state = b.faithful_state
    if state is not None:
        report["fonts"] = sorted(state.embedded - set(("Liberation Serif", "Liberation Sans", "Carlito", "Inter", "Space Grotesk")))
        report["substituted"] = dict(state.substituted)
        report["preset_as_rect"] = sorted(b.preset_missing)
        report["counts"].update({k: v for k, v in state.counts.items()})
    return doc, report
