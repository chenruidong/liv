"""Where each element of a slide sits, in points from the page's top-left corner, from its template.

This is the geometry the browser positions (render.js) and the lint measures against.  A pinned box in the slide's
``boxes:`` replaces the template's box for that element; nothing else moves.  Text is never shrunk here: a box is a
box, and text that does not fit is reported by the lint from the browser's measurement.
"""
from __future__ import annotations

W, H = 960, 540
Box = list  # [x, y, w, h]


def content_band(theme: dict, has_title: bool, has_takeaway: bool) -> tuple[float, float]:
    b = theme["bands"]
    top = b["content_top"] if has_title else b["no_title_content_top"]
    bottom = b["content_bottom"] if has_takeaway else b["content_bottom_no_takeaway"]
    return top, bottom


def title_box(theme: dict) -> Box:
    b, m = theme["bands"], theme["margin"]
    return [m, b["title_top"], W - 2 * m, b["title_bottom"] - b["title_top"]]


def takeaway_box(theme: dict) -> Box:
    b, m = theme["bands"], theme["margin"]
    return [m, b["bar_top"], W - 2 * m, b["bar_bottom"] - b["bar_top"]]


def cite_box(theme: dict) -> Box:
    b, m = theme["bands"], theme["margin"]
    return [m, b["cite_top"], W - 2 * m, 22]


def number_box(theme: dict) -> Box:
    return [0, theme["bands"]["number_top"], W, 18]


def figure_row(theme: dict, n: int, top: float, bottom: float, labels: bool) -> list[tuple[Box, Box | None]]:
    """n figures side by side in the band: (figure box, label box or None) each."""
    m, gap, label_h = theme["margin"], theme["gaps"]["figure"], theme["gaps"]["label"]
    width = (W - 2 * m - gap * (n - 1)) / n
    out = []
    for k in range(n):
        x = m + k * (width + gap)
        if labels:
            out.append(([x, top + label_h, width, bottom - top - label_h], [x, top, width, label_h]))
        else:
            out.append(([x, top, width, bottom - top], None))
    return out


def agenda_rows(theme: dict, n: int, top: float, bottom: float, with_asides: bool) -> list[Box]:
    """n agenda items spread over the band like the talk's agenda slide: one row each, evenly spaced; each row is
    its whole slot (the text sits vertically centred in it), so a two-line item still fits."""
    m = theme["margin"]
    slot = (bottom - top) / max(n, 1)
    width = 420 if with_asides else W - 2 * m
    return [[m, top + slot * k + 4, width, slot - 8] for k in range(n)]


def aside_box(theme: dict, anchor: Box, top: float, bottom: float) -> Box:
    """The block of asides: right of the agenda items, spanning the content band.  The browser measures the block
    and slides it so that it centres on the focused item (``anchor``), clamped inside the band (render.js settle)."""
    m = theme["margin"]
    x = anchor[0] + anchor[2] + 24
    return [x, top, W - m - x, bottom - top]


def title_slide_boxes(theme: dict, has_hero: bool) -> dict[str, Box]:
    m = theme["margin"]
    return {
        "title": [m, 36, W - 2 * m, 116],
        "subtitle": [m, 152, W - 2 * m, 40],
        "hero": [144, 204, 672, 262] if has_hero else [144, 204, 672, 262],
        "byline": [m, 474, W - 2 * m, 56],
    }


def text_body_box(theme: dict, has_title: bool) -> Box:
    m = theme["margin"]
    top, bottom = content_band(theme, has_title, False)
    return [m, top, W - 2 * m, bottom - top]
