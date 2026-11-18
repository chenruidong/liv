"""lint.py: every rule, its level and its fix, on decks built in tmp_path with small generated PNGs.

Two calibration decks anchor the thresholds: one in the talk's style (titles of 6-10 words, one wide figure whose
text prints at 15 pt, a 12-word takeaway, a cite) must yield zero errors; a "v0 pasted" figure slide carrying three
40-60 word extras must fail the word budget.
"""
from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
from PIL import Image

from livedeck import lint
from livedeck.model import Deck


# ====================================================================================================== helpers ===
def png(path: Path, width: int, height: int, dpi: float | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (width, height), "white")
    if dpi:
        image.save(path, dpi=(dpi, dpi))
    else:
        image.save(path)


def resolve(folder: Path, yaml_text: str, strict: bool = True) -> dict:
    """Write deck.yaml into ``folder`` and return the resolved deck; ``strict`` fails on model check errors."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "deck.yaml").write_text(textwrap.dedent(yaml_text), encoding="utf-8")
    deck = Deck.load(folder)
    if strict:
        assert not [f for f in deck.findings if f.level == "error"], [f.as_dict() for f in deck.findings]
    return deck.resolved()


def of(findings: list[dict], rule: str, slide: str | None = None, el: str | None = "*") -> list[dict]:
    return [f for f in findings if f["rule"] == rule and (slide is None or f["slide"] == slide)
            and (el == "*" or f["el"] == el)]


def prose(n: int, stem: str = "word") -> str:
    return " ".join(f"{stem}{k}" for k in range(n))


FINDING_KEYS = {"slide", "el", "rule", "level", "value", "message", "fix"}


# ============================================================================================= calibration decks ===
CALIBRATION = """\
livedeck: 1
meta: {title: Learning by watching, author: Test Author, date: 2026-10-14}
agenda:
  - {id: watch, text: Can a monkey learn by watching?}
  - {id: acc, text: How does ACC weigh self against other?}
slides:
  - id: title
    template: title
    title: Learning by watching another monkey choose
    subtitle: How a monkey borrows another's evidence
    byline: Ruidong Chen · MIT McGovern Institute
    notes: Thank the hosts. 20 s.
  - id: agenda_watch
    template: agenda
    focus: watch
    asides: [Observation-locked firing?]
  - id: switching
    template: figure
    section: acc
    title: Switching behavior shows biased integration of self and other evidence
    figures:
      - {id: monkey, src: figures/switching.png, source: imitation_phys switching stage 2026-09-30}
    takeaway: {text: The monkey weighs its own evidence twice as heavily as the partner's, kind: claim}
    cite: Gadagkar et al., 2016
    notes: |
      Reading guide (speaker only): blue = self, orange = other.
  - id: summary
    template: text
    title: What the five sessions say so far
    body:
      - 53% of stable units carry an intention term in the full model
      - PM sits off the PP-MM line, weakly but generally across sessions
      - Switching is slower after an observed error than after an own error
      - The bias toward self evidence survives a change of partner
      - Observation-locked firing precedes the choice by about 200 ms
      - Five sessions, two monkeys, one consistent picture of the circuit
"""


def calibration_deck(tmp_path: Path, width: int = 1200, height: int = 800, dpi: float = 150) -> dict:
    folder = tmp_path / "talk"
    png(folder / "figures" / "switching.png", width, height, dpi)
    return resolve(folder, CALIBRATION)


def test_calibration_deck_has_zero_errors(tmp_path: Path):
    deck = calibration_deck(tmp_path)
    findings = lint.lint(deck)
    assert lint.summary(findings)["errors"] == 0, findings
    assert lint.exit_code(findings) == 0
    assert of(findings, "words") == []                     # 22 words on the figure slide, 17 on the title slide
    assert of(findings, "figure_text") == []
    assert of(findings, "min_pt") == []
    assert of(findings, "title_lines") == []
    assert of(findings, "label_not_claim") == []
    assert of(findings, "figure_area") == [] and of(findings, "too_many") == []
    assert of(findings, "missing_source") == []            # the figure names its source
    for finding in findings:
        assert set(finding) == FINDING_KEYS
        assert finding["level"] in lint.LEVELS and finding["rule"] in lint.RULES


def test_calibration_figure_prints_at_15_pt(tmp_path: Path):
    deck = calibration_deck(tmp_path)
    slide = next(s for s in deck["slides"] if s["id"] == "switching")
    monkey = next(e for e in slide["elements"] if e["id"] == "monkey")
    assert monkey["box"][2] == 864
    assert monkey["natural"][:2] == [1200, 800]
    # 10 pt * 864 / (1200 px / 150 dpi * 72) = 15 pt (PIL stores dpi as px/m, so 150 comes back as 150.01)
    assert lint.figure_printed_pt(monkey, 10) == pytest.approx(15.0, abs=0.01)


def test_calibration_with_the_wide_96_dpi_png_fails_figure_text(tmp_path: Path):
    """The 1958 x 582 px screenshot at 96 dpi prints its 10 pt text at 10 * 864 / (1958 / 96 * 72) = 5.9 pt."""
    deck = calibration_deck(tmp_path, 1958, 582, 96)
    findings = lint.lint(deck)
    [finding] = of(findings, "figure_text")
    assert finding["slide"] == "switching" and finding["el"] == "monkey"
    assert finding["level"] == "error" and finding["value"] == 5.9
    assert finding["fix"] is None
    assert "crop one panel" in finding["message"] and "split into 3 slides" in finding["message"]
    assert lint.exit_code(findings) == 1
    assert [f for f in findings if f["level"] == "error"] == [finding]


def test_v0_pasted_deck_fails_the_word_budget(tmp_path: Path):
    folder = tmp_path / "v0"
    png(folder / "figures" / "grid.png", 1958, 582, 96)
    deck = resolve(folder, f"""\
        livedeck: 1
        slides:
          - id: results
            template: figure
            title: Results
            figure: figures/grid.png
            extras:
              - {{id: p1, type: text, text: {prose(40, 'alpha')}, box: [48, 116, 280, 300]}}
              - {{id: p2, type: text, text: {prose(60, 'beta')}, box: [340, 116, 280, 300]}}
              - {{id: p3, type: text, text: {prose(50, 'gamma')}, box: [632, 116, 280, 300]}}
        """)
    findings = lint.lint(deck)
    [finding] = of(findings, "words")
    assert finding["level"] == "error" and finding["value"] == 151           # 1 + 40 + 60 + 50
    assert finding["el"] is None
    # the largest extra, with the text the finding saw so a stale fix is refused (DESIGN decision 6)
    assert finding["fix"] == {"op": "demote_to_notes", "at": "results/p2", "expect": prose(60, "beta")}
    assert lint.exit_code(findings) == 1
    assert of(findings, "label_not_claim")[0]["fix"] == {"op": "set_takeaway", "slide": "results", "text": "So what…",
                                                         "expect": ""}
    assert of(findings, "figure_text") and of(findings, "missing_source")
    assert lint.summary(findings) == {"errors": 2, "warnings": 1, "info": 1}     # the one warning is label_not_claim


# ======================================================================================================== words ===
def test_words_warning_and_exemptions(tmp_path: Path):
    folder = tmp_path / "words"
    png(folder / "figures" / "a.png", 1200, 800, 150)
    deck = resolve(folder, f"""\
        livedeck: 1
        slides:
          - id: warn
            template: figure
            title: A claim about the data in eight words
            figure: {{src: figures/a.png, source: lab}}
            takeaway: {prose(25)}
          - id: fine
            template: figure
            title: A claim about the data in eight words
            figure: {{src: figures/a.png, source: lab}}
            takeaway: {prose(20)}
            cite: {prose(30, 'cite')}
          - id: dense_text
            template: text
            title: A text slide is exempt from the budget
            body:
              - {prose(30, 'one')}
              - {prose(30, 'two')}
          - id: dense_appendix
            template: appendix
            title: So is an appendix slide
            body:
              - {prose(70, 'ap')}
          - id: hidden
            template: figure
            hidden: true
            title: {prose(80, 'hid')}
            figure: figures/a.png
        """)
    findings = lint.lint(deck)
    [warn] = of(findings, "words")
    assert warn["slide"] == "warn" and warn["level"] == "warning" and warn["value"] == 33
    assert warn["fix"] == {"op": "demote_to_notes", "at": "warn/takeaway", "expect": prose(25)}   # no extras: the takeaway
    assert of(findings, "words", "fine") == []                                 # 28 words: cite is not counted
    assert of(findings, "words", "dense_text") == [] and of(findings, "words", "dense_appendix") == []
    assert [f for f in findings if f["slide"] == "hidden"] == []


def test_words_error_with_no_demotable_element_has_no_fix(tmp_path: Path):
    folder = tmp_path / "words_title"
    deck = resolve(folder, f"""\
        livedeck: 1
        slides:
          - id: t
            template: title
            title: {prose(55)}
        """)
    [finding] = of(lint.lint(deck), "words")
    assert finding["level"] == "error" and finding["value"] == 55 and finding["fix"] is None


# ===================================================================================================== overflow ===
def test_overflow_is_measured_only(tmp_path: Path):
    folder = tmp_path / "overflow"
    png(folder / "figures" / "a.png", 1200, 800, 150)
    deck = resolve(folder, """\
        livedeck: 1
        agenda:
          - {id: watch, text: Can a monkey learn by watching?}
          - {id: acc, text: How does ACC weigh self against other?}
        slides:
          - id: fig
            template: figure
            title: Switching behavior shows biased integration of evidence
            figure: {src: figures/a.png, source: lab}
            takeaway: The monkey weighs its own evidence twice as heavily
            extras:
              - {id: note, type: text, text: bias toward self, box: [600, 240, 220, 40]}
          - id: txt
            template: text
            title: What the five sessions say
            body: [first line, second line]
          - id: ag
            template: agenda
            focus: acc
            asides: [Observation-locked firing?, Same cells as self-movement?]
        """)
    assert of(lint.lint(deck), "overflow") == []
    measured = {"rev": 3, "slides": {
        "fig": {"steps": 1, "elements": {
            "title": {"box": [48, 20, 864, 88], "content_h": 126.4, "lines": 3, "overflow": True, "font_pt": 36},
            "note": {"box": [600, 240, 220, 40], "content_h": 55, "lines": 2, "overflow": True, "font_pt": 22},
            "takeaway": {"box": [48, 440, 864, 72], "content_h": 30, "lines": 1, "overflow": False, "font_pt": 24}}},
        "txt": {"steps": 1, "elements": {
            "body": {"box": [48, 116, 864, 384], "content_h": 420, "overflow": True},
            "body.1": {"box": None, "content_h": 72, "lines": 2, "overflow": True}}},
        "ag": {"steps": 1, "elements": {
            "asides": {"box": [512, 200, 400, 72], "content_h": 108, "overflow": True}}}}}
    findings = lint.lint(deck, measured)
    overflow = of(findings, "overflow")
    assert all(f["level"] == "error" for f in overflow)
    assert {f["el"] for f in overflow} == {"title", "note", "body", "body.1", "asides"}
    by_el = {f["el"]: f for f in overflow}
    assert by_el["title"]["fix"] is None and by_el["title"]["value"] == 126.4
    assert "126 pt tall in a 88 pt box" in by_el["title"]["message"]
    assert by_el["note"]["fix"] == {"op": "demote_to_notes", "at": "fig/note", "expect": "bias toward self"}
    assert by_el["body.1"]["fix"] == {"op": "demote_to_notes", "at": "txt/body.1", "expect": "second line"}
    assert by_el["body"]["fix"] == by_el["body.1"]["fix"]                              # the group: its last line
    assert by_el["asides"]["fix"] == {"op": "demote_to_notes", "at": "ag/asides.1",    # the asides group likewise
                                      "expect": "Same cells as self-movement?"}
    assert of(findings, "title_lines", "fig") == [{"slide": "fig", "el": "title", "rule": "title_lines", "level": "warning",
                                                   "value": 3, "message": "title runs to 3 lines; shorten it to two",
                                                   "fix": None}]


# ======================================================================================================= min_pt ===
def test_min_pt_floor_appendix_floor_and_exemptions(tmp_path: Path):
    folder = tmp_path / "minpt"
    png(folder / "figures" / "a.png", 1200, 800, 150)
    deck = resolve(folder, """\
        livedeck: 1
        slides:
          - id: fig
            template: figure
            title: Switching behavior shows biased integration of evidence
            figure: {src: figures/a.png, source: lab}
            takeaway: The monkey weighs its own evidence twice as heavily
            cite: Gadagkar et al., 2016
            styles:
              takeaway: {size: 18}
            extras:
              - {id: small, type: text, text: bias toward self, box: [600, 240, 220, 40], style: {size: 12, italic: true}}
              - {id: ok, type: text, text: fine, box: [600, 300, 220, 40], style: {size: 18}}
          - id: ap
            template: appendix
            title: Appendix detail for the curious
            body: [one line, two line, three line]
            styles:
              body.0: {size: 14}
              body.1: {size: 12}
        """)
    findings = lint.lint(deck)
    found = of(findings, "min_pt")
    assert [(f["slide"], f["el"], f["value"]) for f in found] == [("fig", "small", 12.0), ("ap", "body.1", 12.0)]
    assert all(f["level"] == "error" for f in found)
    assert found[0]["fix"] == {"op": "set_style", "at": "fig/small", "style": {"size": None}}
    assert found[1]["fix"] == {"op": "set_style", "at": "ap/body.1", "style": {"size": None}}
    assert "18 pt floor" in found[0]["message"] and "14 pt floor" in found[1]["message"]
    assert of(findings, "min_pt", el="cite") == [] and of(findings, "min_pt", el="number") == []


def test_min_pt_respects_theme_overrides(tmp_path: Path):
    folder = tmp_path / "minpt_theme"
    deck = resolve(folder, """\
        livedeck: 1
        theme: {floor: 20, floor_exempt: [cite, number, byline]}
        slides:
          - id: t
            template: title
            title: Learning by watching another monkey choose
            byline: a byline at 20 pt is exempt here
          - id: fr
            template: free
            extras:
              - {id: e, type: text, text: nineteen point text, box: [10, 10, 300, 40], style: {size: 19}}
        """)
    found = of(lint.lint(deck), "min_pt")
    assert [(f["slide"], f["el"]) for f in found] == [("fr", "e")]


def test_a_decks_own_floor_replaces_18_and_lowers_the_appendix_floor(tmp_path: Path):
    deck = resolve(tmp_path / "own_floor", """\
        livedeck: 1
        theme: {floor: 12}
        slides:
          - id: fr
            template: free
            extras:
              - {id: ok, type: text, text: twelve point text, box: [10, 10, 300, 40], style: {size: 12}}
              - {id: small, type: text, text: eleven point text, box: [10, 60, 300, 40], style: {size: 11}}
        """)
    assert deck["theme"]["floor"] == 12 and deck["theme"]["appendix_floor"] == 12            # never above the deck's own floor
    found = of(lint.lint(deck), "min_pt")
    assert [(f["slide"], f["el"]) for f in found] == [("fr", "small")] and "12 pt floor" in found[0]["message"]
    plain = resolve(tmp_path / "default_floor", "livedeck: 1\nslides:\n  - id: fr\n    template: free\n    extras:\n      - {id: e, type: text, text: sixteen, box: [10, 10, 300, 40], style: {size: 16}}\n")
    assert plain["theme"]["floor"] == 18 and [f["el"] for f in of(lint.lint(plain), "min_pt")] == ["e"]       # 18 unless a theme says


# ================================================================================================== title_lines ===
def test_title_lines_word_heuristic_and_measurement(tmp_path: Path):
    folder = tmp_path / "title"
    deck = resolve(folder, f"""\
        livedeck: 1
        slides:
          - id: long
            template: text
            title: {prose(15, 't')}
            body: [a line]
          - id: short
            template: text
            title: Fourteen words is the most a title should carry before it wraps badly
            body: [a line]
        """)
    findings = lint.lint(deck)
    [warn] = of(findings, "title_lines")
    assert warn["slide"] == "long" and warn["level"] == "warning" and warn["value"] == 15 and warn["fix"] is None
    measured = {"slides": {"long": {"elements": {"title": {"lines": 2, "overflow": False}}},
                           "short": {"elements": {"title": {"lines": 3, "overflow": False}}}}}
    findings = lint.lint(deck, measured)
    [error] = of(findings, "title_lines")                 # the measurement replaces the word heuristic
    assert error["slide"] == "short" and error["level"] == "warning" and error["value"] == 3      # a three-line title is a warning


# ====================================================================================== label_not_claim ===
def test_label_not_claim_and_an_optional_takeaway(tmp_path: Path):
    folder = tmp_path / "claim"
    png(folder / "figures" / "a.png", 1200, 800, 150)
    deck = resolve(folder, """\
        livedeck: 1
        slides:
          - id: label
            template: figure
            title: Switching behavior
            figure: {src: figures/a.png, source: lab}
          - id: claim_no_takeaway
            template: figure
            title: Switching behavior shows biased integration
            figure: {src: figures/a.png, source: lab}
          - id: label_with_takeaway
            template: figure
            title: Switching behavior
            figure: {src: figures/a.png, source: lab}
            takeaway: The monkey weighs its own evidence twice as heavily
          - id: free_label
            template: free
            title: Setup
            extras:
              - {id: e, type: text, text: a pinned caption, box: [10, 10, 300, 40]}
          - id: free_untitled
            template: free
            extras:
              - {id: e, type: text, text: a pinned caption, box: [10, 10, 300, 40]}
          - id: text_label
            template: text
            title: Summary
            body: [a line]
        """)
    findings = lint.lint(deck)
    fix = {"op": "set_takeaway", "slide": "label", "text": "So what…", "expect": ""}
    [label] = of(findings, "label_not_claim", "label")
    assert label["level"] == "warning" and label["value"] == 2 and label["el"] == "title" and label["fix"] == fix
    assert of(findings, "label_not_claim", "claim_no_takeaway") == []
    assert [f for f in findings if f["slide"] == "claim_no_takeaway"] == []        # a takeaway is optional: no finding at all
    assert of(findings, "label_not_claim", "label_with_takeaway") == []
    [free] = of(findings, "label_not_claim", "free_label")
    assert free["fix"]["slide"] == "free_label"
    [untitled] = of(findings, "label_not_claim", "free_untitled")
    assert untitled["value"] == 0 and untitled["el"] is None and "no title" in untitled["message"]
    assert of(findings, "label_not_claim", "text_label") == []
    assert "missing_takeaway" not in lint.RULES and not any(f["rule"] == "missing_takeaway" for f in findings)   # the rule is gone


# ================================================================================================== figure_text ===
def test_figure_text_svg_recipe_min_font_crop_and_unknown(tmp_path: Path):
    folder = tmp_path / "figtext"
    png(folder / "figures" / "wide.png", 1958, 582, 96)
    png(folder / "figures" / "nodpi.png", 2400, 600)       # no dpi metadata: text size unknown, so no finding
    (folder / "figures" / "plot.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 400"></svg>', encoding="utf-8")
    deck = resolve(folder, """\
        livedeck: 1
        slides:
          - id: s
            template: figure
            title: Switching behavior shows biased integration of evidence
            figures:
              - {id: svg_small, src: figures/plot.svg, recipe: {script: recipes/plot.py}}
              - {id: svg_big, src: figures/plot.svg, recipe: {script: recipes/plot.py, min_font: 40}}
              - {id: nodpi, src: figures/nodpi.png, source: lab}
            takeaway: The monkey weighs its own evidence twice as heavily
          - id: c
            template: figure
            title: Switching behavior shows biased integration of evidence
            figures:
              - {id: whole, src: figures/wide.png, source: lab}
              - {id: cropped, src: figures/wide.png, source: lab, crop: [0, 0, 0.2, 1]}
            takeaway: The monkey weighs its own evidence twice as heavily
          - id: u
            template: figure
            title: Switching behavior shows biased integration of evidence
            figure: {src: figures/missing.png, source: lab}
            takeaway: The monkey weighs its own evidence twice as heavily
        """, strict=False)                                   # the missing file is the model's finding, not ours
    findings = lint.lint(deck)
    s = {f["el"]: f for f in of(findings, "figure_text", "s")}
    # three figures share the row: (864 - 2 * 24) / 3 = 272 pt each
    assert "svg_small" not in s                 # an SVG without a stated min_font: text size unknown, rule silent
    assert "svg_big" not in s                                                        # 40 * 272 / 600 = 18.1 pt
    assert "nodpi" not in s                     # no dpi metadata (a PDF extract, a screenshot): unknown, rule silent
    c = {f["el"]: f for f in of(findings, "figure_text", "c")}
    assert c["whole"]["value"] == pytest.approx(10 * 420 / (1958 / 96 * 72), abs=0.05)
    assert "cropped" not in c                                                        # one fifth of the width: 5x larger
    assert of(findings, "figure_text", "u") == []                                    # natural unknown: no finding
    assert all(f["level"] == "error" and f["fix"] is None for f in of(findings, "figure_text"))


def test_figure_text_skips_the_hero_image(tmp_path: Path):
    folder = tmp_path / "hero"
    png(folder / "figures" / "hero.jpg", 3000, 1200)
    deck = resolve(folder, """\
        livedeck: 1
        slides:
          - id: t
            template: title
            title: Learning by watching another monkey choose
            hero: figures/hero.jpg
        """)
    assert of(lint.lint(deck), "figure_text") == []


# ================================================================================================== figure_area ===
def test_figure_area_small_pinned_figure(tmp_path: Path):
    folder = tmp_path / "area"
    png(folder / "figures" / "a.png", 1200, 800, 150)
    deck = resolve(folder, """\
        livedeck: 1
        slides:
          - id: small
            template: figure
            title: Switching behavior shows biased integration of evidence
            figure: {src: figures/a.png, source: lab}
            takeaway: The monkey weighs its own evidence twice as heavily
            boxes:
              figure: [48, 116, 300, 200]
          - id: full
            template: figure
            title: Switching behavior shows biased integration of evidence
            figure: {src: figures/a.png, source: lab}
            takeaway: The monkey weighs its own evidence twice as heavily
          - id: half
            template: figure
            title: Switching behavior shows biased integration of evidence
            figures:
              - {id: a, src: figures/a.png, source: lab}
              - {id: b, src: figures/a.png, source: lab}
            takeaway: The monkey weighs its own evidence twice as heavily
            boxes:
              a: [48, 116, 420, 200]
              b: [492, 116, 200, 100]
        """)
    findings = lint.lint(deck)
    [small] = of(findings, "figure_area", "small")
    assert small["level"] == "warning"
    assert small["value"] == round(300 * 200 / (864 * 312), 2)
    assert small["fix"] == {"op": "reset_box", "at": "small/figure"}
    assert of(findings, "figure_area", "full") == []
    [half] = of(findings, "figure_area", "half")
    assert half["value"] == round((420 * 200 + 200 * 100) / (864 * 312), 2)
    assert half["fix"] == {"op": "reset_box", "at": "half/a"}                        # the first pinned figure


def test_figure_area_without_a_takeaway_uses_the_taller_band(tmp_path: Path):
    folder = tmp_path / "area_band"
    png(folder / "figures" / "a.png", 1200, 800, 150)
    deck = resolve(folder, """\
        livedeck: 1
        slides:
          - id: s
            template: figure
            title: Switching behavior shows biased integration of evidence
            figure: {src: figures/a.png, source: lab}
            boxes:
              figure: [48, 116, 864, 190]
        """)
    [finding] = of(lint.lint(deck), "figure_area")
    assert finding["value"] == round(864 * 190 / (864 * 384), 2)                     # band 116-500 without a takeaway


# ===================================================================================================== too_many ===
def test_too_many_figures_and_agenda_items(tmp_path: Path):
    folder = tmp_path / "many"
    png(folder / "figures" / "a.png", 1200, 800, 150)
    deck = resolve(folder, """\
        livedeck: 1
        agenda:
          - {id: a, text: One}
          - {id: b, text: Two}
          - {id: c, text: Three}
          - {id: d, text: Four}
          - {id: e, text: Five}
          - {id: f, text: Six}
        slides:
          - id: four
            template: figure
            title: Switching behavior shows biased integration of evidence
            figures:
              - {id: f1, src: figures/a.png, source: lab}
              - {id: f2, src: figures/a.png, source: lab}
              - {id: f3, src: figures/a.png, source: lab}
              - {id: f4, src: figures/a.png, source: lab}
            takeaway: The monkey weighs its own evidence twice as heavily
          - id: agenda
            template: agenda
            focus: a
        """)
    findings = lint.lint(deck)
    [figs] = of(findings, "too_many", "four")
    assert figs["level"] == "warning" and figs["value"] == 4 and figs["el"] is None and "split into 2 slides" in figs["message"]
    [items] = of(findings, "too_many", "agenda")
    assert items["level"] == "warning" and items["value"] == 6


def test_too_many_body_lines_on_a_text_slide(tmp_path: Path):
    """DESIGN: the text template holds at most 6 lines (``budgets.max_body_lines``); the appendix is exempt because
    it is where spilled lines go, and the measured overflow rule bounds it instead."""
    folder = tmp_path / "lines"
    lines = "\n".join(f"              - line {k}" for k in range(7))
    deck = resolve(folder, f"""\
        livedeck: 1
        slides:
          - id: seven
            template: text
            title: What the five sessions say so far
            body:
{lines}
          - id: six
            template: text
            title: What the five sessions say so far
            body: [one, two, three, four, five, six]
          - id: ap
            template: appendix
            title: Appendix detail for the curious
            body: [a, b, c, d, e, f, g, h, i, j, k, l]
        """)
    findings = lint.lint(deck)
    [seven] = of(findings, "too_many", "seven")
    assert seven["level"] == "warning" and seven["value"] == 7 and seven["el"] == "body"
    assert "7 body lines (at most 6)" in seven["message"] and "split into 2 slides" in seven["message"]
    assert seven["fix"] == {"op": "demote_to_notes", "at": "seven/body.6", "expect": "line 6"}
    assert of(findings, "too_many", "six") == [] and of(findings, "too_many", "ap") == []
    assert of(findings, "words") == []                                               # text slides stay word-exempt


# ============================================================================================ the example decks ===
EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.mark.skipif(not (EXAMPLES / "talk" / "figures" / "songbird_setup.png").exists(),
                    reason="the talk figures are not linked in (they live in Dropbox, see examples/talk/README.md)")
def test_example_talk_passes_the_communication_rules():
    """DESIGN decision 9's calibration: the talk passes the word budget and every claim rule.  Its PNGs are 72 dpi
    exports, so by decision 10 their text prints at 4-9 pt: ``figure_text`` is the only rule allowed to fail."""
    deck = Deck.load(EXAMPLES / "talk")
    assert not [f for f in deck.findings if f.level == "error"], [f.as_dict() for f in deck.findings]
    findings = lint.lint(deck.resolved())
    assert [f for f in of(findings, "words") if f["level"] == "error"] == []
    for rule in ("min_pt", "title_lines", "label_not_claim", "figure_area", "too_many"):
        assert of(findings, rule) == [], rule
    assert all(f["rule"] == "figure_text" for f in findings if f["level"] == "error")
    for finding in findings:
        assert set(finding) == FINDING_KEYS and finding["rule"] in lint.RULES


@pytest.mark.skipif(not (EXAMPLES / "initial_neural_analysis" / "figures" / "session_units_depth.png").exists(),
                    reason="the initial_neural_analysis figures are not linked in (they live in Dropbox, see its README)")
def test_example_import_passes_the_word_budget_without_takeaways():
    """The importer demotes every reading guide to notes and never invents a takeaway: the word budget passes, and a
    figure slide without a takeaway is not a finding (a takeaway is optional)."""
    deck = Deck.load(EXAMPLES / "initial_neural_analysis")
    assert not [f for f in deck.findings if f.level == "error"], [f.as_dict() for f in deck.findings]
    resolved = deck.resolved()
    findings = lint.lint(resolved)
    figure_slides = sorted(s["id"] for s in resolved["slides"] if s["template"] == "figure")
    assert figure_slides and not any(f["rule"] == "missing_takeaway" for f in findings)
    assert of(findings, "words") == [] and of(findings, "min_pt") == []
    for finding in findings:
        assert set(finding) == FINDING_KEYS and finding["rule"] in lint.RULES


# ================================================================================= missing_source, stale_figure ===
def test_missing_source_and_stale_figure(tmp_path: Path):
    folder = tmp_path / "prov"
    png(folder / "figures" / "a.png", 300, 200, 150)      # 2 in wide: 18.9 pt in a 272 pt box, so no figure_text
    deck = resolve(folder, """\
        livedeck: 1
        slides:
          - id: s
            template: figure
            title: Switching behavior shows biased integration of evidence
            figures:
              - {id: bare, src: figures/a.png}
              - {id: sourced, src: figures/a.png, source: imitation_phys 2026-09-30}
              - {id: drawn, src: figures/a.png, recipe: {script: recipes/plot.py}, sha: 0123abcd}
            takeaway: The monkey weighs its own evidence twice as heavily
        """)
    findings = lint.lint(deck)
    [missing] = of(findings, "missing_source")
    assert missing["el"] == "bare" and missing["level"] == "info" and missing["fix"] is None
    [stale] = of(findings, "stale_figure")
    assert stale["el"] == "drawn" and stale["level"] == "info" and stale["value"] == "0123abcd"
    assert "not checked" in stale["message"]
    assert lint.summary(findings)["errors"] == 0                                     # info never fails the lint


# ======================================================================================= summary and exit code ===
def test_summary_and_exit_code():
    findings = [{"level": "error"}, {"level": "warning"}, {"level": "warning"}, {"level": "info"}]
    assert lint.summary(findings) == {"errors": 1, "warnings": 2, "info": 1}
    assert lint.exit_code(findings) == 1
    assert lint.exit_code(findings[1:]) == 0
    assert lint.summary([]) == {"errors": 0, "warnings": 0, "info": 0}
    assert lint.lint({"slides": []}) == []
