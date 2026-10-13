"""Weekly decks (`kind: weekly`): the template's look and slides, sections and points, their ops, the lint profile,
and `livedeck new --weekly` with last week carried over."""
import json
import os
import re
from pathlib import Path

import pytest
from PIL import Image

from livedeck import cli, lint, ops, theme, weekly, yamlio
from livedeck.model import Deck

DECK = """livedeck: 1
kind: weekly
meta: {title: Weekly, date: '2026-10-15'}
sections:
  - id: neural
    title: Neural analysis
    points:
      - {id: decoding, label: World decoding, text: ACC tells PP from PM before the outcome.}
      - {id: geometry, label: Geometry}
  - id: psy
    title: Human psychophysics
    points: []
slides:
  - {id: last-week, template: last-week}
  - {id: this-week, template: this-week}
  - {id: neural-overview, template: overview, section: neural}
  - id: neural-decoding
    template: point
    section: neural
    point: decoding
    body:
      - What we did and what we expected.
      - {text: The result and what it means., step: 2}
    figures:
      - {id: auc, src: figures/a.png, step: 2}
  - {id: neural-summary, template: summary, section: neural, body: [Found it, 'Next: more sessions']}
"""


@pytest.fixture
def deck_dir(tmp_path: Path) -> Path:
    (tmp_path / "figures").mkdir()
    for name in ("a.png", "b.png", "c.png"):
        Image.new("RGB", (800, 400), "white").save(tmp_path / "figures" / name, dpi=(200, 200))
    (tmp_path / "deck.yaml").write_text(DECK, encoding="utf-8")
    return tmp_path


def resolved(deck_dir: Path) -> dict:
    return Deck.load(deck_dir).resolved()


def slide(r: dict, sid: str) -> dict:
    return next(s for s in r["slides"] if s["id"] == sid)


def els(s: dict) -> dict:
    return {e["id"]: e for e in s["elements"]}


def apply(deck_dir: Path, *items: dict) -> list[str]:
    deck = Deck.load(deck_dir)
    out = ops.apply_all(deck, list(items))
    deck.save()
    return out


# ------------------------------------------------------------------------------------------------- the look ---
def test_weekly_theme_is_the_templates(deck_dir):
    th = Deck.load(deck_dir).theme
    assert th["colors"]["paper"] == "#d5d5d5" and th["fonts"]["sans"] == "Helvetica Neue"
    assert th["roles"]["title"]["size"] == 42.5 and th["roles"]["title"]["align"] == "left"
    assert th["roles"]["body"]["size"] == 24 and th["roles"]["body"]["italic"] is True
    assert th["page_numbers"] is False and th["budgets"]["max_figures"] == 2
    assert theme.load_theme(deck_dir, None)["colors"]["paper"] == "#ffffff"        # a talk deck keeps its own


def test_titles_and_bullets_come_from_the_sections(deck_dir):
    r = resolved(deck_dir)
    assert r["kind"] == "weekly" and [s["id"] for s in r["sections"]] == ["neural", "psy"]
    point = els(slide(r, "neural-decoding"))
    assert point["title"]["text"] == "Neural analysis" and point["title"]["path"] == ["sections", 0, "title"]
    assert point["title"]["deck_level"] is True
    assert point["subtitle"]["text"] == "World decoding" and point["subtitle"]["path"] == ["sections", 0, "points", 0, "label"]
    assert point["body.1"]["bullet"] is True and point["body.1"]["step"] == 2
    this = els(slide(r, "this-week"))
    lines = [e["text"] for e in slide(r, "this-week")["elements"] if e.get("bullet")]
    assert lines == ["Neural analysis", "World decoding", "Geometry", "Human psychophysics"]
    assert this["items.neural.decoding"]["level"] == 2 and this["items.neural"]["level"] == 1
    overview = els(slide(r, "neural-overview"))
    assert overview["subtitle"]["text"] == "Overview"
    assert overview["points.decoding"]["text"] == "ACC tells PP from PM before the outcome."
    assert overview["points.geometry"]["text"] == "Geometry"                         # no sentence yet: its label
    assert els(slide(r, "neural-summary"))["subtitle"]["text"] == "Summary"
    assert els(slide(r, "last-week"))["title"]["text"] == "Last week"
    assert not any(e["id"] == "number" for s in r["slides"] for e in s["elements"])  # no page numbers


def test_figures_go_in_the_right_column(deck_dir):
    one = els(slide(resolved(deck_dir), "neural-decoding"))
    g = theme.WEEKLY["weekly"]
    assert one["auc"]["box"] == [g["figure_left"], g["figure_top"], g["figure_right"] - g["figure_left"], g["figure_bottom"] - g["figure_top"]]
    assert one["body"]["box"][0] == g["column_left"] and one["body"]["box"][0] + one["body"]["box"][2] == g["column_right"]
    apply(deck_dir, {"op": "add_figure", "slide": "neural-decoding", "src": "figures/b.png", "id": "time", "step": 3})
    two = els(slide(resolved(deck_dir), "neural-decoding"))
    top, bottom = two["auc"]["box"], two["time"]["box"]
    assert top[1] == g["figure_top"] and bottom[1] + bottom[3] == pytest.approx(g["figure_bottom"])
    assert bottom[1] == pytest.approx(top[1] + top[3] + g["figure_gap"])
    assert slide(resolved(deck_dir), "neural-decoding")["template"] == "point"       # adding a figure keeps it weekly
    text_only = els(slide(resolved(deck_dir), "neural-summary"))
    assert text_only["body"]["box"][0] == g["left"]                                    # no figure: full width


def test_hints_only_while_a_slide_is_empty(deck_dir):
    r = resolved(deck_dir)
    assert els(slide(r, "last-week"))["hint"]["hint"] is True
    assert "hint" not in els(slide(r, "neural-decoding"))
    assert "hint" not in els(slide(r, "this-week"))                                   # drawn from the sections
    apply(deck_dir, {"op": "set_sections", "sections": []})
    assert "hint" in els(slide(resolved(deck_dir), "this-week"))


def test_removing_the_hint_turns_it_off_for_that_slide(deck_dir):
    apply(deck_dir, {"op": "remove_element", "at": "last-week/hint"})
    assert "hint" not in els(slide(resolved(deck_dir), "last-week"))
    assert "hint: false" in (deck_dir / "deck.yaml").read_text()
    apply(deck_dir, {"op": "set_sections", "sections": []})
    assert "hint" in els(slide(resolved(deck_dir), "this-week"))                       # other slides keep theirs


# --------------------------------------------------------------------------------------------------- ops ---
def test_editing_a_derived_title_renames_the_section(deck_dir):
    apply(deck_dir, {"op": "set_text", "at": "neural-decoding/title", "text": "Neural data", "expect": "Neural analysis"})
    r = resolved(deck_dir)
    assert els(slide(r, "neural-summary"))["title"]["text"] == "Neural data"
    assert els(slide(r, "this-week"))["items.neural"]["text"] == "Neural data"
    apply(deck_dir, {"op": "set_text", "at": "this-week/items.neural.geometry", "text": "Population geometry"},
          {"op": "set_text", "at": "neural-overview/points.geometry", "text": "PM sits between PP and MM."})
    sec = Deck.load(deck_dir).plain()["sections"][0]
    assert sec["points"][1] == {"id": "geometry", "label": "Population geometry", "text": "PM sits between PP and MM."}
    with pytest.raises(ops.OpError, match="changed since"):
        apply(deck_dir, {"op": "set_text", "at": "neural-decoding/title", "text": "x", "expect": "Neural analysis"})
    out = apply(deck_dir, {"op": "remove_element", "at": "neural-decoding/subtitle"})   # this slide shows none
    assert "subtitle removed from this slide" in out[0]
    assert next(x for x in Deck.load(deck_dir).plain()["slides"] if x["id"] == "neural-decoding")["subtitle"] == ""
    assert Deck.load(deck_dir).plain()["sections"][0]["points"][0]["label"] == "World decoding"


def test_add_section_and_point_put_slides_in_order(deck_dir):
    apply(deck_dir, {"op": "add_section", "title": "Modeling"})
    apply(deck_dir, {"op": "add_point", "section": "psy", "label": "Speed and accuracy", "slide": {"body": ["What we did"]}})
    apply(deck_dir, {"op": "add_point", "section": "neural", "label": "Second look", "after": "decoding"})
    order = [s["id"] for s in resolved(deck_dir)["slides"]]
    assert order.index("neural-second-look") == order.index("neural-decoding") + 1
    assert order.index("neural-second-look") < order.index("neural-summary")
    assert order[-3:] == ["psy-speed-and-accuracy", "modeling-overview", "modeling-summary"]
    psy = slide(resolved(deck_dir), "psy-speed-and-accuracy")
    assert els(psy)["title"]["text"] == "Human psychophysics" and els(psy)["subtitle"]["text"] == "Speed and accuracy"
    with pytest.raises(ops.OpError, match="no section"):
        apply(deck_dir, {"op": "add_point", "section": "nope", "label": "x"})
    apply(deck_dir, {"op": "remove_section", "section": "modeling"})
    assert "modeling-overview" not in [s["id"] for s in resolved(deck_dir)["slides"]]


def test_add_line_and_no_takeaway(deck_dir):
    summary = apply(deck_dir, {"op": "add_line", "slide": "neural-decoding", "text": "One more thing", "step": 3})
    assert "body.2" in summary[0]
    body = Deck.load(deck_dir).plain()["slides"][3]["body"]
    assert body[-1] == {"text": "One more thing", "step": 3}
    with pytest.raises(ops.OpError, match="no takeaway"):
        apply(deck_dir, {"op": "promote_to_takeaway", "at": "neural-decoding/body.0"})
    with pytest.raises(ops.OpError, match="no takeaway"):
        apply(deck_dir, {"op": "set_takeaway", "slide": "neural-decoding", "text": "So what"})


def test_set_sections_checks_ids_and_expect(deck_dir):
    current = Deck.load(deck_dir).plain()["sections"]
    with pytest.raises(ops.OpError, match="duplicate point"):
        apply(deck_dir, {"op": "set_sections", "sections": [{"id": "a", "title": "A", "points": [{"id": "p", "label": "x"}]},
                                                              {"id": "b", "title": "B", "points": [{"id": "p", "label": "y"}]}]})
    with pytest.raises(ops.OpError, match="changed since"):
        apply(deck_dir, {"op": "set_sections", "sections": [], "expect": []})
    apply(deck_dir, {"op": "set_sections", "sections": current[:1], "expect": current})
    assert [s["id"] for s in Deck.load(deck_dir).plain()["sections"]] == ["neural"]


def test_check_flags_unknown_sections_and_points(deck_dir):
    text = (deck_dir / "deck.yaml").read_text().replace("point: decoding", "point: nope")
    (deck_dir / "deck.yaml").write_text(text + "  - {id: stray, template: overview, section: ghost}\n")
    messages = [f.message for f in Deck.load(deck_dir).findings]
    assert any("point 'nope'" in m for m in messages) and any("section 'ghost'" in m for m in messages)


# -------------------------------------------------------------------------------------------------- lint ---
def rules(deck_dir: Path, sid: str | None = None) -> dict:
    found = lint.lint(resolved(deck_dir))
    return {f["rule"]: f for f in found if sid is None or f["slide"] == sid}


def test_weekly_lint_follows_the_template(deck_dir):
    long = " ".join(["word"] * 40)
    apply(deck_dir, {"op": "add_line", "slide": "neural-summary", "text": long})
    found = rules(deck_dir)
    assert "words" not in found and "label_not_claim" not in found and "figure_area" not in found
    assert found["bullet_words"]["slide"] == "neural-summary" and found["bullet_words"]["fix"]["op"] == "demote_to_notes"
    apply(deck_dir, {"op": "add_figure", "slide": "neural-decoding", "src": "figures/b.png", "id": "b", "step": 2},
          {"op": "add_line", "slide": "neural-decoding", "text": "Another", "step": 2})
    found = rules(deck_dir, "neural-decoding")
    assert found["one_new_thing"]["value"] == 2
    apply(deck_dir, {"op": "add_figure", "slide": "neural-decoding", "src": "figures/c.png", "id": "c"})
    found = rules(deck_dir, "neural-decoding")
    assert found["too_many"]["value"] == 3
    assert found["first_build_text"]["fix"] == {"op": "set_step", "at": "neural-decoding/c", "step": 2}


def test_annotations_have_their_own_floor(deck_dir):
    apply(deck_dir, {"op": "add_element", "slide": "neural-decoding",
                     "element": {"id": "note", "type": "text", "text": "callout", "box": [700, 300, 120, 40], "style": "annotation"}})
    note = els(slide(resolved(deck_dir), "neural-decoding"))["note"]
    assert note["role"] == "annotation" and note["style"]["size"] == 15.5
    assert "min_pt" not in rules(deck_dir, "neural-decoding")                        # 15.5 pt: above the 14 floor
    text = re.sub(r"(\n\s+)style: annotation", r"\1role: annotation\1style: {size: 12}", (deck_dir / "deck.yaml").read_text())
    (deck_dir / "deck.yaml").write_text(text)
    found = rules(deck_dir, "neural-decoding")["min_pt"]
    assert found["value"] == 12 and "14 pt floor" in found["message"]


# --------------------------------------------------------------------------------------------- new deck ---
def test_new_weekly_deck_holds_only_the_template(tmp_path):
    r = weekly.new_deck(tmp_path / "2026-10-15")
    folder = Path(r["dir"])
    deck = Deck.load(folder)
    assert deck.findings == [] and r["date"] == "2026-10-15" and r["previous"] is None
    res = deck.resolved()
    assert [s["id"] for s in res["slides"] if not s["hidden"]] == ["last-week", "this-week"]
    assert all(s["hidden"] for s in res["slides"] if s["section"] == "example")
    assert els(slide(res, "example-review"))["hint"]["text"] == weekly.REVIEW_HINT
    assert (folder / "CLAUDE.md").read_text().startswith("# This folder is a weekly-meeting deck")
    assert os.access(folder / "ld", os.X_OK)
    launch = json.loads((folder / ".claude" / "launch.json").read_text())
    assert launch["configurations"][0]["runtimeArgs"][:3] == ["-m", "livedeck", "serve"]
    assert launch["configurations"][0]["port"] == 8781 and launch["configurations"][0]["runtimeArgs"][-3:] == ["--port", "8781", "--no-open"]
    with pytest.raises(weekly.WeeklyError):
        weekly.new_deck(folder)


def test_last_week_is_carried_over(tmp_path):
    prev = tmp_path / "2026-10-08"
    prev.mkdir()
    (prev / "figures").mkdir()
    Image.new("RGB", (800, 400), "white").save(prev / "figures" / "a.png")
    (prev / "deck.yaml").write_text(DECK, encoding="utf-8")
    r = weekly.new_deck(tmp_path / "2026-10-15")
    assert r["previous"] == str(prev) and r["carried"] == 4
    doc = Deck.load(Path(r["dir"])).plain()
    last = doc["slides"][0]
    assert last["body"][:2] == ["Neural analysis", {"text": "World decoding", "level": 2}]
    assert "Found it" in last["notes"] and doc["meta"]["previous"] == "../2026-10-08"
    lines = [e["text"] for e in slide(Deck.load(Path(r["dir"])).resolved(), "last-week")["elements"] if e.get("bullet")]
    assert lines == ["Neural analysis", "World decoding", "Geometry", "Human psychophysics"]
    alone = weekly.new_deck(tmp_path / "2026-10-22", previous=False)
    assert alone["previous"] is None


def test_cli_new_weekly(tmp_path, capsys):
    cli.main(["new", str(tmp_path / "2026-10-15"), "--weekly"])
    out = capsys.readouterr().out
    assert "weekly template" in out and (tmp_path / "2026-10-15" / "deck.yaml").is_file()
    assert yamlio.plain(yamlio.load(tmp_path / "2026-10-15" / "deck.yaml"))["kind"] == "weekly"


def test_a_figure_drawn_for_another_slot_is_flagged():
    from livedeck.lint import _Slide, _rule_figure_fit, figure_printed_pt
    th = theme.merge(theme.DEFAULTS, theme.WEEKLY)
    fitted = {"id": "f", "kind": "image", "role": "figure", "natural": [1233, 1377, 200.0], "box": [508, 26, 444, 496],
              "cache": {"id": "f", "min_font": 20}}
    slide = {"id": "s", "template": "point", "elements": [fitted]}
    assert _rule_figure_fit(_Slide(slide, th, th["budgets"], {})) == []
    assert figure_printed_pt(fitted) == pytest.approx(20, abs=0.1)
    halved = dict(fitted, box=[508, 26, 444, 245])                     # a second figure joined the slide
    [found] = _rule_figure_fit(_Slide(dict(slide, elements=[halved]), th, th["budgets"], {}))
    assert found["rule"] == "figure_fit" and found["value"] == pytest.approx(0.49, abs=0.01)
    assert figure_printed_pt(halved) == pytest.approx(9.9, abs=0.1)    # and its text no longer prints at 20 pt


def test_set_level_moves_body_lines_in_and_out(deck_dir):
    apply(deck_dir, {"op": "set_level", "at": "neural-decoding/body.1", "level": 2})
    assert Deck.load(deck_dir).plain()["slides"][3]["body"][1] == {"text": "The result and what it means.", "step": 2, "level": 2}
    assert els(slide(resolved(deck_dir), "neural-decoding"))["body.1"]["level"] == 2
    apply(deck_dir, {"op": "set_level", "at": "neural-decoding/body.0", "level": 2},
          {"op": "set_level", "at": "neural-decoding/body.0", "level": 1},
          {"op": "set_level", "at": "neural-decoding/body.1", "level": 1})
    assert Deck.load(deck_dir).plain()["slides"][3]["body"] == ["What we did and what we expected.",
                                                               {"text": "The result and what it means.", "step": 2}]
    with pytest.raises(ops.OpError, match="1 or 2"):
        apply(deck_dir, {"op": "set_level", "at": "neural-decoding/body.0", "level": 3})
    with pytest.raises(ops.OpError, match="not a bullet"):
        apply(deck_dir, {"op": "set_level", "at": "neural-overview/points.decoding", "level": 2})


def test_this_week_bullets_become_sections_and_points(deck_dir):
    apply(deck_dir, {"op": "add_point", "section": "neural", "label": "…", "after": "geometry"})
    before = Deck.load(deck_dir).plain()
    assert "neural-item" in [s["id"] for s in before["slides"]]
    out = apply(deck_dir, {"op": "set_level", "at": "this-week/items.neural.item", "level": 1, "expect": "…"})
    assert out[0].endswith("=> items.item")
    plain = Deck.load(deck_dir).plain()
    assert [s["id"] for s in plain["sections"]] == ["neural", "item", "psy"]
    order = [s["id"] for s in plain["slides"]]
    assert "neural-item" not in order and order.index("item-overview") == order.index("neural-summary") + 1
    assert "items.item" in els(slide(resolved(deck_dir), "this-week"))
    out = apply(deck_dir, {"op": "set_level", "at": "this-week/items.item", "level": 2})
    assert out[0].endswith("=> items.neural.item")
    assert Deck.load(deck_dir).plain() == before                    # in and out again: the deck as it was
    # a point with an Overview sentence (or slides with content) stays a point; the first section has none before it
    with pytest.raises(ops.OpError, match="Overview sentence"):
        apply(deck_dir, {"op": "set_level", "at": "this-week/items.neural.decoding", "level": 1})
    with pytest.raises(ops.OpError, match="first one"):
        apply(deck_dir, {"op": "set_level", "at": "this-week/items.neural", "level": 2})
    # a point taken out takes the points below it along: geometry out of neural brings 'item' with it
    apply(deck_dir, {"op": "set_level", "at": "this-week/items.neural.geometry", "level": 1})
    plain = Deck.load(deck_dir).plain()
    assert [p["id"] for p in plain["sections"][1]["points"]] == ["item"] and plain["sections"][1]["id"] == "geometry"
    assert next(s for s in plain["slides"] if s["id"] == "neural-item")["section"] == "geometry"
    # an empty section taken in becomes a point, with a point slide before the section's summary
    apply(deck_dir, {"op": "set_level", "at": "this-week/items.psy", "level": 2})
    plain = Deck.load(deck_dir).plain()
    assert [s["id"] for s in plain["sections"]] == ["neural", "geometry"]
    assert plain["sections"][1]["points"][-1] == {"id": "psy", "label": "Human psychophysics"}


def test_delete_on_this_week_removes_an_empty_point(deck_dir):
    apply(deck_dir, {"op": "add_point", "section": "neural", "label": "…"})
    out = apply(deck_dir, {"op": "remove_element", "at": "this-week/items.neural.item", "expect": "…"})
    assert "removed with 1 empty slide" in out[0]
    assert "neural-item" not in [s["id"] for s in Deck.load(deck_dir).plain()["slides"]]
    with pytest.raises(ops.OpError, match="slides with content"):
        apply(deck_dir, {"op": "remove_element", "at": "this-week/items.neural.decoding"})
    with pytest.raises(ops.OpError, match="still has points"):
        apply(deck_dir, {"op": "remove_element", "at": "this-week/items.neural"})
    apply(deck_dir, {"op": "remove_element", "at": "this-week/items.psy"})
    assert [s["id"] for s in Deck.load(deck_dir).plain()["sections"]] == ["neural"]


def two_sections(deck_dir: Path) -> str:
    """The fixture with Geometry's slide and Human psychophysics' overview and summary; returns deck.yaml's text."""
    apply(deck_dir, {"op": "add_point", "section": "neural", "label": "Geometry", "id": "geometry-2", "slide": False})
    apply(deck_dir, {"op": "remove_element", "at": "this-week/items.neural.geometry-2"},
          {"op": "add_slide", "after": "neural-decoding", "id": "neural-geometry", "slide": {"template": "point", "section": "neural", "point": "geometry"}},
          {"op": "add_slide", "after": "neural-summary", "id": "psy-overview", "slide": {"template": "overview", "section": "psy"}},
          {"op": "add_slide", "after": "psy-overview", "id": "psy-summary", "slide": {"template": "summary", "section": "psy"}})
    return (deck_dir / "deck.yaml").read_text()


def outline(deck_dir: Path) -> tuple[list, list]:
    plain = Deck.load(deck_dir).plain()
    return ([(s["id"], [p["id"] for p in s["points"]]) for s in plain["sections"]],
            [(s["id"], s.get("section"), s.get("point")) for s in plain["slides"]])


def test_moving_a_point_slide_moves_its_point(deck_dir):
    text = two_sections(deck_dir)
    order = [s for s, _, _ in outline(deck_dir)[1]]
    assert order == ["last-week", "this-week", "neural-overview", "neural-decoding", "neural-geometry", "neural-summary",
                     "psy-overview", "psy-summary"]
    out = apply(deck_dir, {"op": "move_slide", "slide": "neural-decoding", "to": 6})   # after Human psychophysics' overview
    assert out[0].endswith("; point decoding -> section psy, first")
    sections, slides = outline(deck_dir)
    assert sections == [("neural", ["geometry"]), ("psy", ["decoding"])]
    assert ("neural-decoding", "psy", "decoding") in slides
    assert "items.psy.decoding" in els(slide(resolved(deck_dir), "this-week"))
    apply(deck_dir, {"op": "move_slide", "slide": "neural-decoding", "to": 3})          # and back: the file as it was
    assert (deck_dir / "deck.yaml").read_text() == text
    out = apply(deck_dir, {"op": "move_slide", "slide": "neural-decoding", "to": 4})    # after Geometry: reordered
    assert out[0].endswith("; point decoding -> section neural, after geometry")
    assert outline(deck_dir)[0][0] == ("neural", ["geometry", "decoding"])
    apply(deck_dir, {"op": "move_slide", "slide": "neural-decoding", "to": 3})
    assert (deck_dir / "deck.yaml").read_text() == text
    out = apply(deck_dir, {"op": "move_slide", "slide": "neural-decoding", "to": 6},    # between two sections: it stays
                {"op": "move_slide", "slide": "neural-decoding", "to": 5})
    assert ";" not in out[1] and outline(deck_dir)[0] == [("neural", ["geometry"]), ("psy", ["decoding"])]
    apply(deck_dir, {"op": "move_slide", "slide": "neural-decoding", "to": 3})
    assert (deck_dir / "deck.yaml").read_text() == text


def test_a_point_slide_brings_the_points_other_slides(deck_dir):
    two_sections(deck_dir)
    apply(deck_dir, {"op": "duplicate_slide", "slide": "neural-decoding", "id": "neural-decoding-2"})
    out = apply(deck_dir, {"op": "move_slide", "slide": "neural-decoding-2", "to": 7})  # between psy's overview and summary
    assert out[0].endswith("its 1 other slide(s) with it")
    order = [(s, sec) for s, sec, _ in outline(deck_dir)[1]]
    k = order.index(("psy-overview", "psy"))
    assert order[k + 1:k + 4] == [("neural-decoding", "psy"), ("neural-decoding-2", "psy"), ("psy-summary", "psy")]
    out = apply(deck_dir, {"op": "move_slide", "slide": "neural-decoding", "to": order.index(("neural-decoding-2", "psy"))})
    assert ";" not in out[0]                                       # within its own slides: nothing else moves


def test_move_point_and_move_section_take_their_slides(deck_dir):
    text = two_sections(deck_dir)
    out = apply(deck_dir, {"op": "move_point", "point": "decoding", "section": "psy"})
    assert out[0] == "point decoding -> section psy, first with its 1 slide(s) (p7) => items.psy.decoding"
    sections, slides = outline(deck_dir)
    assert sections == [("neural", ["geometry"]), ("psy", ["decoding"])]
    assert [s for s, _, _ in slides][5:8] == ["psy-overview", "neural-decoding", "psy-summary"]
    apply(deck_dir, {"op": "move_point", "point": "decoding", "section": "neural"})
    assert (deck_dir / "deck.yaml").read_text() == text
    apply(deck_dir, {"op": "move_point", "point": "decoding", "after": "geometry"})
    assert [s for s, _, _ in outline(deck_dir)[1]][3:5] == ["neural-geometry", "neural-decoding"]
    apply(deck_dir, {"op": "move_point", "point": "decoding"})
    assert (deck_dir / "deck.yaml").read_text() == text
    out = apply(deck_dir, {"op": "move_section", "section": "psy"})
    assert out[0].endswith("=> items.psy")
    assert [s for s, _, _ in outline(deck_dir)[1]][:5] == ["last-week", "this-week", "psy-overview", "psy-summary", "neural-overview"]
    assert [s["id"] for s in Deck.load(deck_dir).plain()["sections"]] == ["psy", "neural"]
    apply(deck_dir, {"op": "move_section", "section": "psy", "after": "neural"})
    assert (deck_dir / "deck.yaml").read_text() == text
    with pytest.raises(ops.OpError, match="has no point"):
        apply(deck_dir, {"op": "move_point", "point": "decoding", "section": "psy", "after": "geometry"})
    with pytest.raises(ops.OpError, match="no section"):
        apply(deck_dir, {"op": "move_section", "section": "psy", "after": "nope"})
    assert (deck_dir / "deck.yaml").read_text() == text


def test_a_slide_subtitle_changes_that_slide_and_merges_when_the_same(deck_dir):
    apply(deck_dir, {"op": "duplicate_slide", "slide": "neural-decoding", "id": "neural-decoding-b"},
          {"op": "duplicate_slide", "slide": "neural-decoding-b", "id": "neural-decoding-c"})
    text = (deck_dir / "deck.yaml").read_text()
    def state():
        plain = Deck.load(deck_dir).plain()
        sec = plain["sections"][0]
        return ([(p["id"], p["label"]) for p in sec["points"]],
                [(x["id"], x.get("point")) for x in plain["slides"] if x.get("template") == "point"])
    def sub(sid):
        return els(slide(resolved(deck_dir), sid))["subtitle"]["text"]
    # the middle slide: a new point, its old point split around it (the slides after keep the old label)
    out = apply(deck_dir, {"op": "set_text", "at": "neural-decoding-b/subtitle", "text": "Decoding over time", "expect": "World decoding"})
    assert "new point decoding-over-time" in out[0] and "split around it" in out[0]
    points, slides = state()
    assert points == [("decoding", "World decoding"), ("decoding-over-time", "Decoding over time"),
                      ("decoding-2", "World decoding"), ("geometry", "Geometry")]
    assert slides == [("neural-decoding", "decoding"), ("neural-decoding-b", "decoding-over-time"), ("neural-decoding-c", "decoding-2")]
    assert [sub(x) for x in ("neural-decoding", "neural-decoding-b", "neural-decoding-c")] == ["World decoding", "Decoding over time", "World decoding"]
    assert [e["text"] for e in slide(resolved(deck_dir), "this-week")["elements"] if e["id"].startswith("items.neural.")] == [
        "World decoding", "Decoding over time", "World decoding", "Geometry"]
    # the same text as the slide before it: it joins that point, and a point left without slides goes
    out = apply(deck_dir, {"op": "set_text", "at": "neural-decoding-c/subtitle", "text": "Decoding over time", "expect": "World decoding"})
    assert "joins point decoding-over-time" in out[0] and "merged" in out[0]
    assert state()[0] == [("decoding", "World decoding"), ("decoding-over-time", "Decoding over time"), ("geometry", "Geometry")]
    # back again, slide by slide: the deck as it was
    apply(deck_dir, {"op": "set_text", "at": "neural-decoding-b/subtitle", "text": "World decoding"})
    assert state()[1][1] == ("neural-decoding-b", "decoding")
    apply(deck_dir, {"op": "set_text", "at": "neural-decoding-c/subtitle", "text": "World decoding"})
    assert (deck_dir / "deck.yaml").read_text() == text
    # the first slide: a new point before; a point's only slide renames it
    out = apply(deck_dir, {"op": "set_text", "at": "neural-decoding/subtitle", "text": "Setup"})
    assert "new point setup before point decoding" in out[0]
    assert state()[0][:2] == [("setup", "Setup"), ("decoding", "World decoding")]
    out = apply(deck_dir, {"op": "set_text", "at": "neural-decoding/subtitle", "text": "The task"})
    assert "renamed" in out[0] and state()[0][0] == ("setup", "The task")
    # renamed on This week to its neighbour's label: one point
    out = apply(deck_dir, {"op": "set_text", "at": "this-week/items.neural.setup", "text": "World decoding"})
    assert "merged" in out[0]
    assert state()[0] == [("setup", "World decoding"), ("geometry", "Geometry")]
    assert {p for _, p in state()[1]} == {"setup"}
    assert Deck.load(deck_dir).plain()["sections"][0]["points"][0]["text"] == "ACC tells PP from PM before the outcome."
    # Delete: this slide only, and typing the label in again brings it back
    apply(deck_dir, {"op": "remove_element", "at": "neural-decoding-b/subtitle", "expect": "World decoding"})
    assert sub("neural-decoding-b") == "" and sub("neural-decoding") == "World decoding"
    apply(deck_dir, {"op": "set_text", "at": "neural-decoding-b/subtitle", "text": "World decoding", "expect": ""})
    assert "subtitle" not in next(x for x in Deck.load(deck_dir).plain()["slides"] if x["id"] == "neural-decoding-b")


def test_set_body_writes_a_text_box_at_once(deck_dir):
    apply(deck_dir, {"op": "set_step", "at": "neural-decoding/body.1", "until": 3})
    out = apply(deck_dir, {"op": "set_body", "slide": "neural-decoding", "expect": ["What we did and what we expected.", "The result and what it means."],
                           "lines": [{"text": "What we did.", "from": 0},
                                     {"text": "What we expected.", "level": 2},
                                     {"text": "The result and what it means.", "from": 1, "step": 2},
                                     {"text": "   "}]})
    assert out[0] == "p4 neural-decoding: body -> 3 bullet(s), 1 new"
    assert Deck.load(deck_dir).plain()["slides"][3]["body"] == [
        "What we did.", {"text": "What we expected.", "level": 2}, {"text": "The result and what it means.", "step": 2, "until": 3}]
    with pytest.raises(ops.OpError, match="changed since"):
        apply(deck_dir, {"op": "set_body", "slide": "neural-decoding", "expect": ["What we did and what we expected."], "lines": []})
    out = apply(deck_dir, {"op": "set_body", "slide": "neural-decoding", "lines": [{"text": "The result.", "from": 2}]})
    assert "2 removed" in out[0]
    assert Deck.load(deck_dir).plain()["slides"][3]["body"] == [{"text": "The result.", "step": 2, "until": 3}]
    apply(deck_dir, {"op": "set_body", "slide": "neural-decoding", "lines": []})
    assert "body" not in Deck.load(deck_dir).plain()["slides"][3]
    with pytest.raises(ops.OpError, match="drawn from the deck's sections"):
        apply(deck_dir, {"op": "set_body", "slide": "this-week", "lines": [{"text": "x"}]})


def test_removing_a_points_last_slide_removes_the_point(deck_dir):
    apply(deck_dir, {"op": "duplicate_slide", "slide": "neural-decoding", "id": "neural-decoding-b"},
          {"op": "duplicate_slide", "slide": "neural-decoding-b", "id": "neural-decoding-c"},
          {"op": "set_text", "at": "neural-decoding-b/subtitle", "text": "Decoding over time"})
    labels = lambda: [(p["id"], p["label"]) for p in Deck.load(deck_dir).plain()["sections"][0]["points"]]   # noqa: E731
    assert labels()[:3] == [("decoding", "World decoding"), ("decoding-over-time", "Decoding over time"), ("decoding-2", "World decoding")]
    out = apply(deck_dir, {"op": "remove_slide", "slide": "neural-decoding-b"})
    assert "point decoding-over-time with it" in out[0] and "merged" in out[0]
    assert labels() == [("decoding", "World decoding"), ("geometry", "Geometry")]          # the two halves are one again
    assert next(x for x in Deck.load(deck_dir).plain()["slides"] if x["id"] == "neural-decoding-c")["point"] == "decoding"
    out = apply(deck_dir, {"op": "remove_slide", "slide": "neural-decoding-c"})             # not its last slide: it stays
    assert ";" not in out[0] and labels()[0] == ("decoding", "World decoding")
    apply(deck_dir, {"op": "add_point", "section": "neural", "label": "Next"})
    out = apply(deck_dir, {"op": "remove_slide", "slide": "neural-next"})
    assert "point next with it" in out[0] and [p for p, _ in labels()] == ["decoding", "geometry"]
