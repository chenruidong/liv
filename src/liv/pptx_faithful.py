"""The faithful import of a .pptx (docs/DESIGN.md decision 24): every slide is a free slide whose elements sit where, as
large and in the colours and typefaces they have in the file, so the deck looks like the presentation and stays
editable.

- text: a text extra at its box with the file's typeface, size, weight, colour, alignment, line spacing, bullets,
  margins and paragraph spacing (``lines``), the title placeholder as the slide's ``title``;
- shapes: a rect, path or line extra (outline, dash, fill or gradient, corners, shadow, rotation, arrow heads); a shape
  that holds text is that one text element, so it is clicked and moved as one;
- pictures: figures in the figure cache (non-decorative ones) or image extras (small, thin, repeated, decorative,
  rotated, or drawn by the layout or master);
- what the layout and master draw on every slide is copied to the slide, underneath;
- ``background``: the slide's, else the layout's or master's (colour, gradient or picture);
- ``theme.yaml``: the file's typefaces (embedded ones written under ``fonts/`` as ``font_faces``; a typeface that is
  neither embedded nor vendored is drawn in a vendored one), its colours (the theme's palette as tokens), the title's
  look and band (``roles.title``, ``boxes.title``), the page number's box, and whether pages are numbered.

Text layout stays the browser's: the boxes are the file's, the lines break where the browser breaks them.  Nothing is
screenshotted.  :func:`slides` is called by ``pptx.build``; the reading is pptx.py.
"""
from __future__ import annotations

import math
import re
from pathlib import Path

from ruamel.yaml.comments import CommentedMap, CommentedSeq

from . import pptx as P
from .pptx import Para, Shape, Slide, _Build, _Ids

VENDORED = ("Liberation Serif", "Liberation Sans", "Liberation Mono", "Carlito", "Inter", "Space Grotesk")
"""Families liv draws without the file's help (web/fonts/, OFL): a deck needs no ``font_faces`` for them."""
SUBSTITUTES = {"Calibri": "Carlito", "Calibri Light": "Carlito", "Arial": "Liberation Sans", "Helvetica": "Liberation Sans",
               "Helvetica Neue": "Liberation Sans", "Arial Narrow": "Liberation Sans", "Segoe UI": "Liberation Sans",
               "Verdana": "Liberation Sans", "Tahoma": "Liberation Sans", "Trebuchet MS": "Liberation Sans",
               "Times New Roman": "Liberation Serif", "Times": "Liberation Serif", "Georgia": "Liberation Serif",
               "Cambria": "Liberation Serif", "Garamond": "Liberation Serif", "Palatino": "Liberation Serif",
               "Palatino Linotype": "Liberation Serif", "Book Antiqua": "Liberation Serif", "Baskerville": "Liberation Serif",
               "Menlo": "Liberation Mono", "Monaco": "Liberation Mono", "Consolas": "Liberation Mono",
               "Courier": "Liberation Mono", "Courier New": "Liberation Mono", "SF Mono": "Liberation Mono",
               "JetBrains Mono": "Liberation Mono", "Fira Code": "Liberation Mono", "DejaVu Sans Mono": "Liberation Mono",
               "Source Code Pro": "Liberation Mono", "Inconsolata": "Liberation Mono"}
"""Typefaces that are metric-compatible with, or close to, a vendored family: used when the file does not embed them."""
SERIF_HINTS = ("serif", "roman", "times", "georgia", "garamond", "palatino", "book", "cambria", "didot", "bodoni", "century",
               "minion", "caslon", "baskerville", "sabon", "songti", "ming")
MONO_HINTS = ("mono", "menlo", "monaco", "consolas", "courier", "code", "inconsolata", "hack")
_PS_SUFFIX_RE = re.compile(
    r"(?:PS)?"
    r"(?:-(?:SC|TC|HK|JP|KR))?"
    r"(?:-(?:BoldItalic|BoldOblique|LightItalic|MediumItalic|SemiBoldItalic|ExtraBoldItalic|"
    r"SemiBold|ExtraBold|DemiBold|UltraLight|ExtraLight|Bold|Italic|Oblique|Medium|Light|Regular|Thin|Black|Heavy|Book|Roman))?"
    r"(?:PS(?:MT)?|MT)?$",
    re.I,
)
_PS_ALIASES = {
    "helveticaneue": "Helvetica Neue",
    "timesnewroman": "Times New Roman",
    "calibrilight": "Calibri Light",
    "arialnarrow": "Arial Narrow",
    "couriernew": "Courier New",
    "palatinolinotype": "Palatino Linotype",
    "bookantiqua": "Book Antiqua",
    "segoeui": "Segoe UI",
    "trebuchetms": "Trebuchet MS",
    "sfmono": "SF Mono",
    "jetbrainsmono": "JetBrains Mono",
    "firacode": "Fira Code",
    "dejavusansmono": "DejaVu Sans Mono",
    "sourcecodepro": "Source Code Pro",
    "liberationsans": "Liberation Sans",
    "liberationserif": "Liberation Serif",
    "liberationmono": "Liberation Mono",
    "spacegrotesk": "Space Grotesk",
}
CLOSE = ("lines", "text")
DEFAULT_FLOOR = 18
"""liv's smallest audience text unless a theme says otherwise (theme.py); an import lowers it, never raises it."""
NATURAL = {"Carlito": 1.2207, "Liberation Sans": 1.1499, "Liberation Serif": 1.1499, "Liberation Mono": 1.1328,
           "Inter": 1.21, "Space Grotesk": 1.276}
"""A vendored face's single line height (hhea ascent + descent + line gap, in em): the line spacing of a paragraph whose
file sets none."""
PALETTE_TOKENS = {"tx1": "ink", "dk2": "dk2", "lt2": "lt2", "accent1": "accent1", "accent2": "accent2", "accent3": "accent3",
                  "accent4": "accent4", "accent5": "accent5", "accent6": "accent6"}
"""The theme palette as colour tokens of theme.yaml: an element's colour that is one of them is written by name, so
recolouring the theme recolours the deck."""


class Faithful:
    """The state of one faithful import: the typefaces, the palette, the theme it derives and the messages it owes."""

    def __init__(self, b: _Build):
        self.b = b
        self.pres = b.pres
        self.embedded = {f["family"] for f in self.pres.fonts}
        self.substituted: dict[str, str] = {}
        self.tokens = {v.lower(): PALETTE_TOKENS[k] for k, v in self.pres.scheme.items() if k in PALETTE_TOKENS}
        self.theme_fonts = self.pres.theme.get("fonts", {})
        self.counts: dict[str, int] = {}
        self.number: dict = {}
        self.numbered = False
        self.min_size: float | None = None                   # the smallest text size written (pt on the page)
        self.heading: str | None = None                      # the deck's heading and body typefaces (theme.fonts.serif, .sans)
        self.body: str | None = None
        self.paper: str | None = None                        # the most common slide background (theme.colors.paper)

    def natural(self, family: str | None) -> float | None:
        """The single line height of a family (em): a vendored face's, or read from the hhea table of an embedded one."""
        if family in NATURAL:
            return NATURAL[family]
        for face in self.pres.fonts:
            if face["family"] == family:
                import struct
                data = face["data"]
                try:
                    tables = {data[12 + 16 * i:16 + 16 * i].decode("latin-1"): struct.unpack(">II", data[20 + 16 * i:28 + 16 * i])[0]
                              for i in range(struct.unpack(">H", data[4:6])[0])}
                    upm = struct.unpack(">H", data[tables["head"] + 18:tables["head"] + 20])[0]
                    asc, desc, gap = struct.unpack(">hhh", data[tables["hhea"] + 4:tables["hhea"] + 10])
                    return round((asc - desc + gap) / upm, 4)
                except (KeyError, struct.error, ZeroDivisionError):
                    return None
        return None

    # ---------------------------------------------------------------------------------------- typefaces ---
    def family(self, face: str | None, title: bool = False) -> str | None:
        """The family to write for a typeface of the file: itself when embedded or vendored, else the vendored one that
        stands in for it (recorded, and reported)."""
        face = face or self.theme_fonts.get("major" if title else "minor")
        if not face:
            return None
        if face in self.embedded or face in VENDORED:
            return face
        base = _PS_SUFFIX_RE.sub("", face).rstrip("- ") or face
        base = _PS_ALIASES.get(base.lower(), base)
        if base in self.embedded or base in VENDORED:
            return base
        sub = SUBSTITUTES.get(face) or SUBSTITUTES.get(base)
        if sub is None:
            low = base.lower()
            if any(h in low for h in MONO_HINTS):
                sub = "Liberation Mono"
            elif any(h in low for h in SERIF_HINTS):
                sub = "Liberation Serif"
            else:
                sub = "Liberation Sans"
        self.substituted[face] = sub
        return sub

    def note_size(self, *sizes) -> None:
        for v in sizes:
            if v and (self.min_size is None or v < self.min_size):
                self.min_size = v

    def color(self, css: str | None) -> str | None:
        if not css:
            return None
        return self.tokens.get(css.lower(), css)

    # --------------------------------------------------------------------------------------- text styles ---
    def style(self, shape: Shape, base: dict | None = None, title: bool = False) -> CommentedMap:
        """A text's style: its largest paragraph's size, weight, italic, alignment, line spacing, typeface and colour, the
        vertical anchor and no-wrap of its shape; keys equal to ``base`` (the theme's role) are left out."""
        b = self.b
        paras = shape.paras
        top = _dominant(paras)
        style = P._style(b, paras)
        if top is not None:
            fam = self.family(top.font, title)
            if title or fam != self.body:                        # the body typeface is the theme's `sans`
                style["family"] = fam
            col = self.color(top.color or self.pres.scheme.get("tx1"))
            if col != "ink" or base is not None:
                style["color"] = col
            if top.spacing and top.size:
                style["tracking"] = round(top.spacing / top.size, 4)
            style["weight"] = "bold" if top.bold else "normal"
            style["italic"] = bool(top.italic)
            style["align"] = top.align or "left"
            leading = top.leading or self.natural(style.get("family") or self.body if not title else fam)
            if leading:
                style["leading"] = leading
        if shape.anchor in ("ctr", "b"):
            style["valign"] = "middle" if shape.anchor == "ctr" else "bottom"
        if shape.nowrap:
            style["nowrap"] = True
        style.fa.set_flow_style()
        for key in list(style):
            if base is not None and key in base and base[key] == style[key]:
                del style[key]
            elif key in ("italic",) and not style[key]:
                del style[key]
            elif key == "weight" and style[key] == "normal" and (base is None or base.get("weight", "normal") == "normal"):
                del style[key]
        if base is None and style.get("align") == "left":
            del style["align"]
        mixed = sum(1 for p in paras if p.mixed)
        if mixed:
            self.counts["mixed"] = self.counts.get("mixed", 0) + mixed
        return style

    def lines(self, shape: Shape, style: dict) -> CommentedSeq | None:
        """``lines``: one mapping per physical line of a text (a paragraph, or a line of it after a break) with its bullet,
        margin, hanging indent, paragraph spacing and any type that differs from the whole text's; None when no line has any."""
        b = self.b
        out = []
        any_meta = False
        for para_idx, para in enumerate(shape.paras):
            parts = para.text.split("\n")
            for n, _ in enumerate(parts):
                meta = CommentedMap()
                first = n == 0
                marl = (para.marl or 0.0) * b.k
                indent = (para.indent or 0.0) * b.k
                if para.bullet:
                    meta["bullet"] = para.bullet
                    if first and (marl or indent):
                        meta["margin"], meta["indent"] = P._r(marl), P._r(indent)
                    elif marl:
                        meta["margin"] = P._r(marl)
                elif marl or indent:
                    meta["margin"] = P._r(marl + (indent if first and indent > 0 else 0))
                    if first and indent < 0:
                        meta["margin"], meta["indent"] = P._r(marl), P._r(indent)
                if not first:
                    meta.pop("bullet", None)
                    if para.bullet and marl:
                        meta["margin"] = P._r(marl)
                if first and para_idx > 0 and para.before:
                    meta["before"] = P._r(para.before * b.k)
                if n == len(parts) - 1 and para.after:
                    meta["after"] = P._r(para.after * b.k)
                if para.size and abs(para.size * b.k - (style.get("size") or 0)) > 0.05:
                    meta["size"] = P._r(para.size * b.k)
                if para.bold != (style.get("weight") == "bold"):
                    meta["weight"] = "bold" if para.bold else "normal"
                if para.italic != bool(style.get("italic")):
                    meta["italic"] = para.italic
                col = self.color(para.color)
                if col and col != style.get("color", "ink"):
                    meta["color"] = col
                if para.leading and para.leading != style.get("leading"):
                    meta["leading"] = para.leading
                if (para.align or "left") != style.get("align", "left"):
                    meta["align"] = para.align or "left"
                if meta:
                    any_meta = True
                meta.fa.set_flow_style()
                out.append(meta)
        if not any_meta:
            return None
        seq = CommentedSeq(out)
        return seq

    # ------------------------------------------------------------------------------------ geometry keys ---
    def look(self, shape: Shape) -> CommentedMap:
        """The decoration keys of a shape's element (fill, stroke, width, dash, radius, shadow, rotate); the box is the
        shape's box grown by half the outline, which CSS draws inside the box and PowerPoint centres on the edge."""
        b = self.b
        look = CommentedMap()
        x, y, w, h = shape.box
        lw = shape.line[1] if shape.line else 0.0
        look["_box"] = P._flow([P._r(b.ox + (x - lw / 2) * b.k), P._r(b.oy + (y - lw / 2) * b.k), P._r((w + lw) * b.k), P._r((h + lw) * b.k)])
        if shape.fill:
            look["fill"] = self.color(shape.fill)
        if shape.line:
            look["stroke"] = self.color(shape.line[0])
            look["width"] = max(0.5, P._r(lw * b.k))
            if shape.line[2]:
                look["dash"] = shape.line[2]
        radius = preset_radius(shape)
        if radius:
            look["radius"] = radius if isinstance(radius, str) else (
                P._flow([P._r((r + lw / 2) * b.k) for r in radius]) if isinstance(radius, list) else P._r((radius + lw / 2) * b.k))
        if shape.shadow:
            look["shadow"] = P._flow([P._r(shape.shadow[0] * b.k), P._r(shape.shadow[1] * b.k), P._r(shape.shadow[2] * b.k), shape.shadow[3]])
        if shape.rot:
            look["rotate"] = P._r(shape.rot)
        return look


def preset_radius(shape: Shape):
    """Corner radius (pt, or four of them) of a rectangle-like preset, else 0; ellipses that are circles are a radius too."""
    w, h = shape.box[2], shape.box[3]
    geom = shape.geom or "rect"
    adj = shape.adj or {}
    short = min(w, h)
    if geom == "roundRect":
        return shape.radius * short
    if geom == "ellipse" and abs(w - h) < 1:
        return short / 2
    if geom in ("round2SameRect", "round1Rect", "round2DiagRect", "snip2SameRect"):
        a1 = adj.get("adj1", 16667) / 100000 * short
        a2 = adj.get("adj2", 0) / 100000 * short
        return [a1, a1, a2, a2] if geom == "round2SameRect" else [0, a1, 0, 0] if geom == "round1Rect" else [a1, 0, a1, 0]
    return 0


def preset_path(shape: Shape) -> tuple[str, list] | None:
    """SVG path data and its view [w, h] for a preset geometry CSS cannot draw (triangles, arrows, chevrons, ellipses ...),
    with the preset's default adjustments (or the file's); None for a geometry not covered (drawn as a rectangle)."""
    w, h = shape.box[2], shape.box[3]
    s = min(w, h)
    adj = shape.adj or {}
    a = lambda name, default: adj.get(name, default) / 100000          # noqa: E731
    g = shape.geom
    pts: list | None = None
    if g == "ellipse":
        return (f"M0 {h / 2:g} A{w / 2:g} {h / 2:g} 0 1 0 {w:g} {h / 2:g} A{w / 2:g} {h / 2:g} 0 1 0 0 {h / 2:g} Z", [w, h])
    if g == "triangle":
        pts = [(w * a("adj", 50000), 0), (w, h), (0, h)]
    elif g == "rtTriangle":
        pts = [(0, 0), (0, h), (w, h)]
    elif g == "diamond":
        pts = [(w / 2, 0), (w, h / 2), (w / 2, h), (0, h / 2)]
    elif g == "parallelogram":
        o = s * a("adj", 25000)
        pts = [(o, 0), (w, 0), (w - o, h), (0, h)]
    elif g == "trapezoid":
        o = s * a("adj", 25000)
        pts = [(o, 0), (w - o, 0), (w, h), (0, h)]
    elif g == "hexagon":
        o = s * a("adj", 25000)
        pts = [(o, 0), (w - o, 0), (w, h / 2), (w - o, h), (o, h), (0, h / 2)]
    elif g == "homePlate":
        x = w - s * a("adj", 50000)
        pts = [(0, 0), (x, 0), (w, h / 2), (x, h), (0, h)]
    elif g == "chevron":
        x = s * a("adj", 50000)
        pts = [(0, 0), (w - x, 0), (w, h / 2), (w - x, h), (0, h), (x, h / 2)]
    elif g in ("rightArrow", "leftArrow"):
        t, hl = h * a("adj1", 50000), s * a("adj2", 50000)
        y1 = (h - t) / 2
        pts = [(0, y1), (w - hl, y1), (w - hl, 0), (w, h / 2), (w - hl, h), (w - hl, h - y1), (0, h - y1)]
        if g == "leftArrow":
            pts = [(w - x, y) for x, y in pts]
    elif g in ("upArrow", "downArrow"):
        t, hl = w * a("adj1", 50000), s * a("adj2", 50000)
        x1 = (w - t) / 2
        pts = [(x1, h), (x1, hl), (0, hl), (w / 2, 0), (w, hl), (w - x1, hl), (w - x1, h)]
        if g == "downArrow":
            pts = [(x, h - y) for x, y in pts]
    elif g == "plus":
        t = s * a("adj", 25000)
        pts = [(t, 0), (w - t, 0), (w - t, t), (w, t), (w, h - t), (w - t, h - t), (w - t, h), (t, h), (t, h - t), (0, h - t), (0, t), (t, t)]
    elif g == "star5":
        cx, cy, r = w / 2, h / 2, min(w, h) / 2
        pts = []
        for k in range(10):
            ang = -math.pi / 2 + k * math.pi / 5
            rr = r if k % 2 == 0 else r * 0.382
            pts.append((cx + rr * math.cos(ang) * (w / (2 * r)), cy + rr * math.sin(ang) * (h / (2 * r))))
    if pts is None:
        return None
    return "M" + " L".join(f"{x:.2f} {y:.2f}" for x, y in pts) + " Z", [w, h]


def _dominant(paras: list) -> Para | None:
    return max(paras, key=lambda p: (p.size or 0, len(p.text)), default=None)


def _overlap(a: list, c: list) -> bool:
    return a[0] < c[0] + c[2] and c[0] < a[0] + a[2] and a[1] < c[1] + c[3] and c[1] < a[1] + a[3]


def _box(b: _Build, shape: Shape, inset: bool = True) -> CommentedSeq:
    return b.box(shape.box, shape.inset if inset else None)


# ================================================================================================ the slides ===
def derive_theme(f: Faithful) -> dict:
    """The deck's theme before the slides are written: the title's look and band (the most common), so a slide whose title
    is like the others pins nothing."""
    b, pres = f.b, f.pres
    titles = []
    for sl in pres.slides:
        for s in sl.shapes:
            if s.kind == "text" and s.ph in ("title", "ctrTitle") and s.box is not None and s.paras:
                titles.append(s)
    boxes: dict = {}
    role: dict = {}

    def most(values):
        values = [tuple(v) if isinstance(v, list) else v for v in values if v is not None]
        return max(set(values), key=values.count) if values else None

    if titles:
        box = most([tuple(round(v, 1) for v in b.pt_box(s.box, s.inset)) for s in titles])
        if box:
            boxes["title"] = list(box)
        probe = [f.style(s, None, True) for s in titles]
        for key in ("size", "leading", "family", "color", "weight", "align", "italic"):
            v = most([st.get(key) for st in probe])
            if v is not None:
                role[key] = v
        role.setdefault("weight", "normal")
        role.setdefault("align", "left")
        role.setdefault("italic", False)
        role.setdefault("leading", 1.2)
    return {"boxes": boxes, "title_role": role}


def derive_fonts(f: Faithful) -> None:
    """The deck's heading and body typefaces (the most common of the title placeholders and of everything else) and its
    paper (the most common slide background), before any slide is written."""
    pres = f.pres
    texts = [p for sl in pres.slides for s in sl.shapes if s.kind == "text" for p in s.paras]
    titles = [p for sl in pres.slides for s in sl.shapes if s.kind == "text" and s.ph in ("title", "ctrTitle") for p in s.paras]

    def most_used(paras, default):
        """The typeface that sets the most characters (a paragraph that names none uses the theme's)."""
        weight: dict = {}
        for p in paras:
            face = p.font or default
            if face:
                weight[face] = weight.get(face, 0) + len(p.text)
        return max(weight, key=weight.get) if weight else None

    def most(values):
        values = [v for v in values if v]
        return max(set(values), key=values.count) if values else None

    major, minor = pres.theme.get("fonts", {}).get("major"), pres.theme.get("fonts", {}).get("minor")
    f.heading = f.family(most_used(titles, major), True)
    f.body = f.family(most_used([p for p in texts if not any(p is t for t in titles)], minor))
    f.paper = most([sl.background["fill"] for sl in pres.slides
                    if sl.background and sl.background.get("fill") and "gradient" not in sl.background["fill"]])


def slides(b: _Build, sids: list, section_of: dict, ids_taken: set) -> tuple[CommentedSeq, dict]:
    """The faithful slides of ``b.pres`` and the theme document: returns (slides, theme mapping)."""
    f = Faithful(b)
    derive_fonts(f)
    base = derive_theme(f)
    title_base = dict(base["title_role"])
    theme_box = base["boxes"].get("title")
    ids = _Ids(ids_taken)
    out = CommentedSeq()
    for index, (slide, sid) in enumerate(zip(b.pres.slides, sids)):
        out.append(_slide(f, slide, index, sid, ids, section_of.get(slide.key), title_base, theme_box))
    theme = write_theme(f, base)
    b.faithful_state = f
    return out, theme


def _slide(f: Faithful, slide: Slide, index: int, sid: str, ids: _Ids, section: str | None, title_base: dict,
           theme_box) -> CommentedMap:
    b = f.b
    c = P._classify(b, slide)
    doc = CommentedMap()
    doc["id"] = sid
    doc["template"] = "free"
    if section:
        doc["section"] = section
    if slide.hidden:
        doc["hidden"] = True
    title = c["title"]
    if title is not None:
        doc["title"] = P._scalar(P._text_of(title))
    bg = _background(f, slide)
    if bg is not None:
        doc["background"] = bg
    figures, boxes, styles, extras = CommentedSeq(), CommentedMap(), CommentedMap(), CommentedSeq()
    used = set(P.RESERVED_IDS)
    fig_ids = set(map(id, c["figs"]))
    items: list = []                 # (extra | None, shape, position in z-order, figure id | None)
    counters: dict = {}

    def fresh(base: str) -> str:
        counters[base] = counters.get(base, 0) + 1
        out_id = f"{base}{counters[base]}"
        while out_id in used:
            counters[base] += 1
            out_id = f"{base}{counters[base]}"
        used.add(out_id)
        return out_id

    ordered = [(s, True) for s in slide.decor] + [(s, False) for s in slide.shapes]
    for pos, (shape, decor) in enumerate(ordered):
        if shape.kind == "skip":
            if shape.ph == "sldNum" and not decor:
                f.numbered = True
                if not f.number and shape.box is not None:
                    f.number = {"box": shape.box, **{k: v for k, v in shape.defaults.items() if v}}
            continue
        if shape.kind == "text" and shape.ph in P.SKIPPED_PH:
            continue
        if shape.kind == "text" and not decor and P._is_page_number(b, shape, slide):
            f.numbered = True
            if not f.number:
                top = _dominant(shape.paras)
                f.number = {"box": shape.box, "size": top.size, "color": top.color, "font": top.font, "align": top.align}
            continue
        if shape is title:
            if shape.box is None:
                b.say(sid, "the title has no position of its own: it sits in the theme's title band")
            else:
                pinned = tuple(round(v, 1) for v in b.pt_box(shape.box, shape.inset))
                if theme_box is None or tuple(pinned) != tuple(theme_box):
                    boxes["title"] = _box(b, shape)
            st = f.style(shape, title_base, True)
            f.note_size(st.get("size") or title_base.get("size"))
            if st:
                styles["title"] = st
            continue
        if shape.kind == "text":
            e = _text_extra(f, shape, fresh, decor)
            if e is not None:
                items.append((e, shape, pos, None))
        elif shape.kind == "other":
            e = _shape_extra(f, shape, fresh, sid)
            if e is not None:
                items.append((e, shape, pos, None))
        elif shape.kind == "picture":
            if shape.box is None:
                b.say(sid, f"picture {shape.name or shape.media}: it has no position; not imported")
                continue
            if id(shape) in fig_ids and not decor and not shape.rot:
                record = P._figure(b, shape, sid, ids)
                if record is None:
                    continue
                fid, n = record["id"], 2
                while fid in used:
                    fid, n = f"{record['id']}-{n}", n + 1
                used.add(fid)
                fig = CommentedMap()
                fig["id"] = fid
                fig["src"] = record["src"]
                crop = P._flip_crop(shape.crop, shape.flip)
                if crop:
                    fig["crop"] = P._flow(crop)
                figures.append(fig)
                boxes[fid] = b.box(shape.box)
                items.append((None, shape, pos, fid))
            else:
                tmp: CommentedSeq = CommentedSeq()
                P._image_extra(b, shape, sid, tmp, used)
                if tmp:
                    e = tmp[0]
                    if shape.rot:
                        e["rotate"] = P._r(shape.rot)
                    r = preset_radius(shape) if shape.geom in ("roundRect", "ellipse") else 0
                    if r:
                        e["radius"] = P._r(r * b.k)
                    if shape.shadow:
                        e["shadow"] = P._flow([P._r(shape.shadow[0] * b.k), P._r(shape.shadow[1] * b.k), P._r(shape.shadow[2] * b.k), shape.shadow[3]])
                    items.append((e, shape, pos, None))
        elif shape.kind == "table":
            b.count("tables")
            for cell in shape.cells:
                e = _cell_extra(f, shape, cell, fresh)
                if e is not None:
                    items.append((e, shape, pos, None))
    fig_boxes = [(pos, shape.box) for e, shape, pos, fid in items if fid and shape.box]
    for e, shape, pos, fid in items:
        if e is None:
            continue
        if shape.box and (shape.decor or any(fp > pos and _overlap(shape.box, fb) for fp, fb in fig_boxes)):
            e["z"] = -1                                    # under a picture that is above it in the file
        extras.append(e)
    if figures:
        doc["figures"] = figures
    if boxes:
        doc["boxes"] = boxes
    if styles:
        doc["styles"] = styles
    if extras:
        doc["extras"] = extras
    if slide.notes.strip():
        doc["notes"] = P._scalar(slide.notes)
        b.count("notes")
    for s in c["other"]:
        if not s.geom:
            b.dropped[s.what] = b.dropped.get(s.what, 0) + 1
    if slide.builds:
        b.say(sid, "its animations are not imported: every element shows from the start (add steps in liv)")
    for m in slide.messages:
        b.say(sid, m)
    b.count("free")
    return doc


def _background(f: Faithful, slide: Slide):
    """A slide's ``background`` when it is not the deck's paper: a colour (or gradient), or {image, color}."""
    bg = slide.background
    if not bg:
        return None
    if bg.get("image"):
        src = P._plain_file(f.b, Shape("picture", media=bg["image"]), "background")
        if src:
            out = CommentedMap(image=src)
            if bg.get("fill"):
                out["color"] = f.color(bg["fill"])
            return out
    if bg.get("fill") and bg["fill"] != f.paper:
        return f.color(bg["fill"])
    return None


def _text_extra(f: Faithful, shape: Shape, fresh, decor: bool) -> CommentedMap | None:
    b = f.b
    if shape.box is None:
        if decor:
            return None
        b.say(None, f"text {shape.name!r} has no position; it is placed in the content band")
        shape = Shape(**{**shape.__dict__, "box": [48, 116, 864, 312]})
    shaped = bool(shape.fill or shape.line or shape.shadow) and shape.geom not in (None,)
    e = CommentedMap()
    e["id"] = fresh("master" if decor else "text")
    e["type"] = "text"
    e["text"] = P._scalar(P._text_of(shape))
    style = f.style(shape)
    if shaped:
        look = f.look(shape)
        path = None
        if shape.geom == "custGeom" and shape.path is not None:
            path = (shape.path[0], [shape.path[1], shape.path[2]])
        elif shape.geom in _PATH_PRESETS and not (shape.geom == "ellipse" and abs(shape.box[2] - shape.box[3]) < 1):
            path = preset_path(shape)
        e["box"] = look.pop("_box")
        lw = shape.line[1] if shape.line else 0.0
        l, t, r, bt = shape.inset
        e["inset"] = P._flow([P._r((l + lw / 2) * b.k), P._r((t + lw / 2) * b.k), P._r((r + lw / 2) * b.k), P._r((bt + lw / 2) * b.k)])
        for k, v in look.items():
            if path and k in ("radius", "dash"):
                continue
            e[k] = v
        if path:
            e["d"], e["view"] = path[0], P._flow([P._r(path[1][0]), P._r(path[1][1])])
    else:
        e["box"] = _box(b, shape)
        if shape.rot:
            e["rotate"] = P._r(shape.rot)
    e["style"] = style
    lines = f.lines(shape, style)
    if lines is not None:
        e["lines"] = lines
    f.note_size(style.get("size"), *[(ln or {}).get("size") for ln in (lines or [])])
    if any(p.level > 0 for p in shape.paras):
        b.count("levels")
    return e


_PATH_PRESETS = ("ellipse", "triangle", "rtTriangle", "diamond", "parallelogram", "trapezoid", "hexagon", "homePlate", "chevron",
                 "rightArrow", "leftArrow", "upArrow", "downArrow", "plus", "star5")


def _shape_extra(f: Faithful, shape: Shape, fresh, sid: str) -> CommentedMap | None:
    """A shape without text: a rect, a path (custom or preset geometry) or a line (an arrow when it has an arrow head)."""
    b = f.b
    if shape.box is None or shape.geom is None:
        return None
    if shape.geom in ("line", "straightConnector1") or shape.geom.startswith(("bentConnector", "curvedConnector")):
        if not shape.line:
            return None
        x, y, w, h = shape.box
        fx, fy = shape.flip
        p1 = [x + (w if fx else 0), y + (h if fy else 0)]
        p2 = [x + (0 if fx else w), y + (0 if fy else h)]
        head, tail = shape.line[3], shape.line[4]
        if head and not tail:
            p1, p2 = p2, p1                                     # the arrow head is at the start: draw it from the other end
        e = CommentedMap()
        e["id"] = fresh("line")
        e["type"] = "arrow" if (head or tail) else "line"
        e["from"] = P._flow([P._r(b.ox + p1[0] * b.k), P._r(b.oy + p1[1] * b.k)])
        e["to"] = P._flow([P._r(b.ox + p2[0] * b.k), P._r(b.oy + p2[1] * b.k)])
        e["stroke"] = f.color(shape.line[0])
        e["width"] = max(0.5, P._r(shape.line[1] * b.k))
        if shape.line[2]:
            e["dash"] = shape.line[2]
        if shape.shadow:
            e["shadow"] = P._flow([P._r(shape.shadow[0] * b.k), P._r(shape.shadow[1] * b.k), P._r(shape.shadow[2] * b.k), shape.shadow[3]])
        if shape.geom.startswith(("bentConnector", "curvedConnector")):
            b.count("elbow_as_line")
        return e
    if not (shape.fill or shape.line):
        return None
    look = f.look(shape)
    path = None
    if shape.geom == "custGeom":
        if shape.path is not None:
            path = (shape.path[0], [shape.path[1], shape.path[2]])
    elif shape.geom in _PATH_PRESETS and not (shape.geom == "ellipse" and abs(shape.box[2] - shape.box[3]) < 1):
        path = preset_path(shape)
    elif shape.geom not in ("rect", "roundRect", "ellipse", "round2SameRect", "round1Rect", "round2DiagRect", "snip2SameRect"):
        b.count("preset_as_rect")
        b.preset_missing.add(shape.geom)
    e = CommentedMap()
    if path:
        e["id"] = fresh("path")
        e["type"] = "path"
        e["box"] = P._flow([P._r(b.ox + shape.box[0] * b.k), P._r(b.oy + shape.box[1] * b.k), P._r(shape.box[2] * b.k), P._r(shape.box[3] * b.k)])
        e["d"] = path[0]
        e["view"] = P._flow([P._r(path[1][0]), P._r(path[1][1])])
        look.pop("_box")
        look.pop("radius", None)
    else:
        e["id"] = fresh("rect")
        e["type"] = "rect"
        e["box"] = look.pop("_box")
    for k, v in look.items():
        e[k] = v
    return e


def _cell_extra(f: Faithful, table: Shape, cell: dict, fresh) -> CommentedMap | None:
    b = f.b
    if not (cell["paras"] or cell.get("fill") or cell.get("line")):
        return None
    fake = Shape("text", box=cell["box"], paras=cell["paras"], inset=cell["inset"], fill=cell.get("fill"), line=cell.get("line"),
                 geom="rect", anchor=cell.get("anchor"))
    if cell["paras"]:
        return _text_extra(f, fake, lambda base: fresh("table"), False)
    look = f.look(fake)
    e = CommentedMap()
    e["id"] = fresh("table")
    e["type"] = "rect"
    e["box"] = look.pop("_box")
    for k, v in look.items():
        e[k] = v
    return e


def write_theme(f: Faithful, base: dict) -> dict:
    """The deck's theme mapping (written as theme.yaml by pptx.build): typefaces, palette, title look and band, number."""
    b, pres = f.b, f.pres
    theme = CommentedMap()
    heading, body = f.heading, f.body
    fonts = CommentedMap()
    if heading:
        fonts["serif"] = heading
    if body:
        fonts["sans"] = body
    if fonts:
        theme["fonts"] = fonts
    faces = CommentedSeq()
    families = set()
    for face in pres.fonts:
        if face["family"] in VENDORED:
            continue
        fdir = b.out_dir / "fonts"
        fdir.mkdir(parents=True, exist_ok=True)
        name = f"{face['family'].replace(' ', '')}-{'Bold' if face['weight'] >= 700 else 'Regular'}{'Italic' if face['italic'] else ''}.ttf"
        (fdir / name).write_bytes(face["data"])
        faces.append(P._fmap(family=face["family"], src=f"fonts/{name}", weight=face["weight"], style="italic" if face["italic"] else "normal"))
        families.add(face["family"])
    if faces:
        theme["font_faces"] = faces
    colors = CommentedMap()
    ink = (pres.scheme.get("tx1") or "").lower()
    if ink:
        colors["ink"] = ink
    for key, token in PALETTE_TOKENS.items():
        if key != "tx1" and pres.scheme.get(key):
            colors[token] = pres.scheme[key].lower()
    if f.paper:
        colors["paper"] = f.paper.lower()
    theme["colors"] = colors
    # the background of a slide that is the deck's paper pins nothing
    roles = CommentedMap()
    if base["title_role"]:
        r = CommentedMap(**{k: v for k, v in base["title_role"].items() if v is not None})
        if "family" in r:
            del r["family"]                                    # the title role's family is `serif`: the heading typeface
        r.fa.set_flow_style()
        roles["title"] = r
    boxes = CommentedMap()
    if base["boxes"].get("title"):
        boxes["title"] = P._flow(list(base["boxes"]["title"]))
    if f.numbered and f.number.get("box"):
        x, y, w, h = f.number["box"]
        right = b.ox + (x + w) * b.k
        align = {"r": "right", "ctr": "center"}.get(f.number.get("align") or "", None) or "right"
        boxes["number"] = P._flow([P._r(right - 60), P._r(b.oy + y * b.k), 60, P._r(h * b.k)])
        num = CommentedMap(size=P._r((f.number.get("size") or 12) * b.k), align=align)
        col = f.color(f.number.get("color"))
        if col:
            num["color"] = col
        if f.number.get("font"):
            num["family"] = f.family(f.number["font"])
        num.fa.set_flow_style()
        roles["number"] = num
    if roles:
        theme["roles"] = roles
    if boxes:
        theme["boxes"] = boxes
        if boxes.get("title"):
            theme["margin"] = P._r(boxes["title"][0])                  # the title's left edge: what new slides' templates use
    theme["page_numbers"] = bool(f.numbered)
    if f.min_size is not None and f.min_size < DEFAULT_FLOOR:
        theme["floor"] = P._r(f.min_size)                   # the original's smallest text is the deck's floor, never above 18
    return theme
