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
    "fonts": {"serif": "Liberation Serif", "sans": "Liberation Sans"},
    "colors": {"ink": "#111111", "paper": "#ffffff", "muted": "#8a8a8a", "accent": "#b42318",
               "bar": "#5a5a5a", "bar_ink": "#ffffff"},
    # size: pt; leading: line height / size; family: serif | sans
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
    "floor": 18,                 # smallest audience text; the GUI stepper stops here
    "appendix_floor": 14,
    "floor_exempt": ["cite", "number"],
    "bands": {"title_top": 20, "title_bottom": 108, "content_top": 116, "content_bottom": 428,
              "content_bottom_no_takeaway": 500, "bar_top": 440, "bar_bottom": 512, "cite_top": 494, "number_top": 516,
              "no_title_content_top": 24},
    "gaps": {"figure": 24, "label": 30},
    "budgets": {"words_warn": 30, "words_error": 50, "title_words_warn": 14, "max_body_lines": 6,
                "figure_text_min": 14, "png_default_pt": 10, "figure_area_min": 0.5, "max_figures": 3, "max_agenda": 5},
    "page_numbers": True,
    "takeaway_bar": "hug",       # hug: the dark bar fits the text; full: the bar spans the content width
}


def merge(base: dict, override: dict | None) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def load_theme(deck_dir: Path, spec) -> dict:
    """``spec`` is the deck's ``theme`` value: None, a file name relative to the deck folder, or a mapping."""
    from . import yamlio
    if spec is None:
        override = {}
    elif isinstance(spec, str):
        path = deck_dir / spec
        override = yamlio.plain(yamlio.load(path)) or {} if path.exists() else {}
    else:
        override = yamlio.plain(spec)
    theme = merge(DEFAULTS, override)
    theme["page"] = list(PAGE)
    return theme


def role_style(theme: dict, role: str, *overrides: dict | None) -> dict:
    """The resolved style of an element: role defaults, then each override (a slide's ``styles`` entry, the element's
    own ``style``).  Colours and families are resolved to CSS values; ``size`` stays in pt."""
    style = dict(theme["roles"].get(role) or theme["roles"]["extra"])
    for override in overrides:
        if not override:
            continue
        if isinstance(override, str):                       # a role token: borrow that role's look
            style.update(theme["roles"].get(override, {}))
            continue
        style.update({k: v for k, v in override.items() if v is not None})
    family = style.get("family", "sans")
    style["font"] = theme["fonts"].get(family, family)
    color = style.get("color", "ink")
    style["color"] = theme["colors"].get(color, color)
    style.setdefault("weight", "normal")
    style.setdefault("italic", False)
    style.setdefault("align", "left")
    style.setdefault("leading", 1.3)
    return style
