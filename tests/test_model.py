"""Loading, checking and resolving decks: templates, boxes, steps, extends, agenda focus."""
from pathlib import Path

import pytest
from PIL import Image

from livedeck.model import Deck, DeckError


def make(tmp_path: Path, text: str) -> Deck:
    (tmp_path / "figures").mkdir(exist_ok=True)
    Image.new("RGB", (1200, 800), "white").save(tmp_path / "figures" / "a.png", dpi=(150, 150))
    (tmp_path / "deck.yaml").write_text(text, encoding="utf-8")
    return Deck.load(tmp_path)


def test_templates_resolve_with_boxes(tmp_path: Path):
    deck = make(tmp_path, """\
livedeck: 1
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


def test_check_reports_problems_with_lines(tmp_path: Path):
    deck = make(tmp_path, """\
livedeck: 1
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
        make(tmp_path, "livedeck: 1\nslides:\n  - {id: a, title: has: colon}\n")
    assert "line 3" in str(info.value)


def test_save_round_trips(tmp_path: Path):
    deck = make(tmp_path, "livedeck: 1\n# comment\nslides:\n  - id: a\n    template: text\n    body: [x]\n")
    text = deck.save()
    assert text.startswith("livedeck: 1\n# comment\n")
    assert Deck.load(tmp_path).plain() == deck.plain()
