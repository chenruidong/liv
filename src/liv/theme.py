"""Theme defaults (points on a 960 x 540 page) and the resolved style of every element role.

A deck's ``theme.yaml`` (or an inline ``theme:`` mapping) overrides any key below; a slide's ``styles:`` and an
element's ``style:`` override per element.  Sizes never shrink to fit: text that does not fit is a lint finding.
"""
from __future__ import annotations

import copy
from pathlib import Path

PAGE = (960, 540)

DEFAULTS: dict = {
    "margin": 48,
    "fonts": {"serif": "Liberation Serif", "sans": "Liberation Sans", "mono": "Liberation Mono"},
    "colors": {"ink": "#111111", "paper": "#ffffff", "muted": "#8a8a8a", "accent": "#b42318",
               "bar": "transparent", "bar_ink": "#111111"},
    # size: pt; leading: line height / size; family: serif | sans | mono
    "roles": {
        "display":   {"size": 48, "leading": 1.15, "family": "serif", "weight": "bold", "align": "center"},
        "subtitle":  {"size": 28, "leading": 1.25, "family": "serif", "weight": "bold", "align": "center"},
        "byline":    {"size": 20, "leading": 1.3, "family": "sans", "weight": "bold", "align": "center"},
        "title":     {"size": 36, "leading": 1.17, "family": "serif", "weight": "bold", "align": "center"},
        "agenda":    {"size": 32, "leading": 1.5, "family": "sans", "weight": "normal", "align": "left"},
        "aside":     {"size": 24, "leading": 1.5, "family": "sans", "weight": "normal", "italic": True, "align": "left"},
        "body":      {"size": 26, "leading": 1.38, "family": "sans", "weight": "normal", "align": "left"},
        "takeaway":  {"size": 24, "leading": 1.25, "family": "sans", "weight": "normal", "align": "center"},
        "label":     {"size": 22, "leading": 1.25, "family": "sans", "weight": "normal", "align": "center"},
        "extra":     {"size": 22, "leading": 1.25, "family": "sans", "weight": "normal", "align": "left"},
        "cite":      {"size": 16, "leading": 1.25, "family": "serif", "weight": "normal", "italic": True, "align": "right", "color": "ink"},
        "number":    {"size": 12, "leading": 1.2, "family": "sans", "weight": "normal", "align": "center", "color": "ink"},
        "appendix_title": {"size": 28, "leading": 1.2, "family": "serif", "weight": "bold", "align": "left"},
        "appendix":  {"size": 18, "leading": 1.33, "family": "sans", "weight": "normal", "align": "left"},
    },
    "floor": 18,                 # smallest audience text; the GUI stepper stops here (a deck's theme may set its own)
    "appendix_floor": 14,
    "floor_exempt": ["cite", "number"],
    "bands": {"title_top": 20, "title_bottom": 108, "content_top": 116, "content_bottom": 428,
              "content_bottom_no_takeaway": 500, "bar_top": 440, "bar_bottom": 512, "cite_top": 494, "number_top": 516,
              "no_title_content_top": 24},
    "gaps": {"figure": 24, "label": 30},
    "budgets": {"words_warn": 30, "words_error": 50, "title_words_warn": 14, "max_body_lines": 6,
                "figure_text_min": 14, "png_default_pt": 10, "figure_area_min": 0.5, "max_figures": 3, "max_agenda": 5},
    "page_numbers": True,
    "page_number_format": "{i}",
    "page_number_style": "text", # text | progress | dots | html (or page_numbers: false to hide)
    "page_number_on_title": False,
    "takeaway_bar": "hug",       # hug: the bar fits the text; full: the bar spans the content width
}

#: ``kind: weekly`` (the lab's weekly-meeting template, reference/weekly_template.pdf): merged over DEFAULTS before
#: the deck's own theme.  Measured on the template's pages (Keynote, 1920 x 1080 pt, so every value is half of it):
#: Helvetica Neue Bold title 42.5 pt (tracking -2.2%) with its baseline at 85.5, Bold subtitle 27.5 at 122.5, Italic
#: bullets 24 pt on a 25.72 pt line pitch with the first baseline at 192 and 22.5 pt between bullets, the glyph
#: (29.5 pt, 2.5 pt below the baseline) at x 49.5 and the text at 73.5 (41.5 and 65.5 beside figures), figures in the
#: right column x 508-952, axis labels and legends Italic 15.5, callouts Italic 12, paper #d5d5d5 (0.836 grey).
WEEKLY: dict = {
    "fonts": {"serif": "Helvetica Neue", "sans": "Helvetica Neue"},
    "colors": {"ink": "#000000", "paper": "#d5d5d5", "muted": "#6e6e6e", "accent": "#0f8fdc", "callout": "#8c8c8c",
               "bar": "transparent", "bar_ink": "#000000"},
    "roles": {
        "display":    {"size": 42.5, "leading": 1.17, "family": "sans", "weight": "bold", "align": "left"},
        "title":      {"size": 42.5, "leading": 1.17, "family": "sans", "weight": "bold", "align": "left", "tracking": -0.022},
        "subtitle":   {"size": 27.5, "leading": 1.17, "family": "sans", "weight": "bold", "align": "left"},
        "byline":     {"size": 20, "leading": 1.3, "family": "sans", "weight": "normal", "align": "left"},
        "body":       {"size": 24, "leading": 1.0717, "family": "sans", "weight": "normal", "italic": True, "align": "left"},
        "body2":      {"size": 21, "leading": 1.0717, "family": "sans", "weight": "normal", "italic": True, "align": "left"},
        "label":      {"size": 18, "leading": 1.2, "family": "sans", "weight": "normal", "italic": True, "align": "center"},
        "extra":      {"size": 20, "leading": 1.2, "family": "sans", "weight": "normal", "italic": True, "align": "left"},
        "annotation": {"size": 15.5, "leading": 1.2, "family": "sans", "weight": "normal", "italic": True, "align": "center"},
        "hint":       {"size": 18, "leading": 1.3, "family": "sans", "weight": "normal", "italic": True, "align": "left",
                       "color": "muted"},
        "cite":       {"size": 16, "leading": 1.25, "family": "sans", "weight": "normal", "italic": True, "align": "right", "color": "ink"},
        "number":     {"size": 12, "leading": 1.2, "family": "sans", "weight": "normal", "align": "center", "color": "ink"},
    },
    "annotation_floor": 14,      # callouts beside a figure (the template's are 15.5 pt)
    "page_numbers": False,
    "budgets": {"max_figures": 2, "bullet_words_warn": 30, "words_warn": 1000, "words_error": 1000},
    # geometry of the weekly templates (layout.py), pt from the page's top-left corner
    "weekly": {
        "left": 49.5, "right": 48,                  # titles and full-width bullets (the glyph sits at `left`)
        "title_top": 45, "title_h": 50,
        "subtitle_top": 95.5, "subtitle_h": 33,
        "body_top": 170.5, "body_bottom": 518,
        "column_left": 41.5, "column_right": 484,   # slides with figures: the text column
        "figure_left": 508, "figure_right": 952, "figure_top": 26, "figure_bottom": 522, "figure_gap": 6,
        "bullet_gap": 22.5,                         # space between two bullets
        "indent": 24,                               # bullet glyph to text (1 em of body text)
        "indent2": 24,                              # a level-2 bullet starts this much further right
    },
}

KINDS = ("talk", "weekly")

#: The colour of a role whose style (theme role, slide ``styles``, element ``style``) names none; ``ink`` for the
#: rest.  The takeaway's default colour is ``bar_ink`` (which follows ``ink`` when ``bar`` is transparent).
ROLE_COLOR = {"takeaway": "bar_ink"}


def merge(base: dict, override: dict | None) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _normalize_font_faces(theme: dict, asset_index: dict[str, str] | None = None) -> None:
    """Normalize ``theme['font_faces']`` entries whether ``src`` is a relative path or ``sha256:...``."""
    faces = theme.get("font_faces")
    if not isinstance(faces, list):
        return
    normalized = []
    for f in faces:
        if not isinstance(f, dict):
            continue
        entry = dict(f)
        src = str(entry.get("src") or "")
        entry["family"] = str(entry.get("family") or "")
        entry["src"] = src
        entry["weight"] = entry.get("weight", 400)
        entry["style"] = str(entry.get("style") or "normal")
        if src.startswith("sha256:"):
            entry.setdefault("asset_id", src)
        elif asset_index and src in asset_index:
            entry.setdefault("asset_id", asset_index[src])
        normalized.append(entry)
    theme["font_faces"] = normalized


def load_theme_dict(raw: dict | None, deck_dir: Path | None = None, *, kind: str | None = None,
                    asset_index: dict[str, str] | None = None) -> dict:
    """Resolve an inline theme mapping against DEFAULTS (or WEEKLY when ``kind == 'weekly'``)."""
    from . import yamlio
    override = yamlio.plain(raw) or {} if raw is not None else {}
    if not isinstance(override, dict):
        override = {}
    theme = merge(merge(DEFAULTS, WEEKLY) if kind == "weekly" else DEFAULTS, override)
    override_colors = override.get("colors") if isinstance(override.get("colors"), dict) else {}
    if "bar_ink" not in override_colors and theme["colors"].get("bar") in (None, "", "none", "transparent"):
        theme["colors"]["bar_ink"] = theme["colors"]["ink"]
    theme["page"] = list(PAGE)
    # a deck's own `floor` (smallest audience text; 18 unless the theme says: an imported deck sets its original's smallest
    # size) also lowers the appendix and annotation floors that would sit above it
    for key in ("appendix_floor", "annotation_floor"):
        if isinstance(theme.get(key), (int, float)) and isinstance(theme.get("floor"), (int, float)):
            theme[key] = min(theme[key], theme["floor"])
    _normalize_font_faces(theme, asset_index=asset_index)
    return theme


def load_theme(deck_dir: Path | None, spec, kind: str | None = None, *,
               asset_index: dict[str, str] | None = None) -> dict:
    """``spec`` is the deck's ``theme`` value: None, a file name relative to the deck folder, or a mapping.  ``kind``
    is the deck's ``kind``: ``weekly`` starts from the weekly template's look (WEEKLY) instead of the talk's."""
    from . import yamlio
    if spec is None:
        override = {}
    elif isinstance(spec, str):
        path = Path(deck_dir) / spec if deck_dir is not None else None
        override = yamlio.plain(yamlio.load(path)) or {} if (path is not None and path.exists()) else {}
    else:
        override = yamlio.plain(spec)
    return load_theme_dict(override, deck_dir, kind=kind, asset_index=asset_index)


def role_style(theme: dict, role: str, *overrides: dict | None) -> dict:
    """The resolved style of an element: role defaults, then each override (a slide's ``styles`` entry, the element's
    own ``style``).  Colours and families are resolved to CSS values (``color`` is ``ROLE_COLOR`` of the element's role
    unless a style sets one); ``size`` stays in pt."""
    style = dict(theme["roles"].get(role) or theme["roles"]["extra"])
    for override in overrides:
        if not override:
            continue
        if isinstance(override, str):                       # a role token: borrow that role's look
            style.update(theme["roles"].get(override, {}))
            continue
        style.update({k: v for k, v in override.items() if v is not None})
    family = style.get("family", "sans")
    style.setdefault("font", theme["fonts"].get(family, family))
    color = style.get("color", ROLE_COLOR.get(role, "ink"))
    style["color"] = theme["colors"].get(color, color)
    for key in ("fill", "stroke"):
        if isinstance(style.get(key), str):
            style[key] = theme["colors"].get(style[key], style[key])
    style.setdefault("weight", "normal")
    style.setdefault("italic", False)
    style.setdefault("align", "left")
    style.setdefault("leading", 1.3)
    return style
