"""Tests for agenda layout sync, section slide generation, takeaway last-step enforcement, and starter notes."""
from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from liv import cli, lint, ops
from liv.model import Deck


def _png(path: Path, width: int = 1200, height: int = 800, dpi: float = 150) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (width, height), "white").save(path, dpi=(dpi, dpi))


def _load(tmp_path: Path, yaml_text: str) -> Deck:
    (tmp_path / "deck.yaml").write_text(yaml_text, encoding="utf-8")
    return Deck.load(tmp_path)


def _reload(deck: Deck) -> Deck:
    deck.save()
    return Deck.load(deck.dir)


# ====================================================================================== sync_agenda_layout ===
def test_sync_agenda_layout_copies_item_boxes_and_resets(tmp_path: Path):
    deck = _load(tmp_path, """\
liv: 1
agenda:
  - {id: a, text: First section}
  - {id: b, text: Second section}
slides:
  - id: ag1
    template: agenda
    focus: a
    boxes:
      items.a: [60, 140, 420, 60]
      items.b: [60, 220, 420, 60]
      title: [48, 24, 800, 64]
  - id: ag2
    template: agenda
    focus: b
    boxes:
      items.a: [100, 180, 300, 50]
      asides: [520, 140, 380, 200]
  - id: ag3
    template: agenda
    focus: b
""")
    msg = ops.apply(deck, {"op": "sync_agenda_layout"})
    assert "ag1" in msg and "2 slide(s)" in msg
    plain = _reload(deck).plain()
    assert plain["slides"][1]["boxes"]["items.a"] == [60, 140, 420, 60]
    assert plain["slides"][1]["boxes"]["items.b"] == [60, 220, 420, 60]
    assert plain["slides"][1]["boxes"]["asides"] == [520, 140, 380, 200]
    assert "title" not in plain["slides"][1]["boxes"]
    assert plain["slides"][2]["boxes"] == {"items.a": [60, 140, 420, 60], "items.b": [60, 220, 420, 60]}

    # Reset clears items.* on every agenda slide while preserving non-item boxes and pruning empty boxes
    msg_reset = ops.apply(deck, {"op": "sync_agenda_layout", "reset": True})
    assert "3 slide(s)" in msg_reset
    plain2 = _reload(deck).plain()
    assert plain2["slides"][0]["boxes"] == {"title": [48, 24, 800, 64]}
    assert plain2["slides"][1]["boxes"] == {"asides": [520, 140, 380, 200]}
    assert "boxes" not in plain2["slides"][2]


def test_sync_agenda_layout_from_specific_slide_and_errors(tmp_path: Path):
    deck = _load(tmp_path, """\
liv: 1
agenda:
  - {id: a, text: First}
  - {id: b, text: Second}
slides:
  - id: intro
    template: title
    title: Talk
  - id: ag1
    template: agenda
    focus: a
    boxes:
      items.a: [40, 100, 300, 50]
  - id: ag2
    template: agenda
    focus: b
""")
    # Syncing from ag2 (which has no items.* boxes) clears items.* on ag1 and prunes its empty boxes
    ops.apply(deck, {"op": "sync_agenda_layout", "slide": "ag2"})
    assert "boxes" not in _reload(deck).plain()["slides"][1]

    with pytest.raises(ops.OpError, match="not an agenda slide"):
        ops.apply(deck, {"op": "sync_agenda_layout", "slide": "intro"})

    no_ag = _load(tmp_path / "no_ag" if (tmp_path / "no_ag").mkdir() or True else tmp_path, """\
liv: 1
slides:
  - id: intro
    template: title
    title: Talk
""")
    with pytest.raises(ops.OpError, match="no agenda slides"):
        ops.apply(no_ag, {"op": "sync_agenda_layout"})


# =================================================================================== ensure_section_slides ===
def test_ensure_section_slides_focuses_unfocused_inserts_missing_and_is_idempotent(tmp_path: Path):
    deck = _load(tmp_path, """\
liv: 1
agenda:
  - {id: intro, text: Background}
  - {id: method, text: Approach}
  - {id: results, text: Findings}
slides:
  - id: cover
    template: title
    title: My Talk
  - id: roadmap
    template: agenda
    title: Outline
  - id: content
    template: text
    title: Details
    body: [Point one]
""")
    msg1 = ops.apply(deck, {"op": "ensure_section_slides"})
    assert "roadmap" in msg1 and "2 agenda section slide(s)" in msg1
    slides = _reload(deck).plain()["slides"]
    assert [(s["id"], s["template"], s.get("focus"), s.get("title")) for s in slides] == [
        ("cover", "title", None, "My Talk"),
        ("roadmap", "agenda", "intro", "Outline"),
        ("agenda-method", "agenda", "method", "Outline"),
        ("agenda-results", "agenda", "results", "Outline"),
        ("content", "text", None, "Details"),
    ]

    # Second call is a no-op
    before = deck.dumps()
    msg2 = ops.apply(deck, {"op": "ensure_section_slides"})
    assert "all 3 agenda items already have section slides" in msg2
    assert deck.dumps() == before


def test_ensure_section_slides_inserts_at_end_when_none_and_errors_without_agenda(tmp_path: Path):
    deck = _load(tmp_path, """\
liv: 1
agenda:
  - {id: a, text: One}
  - {id: b, text: Two}
slides:
  - id: cover
    template: title
    title: Talk
""")
    ops.apply(deck, {"op": "ensure_section_slides"})
    slides = _reload(deck).plain()["slides"]
    assert [(s["id"], s.get("focus")) for s in slides] == [
        ("cover", None),
        ("agenda-a", "a"),
        ("agenda-b", "b"),
    ]

    empty = tmp_path / "empty"
    empty.mkdir()
    no_agenda = _load(empty, """\
liv: 1
slides:
  - id: cover
    template: title
    title: Talk
""")
    with pytest.raises(ops.OpError, match="no agenda"):
        ops.apply(no_agenda, {"op": "ensure_section_slides"})


# ========================================================================= takeaway always last build step ===
def test_split_steps_keeps_takeaway_on_last_step(tmp_path: Path):
    _png(tmp_path / "figures" / "a.png")
    deck = _load(tmp_path, """\
liv: 1
slides:
  - id: s1
    template: free
    title: Three points build to a takeaway
    body: [first point, second point, third point]
    takeaway: The final conclusion
  - id: s2
    template: free
    title: Existing dict takeaway gets bumped
    asides: [note one, note two]
    takeaway: {text: Main claim, kind: claim, step: 2}
  - id: s3
    template: free
    title: Takeaway already beyond last step stays put
    body: [alpha, beta]
    takeaway: {text: Late claim, step: 5}
""")
    ops.apply(deck, {"op": "split_steps", "at": "s1/body"})
    ops.apply(deck, {"op": "split_steps", "at": "s2/asides"})
    ops.apply(deck, {"op": "split_steps", "at": "s3/body"})
    reloaded = _reload(deck)
    assert "{text: The final conclusion, step: 4}" in reloaded.text

    r = reloaded.resolved()["slides"]
    by_id = {s["id"]: {e["id"]: e for e in s["elements"]} for s in r}
    assert by_id["s1"]["takeaway"]["step"] == 4 and r[0]["steps"] == 4
    assert by_id["s2"]["takeaway"]["step"] == 3 and r[1]["steps"] == 3
    assert by_id["s3"]["takeaway"]["step"] == 5 and r[2]["steps"] == 5


def test_set_takeaway_auto_places_after_content_steps_and_respects_explicit(tmp_path: Path):
    _png(tmp_path / "figures" / "a.png")
    deck = _load(tmp_path, """\
liv: 1
slides:
  - id: multi
    template: figure
    title: Two figures appear in sequence
    figures:
      - {id: f1, src: figures/a.png, source: lab}
      - {id: f2, src: figures/a.png, source: lab, step: 2}
  - id: until_slide
    template: free
    title: Swapped text across steps
    extras:
      - {id: e1, type: text, text: first view, box: [48, 120, 400, 60], step: 1, until: 2}
      - {id: e2, type: text, text: second view, box: [48, 120, 400, 60], step: 2, until: 4}
  - id: single
    template: figure
    title: Single step figure slide
    figure: {src: figures/a.png, source: lab}
""")
    # Adding takeaway to multi-step slide auto-sets step = max_content_step + 1 (3)
    ops.apply(deck, {"op": "set_takeaway", "slide": "multi", "text": "Both agree"})
    # Until=4 implies content visible through step 3 -> takeaway lands on step 4
    ops.apply(deck, {"op": "set_takeaway", "slide": "until_slide", "text": "Net result"})
    # Single-step slide keeps plain string takeaway (step 1)
    ops.apply(deck, {"op": "set_takeaway", "slide": "single", "text": "Simple claim"})

    reloaded = _reload(deck)
    plain = reloaded.plain()
    assert plain["slides"][0]["takeaway"] == {"text": "Both agree", "step": 3}
    assert plain["slides"][1]["takeaway"] == {"text": "Net result", "step": 4}
    assert plain["slides"][2]["takeaway"] == "Simple claim"

    # Explicit step overrides auto-placement
    ops.apply(reloaded, {"op": "set_takeaway", "slide": "multi", "text": "Early claim", "step": 2})
    assert _reload(reloaded).plain()["slides"][0]["takeaway"] == {"text": "Early claim", "step": 2}

    # Updating text only preserves explicit step
    ops.apply(reloaded, {"op": "set_takeaway", "slide": "multi", "text": "Edited early claim"})
    assert _reload(reloaded).plain()["slides"][0]["takeaway"] == {"text": "Edited early claim", "step": 2}


# ====================================================================================== lint takeaway_step ===
def test_takeaway_step_lint_rule_warns_passes_and_fixes(tmp_path: Path):
    assert "takeaway_step" in lint.RULES
    assert "takeaway_step" not in lint.WEEKLY_RULES

    _png(tmp_path / "figures" / "a.png")
    deck = _load(tmp_path, """\
liv: 1
slides:
  - id: early
    template: figure
    title: Switching behavior builds over two figures
    figures:
      - {id: f1, src: figures/a.png, source: lab}
      - {id: f2, src: figures/a.png, source: lab, step: 2}
    takeaway: Shown too early on step one
  - id: on_last
    template: figure
    title: Switching behavior builds over two figures
    figures:
      - {id: f1, src: figures/a.png, source: lab}
      - {id: f2, src: figures/a.png, source: lab, step: 2}
    takeaway: {text: Shown on the last step, step: 2}
  - id: after_last
    template: figure
    title: Switching behavior builds over two figures
    figures:
      - {id: f1, src: figures/a.png, source: lab}
      - {id: f2, src: figures/a.png, source: lab, step: 2}
    takeaway: {text: Shown as its own final step, step: 3}
  - id: single_step
    template: figure
    title: Switching behavior on a single step
    figure: {src: figures/a.png, source: lab}
    takeaway: Single step slide is fine
""")
    findings = lint.lint(deck.resolved())
    ts = [f for f in findings if f["rule"] == "takeaway_step"]
    assert len(ts) == 1
    f = ts[0]
    assert f["slide"] == "early" and f["el"] == "takeaway" and f["level"] == "warning" and f["value"] == 1
    assert f["fix"] == {"op": "set_step", "at": "early/takeaway", "step": 3}

    # Applying the fix resolves the finding completely
    ops.apply(deck, f["fix"])
    deck = _reload(deck)
    assert [x for x in lint.lint(deck.resolved()) if x["rule"] == "takeaway_step"] == []


# ============================================================================== starter slides omit notes ===
def test_liv_new_from_omits_boilerplate_speaker_notes(tmp_path: Path):
    figs = tmp_path / "figs"
    _png(figs / "plot.png", 400, 300)

    folder_deck = tmp_path / "talk"
    cli.main(["new", str(folder_deck), "--title", "Clean Talk", "--from", str(figs)])
    slides_folder = Deck.load(folder_deck).plain()["slides"]
    assert all("notes" not in s for s in slides_folder)

    html_deck = tmp_path / "talk.html"
    cli.main(["new", str(html_deck), "--title", "Clean HTML Talk", "--from", str(figs)])
    slides_html = Deck.load(html_deck).plain()["slides"]
    assert all("notes" not in s for s in slides_html)
