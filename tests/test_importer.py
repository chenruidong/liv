"""The slides.py importer: the three old kinds map to the new templates, panel crops come from white-gutter detection,
figures are copied by basename, and the written deck reloads cleanly and round-trips."""
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from livedeck import importer
from livedeck.model import Deck

W, H = 400, 200
GUTTER = (170, 230)                      # the true white gutter between the two panels: cut at 200 -> 0.5

SLIDES_PY = """
SLIDES = [
    dict(
        id='title', kind='title',
        title='A small deck',
        subtitle='Two panels and a text page',
        footer='Ruidong Chen · MIT',
    ),
    dict(
        id='panels', kind='figure',
        title='The right panel of a two-panel figure',
        figure=[dict(path='figures/two_panel.png', crop='cols 2/2'),
                dict(path='figures/two_panel.png', crop=(0.0, 0.0, 0.5, 1.0))],
        layout='side',
        heading='How to read it',
        bullets=['Left: one block.', 'Right:  another block.'],
        source='tests  ·  generated two_panel.png',
    ),
    dict(
        id='nogap', kind='figure',
        title='No gutter here',
        figure=dict(path='figures/solid.png', crop='rows 1/2'),
    ),
    dict(
        id='closing', kind='text',
        title='What it says',
        panels=[('What we can say', ['One.', 'Two.']), ('Next', ['Three.'])],
        style=dict(panel_body=12),
        source='tests',
    ),
]
"""


def two_panel_image() -> Image.Image:
    """Two black blocks with a white gutter between them, plus a narrow mark near the left edge whose wide gap must be
    rejected (it would leave a panel of only 11.5 % of the width)."""
    image = Image.new("RGB", (W, H), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle([5, 20, 12, 180], fill="black")             # edge mark; the gap 12..80 is wider than the gutter
    draw.rectangle([80, 20, GUTTER[0], 180], fill="black")     # left panel
    draw.rectangle([GUTTER[1], 20, 380, 180], fill="black")    # right panel
    return image


def test_gutter_detection_finds_the_split():
    crop = importer.panel_crop(two_panel_image(), "cols", 1, 2)
    assert crop is not None
    assert crop[0] == 0.0 and crop[1] == 0.0 and crop[3] == 1.0
    assert abs(crop[2] - 0.5) < 0.05                           # not the wide edge gap at 0.115
    right = importer.panel_crop(two_panel_image(), "cols", 2, 2)
    assert right is not None and abs(right[0] - 0.5) < 0.05 and right[2] == 1.0


def test_gutter_detection_works_on_rows_and_fails_without_a_gutter():
    rows = two_panel_image().transpose(Image.Transpose.TRANSPOSE)
    crop = importer.panel_crop(rows, "rows", 1, 2)
    assert crop is not None and abs(crop[3] - 0.5) < 0.05 and crop[2] == 1.0
    solid = Image.new("RGB", (W, H), "black")
    assert importer.panel_crop(solid, "cols", 1, 2) is None
    assert importer.equal_crop("rows", 1, 2) == [0.0, 0.0, 1.0, 0.5]


def test_gutters_and_cuts_on_a_coverage_profile():
    """The widest inner gap wins unless it would leave a panel under 12 % of the length; edge runs never count."""
    cover = [0.0] * 10 + [0.5] * 20 + [0.0] * 6 + [0.5] * 48 + [0.0] * 12 + [0.5] * 4
    runs = importer.gutters(cover)
    assert runs == [(84, 96), (30, 36)]                       # widest first; the leading run (0..10) is not inner
    assert importer.choose_cuts(runs, len(cover), 2) == [33]   # a cut at 90 would leave a 10 % panel on the right
    assert importer.choose_cuts(runs, len(cover), 3) is None   # only one admissible gutter
    assert importer.choose_cuts(runs, len(cover), 1) == []
    assert importer.coverage(Image.new("L", (4, 2), 255), "rows") == [1.0, 1.0]
    assert importer.coverage(Image.new("L", (4, 2), 0), "cols") == [0.0] * 4


def test_parse_panel_spec():
    assert importer.parse_panel_spec("cols 2/3") == ("cols", 2, 3)
    assert importer.parse_panel_spec(" rows 1 / 2 ") == ("rows", 1, 2)
    with pytest.raises(importer.ImportFailed):
        importer.parse_panel_spec("cols 3/2")
    with pytest.raises(importer.ImportFailed):
        importer.parse_panel_spec("panel 1")


@pytest.fixture
def old_deck(tmp_path: Path) -> tuple[Path, Path]:
    figures = tmp_path / "old" / "figures"
    figures.mkdir(parents=True)
    two_panel_image().save(figures / "two_panel.png")
    Image.new("RGB", (120, 80), "black").save(figures / "solid.png")
    slides_py = tmp_path / "old" / "slides.py"
    slides_py.write_text(SLIDES_PY, encoding="utf-8")
    return slides_py, figures


def test_import_maps_the_three_kinds(old_deck: tuple[Path, Path], tmp_path: Path):
    slides_py, figures = old_deck
    out = tmp_path / "deck"
    path = importer.import_slides_py(slides_py, out, figures_dir=figures)
    assert path == out / "deck.yaml"
    deck = Deck.load(out)
    assert deck.findings == []
    plain = deck.plain()
    assert plain["livedeck"] == 1
    assert plain["meta"]["title"] == "A small deck"
    assert plain["meta"]["imported_from"] == str(slides_py.resolve())
    assert isinstance(plain["meta"]["imported"], str) and len(plain["meta"]["imported"]) == 10
    slides = {s["id"]: s for s in plain["slides"]}
    assert [s["id"] for s in plain["slides"]] == ["title", "panels", "nogap", "closing"]
    assert [s["template"] for s in plain["slides"]] == ["title", "figure", "figure", "appendix"]

    title = slides["title"]
    assert title["title"] == "A small deck"
    assert title["subtitle"] == "Two panels and a text page"
    assert title["byline"] == "Ruidong Chen · MIT"
    assert "notes" not in title

    panels = slides["panels"]
    assert panels["title"] == "The right panel of a two-panel figure"
    figs = panels["figures"]
    assert [f["id"] for f in figs] == ["two_panel", "two_panel-2"]
    assert all(f["src"] == "figures/two_panel.png" for f in figs)
    assert figs[0]["source"] == "tests · generated two_panel.png" and "source" not in figs[1]
    crop = figs[0]["crop"]
    assert abs(crop[0] - 0.5) < 0.05 and crop[1:] == [0.0, 1.0, 1.0]
    assert figs[1]["crop"] == [0.0, 0.0, 0.5, 1.0]
    assert panels["notes"] == "**How to read it**\n- Left: one block.\n- Right: another block.\n"
    assert "layout" not in panels

    nogap = slides["nogap"]
    assert nogap["figures"][0]["crop"] == [0.0, 0.0, 1.0, 0.5]
    assert "equal 1/2 split" in nogap["notes"] and "solid.png" in nogap["notes"]
    assert "takeaway" not in nogap and "takeaway" not in panels      # never invented

    closing = slides["closing"]
    assert closing["body"] == ["One.", "Two.", "Three."]
    assert closing["notes"] == "- What we can say\n- Next\n\nSource: tests\n"
    assert "style" not in closing and "panels" not in closing

    # figures copied by basename, and the file round-trips through ruamel unchanged
    assert (out / "figures" / "two_panel.png").read_bytes() == (figures / "two_panel.png").read_bytes()
    assert (out / "figures" / "solid.png").exists()
    text = path.read_text(encoding="utf-8")
    assert deck.dumps() == text
    assert "crop: [0.0, 0.0, 0.5, 1.0]" in text                     # one-line flow list
    resolved = deck.resolved()
    assert [s["template"] for s in resolved["slides"]] == ["title", "figure", "figure", "appendix"]
    assert [e["crop"] for e in resolved["slides"][1]["elements"] if e["kind"] == "image"][1] == [0.0, 0.0, 0.5, 1.0]


def test_import_without_copying_keeps_the_reference(old_deck: tuple[Path, Path], tmp_path: Path):
    slides_py, figures = old_deck
    out = tmp_path / "deck"
    with pytest.raises(importer.ImportFailed, match="missing figure file figures/two_panel.png") as failed:
        importer.import_slides_py(slides_py, out, figures_dir=figures, copy_figures=False)
    assert "kept for inspection: remove it, or name a new folder, before importing again" in str(failed.value)
    plain = Deck.load(out).plain()                                  # the file is still written, for inspection
    assert plain["slides"][1]["figures"][0]["src"] == "figures/two_panel.png"
    assert not (out / "figures").exists()
    with pytest.raises(importer.ImportFailed, match="holds a deck already"):    # and it is a deck: not imported over
        importer.import_slides_py(slides_py, out, figures_dir=figures)
    assert not (out / "figures").exists()
    (out / "deck.yaml").unlink()
    importer.import_slides_py(slides_py, out, figures_dir=figures)
    assert Deck.load(out).findings == []


def test_import_resolves_figures_next_to_the_slides_py(old_deck: tuple[Path, Path], tmp_path: Path):
    slides_py, _ = old_deck
    out = tmp_path / "deck"
    importer.import_slides_py(slides_py, out)                       # no figures_dir: old paths relative to slides.py
    assert (out / "figures" / "two_panel.png").exists()
    assert Deck.load(out).findings == []


def test_import_refuses_a_folder_that_holds_a_deck(old_deck: tuple[Path, Path], tmp_path: Path, capsys):
    """A slides.py is never imported over a deck.yaml (the deck may have been edited since, or be another deck): it
    is refused as the .pptx import refuses, before anything in the slides.py runs and before a figure is copied."""
    from livedeck import cli, ops
    slides_py, figures = old_deck
    out = tmp_path / "deck"
    importer.import_slides_py(slides_py, out, figures_dir=figures)
    ops.commit(Deck.load(out), [{"op": "set_text", "at": "title/title", "text": "Edited in the editor", "expect": "A small deck"},
                                {"op": "add_slide", "slide": {"id": "mine", "template": "text", "title": "A slide of my own"}}])
    edited = (out / "deck.yaml").read_text(encoding="utf-8")
    redrawn = out / "figures" / "solid.png"
    Image.new("RGB", (120, 80), "red").save(redrawn)                # a figure redrawn in the deck since the import
    picture = redrawn.read_bytes()
    marker = tmp_path / "ran"
    slides_py.write_text(f"open({str(marker)!r}, 'w').close()\n" + SLIDES_PY, encoding="utf-8")

    with pytest.raises(importer.ImportFailed, match="holds a deck already; import into a new folder"):
        importer.import_slides_py(slides_py, out, figures_dir=figures)
    with pytest.raises(importer.ImportFailed, match="holds a deck already"):
        importer.import_file(slides_py, out, figures)
    with pytest.raises(SystemExit, match="livedeck import: .* holds a deck already"):
        cli.main(["import", str(slides_py), "-o", str(out), "--figures", str(figures)])
    assert (out / "deck.yaml").read_text(encoding="utf-8") == edited        # byte for byte what the user had
    assert [s["id"] for s in Deck.load(out).plain()["slides"]] == ["title", "panels", "nogap", "closing", "mine"]
    assert redrawn.read_bytes() == picture                                  # no figure was copied over the deck's
    assert not marker.exists()                                              # and the slides.py did not run

    # another deck altogether (not one this import made) is refused the same way; a new folder still works
    other = tmp_path / "other"
    other.mkdir()
    (other / "deck.yaml").write_text("livedeck: 1\nslides:\n  - {id: only, template: text, title: Another deck}\n", encoding="utf-8")
    with pytest.raises(importer.ImportFailed, match="holds a deck already"):
        importer.import_slides_py(slides_py, other, figures_dir=figures)
    assert Deck.load(other).plain()["slides"][0]["title"] == "Another deck" and not (other / "figures").exists()
    assert not marker.exists()
    importer.import_slides_py(slides_py, tmp_path / "fresh", figures_dir=figures)
    assert marker.exists() and Deck.load(tmp_path / "fresh").findings == []


def test_long_footer_goes_to_notes_and_ids_are_made_unique(tmp_path: Path):
    slides_py = tmp_path / "slides.py"
    footer = "analysis_imitation · assembled session NWBs · every figure names its source; " * 2
    slides_py.write_text(
        f"SLIDES = [dict(id='title', kind='title', title='T', footer={footer!r}),\n"
        "          dict(id='title', kind='text', title='Again', panels=[('H', ['p'])]),\n"
        "          dict(kind='text', title='No id', panels=[])]\n", encoding="utf-8")
    importer.import_slides_py(slides_py, tmp_path / "deck")
    plain = Deck.load(tmp_path / "deck").plain()
    assert [s["id"] for s in plain["slides"]] == ["title", "title-2", "slide3"]
    assert "byline" not in plain["slides"][0]
    assert plain["slides"][0]["notes"].startswith("analysis_imitation · assembled")


def test_figure_entries_need_a_path_and_a_grid_is_noted(tmp_path: Path):
    (tmp_path / "f.png").write_bytes(b"")
    with pytest.raises(importer.ImportFailed, match="slide s: figure 1 has no path"):
        importer.build_deck([dict(id="s", kind="figure", figure=dict(crop="cols 1/2"))], _ctx(tmp_path))
    with pytest.raises(importer.ImportFailed, match="slide s: figure 2 has no path"):
        importer.build_deck([dict(id="s", kind="figure", figure=["f.png", ""])], _ctx(tmp_path))
    doc = importer.build_deck([dict(id="g", kind="figure", title="T", figure=["f.png", "f.png"], grid=(2, 1))], _ctx(tmp_path))
    assert "2 x 1 grid" in doc["slides"][0]["notes"]
    assert [f["id"] for f in doc["slides"][0]["figures"]] == ["f", "f-2"]


def _ctx(tmp_path: Path) -> importer._Context:
    return importer._Context(slides_py=tmp_path / "slides.py", out_dir=tmp_path / "deck", figures_dir=None, copy_figures=False)


def test_slug():
    assert importer.slug("intention_unit0410_acc_09-15") == "intention_unit0410_acc_09-15"
    assert importer.slug("a b/c") == "a-b-c"
    assert importer.slug("---") == "figure"
