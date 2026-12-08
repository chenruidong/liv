"""Loading, checking and resolving decks: templates, boxes, steps, extends, agenda focus."""
from pathlib import Path

import pytest
from PIL import Image

from liv.model import Deck, DeckError


def make(tmp_path: Path, text: str) -> Deck:
    (tmp_path / "figures").mkdir(exist_ok=True)
    Image.new("RGB", (1200, 800), "white").save(tmp_path / "figures" / "a.png", dpi=(150, 150))
    (tmp_path / "deck.yaml").write_text(text, encoding="utf-8")
    return Deck.load(tmp_path)


def test_templates_resolve_with_boxes(tmp_path: Path):
    deck = make(tmp_path, """\
liv: 1
agenda:
  - {id: a, text: First}
  - {id: b, text: Second}
slides:
  - {id: t, template: title, title: Deck, subtitle: sub, byline: me, hero: figures/a.png}
  - id: f
    template: figure
    title: Claim
    figures:
      - {id: one, src: figures/a.png, label: L1}
      - {id: two, src: figures/a.png, label: L2, step: 2}
    takeaway: {text: So what, kind: question, step: 3}
    cite: Someone 2026
  - {id: g, template: agenda, focus: b, asides: [why, how]}
  - {id: x, template: text, title: T, body: [one, {text: two, step: 2}]}
  - {id: y, extends: f, title: Variant, takeaway: null}
""")
    assert deck.findings == []
    r = deck.resolved()
    by = {s["id"]: s for s in r["slides"]}
    assert by["t"]["number"] == 1 and {e["id"] for e in by["t"]["elements"]} == {"title", "subtitle", "hero", "byline"}
    f = {e["id"]: e for e in by["f"]["elements"]}
    assert by["f"]["steps"] == 3
    assert f["one"]["box"][0] == 48 and f["two"]["box"][0] == 48 + (864 - 24) / 2 + 24
    assert f["label.one"]["box"][3] == 30 and f["one"]["box"][1] == 116 + 30
    assert f["takeaway"]["step"] == 3 and f["takeaway"]["style"]["italic"] is True
    assert f["cite"]["style"]["size"] == 16 and f["number"]["text"] == "2"
    g = {e["id"]: e for e in by["g"]["elements"]}
    assert g["items.a"]["dim"] is True and g["items.b"]["dim"] is False
    assert g["asides"]["kind"] == "group" and g["asides.0"]["parent"] == "asides" and g["asides"]["anchor"]
    x = {e["id"]: e for e in by["x"]["elements"]}
    assert x["body"]["kind"] == "group" and x["body.1"]["step"] == 2 and by["x"]["steps"] == 2
    y = {e["id"]: e for e in by["y"]["elements"]}
    assert by["y"]["title"] == "Variant" and "takeaway" not in y and "two" in y
    assert y["one"]["box"][3] == 500 - 116 - 30          # no takeaway: the band grows


TAKEAWAY_DECK = """\
liv: 1
{theme}slides:
  - id: f
    template: figure
    title: Claim
    figure: figures/a.png
    takeaway: {{text: So what, kind: question}}
{styles}    extras:
      - {{id: note, type: text, text: Borrows the look, box: [48, 300, 300, 40], style: takeaway}}
"""


def takeaway_colors(tmp_path: Path, theme: str = "", styles: str = "") -> tuple[str, str, str]:
    """The resolved text colour of the takeaway, of an extra that borrows the takeaway's look, and the theme's bar_ink."""
    deck = make(tmp_path, TAKEAWAY_DECK.format(theme=theme, styles=styles))
    assert deck.findings == []
    r = deck.resolved()
    els = {e["id"]: e for e in r["slides"][0]["elements"]}
    return els["takeaway"]["style"]["color"], els["note"]["style"]["color"], r["theme"]["colors"]["bar_ink"]


def test_takeaway_default_has_transparent_bar_and_ink_text(tmp_path: Path):
    """By default the takeaway has no grey bar background (`bar: transparent`), so its text colour (`bar_ink`) follows
    `ink` (#111111 on white paper) just like an element that borrows the takeaway's typography."""
    deck = make(tmp_path, TAKEAWAY_DECK.format(theme="", styles=""))
    assert deck.findings == []
    r = deck.resolved()
    els = {e["id"]: e for e in r["slides"][0]["elements"]}
    assert r["theme"]["colors"]["bar"] == "transparent"
    assert els["takeaway"]["style"]["color"] == r["theme"]["colors"]["bar_ink"] == "#111111"
    assert els["note"]["style"]["color"] == "#111111"


def test_takeaway_colour_follows_a_theme_and_an_explicit_colour_wins(tmp_path: Path):
    deck = lambda name: tmp_path / name                                                       # noqa: E731
    for name in ("bar", "dark", "role", "named", "slide", "file", "box", "question"):
        deck(name).mkdir()
    # a theme that changes the bar and its ink: the takeaway follows it
    assert takeaway_colors(deck("bar"), "theme: {colors: {bar: '#dddddd', bar_ink: '#222222'}}\n")[0] == "#222222"
    # a dark theme without explicit bar_ink keeps transparent bar and follows ink
    assert takeaway_colors(deck("dark"), "theme: {colors: {paper: '#111111', ink: '#eeeeee'}}\n")[0] == "#eeeeee"
    # an explicit colour of the role, as a hex value or a colour name (`ink`, `accent`), is the user's call
    assert takeaway_colors(deck("role"), "theme: {roles: {takeaway: {color: '#123456'}}}\n")[0] == "#123456"
    assert takeaway_colors(deck("named"), "theme: {roles: {takeaway: {color: ink}}}\n")[0] == "#111111"
    # a slide's own style for the element wins over the theme too
    styles = "    styles: {takeaway: {color: accent}}\n"
    assert takeaway_colors(deck("slide"), "theme: {roles: {takeaway: {color: ink}}}\n", styles)[0] == "#b42318"
    # theme.yaml next to the deck is the same path as an inline theme
    (deck("file") / "theme.yaml").write_text("roles: {takeaway: {size: 28}}\ncolors: {bar_ink: '#fafafa'}\n")
    take, _, bar_ink = takeaway_colors(deck("file"), "theme: theme.yaml\n")
    assert take == bar_ink == "#fafafa"
    # fill and stroke in takeaway style resolve theme colour names
    d_box = make(deck("box"), TAKEAWAY_DECK.format(theme="theme: {roles: {takeaway: {fill: accent, stroke: ink}}}\n", styles=""))
    st_box = {e["id"]: e for e in d_box.resolved()["slides"][0]["elements"]}["takeaway"]["style"]
    assert st_box["fill"] == "#b42318" and st_box["stroke"] == "#111111"
    # explicit italic: false on slide or theme overrides kind: question's default italic
    d_q = make(deck("question"), TAKEAWAY_DECK.format(theme="", styles="    styles: {takeaway: {italic: false}}\n"))
    assert {e["id"]: e for e in d_q.resolved()["slides"][0]["elements"]}["takeaway"]["style"]["italic"] is False


def test_weekly_theme_keeps_the_takeaway_transparent_with_weekly_ink(tmp_path: Path):
    """A weekly deck has no takeaway bar of its own, and a hand-written figure slide gets a transparent takeaway bar
    with the weekly ink (#000000)."""
    from liv import theme as theme_mod
    th = theme_mod.load_theme(tmp_path, None, "weekly")
    assert th["colors"]["bar"] == "transparent"
    assert theme_mod.role_style(th, "takeaway")["color"] == th["colors"]["bar_ink"] == "#000000"
    assert theme_mod.role_style(th, "body")["color"] == th["colors"]["ink"] == "#000000"


def test_check_reports_problems_with_lines(tmp_path: Path):
    deck = make(tmp_path, """\
liv: 1
slides:
  - id: a
    template: figure
    figure: figures/missing.png
  - id: a
    template: nope
    boxes: {title: [1, 2]}
  - id: b
    focus: zzz
    extras:
      - {type: text, text: no id}
      - {id: arr, type: arrow}
""")
    messages = [f.message for f in deck.findings]
    assert any("missing figure file" in m for m in messages)
    assert any("duplicate slide id" in m for m in messages)
    assert any("unknown template" in m for m in messages)
    assert any("boxes.title" in m for m in messages)
    assert any("not an agenda id" in m for m in messages)
    assert any("needs an `id`" in m for m in messages)
    assert any("needs `from` and `to`" in m for m in messages)
    assert all(f.line is not None for f in deck.findings if "duplicate" in f.message)


def test_yaml_error_names_the_line(tmp_path: Path):
    with pytest.raises(DeckError) as info:
        make(tmp_path, "liv: 1\nslides:\n  - {id: a, title: has: colon}\n")
    assert "line 3" in str(info.value)


def test_save_round_trips(tmp_path: Path):
    deck = make(tmp_path, "liv: 1\n# comment\nslides:\n  - id: a\n    template: text\n    body: [x]\n")
    text = deck.save()
    assert text.startswith("liv: 1\n# comment\n")
    assert Deck.load(tmp_path).plain() == deck.plain()
