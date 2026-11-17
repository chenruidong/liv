"""One lookup for every command that takes a slide or a figure (figs.resolve): a page, a slide id, ``slide/element``, a
figure's id on its slide or in the cache.  A reference that names several is refused with the candidates, each with a
reference that names only it; names are matched exactly; the references that worked before still do."""
import json
import re
import sys
from pathlib import Path

import pytest
from PIL import Image

from livedeck import cache, cli, figs
from livedeck.model import Deck
from livedeck.server import Session

# draw.py of a built cache: a flat image in the colour of its `color` setting
DRAW = '''import argparse, json
from pathlib import Path
from PIL import Image
HERE = Path(__file__).resolve().parent
p = argparse.ArgumentParser(); p.add_argument("out"); p.add_argument("--set", default="{}"); p.add_argument("--box", nargs=2, type=float)
a = p.parse_args()
values = {k: v.get("value", v.get("default")) for k, v in json.loads((HERE / "settings.json").read_text()).items()}
values.update(json.loads(a.set))
Image.new("RGB", (120, 80), values["color"]).save(a.out)
'''

DECK = """\
livedeck: 1
slides:
  - {id: title, template: title, title: A talk}
  - id: demo-auc                      # page 2: `new --from` names a slide after its file, and `add` a cache
    template: figure
    title: The slide of the file
    figure: figures/plain.png
  - id: learning                      # page 3: the figure is `curve` on the slide and `learning-curve` in the cache
    template: figure
    title: Learning after a rule change
    figures:
      - {id: curve, src: figures/learning-curve/figure.png}
  - id: two                           # page 4: element `selectivity` is not the cache `selectivity-windows`
    template: figure
    title: Two figures
    figures:
      - {id: selectivity, src: figures/ordinal-tuning-summary/figure.png}
      - {id: windows, src: figures/selectivity-windows/figure.png}
  - id: backup                        # hidden, so no page: the cache `demo-auc`, and the first cache of page 4 again
    template: figure
    hidden: true
    title: Backup
    figures:
      - {id: figure, src: figures/demo-auc/figure.png}
      - {id: refresher, src: figures/ordinal-tuning-summary/figure.png}
  - {id: words, template: text, title: Only words, body: [x]}
"""

CACHES = ("learning-curve", "ordinal-tuning-summary", "selectivity-windows", "demo-auc", "orphan")


@pytest.fixture
def deck_dir(tmp_path: Path) -> Path:
    """A deck with one plain figure and five cached ones (built: `fig` redraws them), one of them on no slide."""
    deck = tmp_path / "deck"
    (deck / "figures").mkdir(parents=True)
    (deck / "deck.yaml").write_text(DECK, encoding="utf-8")
    Image.new("RGB", (120, 80), "white").save(deck / "figures" / "plain.png")
    for fid in CACHES:
        source = tmp_path / f"{fid}.png"
        Image.new("RGB", (120, 80), "white").save(source)
        [r] = cache.add(deck, [source], leads=False)
        assert r["id"] == fid
        folder = deck / r["dir"]
        (folder / "draw.py").write_text(DRAW)
        cache.write_settings(folder, {**cache.read_settings(folder), "color": {"value": "white", "default": "white"}})
        cache.update_card(folder, python=sys.executable, code={"entry": {"file": "plots.py", "function": "plot", "line": 1}})
    return deck


def ref(deck_dir: Path, key: str, figure: str | None = None, want: str = "figure") -> str:
    """What a reference resolves to, as ``slide/element`` (a figure), the slide id, or the cache id."""
    r = figs.resolve(Deck.load(deck_dir).resolved(), key, figure, want=want, deck_dir=deck_dir)
    if want == "cache":
        return r.folder.name
    return r.slide["id"] if want == "slide" else f"{r.slide['id']}/{r.el['id']}"


def candidates(error) -> list[str]:
    """The first word of each candidate line of a refusal: the reference to give instead."""
    return [line.split()[0] for line in str(error.value).splitlines()[1:]]


def run(capsys, *argv) -> str:
    cli.main(list(argv))
    return capsys.readouterr().out


# ------------------------------------------------------------------------------------ the recorded refusal ---
def test_a_figure_answers_to_its_cache_id(deck_dir: Path, capsys):
    """`cache list` showed only `learning-curve`; `fig . 3 --figure learning-curve` and `fig . learning-curve` were
    refused, because the figure is `curve` on its slide."""
    assert ref(deck_dir, "3", "learning-curve") == "learning/curve"
    assert ref(deck_dir, "learning-curve") == "learning/curve"
    assert ref(deck_dir, "learning-curve", want="slide") == "learning"
    out = run(capsys, "fig", str(deck_dir), "3", "--figure", "learning-curve", "--set", "color=red")
    assert out.startswith("p3 learning / curve  figures/learning-curve/figure.png")
    assert cache.read_settings(deck_dir / "figures" / "learning-curve")["color"]["value"] == "red"
    assert "restored" in run(capsys, "fig", str(deck_dir), "learning-curve", "--undo")
    assert run(capsys, "show", str(deck_dir), "learning-curve", "--no-provider").startswith("learning  (figure, page 3")
    run(capsys, "callout", str(deck_dir), "learning-curve", "--frac", "0", "0", "0.5", "0.5")
    assert "curve-callout" in (deck_dir / "deck.yaml").read_text()


def test_cache_list_names_the_slide_and_element_of_each_cache(deck_dir: Path, capsys):
    rows = {r["id"]: r for r in cache.listing(deck_dir)}
    assert rows["learning-curve"]["used"] == [{"page": 3, "slide": "learning", "element": "curve", "at": "learning/curve"}]
    assert [u["at"] for u in rows["ordinal-tuning-summary"]["used"]] == ["two/selectivity", "backup/refresher"]
    assert rows["orphan"]["used"] == [] and rows["learning-curve"]["slides"] == ["p3 learning"]
    lines = run(capsys, "cache", "list", str(deck_dir)).splitlines()
    assert lines[0].split() == ["cache", "id", "check", "page", "slide/element", "code"]
    line = next(x for x in lines if x.startswith("learning-curve"))
    assert "p3 learning/curve" in line and "plots.py:1" in line
    assert "p4 two/selectivity, p- backup/refresher" in next(x for x in lines if x.startswith("ordinal-tuning-summary"))
    assert "(on no slide)" in next(x for x in lines if x.startswith("orphan"))
    for u in (u for r in rows.values() for u in r["used"]):                 # what the list prints, every command takes
        assert ref(deck_dir, u["at"]) == u["at"]


# ------------------------------------------------------------------------------------- every kind of name ---
@pytest.mark.parametrize("key, figure, expected", [
    ("3", None, "learning/curve"), ("p3", None, "learning/curve"), ("learning", None, "learning/curve"),      # as before
    ("curve", None, "learning/curve"), ("figures/plain.png", None, "demo-auc/figure"), ("plain.png", None, "demo-auc/figure"),
    ("plain", None, "demo-auc/figure"), ("2", None, "demo-auc/figure"), ("4", "windows", "two/windows"),
    ("learning/curve", None, "learning/curve"), ("3/curve", None, "learning/curve"), ("p3/curve", None, "learning/curve"),
    ("learning/learning-curve", None, "learning/curve"), ("figures/learning-curve", None, "learning/curve"),
    ("figures/learning-curve/", None, "learning/curve"), ("figures/learning-curve/figure.png", None, "learning/curve"),
    ("figures/learning-curve/data", None, "learning/curve"), ("selectivity-windows", None, "two/windows"),
    ("two", "selectivity-windows", "two/windows"), ("two", "two/windows", "two/windows"), ("backup", "demo-auc", "backup/figure"),
])
def test_references_to_a_figure(deck_dir: Path, key, figure, expected):
    assert ref(deck_dir, key, figure) == expected


def test_a_name_is_matched_exactly_never_by_similarity(deck_dir: Path):
    """Element `selectivity` is drawn from the cache `ordinal-tuning-summary`; `figures/selectivity-windows/` belongs to
    the other figure of the slide."""
    assert ref(deck_dir, "selectivity") == "two/selectivity"
    assert ref(deck_dir, "4", "selectivity") == "two/selectivity"
    assert ref(deck_dir, "selectivity", want="cache") == "ordinal-tuning-summary"
    assert ref(deck_dir, "4", "ordinal-tuning-summary") == "two/selectivity"
    for near in ("select", "selectivity-window", "Selectivity", "tuning", "curv", "learning_curve"):
        with pytest.raises(figs.FigError, match="no slide, page or figure"):
            ref(deck_dir, near)
        with pytest.raises(figs.FigError, match=r"has no figure .*; its figures: selectivity \(cache ordinal-tuning-summary\), "
                                                r"windows \(cache selectivity-windows\)"):
            ref(deck_dir, "4", near)


def test_references_to_a_slide(deck_dir: Path, capsys):
    for key, expected in (("3", "learning"), ("p3", "learning"), ("learning", "learning"), ("curve", "learning"),
                          ("learning/curve", "learning"), ("learning/title", "learning"), ("3/title", "learning"),
                          ("words", "words"), ("5", "words"), ("two", "two"), ("windows", "two"), ("backup", "backup"),
                          ("refresher", "backup"), ("figures/plain.png", "demo-auc")):
        assert ref(deck_dir, key, want="slide") == expected
    assert run(capsys, "show", str(deck_dir), "learning/title", "--no-provider").startswith("learning  (figure, page 3")
    assert "redraw    livedeck fig" in run(capsys, "show", str(deck_dir), "3")
    assert f"livedeck fig {deck_dir} 4 --figure windows --set" in run(capsys, "show", str(deck_dir), "two")


# ------------------------------------------------------------------------------------------ ambiguity ---
def test_a_name_on_several_slides_is_refused_with_the_candidates(deck_dir: Path):
    """`figure` is an element id on two slides and the stem of every cached figure; `figure.png` is the file name of
    every cached figure.  The first match used to be taken."""
    for key in ("figure", "figure.png"):
        with pytest.raises(figs.FigError, match=f"'{key}' names . figures; give one of") as error:
            ref(deck_dir, key)
        listed = candidates(error)
        assert {"learning/curve", "two/selectivity", "two/windows", "backup/figure", "backup/refresher"} <= set(listed)
        assert [ref(deck_dir, address) for address in listed] == listed          # each names exactly that figure
        with pytest.raises(figs.FigError, match=f"'{key}' names . slides; give one of") as error:
            ref(deck_dir, key, want="slide")
        slides = candidates(error)
        assert len({ref(deck_dir, address, want="slide") for address in slides}) == len(slides) >= 3
    with pytest.raises(figs.FigError, match="'figure.png' names 2 figures of slide two; give one of") as error:
        ref(deck_dir, "4", "figure.png")
    assert candidates(error) == ["two/selectivity", "two/windows"]


def test_a_slide_id_does_not_win_over_a_cache_of_the_same_name(deck_dir: Path, capsys):
    """Slide `demo-auc` shows figures/plain.png; the cache `demo-auc` is on another slide."""
    with pytest.raises(figs.FigError, match="'demo-auc' names 2 slides") as error:
        ref(deck_dir, "demo-auc", want="slide")
    assert candidates(error) == ["p2", "backup"]
    assert "(the slide itself)" in str(error.value) and "(its figure backup/figure)" in str(error.value)
    assert [ref(deck_dir, address, want="slide") for address in candidates(error)] == ["demo-auc", "backup"]
    with pytest.raises(figs.FigError, match="'demo-auc' names 2 figures") as error:
        ref(deck_dir, "demo-auc")
    assert candidates(error) == ["demo-auc/figure", "backup/figure"]
    assert "(cache demo-auc)" in str(error.value).splitlines()[2] and "(cache" not in str(error.value).splitlines()[1]
    assert ref(deck_dir, "demo-auc", want="cache") == "demo-auc"               # only one of them is a cached figure
    with pytest.raises(SystemExit, match="names 2 slides; give one of\n  p2 "):
        cli.main(["show", str(deck_dir), "demo-auc"])
    with pytest.raises(SystemExit, match="names 2 figures; give one of\n  demo-auc/figure "):
        cli.main(["fig", str(deck_dir), "demo-auc", "--dry"])
    assert run(capsys, "show", str(deck_dir), "p2", "--no-provider").startswith("demo-auc  (figure, page 2")
    # a caller that holds the slide id (the editor) still gets that slide, and a figure by its id on it
    resolved = Deck.load(deck_dir).resolved()
    assert figs.find_slide(resolved, "demo-auc")["id"] == "demo-auc"
    backup = figs.find_slide(resolved, "backup")
    assert figs.pick_figure(backup, "backup", "figure")["src"] == "figures/demo-auc/figure.png"
    assert Session(deck_dir).figure_info({"slide": "backup", "figure": "figure"})["src"] == "figures/demo-auc/figure.png"


def test_a_slide_with_two_figures_asks_which(deck_dir: Path):
    with pytest.raises(figs.FigError, match="slide two has 2 figures; add --figure ID, or give one of") as error:
        ref(deck_dir, "4")
    assert candidates(error) == ["two/selectivity", "two/windows"]
    with pytest.raises(figs.FigError, match="slide words .page 5. has no figure"):
        ref(deck_dir, "words")
    with pytest.raises(figs.FigError, match="learning/title is not a figure .it is the slide's title.; the figures of learning: "
                                            "curve .cache learning-curve."):
        ref(deck_dir, "learning/title")


def test_a_cache_on_two_slides_is_one_cache_and_two_figures(deck_dir: Path):
    assert ref(deck_dir, "ordinal-tuning-summary", want="cache") == "ordinal-tuning-summary"
    with pytest.raises(figs.FigError, match="'ordinal-tuning-summary' names 2 figures") as error:
        ref(deck_dir, "ordinal-tuning-summary")
    assert candidates(error) == ["two/selectivity", "backup/refresher"]
    with pytest.raises(figs.FigError, match="'backup' names 2 cached figures; give one of") as error:
        ref(deck_dir, "backup", want="cache")
    assert candidates(error) == ["figures/demo-auc", "figures/ordinal-tuning-summary"]
    assert "shown by two/selectivity (page 4), backup/refresher (page -)" in str(error.value)
    assert [ref(deck_dir, address, want="cache") for address in candidates(error)] == ["demo-auc", "ordinal-tuning-summary"]


def test_a_slide_id_that_is_another_slides_page_number(tmp_path: Path):
    (tmp_path / "deck.yaml").write_text("livedeck: 1\nslides:\n  - {id: '3', template: text, title: A, body: [x]}\n"
                                        "  - {id: b, template: text, title: B, body: [x]}\n"
                                        "  - {id: c, template: text, title: C, body: [x]}\n")
    resolved = Deck.load(tmp_path).resolved()
    with pytest.raises(figs.FigError, match="'3' names 2 slides") as error:
        figs.resolve(resolved, "3")
    assert candidates(error) == ["p1", "p3"]
    assert figs.resolve(resolved, "p3").slide["id"] == "c" and figs.resolve(resolved, "p1").slide["id"] == "3"
    assert figs.resolve(resolved, "3/title").slide["id"] == "3"             # an address is the slide id first
    assert figs.find_slide(resolved, "3")["id"] == "3"                      # and so is an id the editor holds


# --------------------------------------------------------------------------------------- cache and py ---
def test_cache_and_py_take_the_same_references(deck_dir: Path, capsys):
    for key in ("learning-curve", "curve", "3", "learning", "learning/curve", "figures/learning-curve",
                "figures/learning-curve/data/table.csv", str(deck_dir / "figures" / "learning-curve" / "draw.py")):
        assert cache.resolve(deck_dir, key) == deck_dir / "figures" / "learning-curve"
    assert cache.resolve(deck_dir, "4", "selectivity").name == "ordinal-tuning-summary"
    assert cache.resolve(deck_dir, "orphan").name == "orphan"                  # on no slide: still a cache
    with pytest.raises(cache.CacheError, match="figures/plain.png .slide demo-auc. is not in the figure cache"):
        cache.resolve(deck_dir, "2")
    with pytest.raises(cache.CacheError, match="no slide, page or figure 'nope' .*; cached figures: demo-auc, learning-curve"):
        cache.resolve(deck_dir, "nope")
    with pytest.raises(SystemExit) as done:
        cli.main(["cache", "check", str(deck_dir), "learning/curve"])
    assert done.value.code == 0 and "learning-curve: redraws the original exactly" in capsys.readouterr().out
    assert "\nid: learning-curve\n" in run(capsys, "cache", "show", str(deck_dir), "curve")
    with pytest.raises(SystemExit) as done:
        cli.main(["py", str(deck_dir), "curve", "-c", "import os; print(os.path.basename(os.getcwd()))"])
    assert done.value.code == 0 and capsys.readouterr().out.strip() == "learning-curve"
    with pytest.raises(SystemExit, match="names 2 cached figures"):
        cli.main(["cache", "show", str(deck_dir), "backup"])


def test_a_cache_on_no_slide(deck_dir: Path):
    with pytest.raises(figs.FigError, match=r"the cached figure orphan \(figures/orphan/\) is on no slide yet"):
        ref(deck_dir, "orphan")
    with pytest.raises(figs.FigError, match="is on no slide yet"):
        ref(deck_dir, "figures/orphan", want="slide")


def test_a_deck_that_does_not_load_still_finds_a_cache_by_id(deck_dir: Path):
    (deck_dir / "deck.yaml").write_text("slides: [unclosed\n")
    assert cache.resolve(deck_dir, "learning-curve").name == "learning-curve"
    with pytest.raises(cache.CacheError, match="deck.yaml"):
        cache.resolve(deck_dir, "3")


# ------------------------------------------------------------------------------------- the other commands ---
def test_lint_slide_takes_a_page(deck_dir: Path, capsys):
    with pytest.raises(SystemExit):
        cli.main(["lint", str(deck_dir), "--json", "--slide", "4"])
    by_page = json.loads(capsys.readouterr().out)["findings"]
    for key in ("two", "windows", "two/windows", "selectivity-windows"):
        with pytest.raises(SystemExit):
            cli.main(["lint", str(deck_dir), "--json", "--slide", key])
        assert by_page == json.loads(capsys.readouterr().out)["findings"]
    assert by_page and {f["slide"] for f in by_page} == {"two"}
    with pytest.raises(SystemExit, match="no slide, page or figure 'wrods'"):
        cli.main(["lint", str(deck_dir), "--slide", "wrods"])


def test_the_guides_say_which_id_goes_where():
    web = Path(figs.__file__).parent / "web"
    weekly = (web / "CLAUDE_WEEKLY.md").read_text(encoding="utf-8")
    assert not re.search(r"--figure ID\b", weekly)                           # ID alone read as the cache id
    assert "slide/element" in weekly and "cache id" in weekly
    assert "slide/element" in (web / "CLAUDE_DECK.md").read_text(encoding="utf-8")
