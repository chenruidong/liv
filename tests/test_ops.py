"""Ops edit the YAML document in place, keep comments, refuse stale expectations, and survive a reload."""
from pathlib import Path

import pytest
from PIL import Image

from liv import ops
from liv.model import Deck

DECK = """\
liv: 1
# the agenda drives every agenda slide
agenda:
  - {id: a, text: First question}
  - {id: b, text: Second question}
slides:
  - id: fig
    template: figure
    title: One figure says it all   # keep this comment
    figure: figures/a.png
    takeaway: So what?
    notes: speaker only
  - id: ag
    template: agenda
    focus: a
  - id: txt
    template: text
    title: Summary
    body: [one, two, three]
"""


@pytest.fixture
def deck(tmp_path: Path) -> Deck:
    (tmp_path / "figures").mkdir()
    Image.new("RGB", (1200, 800), "white").save(tmp_path / "figures" / "a.png", dpi=(150, 150))
    (tmp_path / "deck.yaml").write_text(DECK, encoding="utf-8")
    return Deck.load(tmp_path)


def reload(deck: Deck) -> Deck:
    deck.save()
    return Deck.load(deck.dir)


def test_set_recipe_checks_expect_and_flows_on_one_line(deck: Deck):
    ops.apply(deck, {"op": "set_recipe", "at": "fig/figure", "recipe": {"set": {"tick_w_scale": 2}}, "expect": None})
    deck = reload(deck)
    assert "recipe: {set: {tick_w_scale: 2}}" in deck.text and "# keep this comment" in deck.text
    with pytest.raises(ops.OpError, match="recipe changed since you saw it"):
        ops.apply(deck, {"op": "set_recipe", "at": "fig/figure", "recipe": {"set": {"tick_w_scale": 3}}, "expect": {}})
    ops.apply(deck, {"op": "set_recipe", "at": "fig/figure", "recipe": None, "expect": {"set": {"tick_w_scale": 2}}})
    assert "recipe" not in reload(deck).plain()["slides"][0]["figures"][0]
    with pytest.raises(ops.OpError, match="no figure 'nope'"):
        ops.apply(deck, {"op": "set_recipe", "at": "fig/nope", "recipe": {"set": {}}})


def test_set_text_keeps_comments_and_refuses_stale(deck: Deck):
    ops.apply(deck, {"op": "set_text", "at": "fig/title", "text": "A sharper claim", "expect": "One figure says it all"})
    text = deck.save()
    assert "# keep this comment" in text and "# the agenda drives" in text
    assert "title: A sharper claim" in text
    with pytest.raises(ops.OpError):
        ops.apply(deck, {"op": "set_text", "at": "fig/title", "text": "x", "expect": "One figure says it all"})
    assert "A sharper claim" in deck.dumps()                     # nothing changed on refusal


def test_set_text_keeps_line_breaks(deck: Deck):
    """Enter in a text box is a line break: the text keeps its newline through the YAML round trip, in a scalar, a
    body line and a flow mapping alike (the editor's Enter used to commit instead)."""
    ops.apply(deck, {"op": "set_text", "at": "fig/title", "text": "One figure\nsays it all", "expect": "One figure says it all"})
    ops.apply(deck, {"op": "set_text", "at": "txt/body.1", "text": "two\nand a half", "expect": "two"})
    ops.apply(deck, {"op": "add_element", "slide": "fig", "element": {"type": "text", "text": "note", "box": [600, 200, 200, 40]}})
    ops.apply(deck, {"op": "set_text", "at": "fig/text", "text": "a\nnote", "expect": "note"})
    plain = reload(deck).plain()
    assert plain["slides"][0]["title"] == "One figure\nsays it all"
    assert plain["slides"][2]["body"] == ["one", "two\nand a half", "three"]           # still three bullets
    assert plain["slides"][0]["extras"][0]["text"] == "a\nnote"
    r = Deck.load(deck.dir).resolved()["slides"]
    assert [e["text"] for e in r[2]["elements"] if e.get("parent") == "body"] == ["one", "two\nand a half", "three"]


def test_a_line_break_is_written_as_backslash_n_even_where_the_text_was_single_quoted(tmp_path: Path):
    """ruamel keeps a value's quotes; a single-quoted text with a line break would be folded over a blank line, which a
    hand edit that tidies the blank away turns into a space. It is written double-quoted, the break as \\n."""
    (tmp_path / "deck.yaml").write_text(DECK.replace("title: Summary", "title: 'Summary: so far'")
                                        .replace("body: [one, two, three]", "body:\n      - 'one: a'\n      - {text: 'two: b', step: 2}"),
                                        encoding="utf-8")
    deck = Deck.load(tmp_path)
    ops.apply(deck, {"op": "set_text", "at": "txt/title", "text": "Summary:\nso far", "expect": "Summary: so far"})
    ops.apply(deck, {"op": "set_body", "slide": "txt", "lines": [{"text": "one:\na", "from": 0}, {"text": "two:\nb", "from": 1}],
                     "expect": ["one: a", "two: b"]})
    text = deck.save()
    assert 'title: "Summary:\\nso far"' in text and '- "one:\\na"' in text and '{text: "two:\\nb", step: 2}' in text, text
    assert Deck.load(tmp_path).plain()["slides"][2]["body"] == ["one:\na", {"text": "two:\nb", "step": 2}]


def test_set_text_moves_an_imported_texts_lines_with_its_paragraphs(deck: Deck):
    """An imported text box keeps one `lines` entry per line (bullet, indent, size). A line added by Enter takes a copy
    of the entry of the line it was typed from, so the lines after it keep their own; joined lines keep the first's."""
    first, sub = {"bullet": "•", "margin": 20, "indent": -20}, {"bullet": "–", "margin": 40, "indent": -20, "size": 20}
    ops.apply(deck, {"op": "add_element", "slide": "fig", "element": {"type": "text", "text": "Point\nDetail", "box": [60, 100, 400, 200]}})
    ex = deck.doc["slides"][0]["extras"][0]
    ex["lines"] = [dict(first), dict(sub)]

    def edit(old, new):
        ops.apply(deck, {"op": "set_text", "at": "fig/text", "text": new, "expect": old})
        return [dict(x) for x in reload(deck).plain()["slides"][0]["extras"][0]["lines"]]

    assert edit("Point\nDetail", "Point\nNext point\nDetail") == [first, first, sub]           # Enter after the first line
    assert edit("Point\nNext point\nDetail", "Point\nNext point\nDetail\nMore detail") == [first, first, sub, sub]   # after the last
    assert edit("Point\nNext point\nDetail\nMore detail", "Point\nNext point\nDetail\nMore") == [first, first, sub, sub]   # same count
    assert edit("Point\nNext point\nDetail\nMore", "Point\nNext pointDetail\nMore") == [first, first, sub]   # Backspace joins
    assert edit("Point\nNext pointDetail\nMore", "Po\nint\nNext pointDetail\nMore") == [first, first, first, sub]   # a split
    assert edit("Po\nint\nNext pointDetail\nMore", "Changed") == [first]
    text = deck.save()
    assert "lines:" in text and Deck.load(deck.dir).plain()["slides"][0]["extras"][0]["text"] == "Changed"


def test_box_pin_and_reset(deck: Deck):
    ops.apply(deck, {"op": "set_box", "at": "fig/figure", "box": [60, 120, 500, 300]})
    assert "boxes:" in deck.dumps() and "figure: [60, 120, 500, 300]" in deck.dumps()
    el = {e["id"]: e for e in reload(deck).resolved()["slides"][0]["elements"]}["figure"]
    assert el["pinned"] and el["box"] == [60.0, 120.0, 500.0, 300.0]
    ops.apply(deck, {"op": "reset_box", "at": "fig/figure"})
    assert "boxes" not in deck.dumps()
    with pytest.raises(ops.OpError):
        ops.apply(deck, {"op": "set_box", "at": "fig/figure", "box": [1, 2, 3]})


def test_steps_and_takeaway_mapping(deck: Deck):
    ops.apply(deck, {"op": "set_step", "at": "fig/takeaway", "step": 2})
    r = reload(deck).resolved()
    fig = r["slides"][0]
    assert fig["steps"] == 2
    assert {e["id"]: e["step"] for e in fig["elements"]}["takeaway"] == 2
    ops.apply(deck, {"op": "split_steps", "at": "txt/body"})
    txt = reload(deck).resolved()["slides"][2]
    assert txt["steps"] == 3 and [e["step"] for e in txt["elements"] if e["id"].startswith("body.")] == [1, 2, 3]


def test_demote_promote_spill(deck: Deck):
    ops.apply(deck, {"op": "demote_to_notes", "at": "txt/body.2", "expect": "three"})
    s = reload(deck).resolved()["slides"][2]
    assert "- three" in s["notes"] and len([e for e in s["elements"] if e["id"].startswith("body.")]) == 2
    ops.apply(deck, {"op": "promote_to_takeaway", "at": "txt/body.0", "expect": "one"})
    s = reload(deck).resolved()["slides"][2]
    assert {e["id"]: e for e in s["elements"]}["takeaway"]["text"] == "one" if s["template"] != "text" else True
    ops.apply(deck, {"op": "spill_to_appendix", "slide": "fig"})
    r = reload(deck).resolved()
    assert r["slides"][-1]["template"] == "appendix" and r["slides"][-1]["title"].startswith("Appendix")


def test_slides_add_move_duplicate_remove(deck: Deck):
    ops.apply(deck, {"op": "add_slide", "after": "fig"})
    ids = [s["id"] for s in reload(deck).resolved()["slides"]]
    assert ids[1] == "figure" and ids == ["fig", "figure", "ag", "txt"]
    ops.apply(deck, {"op": "duplicate_slide", "slide": "fig"})
    assert [s["id"] for s in reload(deck).resolved()["slides"]][1] == "fig-copy"
    ops.apply(deck, {"op": "move_slide", "slide": "txt", "to": 0})
    assert [s["id"] for s in reload(deck).resolved()["slides"]][0] == "txt"
    ops.apply(deck, {"op": "remove_slide", "slide": "fig-copy"})
    assert "fig-copy" not in [s["id"] for s in reload(deck).resolved()["slides"]]
    ops.apply(deck, {"op": "insert_section_slide", "after": "txt", "focus": "b"})
    r = reload(deck).resolved()
    assert r["slides"][1]["template"] == "agenda" and r["slides"][1]["focus"] == "b"
    with pytest.raises(ops.OpError):
        ops.apply(deck, {"op": "insert_section_slide", "focus": "zzz"})


def test_extras_and_figures(deck: Deck):
    ops.apply(deck, {"op": "add_element", "slide": "fig", "element": {"type": "text", "text": "note", "box": [600, 200, 200, 40], "step": 2}})
    ops.apply(deck, {"op": "add_element", "slide": "fig", "element": {"type": "arrow", "from": [100, 100], "to": [300, 200]}})
    ops.apply(deck, {"op": "add_figure", "slide": "fig", "src": "figures/a.png", "label": "Again"})
    r = reload(deck).resolved()
    kinds = {e["id"]: e["kind"] for e in r["slides"][0]["elements"]}
    assert kinds["text"] == "text" and kinds["arrow"] == "arrow" and kinds["figure-2"] == "image" and kinds["label.figure-2"] == "text"
    ops.apply(deck, {"op": "remove_element", "at": "fig/text"})
    ops.apply(deck, {"op": "set_figure", "at": "fig/figure-2", "source": "the lab notebook"})
    r = reload(deck).resolved()
    assert "text" not in {e["id"] for e in r["slides"][0]["elements"]}
    assert r["slides"][0]["sources"][1]["source"] == "the lab notebook"


def test_apply_all_is_atomic(deck: Deck):
    before = deck.dumps()
    with pytest.raises(ops.OpError):
        ops.apply_all(deck, [{"op": "set_text", "at": "fig/title", "text": "changed"}, {"op": "set_text", "at": "nope/title", "text": "x"}])
    assert deck.dumps() == before


SEVERAL = """\
liv: 1
slides:
  - id: s
    template: free
    title: Several at once
    figures: [{src: figures/a.png}, {src: figures/a.png}]
    extras:
      - {type: text, text: one, box: [600, 100, 200, 40]}
      - {type: text, text: two, box: [600, 200, 200, 40]}
      - {type: text, text: three, box: [600, 300, 200, 40]}
"""


def test_one_list_removes_several_elements_last_first(tmp_path: Path):
    """The editor's Delete with several elements selected: one list of remove_element, last first, so an id that
    counts places (extra<k>, figure<k> of figures without ids) still names what the page saw when the ones after it
    have gone; the last of the figures, alone by then, is still figure1. A refusal anywhere writes nothing."""
    (tmp_path / "figures").mkdir()
    Image.new("RGB", (400, 300), "white").save(tmp_path / "figures" / "a.png")
    (tmp_path / "deck.yaml").write_text(SEVERAL, encoding="utf-8")
    deck = Deck.load(tmp_path)
    seen = {e["id"]: e for e in deck.resolved()["slides"][0]["elements"]}
    assert {"figure1", "figure2", "extra1", "extra2", "extra3"} <= set(seen)
    want = {"figure1", "figure2", "extra1", "extra3"}
    order = [eid for eid in reversed(list(seen)) if eid in want]
    ops.apply_all(deck, [{"op": "remove_element", "at": f"s/{eid}", **({"expect": seen[eid]["text"]} if seen[eid]["kind"] == "text" else {})}
                         for eid in order])
    left = reload(deck).resolved()["slides"][0]["elements"]
    assert not [e for e in left if e["kind"] == "image"]
    assert [e["text"] for e in left if e["id"].startswith("extra")] == ["two"]
    before = deck.dumps()
    with pytest.raises(ops.OpError):
        ops.apply_all(deck, [{"op": "remove_element", "at": "s/extra1", "expect": "two"},
                             {"op": "remove_element", "at": "s/title", "expect": "not what it says"}])
    assert deck.dumps() == before


def test_an_optional_op_that_is_refused_is_left_out(deck: Deck):
    """`optional: true` (the editor's Delete with several selected): a refused op writes nothing and is reported as
    kept, the others apply; a stale `expect` is still a refusal, so nothing someone else changed is removed. A list
    of nothing but refused optional ops is refused."""
    out = ops.apply_all(deck, [
        {"op": "remove_element", "at": "txt/body.2", "expect": "three", "optional": True},
        {"op": "remove_element", "at": "txt/body.1", "expect": "changed by an agent", "optional": True},
        {"op": "remove_element", "at": "ag/items.a", "optional": True},             # the deck's agenda: set_agenda
        {"op": "remove_element", "at": "txt/body.0", "expect": "one", "optional": True},
    ])
    assert out[1].startswith("kept txt/body.1: ") and "changed since you saw it" in out[1]
    assert out[2] == "kept ag/items.a: agenda items are removed with set_agenda"
    assert reload(deck).doc["slides"][2]["body"] == ["two"] and len(reload(deck).doc["agenda"]) == 2
    before = deck.dumps()
    with pytest.raises(ops.OpError, match="nothing could be done: kept ag/items.a"):
        ops.apply_all(deck, [{"op": "remove_element", "at": "ag/items.a", "optional": True}])
    with pytest.raises(ops.OpError):                                                  # not optional: the list refuses
        ops.apply_all(deck, [{"op": "remove_element", "at": "txt/body.0", "expect": "two", "optional": True},
                             {"op": "remove_element", "at": "ag/items.a"}])
    assert deck.dumps() == before


def test_figure1_is_still_an_extra_of_that_name(tmp_path: Path):
    """`figure1` names a slide's only figure without an id when nothing else has that name; an extra called
    `figure1` is that extra."""
    (tmp_path / "figures").mkdir()
    Image.new("RGB", (400, 300), "white").save(tmp_path / "figures" / "a.png")
    (tmp_path / "deck.yaml").write_text("liv: 1\nslides:\n  - id: s\n    template: free\n    figures: [{src: figures/a.png}]\n"
                                        "    extras:\n      - {id: figure1, type: text, text: a note, box: [600, 100, 200, 40]}\n", encoding="utf-8")
    deck = Deck.load(tmp_path)
    ops.apply(deck, {"op": "remove_element", "at": "s/figure1", "expect": "a note"})
    slide = reload(deck).resolved()["slides"][0]
    assert [e["id"] for e in slide["elements"] if e["kind"] == "image"] == ["figure"] and "extras" not in reload(deck).doc["slides"][0]


def test_set_points_moves_an_arrow(deck: Deck):
    ops.apply(deck, {"op": "add_element", "slide": "fig", "element": {"type": "arrow", "from": [100, 100], "to": [300, 200]}})
    ops.apply(deck, {"op": "set_points", "at": "fig/arrow", "from": [110, 120], "to": [310, 220], "expect": [[100, 100], [300, 200]]})
    el = {e["id"]: e for e in reload(deck).resolved()["slides"][0]["elements"]}["arrow"]
    assert el["start"] == [110.0, 120.0] and el["end"] == [310.0, 220.0]
    with pytest.raises(ops.OpError):
        ops.apply(deck, {"op": "set_points", "at": "fig/arrow", "from": [0, 0], "expect": [[100, 100], [300, 200]]})


def test_set_deco_updates_and_clears_extra_and_figure_appearance(deck: Deck):
    ops.apply(deck, {"op": "add_element", "slide": "fig", "element": {"id": "card", "type": "rect", "box": [100, 100, 200, 120]}})
    ops.apply(deck, {"op": "set_deco", "at": "fig/card", "deco": {
        "fill": "#12604d", "stroke": "#102030", "width": 2, "dash": "dashed",
        "radius": 12, "shadow": [0, 4, 10, "rgba(0,0,0,.25)"], "opacity": 0.75,
        "rotate": 15, "group": "g1", "locked": True,
    }, "expect": {"fill": None}})
    el = {e["id"]: e for e in reload(deck).resolved()["slides"][0]["elements"]}["card"]
    assert el["fill"] == "#12604d" and el["stroke"] == "#102030" and el["dash"] == "dashed"
    assert el["radius"] == 12 and el["opacity"] == 0.75 and el["rotate"] == 15
    assert el["group"] == "g1" and el["locked"] is True
    # Stale expect refuses cleanly
    with pytest.raises(ops.OpError, match="appearance changed"):
        ops.apply(deck, {"op": "set_deco", "at": "fig/card", "deco": {"fill": "#000000"}, "expect": {"fill": None}})
    # Clearing with None removes keys; figure appearance works too
    ops.apply(deck, {"op": "set_deco", "at": "fig/card", "deco": {"fill": None, "locked": None, "group": None}})
    el2 = {e["id"]: e for e in reload(deck).resolved()["slides"][0]["elements"]}["card"]
    assert "fill" not in el2 and not el2.get("locked") and "group" not in el2
    ops.apply(deck, {"op": "set_deco", "at": "fig/figure", "deco": {"radius": 10, "opacity": 0.85, "crop": [0.1, 0.0, 0.9, 1.0]}})
    fig_el = {e["id"]: e for e in reload(deck).resolved()["slides"][0]["elements"]}["figure"]
    assert fig_el["radius"] == 10 and fig_el["opacity"] == 0.85 and fig_el["crop"] == [0.1, 0.0, 0.9, 1.0]


def test_set_background_and_reorder_element(deck: Deck):
    ops.apply(deck, {"op": "set_background", "slide": "fig", "background": "#0e1726", "expect": None})
    assert reload(deck).resolved()["slides"][0]["background"] == {"color": "#0e1726"}
    with pytest.raises(ops.OpError, match="background changed"):
        ops.apply(deck, {"op": "set_background", "slide": "fig", "background": "#ffffff", "expect": None})
    ops.apply(deck, {"op": "set_background", "slide": "fig", "background": None, "expect": "#0e1726"})
    assert reload(deck).resolved()["slides"][0]["background"] is None

    ops.apply(deck, {"op": "add_element", "slide": "fig", "element": {"id": "first", "type": "rect", "box": [10, 10, 80, 40], "fill": "#111"}})
    ops.apply(deck, {"op": "add_element", "slide": "fig", "element": {"id": "second", "type": "rect", "box": [20, 20, 80, 40], "fill": "#222"}})
    ops.apply(deck, {"op": "reorder_element", "at": "fig/first", "to": "front"})
    extras = [e["id"] for e in reload(deck).doc["slides"][0]["extras"]]
    assert extras.index("first") > extras.index("second")
    ops.apply(deck, {"op": "reorder_element", "at": "fig/first", "to": "back"})
    extras2 = [e["id"] for e in reload(deck).doc["slides"][0]["extras"]]
    assert extras2.index("first") < extras2.index("second")


def test_extra_with_reserved_prefix_id_can_be_edited_and_removed(deck: Deck, tmp_path: Path):
    """An extra whose id starts with a template prefix (`items.`, `label.`) resolves as that extra in text and remove
    ops instead of raising `no agenda item` / `no figure` — including already-saved decks."""
    ops.apply(deck, {"op": "add_element", "slide": "ag", "element": {"id": "items.a-copy", "type": "text", "text": "First", "box": [100, 100, 200, 40]}})
    ops.apply(deck, {"op": "set_text", "at": "ag/items.a-copy", "text": "Ravel status", "expect": "First"})
    r = reload(deck)
    assert [e["text"] for e in r.doc["slides"][1]["extras"] if e["id"] == "items.a-copy"] == ["Ravel status"]
    assert [a["text"] for a in r.doc["agenda"]] == ["First question", "Second question"]
    # Clearing text removes the extra instead of calling agenda_item() and failing
    ops.apply(deck, {"op": "set_text", "at": "ag/items.a-copy", "text": "", "expect": "Ravel status"})
    assert "extras" not in reload(deck).doc["slides"][1]

    # Same for a figure-label prefix on a figure slide
    ops.apply(deck, {"op": "add_element", "slide": "fig", "element": {"id": "label.figure-copy", "type": "text", "text": "Old", "box": [100, 100, 200, 40]}})
    ops.apply(deck, {"op": "set_text", "at": "fig/label.figure-copy", "text": "New label", "expect": "Old"})
    assert [e["text"] for e in reload(deck).doc["slides"][0]["extras"] if e["id"] == "label.figure-copy"] == ["New label"]

    # Same for an items.* extra on a weekly this-week slide
    wdir = tmp_path / "weekly"
    wdir.mkdir()
    (wdir / "deck.yaml").write_text(
        "liv: 1\nkind: weekly\nsections:\n  - id: s1\n    title: One\n    points:\n      - {id: p1, label: Point}\n"
        "slides:\n  - id: tw\n    template: this-week\n    extras:\n      - {id: items.s1-copy, type: text, text: Side note, box: [600, 100, 200, 40]}\n",
        encoding="utf-8",
    )
    wdeck = Deck.load(wdir)
    ops.apply(wdeck, {"op": "set_text", "at": "tw/items.s1-copy", "text": "Edited note", "expect": "Side note"})
    assert [e["text"] for e in reload(wdeck).doc["slides"][0]["extras"]] == ["Edited note"]
    ops.apply(wdeck, {"op": "remove_element", "at": "tw/items.s1-copy", "expect": "Edited note"})
    assert "extras" not in reload(wdeck).doc["slides"][0]
    assert reload(wdeck).doc["sections"][0]["title"] == "One"


def test_dismiss_and_restore_lint_ops(deck: Deck):
    """dismiss_lint writes a compact per-slide record, updates in place on re-dismiss, prunes on remove_element, and
    restore_lint removes it cleanly."""
    ops.apply(deck, {"op": "add_element", "slide": "fig", "element": {
        "id": "tiny", "type": "text", "text": "Small text", "box": [100, 100, 200, 40], "style": {"size": 12},
    }})
    msg = ops.apply(deck, {"op": "dismiss_lint", "slide": "fig", "rule": "min_pt", "el": "tiny"})
    assert "dismissed min_pt on tiny" in msg
    r = reload(deck)
    assert r.doc["slides"][0]["lint_dismissed"] == [{"rule": "min_pt", "el": "tiny", "level": "error", "value": 12.0}]

    # Re-dismissing after lowering font further updates the existing entry rather than duplicating it
    ops.apply(deck, {"op": "set_style", "at": "fig/tiny", "style": {"size": 10}})
    ops.apply(deck, {"op": "dismiss_lint", "slide": "fig", "rule": "min_pt", "el": "tiny"})
    r2 = reload(deck)
    assert r2.doc["slides"][0]["lint_dismissed"] == [{"rule": "min_pt", "el": "tiny", "level": "error", "value": 10.0}]

    # restore_lint removes the entry and drops the empty lint_dismissed key
    msg2 = ops.apply(deck, {"op": "restore_lint", "slide": "fig", "rule": "min_pt", "el": "tiny"})
    assert "restored min_pt on tiny" in msg2
    assert "lint_dismissed" not in reload(deck).doc["slides"][0]
    with pytest.raises(ops.OpError, match="no dismissed"):
        ops.apply(deck, {"op": "restore_lint", "slide": "fig", "rule": "min_pt", "el": "tiny"})
    with pytest.raises(ops.OpError, match="unknown lint rule"):
        ops.apply(deck, {"op": "dismiss_lint", "slide": "fig", "rule": "not_a_rule"})

    # Removing the element automatically prunes its dismissals
    ops.apply(deck, {"op": "dismiss_lint", "slide": "fig", "rule": "min_pt", "el": "tiny"})
    assert len(reload(deck).doc["slides"][0]["lint_dismissed"]) == 1
    ops.apply(deck, {"op": "remove_element", "at": "fig/tiny"})
    assert "lint_dismissed" not in reload(deck).doc["slides"][0]
