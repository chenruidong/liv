"""Lint: badges on the audience layer, never blockers (``liv lint`` exits 1 on errors).

``lint(resolved_deck, measured=None)`` reads the resolved deck JSON (CONTRACT §1) and, when given, the browser's
measured layout (CONTRACT §4), and returns one finding per problem (CONTRACT §5)::

    {"slide": id, "el": id | None, "rule": name, "level": "error" | "warning" | "info",
     "value": any, "message": str, "fix": {"op": ..., ...} | None}

Thresholds come from the resolved theme: ``budgets`` (word budgets, figure text minimum, figure area, counts),
``floor`` / ``appendix_floor`` / ``annotation_floor`` / ``floor_exempt`` (smallest audience text).  Hidden slides are
never linted.  Every rule works from the resolved deck alone except ``overflow`` (measured only) and ``title_lines``
(word count without a measurement, line count with one).  The rule table with its rationale is in docs/DESIGN.md.

A ``kind: weekly`` deck follows the weekly template instead of the talk's rules (the user's decision, 2026-10-08):
no slide word budget, no claim titles, no takeaway; instead a bullet length, one new thing per build, a text-only first
build, at most two figures, and the figure cache's checklist and staleness (WEEKLY_RULES).

A ``fix`` is an op the GUI or ``liv op`` can post as is (CONTRACT §2).  Fixes that remove or replace text
(``demote_to_notes``, ``set_takeaway``) carry ``expect``, the text the finding was computed from, so a finding that
went stale is refused instead of clobbering an edit (DESIGN decision 6).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from . import layout, theme as theme_mod
from .model import words

Finding = dict[str, Any]

RULES = ("words", "overflow", "min_pt", "title_lines", "label_not_claim", "takeaway_step", "figure_text",
         "figure_area", "too_many", "missing_source", "stale_figure",
         "widget_bounds", "widget_empty", "widget_syntax")
WEEKLY_RULES = ("overflow", "min_pt", "title_lines", "figure_text", "too_many", "missing_source", "stale_figure",
                "bullet_words", "one_new_thing", "first_build_text", "figure_fit", "figure_checklist",
                "widget_bounds", "widget_empty", "widget_syntax")
ALL_RULES = tuple(dict.fromkeys(RULES + WEEKLY_RULES))
LEVELS = ("error", "warning", "info")
LEVEL_RANK = {"error": 0, "warning": 1, "info": 2}

#: Text roles that are projected but never count toward the word budget (they are also floor-exempt by default).
AUDIENCE_EXEMPT_ROLES = ("cite", "number")
#: Templates whose words are not counted: text/appendix have their own line limit; an agenda is a list of big items.
WORDS_EXEMPT_TEMPLATES = ("text", "appendix", "agenda")
#: Templates whose title must be a claim, backed by a takeaway.
CLAIM_TEMPLATES = ("figure", "free")
TAKEAWAY_PLACEHOLDER = "So what…"
#: Assumed resolution of a raster figure without dpi metadata, and of SVG user units.
RASTER_DEFAULT_DPI = 100.0
SVG_DPI = 72.0
POINTS_PER_INCH = 72.0


# ======================================================================================================= public ===
def partition(resolved_deck: dict, measured: dict | None = None) -> tuple[list[Finding], list[Finding]]:
    """Split every finding on the deck into ``(active, dismissed)`` in slide order and rule order within a slide.

    ``measured`` is the layout the browser posted (``{"slides": {sid: {"elements": {eid: {...}}}}}``); without it the
    measured rules are skipped or fall back to a heuristic (see ``title_lines``).  A finding that matches one of its
    slide's ``lint_dismissed`` entries (and has not escalated in severity, changed figure file, or worsened beyond the
    rule's tolerance) moves to ``dismissed`` instead of ``active``.
    """
    theme = theme_mod.merge(theme_mod.DEFAULTS, resolved_deck.get("theme") or {})
    measured_slides = (measured or {}).get("slides") or {}
    rules = _WEEKLY if resolved_deck.get("kind") == "weekly" else _RULES
    active: list[Finding] = []
    dismissed: list[Finding] = []
    for slide in resolved_deck.get("slides") or []:
        if not isinstance(slide, dict) or slide.get("hidden"):
            continue
        measured_elements = (measured_slides.get(str(slide.get("id"))) or {}).get("elements") or {}
        ctx = _Slide(slide, theme, theme["budgets"], measured_elements)
        entries = [d for d in (slide.get("lint_dismissed") or []) if isinstance(d, dict)]
        for rule in rules:
            for finding in rule(ctx):
                if entries and any(_matches_dismissal(entry, finding, ctx) for entry in entries):
                    dismissed.append(finding)
                else:
                    active.append(finding)
    return active, dismissed


def lint(resolved_deck: dict, measured: dict | None = None, *, include_dismissed: bool = False) -> list[Finding]:
    """Every active finding on the deck, in slide order and rule order within a slide.

    When ``include_dismissed`` is true, dismissed findings are returned alongside active ones.
    """
    if not include_dismissed:
        return partition(resolved_deck, measured)[0]
    theme = theme_mod.merge(theme_mod.DEFAULTS, resolved_deck.get("theme") or {})
    measured_slides = (measured or {}).get("slides") or {}
    rules = _WEEKLY if resolved_deck.get("kind") == "weekly" else _RULES
    findings: list[Finding] = []
    for slide in resolved_deck.get("slides") or []:
        if not isinstance(slide, dict) or slide.get("hidden"):
            continue
        measured_elements = (measured_slides.get(str(slide.get("id"))) or {}).get("elements") or {}
        ctx = _Slide(slide, theme, theme["budgets"], measured_elements)
        for rule in rules:
            findings.extend(rule(ctx))
    return findings


def dismissal_entry(
    resolved_deck: dict,
    slide_id: str,
    rule: str,
    el: str | None = None,
    step: int | None = None,
    measured: dict | None = None,
    overrides: dict | None = None,
) -> dict[str, Any]:
    """Build the compact ``lint_dismissed`` record to store on ``slide_id`` for ``(rule, el, step)``.

    Captures the currently firing finding's severity and rule-specific baseline (printed pt, font pt, overflow excess,
    word count, figure ``src``, etc.) so routine edits keep the dismissal valid while worse or materially different
    errors re-surface.  Explicit fields in ``overrides`` fill in when a measured finding has not reached the server yet.
    """
    entry: dict[str, Any] = {"rule": str(rule)}
    if el is not None:
        entry["el"] = str(el)
    if step is not None:
        entry["step"] = int(step)
    slide = next((s for s in (resolved_deck.get("slides") or []) if isinstance(s, dict) and str(s.get("id")) == str(slide_id)), None)
    matched: Finding | None = None
    ctx: _Slide | None = None
    if slide is not None:
        theme = theme_mod.merge(theme_mod.DEFAULTS, resolved_deck.get("theme") or {})
        measured_elements = ((measured or {}).get("slides") or {}).get(str(slide_id), {}).get("elements") or {}
        ctx = _Slide(slide, theme, theme["budgets"], measured_elements)
        rules = _WEEKLY if resolved_deck.get("kind") == "weekly" else _RULES
        for fn in rules:
            for f in fn(ctx):
                if (f.get("rule") == rule
                        and (f.get("el") or None) == (el or None)
                        and f.get("step") == (int(step) if step is not None else None)):
                    matched = f
                    break
            if matched is not None:
                break
    if matched is not None and ctx is not None:
        entry["level"] = matched["level"]
        val = _baseline_value(matched, ctx)
        if val is not None:
            entry["value"] = val
        if rule == "title_lines" and _number((ctx.measured.get("title") or {}).get("lines")) is not None:
            entry["measured"] = True
        if rule == "one_new_thing" and _number(matched.get("value")) is not None:
            entry["count"] = _one_new_thing_count(ctx, int(matched["value"]))
        el_obj = ctx.by_id(str(el)) if el else None
        if el_obj is not None and el_obj.get("kind") == "image" and el_obj.get("src"):
            entry["src"] = str(el_obj["src"])
            if rule == "stale_figure":
                built = ((el_obj.get("cache") or {}).get("built") if isinstance(el_obj.get("cache"), dict) else None)
                if built:
                    entry["built"] = str(built)
    elif ctx is not None and el:
        el_obj = ctx.by_id(str(el))
        if el_obj is not None and el_obj.get("kind") == "image" and el_obj.get("src"):
            entry["src"] = str(el_obj["src"])
    if isinstance(overrides, dict):
        for key in ("level", "value", "src", "built", "count", "measured"):
            if key in overrides and overrides[key] is not None and key not in entry:
                entry[key] = overrides[key]
    return entry


def summary(findings: list[Finding]) -> dict[str, int]:
    """``{"errors": n, "warnings": n, "info": n}``."""
    counts = {"errors": 0, "warnings": 0, "info": 0}
    for finding in findings:
        level = finding.get("level")
        if level == "error":
            counts["errors"] += 1
        elif level == "warning":
            counts["warnings"] += 1
        elif level == "info":
            counts["info"] += 1
    return counts


def exit_code(findings: list[Finding]) -> int:
    """1 when any finding is an error, else 0 (the CLI's exit status)."""
    return 1 if summary(findings)["errors"] else 0


def figure_printed_pt(element: dict, default_pt: float = 10.0) -> float | None:
    """The size, in printed points, of the text inside an image element once it is scaled into its box.

    ``figure_width_in = w_px / dpi`` (dpi from the file or ``recipe.dpi`` for a raster, and 72 for an SVG, whose
    ``natural`` is in user units); a ``crop`` narrows the drawn part of the image accordingly.  The text size inside
    the file is ``recipe.min_font`` when the figure carries a recipe that states it, else ``default_pt`` (the theme's
    ``png_default_pt``).  ``printed_pt = text_pt * box_w / (figure_width_in * 72)``.  None when the image's natural
    size is unknown (missing or unreadable file), when a raster has no DPI metadata (so physical width is unknown), or
    when the element has no box.
    """
    natural = element.get("natural")
    box = element.get("box")
    if not natural or not box or len(natural) < 2 or len(box) < 3:
        return None
    width_px = _number(natural[0])
    if width_px is None or width_px <= 0:
        return None
    svg = str(element.get("src") or "").lower().endswith(".svg")
    dpi = _number(natural[2]) if len(natural) > 2 else None
    text_pt = default_pt
    recipe = element.get("recipe")
    stated = None
    cache = element.get("cache") if isinstance(element.get("cache"), dict) else {}
    if _number(cache.get("min_font")):
        # redrawn for a slot by the figure cache, with this text size: it prints at it times the scale the box
        # draws it at (1 while the box is the slot it was drawn for)
        return float(cache["min_font"]) * (fit_scale(element) or 1.0)
    if isinstance(recipe, dict):
        min_font = _number(recipe.get("min_font"))
        if min_font and min_font > 0:
            stated = text_pt = min_font
        if not dpi or dpi <= 0:
            recipe_dpi = _number(recipe.get("dpi"))
            if recipe_dpi and recipe_dpi > 0:
                dpi = recipe_dpi
    # Without a recipe, the file's dpi is the only clue to its text size.  matplotlib writes the dpi it drew at
    # (100 by default); an image pulled out of a PDF, a screenshot or a photo carries 72 dpi or nothing, and its text
    # size is unknown, so the rule stays silent rather than guess (calibrated 2026-10-06 on the talk's figures).
    if stated is None and (svg or not dpi or dpi <= 72.5):
        return None
    # A raster without DPI metadata has unknown physical width even when recipe.min_font is stated; guessing 100 dpi
    # turns high-resolution 3D renders / retina screenshots into bogus single-digit pt errors.
    if not svg and (not dpi or dpi <= 0):
        return None
    if not dpi or dpi <= 0:
        dpi = SVG_DPI
    width_px *= _crop_fraction(element.get("crop"))
    width_in = width_px / dpi
    return text_pt * float(box[2]) / (width_in * POINTS_PER_INCH)


def fit_scale(element: dict) -> float | None:
    """How much an image is scaled to fit its box (object-fit: contain, after its crop), from its physical size (pixels
    over its dpi); None without a dpi or a box."""
    natural, box = element.get("natural"), element.get("box")
    if not natural or not box or len(natural) < 3 or not _number(natural[2]) or not natural[2]:
        return None
    crop = element.get("crop") if isinstance(element.get("crop"), (list, tuple)) and len(element["crop"]) == 4 else [0, 0, 1, 1]
    w_pt = float(natural[0]) * (crop[2] - crop[0]) / float(natural[2]) * POINTS_PER_INCH
    h_pt = float(natural[1]) * (crop[3] - crop[1]) / float(natural[2]) * POINTS_PER_INCH
    if w_pt <= 0 or h_pt <= 0:
        return None
    return min(float(box[2]) / w_pt, float(box[3]) / h_pt)


# ====================================================================================================== context ===
@dataclass
class _Slide:
    """One slide with everything a rule needs: the resolved slide, theme, budgets and its measured elements."""
    data: dict
    theme: dict
    budgets: dict
    measured: dict

    @property
    def id(self) -> str:
        return str(self.data.get("id"))

    @property
    def template(self) -> str:
        return str(self.data.get("template") or "free")

    @property
    def elements(self) -> list[dict]:
        return [e for e in (self.data.get("elements") or []) if isinstance(e, dict)]

    @property
    def title_text(self) -> str:
        return str(self.data.get("title") or "")

    @property
    def steps(self) -> int:
        seen = [int(self.data.get("steps") or 1)]
        for e in self.elements:
            if e.get("step"):
                seen.append(int(e["step"]))
            if e.get("until"):
                seen.append(int(e["until"]) - 1)
        return max(1, max(seen))

    def visible_at(self, element: dict, step: int) -> bool:
        if not _is_on(element, step):
            return False
        parent_id = element.get("parent")
        if parent_id:
            parent = self.by_id(str(parent_id))
            if parent is not None and not _is_on(parent, step):
                return False
        return True

    def by_id(self, eid: str) -> dict | None:
        return next((e for e in self.elements if e.get("id") == eid), None)

    def texts(self) -> list[dict]:
        return [e for e in self.elements if e.get("kind") == "text"]

    def figures(self) -> list[dict]:
        return [e for e in self.elements if e.get("kind") == "image" and e.get("role") == "figure"]

    def widgets(self) -> list[dict]:
        return [e for e in self.elements if e.get("kind") == "html"]

    def takeaway(self) -> dict | None:
        return self.by_id("takeaway")

    def at(self, eid: str) -> str:
        return f"{self.id}/{eid}"

    def finding(self, rule: str, level: str, value: Any, message: str, el: str | None = None,
                fix: dict | None = None, step: int | None = None) -> Finding:
        out: Finding = {"slide": self.id, "el": el, "rule": rule, "level": level, "value": value,
                        "message": message, "fix": fix}
        if step is not None:
            out["step"] = step
        return out

    def takeaway_fix(self) -> dict:
        """Insert the placeholder takeaway; ``expect: ""`` refuses the op if a takeaway has appeared meanwhile."""
        return {"op": "set_takeaway", "slide": self.id, "text": TAKEAWAY_PLACEHOLDER, "expect": ""}

    def demote_fix(self, element: dict) -> dict:
        """``demote_to_notes`` for ``element``, expecting the text the finding was computed from."""
        return {"op": "demote_to_notes", "at": self.at(str(element.get("id"))), "expect": str(element.get("text") or "")}


# ======================================================================================================== rules ===
def _rule_words(s: _Slide) -> list[Finding]:
    """Words on the audience layer per view (build step): every visible text element but cite and page number;
    text/appendix/agenda slides exempt."""
    if s.template in WORDS_EXEMPT_TEMPLATES:
        return []
    warn, error = s.budgets["words_warn"], s.budgets["words_error"]
    steps = s.steps
    audience = [e for e in s.texts() if not e.get("hint") and e.get("role") not in AUDIENCE_EXEMPT_ROLES]
    out: list[Finding] = []
    for step in range(1, steps + 1):
        visible = [e for e in audience if s.visible_at(e, step)]
        count = sum(words(str(e.get("text") or "")) for e in visible)
        if count <= warn:
            continue
        level = "error" if count > error else "warning"
        target = _largest_demotable(visible)
        fix = s.demote_fix(target) if target else None
        prefix = f"step {step} of {steps}: " if steps > 1 else ""
        message = (f"{prefix}{count} words on the audience layer (warn above {warn}, error above {error}); "
                   "demote the detail to notes or spill it to an appendix slide")
        out.append(s.finding("words", level, count, message, fix=fix, step=step if steps > 1 else None))
    return out


def _rule_overflow(s: _Slide) -> list[Finding]:
    """Measured text taller than its box (the browser's ``overflow`` flag)."""
    out: list[Finding] = []
    for e in s.elements:
        m = s.measured.get(str(e.get("id"))) or {}
        if not m.get("overflow"):
            continue
        content_h = _number(m.get("content_h"))
        box = m.get("box") or e.get("box")
        box_h = _number(box[3]) if box and len(box) == 4 else None
        if content_h is not None and box_h is not None:
            message = f"text is {content_h:.0f} pt tall in a {box_h:.0f} pt box"
        else:
            message = "text overflows its box"
        message += "; fewer words, demote to notes, spill to an appendix or split into steps"
        value = round(content_h, 1) if content_h is not None else True
        out.append(s.finding("overflow", "error", value, message, el=str(e.get("id")), fix=_demote_fix(s, e)))
    return out


def _rule_min_pt(s: _Slide) -> list[Finding]:
    """Audience text below the floor (14 on appendix slides, 18 elsewhere, ``annotation_floor`` for a callout beside a
    figure); cite and number are exempt, and so is the editor's guidance (``hint``)."""
    slide_floor = s.theme["appendix_floor"] if s.template == "appendix" else s.theme["floor"]
    exempt = set(s.theme.get("floor_exempt") or [])
    out: list[Finding] = []
    for e in s.elements:
        if e.get("kind") not in ("text", "group") or e.get("role") in exempt or e.get("hint"):
            continue
        floor = s.theme.get("annotation_floor", slide_floor) if e.get("role") == "annotation" else slide_floor
        size = _number((e.get("style") or {}).get("size"))
        if size is None or size >= floor:
            continue
        eid = str(e.get("id"))
        fix = {"op": "set_style", "at": s.at(eid), "style": {"size": None}}
        message = f"{size:g} pt is below the {floor:g} pt floor; reset the style (the type never shrinks to fit)"
        out.append(s.finding("min_pt", "error", size, message, el=eid, fix=fix))
    return out


def _rule_title_lines(s: _Slide) -> list[Finding]:
    """A title on three lines is a warning (measured); unmeasured, more than ``title_words_warn`` words is a warning."""
    title = s.by_id("title")
    if title is None or not str(title.get("text") or "").strip():
        return []
    lines = _number((s.measured.get("title") or {}).get("lines"))
    if lines is not None:
        if lines >= 3:
            message = f"title runs to {lines:g} lines; shorten it to two"
            return [s.finding("title_lines", "warning", int(lines), message, el="title")]
        return []
    count = words(str(title.get("text")))
    limit = s.budgets["title_words_warn"]
    if count > limit:
        message = f"title has {count} words (more than {limit}) and will likely wrap to three lines; shorten it"
        return [s.finding("title_lines", "warning", count, message, el="title")]
    return []


def _rule_label_not_claim(s: _Slide) -> list[Finding]:
    """A figure or free slide whose title is under four words and has no takeaway states no claim."""
    if s.template not in CLAIM_TEMPLATES or s.takeaway() is not None:
        return []
    count = words(s.title_text)
    if count >= 4:
        return []
    if count:
        message = f"title has {count} word{'s' if count != 1 else ''}: a label, not a claim; add a takeaway"
    else:
        message = "no title and no takeaway: the slide states no claim; add a takeaway"
    return [s.finding("label_not_claim", "warning", count, message, el="title" if s.by_id("title") else None,
                      fix=s.takeaway_fix())]


def _rule_takeaway_step(s: _Slide) -> list[Finding]:
    """On a multi-step claim slide, the takeaway should appear on the last build step."""
    if s.template not in CLAIM_TEMPLATES or s.steps <= 1:
        return []
    takeaway = s.takeaway()
    if takeaway is None or not str(takeaway.get("text") or "").strip():
        return []
    t_step = int(takeaway.get("step") or 1)
    if t_step >= s.steps:
        return []
    max_other = max(
        [1] + [
            max(int(e.get("step") or 1), int(e.get("until") or 1) - 1)
            for e in s.elements
            if e.get("id") != "takeaway"
        ]
    )
    target_step = max(max_other + 1, s.steps)
    message = f"takeaway appears on step {t_step} of {s.steps}; move it to the last step (step {target_step})"
    fix = {"op": "set_step", "at": s.at("takeaway"), "step": target_step}
    return [s.finding("takeaway_step", "warning", t_step, message, el="takeaway", fix=fix)]


def _rule_figure_text(s: _Slide) -> list[Finding]:
    """Text inside a figure that prints under ``figure_text_min`` pt once the image is scaled into its box."""
    minimum = float(s.budgets["figure_text_min"])
    default_pt = float(s.budgets["png_default_pt"])
    out: list[Finding] = []
    for e in s.elements:
        if e.get("kind") != "image" or e.get("role") == "hero":
            continue
        printed = figure_printed_pt(e, default_pt)
        if printed is None or printed >= minimum:
            continue
        parts = max(2, math.ceil(minimum / printed)) if printed > 0 else 2
        message = (f"figure text prints at about {printed:.1f} pt (minimum {minimum:g}); "
                   f"crop one panel or split into {parts} slides")
        if isinstance(e.get("recipe"), dict) and not (e["recipe"] or {}).get("min_font"):
            message += ", or state min_font in the recipe"
        out.append(s.finding("figure_text", "error", round(printed, 1), message, el=str(e.get("id"))))
    return out


def _rule_figure_area(s: _Slide) -> list[Finding]:
    """Figures on a figure slide covering less than ``figure_area_min`` of the content band."""
    if s.template != "figure":
        return []
    figures = s.figures()
    if not figures:
        return []
    has_title = bool(s.title_text.strip())
    top, bottom = layout.content_band(s.theme, has_title, s.takeaway() is not None)
    page_w = (s.theme.get("page") or theme_mod.PAGE)[0]
    band_area = (page_w - 2 * s.theme["margin"]) * (bottom - top)
    if band_area <= 0:
        return []
    area = sum(float(f["box"][2]) * float(f["box"][3]) for f in figures if f.get("box") and len(f["box"]) == 4)
    ratio = area / band_area
    minimum = float(s.budgets["figure_area_min"])
    if ratio >= minimum:
        return []
    pinned = next((f for f in figures if f.get("pinned")), None)
    fix = {"op": "reset_box", "at": s.at(str(pinned["id"]))} if pinned else None
    message = f"figures cover {ratio:.0%} of the content band (under {minimum:.0%}); reset the boxes"
    return [s.finding("figure_area", "warning", round(ratio, 2), message, fix=fix)]


def _rule_too_many(s: _Slide) -> list[Finding]:
    """More than ``max_figures`` figures, more than ``max_agenda`` agenda items on an agenda slide, or more than
    ``max_body_lines`` body lines on a text slide (DESIGN: ``text`` holds at most 6 lines; the appendix is the
    overflow's destination and is bounded by the measured ``overflow`` rule instead)."""
    out: list[Finding] = []
    n_figures = len(s.figures())
    max_figures = s.budgets["max_figures"]
    if n_figures > max_figures:
        parts = math.ceil(n_figures / max(1, max_figures))
        message = f"{n_figures} figures on one slide (at most {max_figures}); split into {parts} slides"
        out.append(s.finding("too_many", "warning", n_figures, message))
    n_items = sum(1 for e in s.elements if e.get("role") == "agenda")
    max_agenda = s.budgets["max_agenda"]
    if n_items > max_agenda:
        message = f"{n_items} agenda items (at most {max_agenda}); merge or split the agenda"
        out.append(s.finding("too_many", "warning", n_items, message))
    if s.template == "text":
        lines = [e for e in s.texts() if e.get("parent") == "body"]
        max_lines = s.budgets.get("max_body_lines")
        if max_lines is not None and len(lines) > max_lines:
            parts = math.ceil(len(lines) / max(1, int(max_lines)))
            message = (f"{len(lines)} body lines (at most {max_lines:g}); split into {parts} slides "
                       "or demote lines to notes")
            fix = _demote_fix(s, s.by_id("body") or {"kind": "group", "id": "body"})
            out.append(s.finding("too_many", "warning", len(lines), message, el="body", fix=fix))
    return out


def _rule_missing_source(s: _Slide) -> list[Finding]:
    """A figure with neither ``source`` nor ``recipe`` nor a cache folder: nobody will know where it came from."""
    out: list[Finding] = []
    for f in s.figures():
        if f.get("source") or f.get("recipe") or f.get("cache"):
            continue
        message = ("figure is not in the figure cache: `liv add . <its path>` records where it came from"
                   if s.theme.get("weekly") else "figure has neither source nor recipe; fill in where it came from")
        out.append(s.finding("missing_source", "info", None, message, el=str(f.get("id"))))
    return out


def _rule_stale_figure(s: _Slide) -> list[Finding]:
    """A figure whose recipe or inputs are newer than its ``sha``.

    TODO(stale_figure): hash the recipe script and its inputs (``recipe.inputs`` or the files the recipe names) and
    compare with ``sha``; until then a figure that carries both is only reported as not checked.
    """
    out: list[Finding] = []
    for f in s.figures():
        cache = f.get("cache") if isinstance(f.get("cache"), dict) else None
        if cache is not None:
            if cache.get("stale"):
                message = (f"the original figure changed since it was cached ({cache.get('source')}): add it again "
                           f"(liv add) or rebuild its cache")
                out.append(s.finding("stale_figure", "warning", cache.get("source"), message, el=str(f.get("id"))))
            continue
        if not (f.get("recipe") and f.get("sha")):
            continue
        message = "staleness not checked: recipe inputs are not hashed yet (redraw to be sure)"
        out.append(s.finding("stale_figure", "info", f.get("sha"), message, el=str(f.get("id"))))
    return out


# ------------------------------------------------------------------------------------------- weekly template ---
def _bullets(s: _Slide) -> list[dict]:
    return [e for e in s.elements if e.get("bullet") and str(e.get("text") or "").strip()]


def _rule_bullet_words(s: _Slide) -> list[Finding]:
    """A weekly bullet longer than ``bullet_words_warn`` words (the template's are sentences of about 20)."""
    limit = s.budgets.get("bullet_words_warn", 30)
    out: list[Finding] = []
    for e in _bullets(s):
        count = words(str(e.get("text")))
        if count > limit:
            message = f"bullet has {count} words (more than {limit}): one sentence per bullet; move detail to the notes"
            fix = s.demote_fix(e) if not e.get("deck_level") else None
            out.append(s.finding("bullet_words", "warning", count, message, el=str(e.get("id")), fix=fix))
    return out


def _rule_one_new_thing(s: _Slide) -> list[Finding]:
    """Each build step adds one new thing (the template): at most one figure and one bullet appear at a step.
    Callouts (extras) go with what they call out."""
    out: list[Finding] = []
    steps = int(s.data.get("steps") or 1)
    for step in range(2, steps + 1):
        figs = [e for e in s.figures() if int(e.get("step") or 1) == step]
        lines = [e for e in _bullets(s) if int(e.get("step") or 1) == step]
        if len(figs) > 1 or len(lines) > 1:
            what = ", ".join(x for x in (f"{len(figs)} figures" if len(figs) > 1 else "", f"{len(lines)} bullets" if len(lines) > 1 else "") if x)
            message = f"step {step} adds {what}: one new thing per build; give the next one its own step"
            out.append(s.finding("one_new_thing", "warning", step, message, el=str((figs or lines)[-1].get("id"))))
    return out


def _rule_first_build_text(s: _Slide) -> list[Finding]:
    """On a point slide that builds, the template keeps the first build text only: a figure shown from step 1 next to
    bullets is noted, with a fix that shows it from step 2."""
    if s.template != "point" or not _bullets(s):
        return []
    out: list[Finding] = []
    for f in s.figures():
        if int(f.get("step") or 1) == 1:
            message = "the first build is text only in the template (what did you do, what would you expect?): show the figure from step 2"
            fix = {"op": "set_step", "at": s.at(str(f.get("id"))), "step": 2}
            out.append(s.finding("first_build_text", "info", 1, message, el=str(f.get("id")), fix=fix))
    return out


def _rule_figure_fit(s: _Slide) -> list[Finding]:
    """A figure the cache drew for its slot (`fit_slot`) whose box has changed since (a second figure joined the
    slide, a pinned box): it is scaled to fit, so its text no longer prints at the size it was drawn for."""
    out: list[Finding] = []
    for f in s.figures():
        cache = f.get("cache") if isinstance(f.get("cache"), dict) else {}
        scale = fit_scale(f) if cache.get("min_font") else None
        if scale is None or abs(scale - 1) <= 0.08:
            continue
        box = f.get("box") or [0, 0, 0, 0]
        message = (f"drawn for another slot (it is scaled by {scale:.2f} to fit its {box[2] / 72:.2f} x {box[3] / 72:.2f} in box): "
                   f"redraw it for this one, `liv fig . {s.id} --figure {f.get('id')}`")
        out.append(s.finding("figure_fit", "warning", round(scale, 2), message, el=str(f.get("id"))))
    return out


def _rule_figure_checklist(s: _Slide) -> list[Finding]:
    """What the figure cache's ``checklist`` (figure.yaml) says a cached figure lacks: axis labels, a legend, units."""
    out: list[Finding] = []
    for f in s.figures():
        checklist = (f.get("cache") or {}).get("checklist") if isinstance(f.get("cache"), dict) else None
        if not isinstance(checklist, dict):
            continue
        missing = [str(k).replace("_", " ") for k, v in checklist.items() if v is False]
        if missing:
            message = f"figure checklist (figure.yaml): no {', no '.join(missing)}; label the axes and add the legend when it is redrawn"
            out.append(s.finding("figure_checklist", "warning", missing, message, el=str(f.get("id"))))
    return out


# ------------------------------------------------------------------------------------------- html widgets ---
def _rule_widget_bounds(s: _Slide) -> list[Finding]:
    """A ``type: html`` widget whose box extends outside the 960 x 540 slide canvas."""
    page_w, page_h = (s.theme.get("page") or theme_mod.PAGE)[:2]
    out: list[Finding] = []
    for w in s.widgets():
        box = w.get("box")
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        x, y, bw, bh = (_number(v) for v in box)
        if None in (x, y, bw, bh):
            continue
        assert x is not None and y is not None and bw is not None and bh is not None
        if x < -1e-6 or y < -1e-6 or x + bw > page_w + 1e-6 or y + bh > page_h + 1e-6:
            message = f"widget box {[round(v, 1) for v in (x, y, bw, bh)]} extends outside {int(page_w)}x{int(page_h)} slide"
            out.append(s.finding("widget_bounds", "warning", list(box), message, el=str(w.get("id"))))
    return out


def _rule_widget_empty(s: _Slide) -> list[Finding]:
    """A ``type: html`` widget with no html, no js, and no poster."""
    out: list[Finding] = []
    for w in s.widgets():
        if str(w.get("html") or "").strip() or str(w.get("js") or "").strip() or str(w.get("poster") or "").strip():
            continue
        out.append(s.finding("widget_empty", "warning", None, "html widget has empty html, empty js, and no poster",
                             el=str(w.get("id"))))
    return out


def _rule_widget_syntax(s: _Slide) -> list[Finding]:
    """A ``type: html`` widget whose JS fails basic syntax sanity or reported a runtime ``widget_error``."""
    out: list[Finding] = []
    for w in s.widgets():
        eid = str(w.get("id"))
        m_err = (s.measured.get(eid) or {}).get("widget_error")
        if m_err:
            out.append(s.finding("widget_syntax", "error", str(m_err), f"widget script error: {m_err}", el=eid))
            continue
        js = str(w.get("js") or "")
        if js.strip():
            err = _check_js_syntax(js)
            if err:
                out.append(s.finding("widget_syntax", "error", err, f"widget JS syntax error: {err}", el=eid))
    return out


_REGEX_AFTER_KEYWORDS = frozenset({
    "return", "throw", "case", "delete", "void", "typeof", "in", "instanceof",
    "new", "else", "do", "yield", "await", "of",
})
_BRACKET_MATCH = {"(": ")", "[": "]", "{": "}"}


def _check_js_syntax(source: str) -> str | None:
    """Fast lexical JS syntax sanity check: balanced delimiters, closed strings/templates/comments/regexes."""
    n = len(source)
    i = 0
    stack: list[str] = []
    allow_regex = True

    def scan_template(pos: int) -> tuple[int, bool, str | None]:
        """Scan inside a template literal starting after `` ` `` or ``}``. Returns (next_pos, hit_interp, err)."""
        while pos < n:
            ch = source[pos]
            if ch == "\\":
                if pos + 1 >= n:
                    return n, False, "unterminated escape in template literal"
                pos += 2
                continue
            if ch == "`":
                return pos + 1, False, None
            if ch == "$" and pos + 1 < n and source[pos + 1] == "{":
                return pos + 2, True, None
            pos += 1
        return n, False, "unterminated template literal"

    while i < n:
        ch = source[i]
        if ch in " \t\r\n":
            i += 1
            continue
        if ch == "/":
            if i + 1 < n and source[i + 1] == "/":
                nl = source.find("\n", i + 2)
                i = n if nl == -1 else nl + 1
                continue
            if i + 1 < n and source[i + 1] == "*":
                end = source.find("*/", i + 2)
                if end == -1:
                    return "unterminated block comment"
                i = end + 2
                continue
            if allow_regex:
                i += 1
                in_class = False
                closed = False
                while i < n:
                    rc = source[i]
                    if rc == "\\":
                        if i + 1 >= n or source[i + 1] in ("\n", "\r"):
                            return "unterminated regular expression"
                        i += 2
                        continue
                    if rc in ("\n", "\r"):
                        return "unterminated regular expression"
                    if rc == "[":
                        in_class = True
                    elif rc == "]" and in_class:
                        in_class = False
                    elif rc == "/" and not in_class:
                        i += 1
                        while i < n and source[i].isalpha():
                            i += 1
                        closed = True
                        break
                    i += 1
                if not closed:
                    return "unterminated regular expression"
                allow_regex = False
                continue
            i += 1
            if i < n and source[i] == "=":
                i += 1
            allow_regex = True
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            closed = False
            while i < n:
                sc = source[i]
                if sc == "\\":
                    if i + 1 >= n:
                        return "unterminated string literal"
                    i += 2
                    continue
                if sc in ("\n", "\r"):
                    return "unterminated string literal"
                if sc == quote:
                    i += 1
                    closed = True
                    break
                i += 1
            if not closed:
                return "unterminated string literal"
            allow_regex = False
            continue
        if ch == "`":
            i, interp, err = scan_template(i + 1)
            if err:
                return err
            if interp:
                stack.append("${")
                allow_regex = True
            else:
                allow_regex = False
            continue
        if ch in ("(", "[", "{"):
            stack.append(ch)
            i += 1
            allow_regex = True
            continue
        if ch in (")", "]", "}"):
            if not stack:
                return f"unexpected '{ch}'"
            top = stack.pop()
            if ch == "}" and top == "${":
                i, interp, err = scan_template(i + 1)
                if err:
                    return err
                if interp:
                    stack.append("${")
                    allow_regex = True
                else:
                    allow_regex = False
                continue
            if _BRACKET_MATCH.get(top) != ch:
                return f"mismatched '{ch}'"
            i += 1
            allow_regex = ch == "}"
            continue
        if ch.isalpha() or ch in ("_", "$"):
            start = i
            i += 1
            while i < n and (source[i].isalnum() or source[i] in ("_", "$")):
                i += 1
            ident = source[start:i]
            allow_regex = ident in _REGEX_AFTER_KEYWORDS
            continue
        if ch.isdigit() or (ch == "." and i + 1 < n and source[i + 1].isdigit()):
            i += 1
            while i < n and (source[i].isalnum() or source[i] in (".", "_")):
                i += 1
            allow_regex = False
            continue
        if ch in ("+", "-") and i + 1 < n and source[i + 1] == ch:
            i += 2
            allow_regex = False
            continue
        if ch == "=" and i + 1 < n and source[i + 1] == ">":
            i += 2
            allow_regex = True
            continue
        if ch in (",", ";", ":", "!", "?", "~", "=", "&", "|", "^", "+", "-", "*", "%", "<", ">"):
            i += 1
            allow_regex = True
            continue
        i += 1

    if stack:
        return f"unclosed '{stack[-1]}'"
    return None


_RULES = (_rule_words, _rule_overflow, _rule_min_pt, _rule_title_lines, _rule_label_not_claim,
          _rule_takeaway_step, _rule_figure_text, _rule_figure_area, _rule_too_many, _rule_missing_source,
          _rule_stale_figure, _rule_widget_bounds, _rule_widget_empty, _rule_widget_syntax)
_WEEKLY = (_rule_overflow, _rule_min_pt, _rule_title_lines, _rule_figure_text, _rule_too_many, _rule_missing_source,
           _rule_stale_figure, _rule_bullet_words, _rule_one_new_thing, _rule_first_build_text, _rule_figure_fit,
           _rule_figure_checklist, _rule_widget_bounds, _rule_widget_empty, _rule_widget_syntax)


# =================================================================================================== dismissals ===
def _overflow_excess(s: _Slide, el_id: str | None) -> float | None:
    if not el_id:
        return None
    m = s.measured.get(str(el_id)) or {}
    content_h = _number(m.get("content_h"))
    if content_h is None:
        return None
    el = s.by_id(str(el_id))
    box = m.get("box") or (el.get("box") if el else None)
    box_h = _number(box[3]) if isinstance(box, (list, tuple)) and len(box) == 4 else None
    if box_h is not None:
        return round(max(0.0, content_h - box_h), 1)
    return round(content_h, 1)


def _widget_overshoot(s: _Slide, box: Any) -> float | None:
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    nums = [_number(v) for v in box]
    if any(v is None for v in nums):
        return None
    x, y, bw, bh = nums  # type: ignore[misc]
    assert x is not None and y is not None and bw is not None and bh is not None
    page_w, page_h = (s.theme.get("page") or theme_mod.PAGE)[:2]
    return round(max(0.0, -x, -y, x + bw - float(page_w), y + bh - float(page_h)), 1)


def _one_new_thing_count(s: _Slide, step: int) -> int:
    figs = sum(1 for e in s.figures() if int(e.get("step") or 1) == step)
    lines = sum(1 for e in _bullets(s) if int(e.get("step") or 1) == step)
    return figs + lines


def _baseline_value(finding: Finding, s: _Slide) -> Any:
    rule = finding.get("rule")
    if rule == "overflow":
        excess = _overflow_excess(s, finding.get("el"))
        return excess if excess is not None else finding.get("value")
    if rule == "widget_bounds":
        over = _widget_overshoot(s, finding.get("value"))
        return over if over is not None else finding.get("value")
    return finding.get("value")


def _matches_dismissal(entry: dict, finding: Finding, s: _Slide) -> bool:
    """Whether ``entry`` suppresses ``finding`` on ``s``.

    Identity (``rule``, ``el``, ``step``) must match.  A dismissal never suppresses a finding that escalated in
    severity (e.g. warning -> error), moved to a different figure ``src`` or cache build, or worsened past the rule's
    tolerance.
    """
    if entry.get("rule") != finding.get("rule"):
        return False
    if (entry.get("el") or None) != (finding.get("el") or None):
        return False
    e_step = entry.get("step")
    f_step = finding.get("step")
    try:
        e_step_n = int(e_step) if e_step is not None else None
    except (TypeError, ValueError):
        return False
    f_step_n = int(f_step) if f_step is not None else None
    if e_step_n != f_step_n:
        return False

    e_level = entry.get("level")
    f_level = finding.get("level")
    if e_level in LEVEL_RANK and f_level in LEVEL_RANK and LEVEL_RANK[f_level] < LEVEL_RANK[e_level]:
        return False

    el_obj = s.by_id(str(finding["el"])) if finding.get("el") else None
    if entry.get("src") is not None:
        if el_obj is None or str(el_obj.get("src") or "") != str(entry["src"]):
            return False
    if entry.get("built") is not None:
        cur_built = str(((el_obj or {}).get("cache") or {}).get("built") or "") if isinstance((el_obj or {}).get("cache"), dict) else ""
        if cur_built != str(entry["built"]):
            return False

    base = entry.get("value")
    if base is None:
        return True

    rule = finding["rule"]
    if rule == "figure_text":
        cur, b = _number(finding.get("value")), _number(base)
        return not (cur is not None and b is not None and cur < b - 0.5)
    if rule == "min_pt":
        cur, b = _number(finding.get("value")), _number(base)
        return not (cur is not None and b is not None and cur < b)
    if rule == "overflow":
        cur = _overflow_excess(s, finding.get("el"))
        b = _number(base)
        return not (cur is not None and b is not None and cur > b + 4.0)
    if rule == "words":
        cur, b = _number(finding.get("value")), _number(base)
        return not (cur is not None and b is not None and cur > b + 5)
    if rule == "bullet_words":
        cur, b = _number(finding.get("value")), _number(base)
        return not (cur is not None and b is not None and cur > b + 3)
    if rule == "title_lines":
        cur_measured = _number((s.measured.get("title") or {}).get("lines")) is not None
        base_measured = bool(entry.get("measured"))
        cur, b = _number(finding.get("value")), _number(base)
        if cur is not None and b is not None:
            if cur_measured:
                return cur <= b if base_measured else cur <= 3
            return True if base_measured else cur <= b + 2
        return True
    if rule == "figure_area":
        cur, b = _number(finding.get("value")), _number(base)
        return not (cur is not None and b is not None and cur < b - 0.05)
    if rule == "too_many":
        cur, b = _number(finding.get("value")), _number(base)
        return not (cur is not None and b is not None and cur > b)
    if rule == "takeaway_step":
        cur, b = _number(finding.get("value")), _number(base)
        return not (cur is not None and b is not None and cur < b)
    if rule == "figure_fit":
        cur, b = _number(finding.get("value")), _number(base)
        return not (cur is not None and b is not None and abs(cur - 1.0) > abs(b - 1.0) + 0.08)
    if rule == "figure_checklist":
        if isinstance(finding.get("value"), list) and isinstance(base, list):
            return set(finding["value"]) <= set(base)
        return True
    if rule == "stale_figure":
        return finding.get("value") == base
    if rule == "one_new_thing":
        cur, b = _number(finding.get("value")), _number(base)
        if cur is not None and b is not None and int(cur) != int(b):
            return False
        base_count = _number(entry.get("count"))
        if base_count is not None and cur is not None and _one_new_thing_count(s, int(cur)) > base_count:
            return False
        return True
    if rule == "widget_bounds":
        cur = _widget_overshoot(s, finding.get("value"))
        b = _number(base)
        return not (cur is not None and b is not None and cur > b + 4.0)
    if rule == "widget_syntax":
        return str(finding.get("value") or "") == str(base)
    return True


# ====================================================================================================== helpers ===
def _is_on(element: dict, step: int) -> bool:
    """Whether ``element`` is visible on build ``step`` (same rule as ``render.js`` ``isOn``)."""
    start = int(element.get("step") or 1)
    until = element.get("until")
    return step >= start and (until is None or step < int(until))


def _largest_demotable(texts: list[dict]) -> dict | None:
    """The element whose demotion to notes removes the most words: the largest text extra, else the largest aside,
    else the takeaway."""
    for roles in (("extra",), ("aside",), ("takeaway",)):
        candidates = [e for e in texts if e.get("role") in roles and str(e.get("text") or "").strip()]
        if candidates:
            return max(candidates, key=lambda e: words(str(e.get("text"))))
    return None


def _demote_fix(s: _Slide, element: dict) -> dict | None:
    """``demote_to_notes`` for what ops can remove (an extra, a body line, an aside); for a group (``body``,
    ``asides``), its last non-empty line; None for everything else (title, takeaway, labels)."""
    role, kind = element.get("role"), element.get("kind")
    if kind == "text" and (role in ("extra", "aside") or element.get("parent") is not None):
        return s.demote_fix(element)
    if kind == "group":
        lines = [e for e in s.elements if e.get("parent") == element.get("id") and str(e.get("text") or "").strip()]
        if lines:
            return s.demote_fix(lines[-1])
    return None


def _crop_fraction(crop) -> float:
    """The horizontal fraction of the image a ``crop: [x0, y0, x1, y1]`` keeps (1.0 without a valid crop)."""
    if not isinstance(crop, (list, tuple)) or len(crop) != 4:
        return 1.0
    x0, x1 = _number(crop[0]), _number(crop[2])
    if x0 is None or x1 is None or not 0 <= x0 < x1 <= 1:
        return 1.0
    return x1 - x0


def _number(value) -> float | None:
    """``value`` as a float when it is a real number (bools excluded), else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)
