"""`livedeck fill` (handoff.py): figure folders filled from a handoff folder's manifest.  A row is matched to one figure
by slide number and alt text exactly; code and tables are copied, the script's named options become settings, the card
says where the tables came from; nothing that was handed over is run, and no path may leave the handoff folder."""
import csv
import json
import os
from pathlib import Path

import pytest
from PIL import Image

from livedeck import build, cache, cli, figs, handoff, ops
from livedeck.model import Deck

SCRIPT = '''open(__file__ + ".ran", "w").close()   # the first line of the handed-over script: a trace that it ran
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _helper  # noqa: E402


def draw(data_csv, out_png, *, width=8, colour="black", ticks=(1, 2, 3), show_axis=True, scale=1.0, label="bars"):
    """Draw one bar per row."""
    _helper.bars(_helper.read(data_csv), out_png, width, colour, show_axis, scale)
'''
HELPER = '''import csv
from PIL import Image, ImageDraw


def read(path):
    with open(path, newline="") as f:
        return [float(r["value"]) for r in csv.DictReader(f)]


def bars(values, out, width, colour, show_axis, scale):
    im = Image.new("RGB", (120, 80), "white")
    d = ImageDraw.Draw(im)
    for k, value in enumerate(values):
        d.rectangle([6 + 18 * k, 79 - int(value * 70 * scale), 6 + 18 * k + int(width), 79], fill=colour)
    if show_axis:
        d.line([0, 79, 119, 79], fill="black")
    im.save(out)
'''
COMPOSITE = '''"""A picture composed from a screenshot: constants at the top, a main(), no draw(data, out, *, options)."""
OUT = "composites/out.png"


def main():
    raise SystemExit("not called by the filler")
'''
COLUMNS = ["slide_number", "slide_id", "order_on_slide", "alt_text", "kind", "how_made", "script_file", "data_files", "options",
           "upload_file_name", "upload_origin", "source", "notes"]


def write_manifest(folder: Path, rows: list[dict]) -> None:
    with open(folder / "manifest.csv", "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({name: row.get(name, "") for name in COLUMNS})


@pytest.fixture()
def handed(tmp_path: Path, capsys) -> tuple[Path, Path]:
    """(a deck as `livedeck import` leaves it: pictures in figure folders with an alt text and no code; the handoff
    folder that came with it)."""
    deck_dir = tmp_path / "deck"
    cli.main(["new", str(deck_dir), "--title", "Imported"])
    Image.new("RGB", (120, 80), "grey").save(tmp_path / "pic.png")
    pictures = {"image-2-1": "The plot before", "image-2-2": "The plot after", "image-3-1": "The editor, cut from a still",
                "image-3-2": "A person at a laptop", "image-4-1": "Twice the same words", "image-4-2": "Twice the same words"}
    for fid, alt in pictures.items():
        cache.add_image(deck_dir, tmp_path / "pic.png", fid, {"presentation": "~/talk.pptx", "part": f"ppt/media/{fid}.png", "alt": alt})
    slide = lambda sid, *ids: {"op": "add_slide", "slide": {"id": sid, "template": "free", "title": sid,                # noqa: E731
                                                            "figures": [{"id": i, "src": f"figures/{i}/figure.png"} for i in ids]}}
    ops.commit(Deck.load(deck_dir), [slide("plots", "image-2-1", "image-2-2"), slide("mock", "image-3-1", "image-3-2"),
                                     slide("twins", "image-4-1", "image-4-2"), {"op": "remove_slide", "slide": "first"}])
    assert [s["id"] for s in Deck.load(deck_dir).plain()["slides"]] == ["title", "plots", "mock", "twins"]
    hand = tmp_path / "handoff"
    for sub in ("plots", "data", "composites", "uploads"):
        (hand / sub).mkdir(parents=True)
    (hand / "plots" / "bars.py").write_text(SCRIPT, encoding="utf-8")
    (hand / "plots" / "_helper.py").write_text(HELPER, encoding="utf-8")
    (hand / "plots" / "unused.py").write_text("raise SystemExit('never imported')\n", encoding="utf-8")
    (hand / "composites" / "make_mock.py").write_text(COMPOSITE, encoding="utf-8")
    (hand / "data" / "table.csv").write_text("step,value\n1,0.2\n2,0.5\n3,0.7\n", encoding="utf-8")
    Image.new("RGB", (60, 40), "blue").save(hand / "uploads" / "still.png")
    (hand / "uploads" / "still.png").chmod(0o444)               # an upload handed over read-only
    (tmp_path / "outside.py").write_text("print('outside the handoff folder')\n", encoding="utf-8")
    write_manifest(hand, [
        {"slide_number": 1, "slide_id": "cover", "alt_text": "A stack of slides", "kind": "decoration", "how_made": "the slide's own code"},
        {"slide_number": 2, "slide_id": "plots", "order_on_slide": 1, "alt_text": "The plot  before", "kind": "plot", "how_made": "script you ran",
         "script_file": "plots/bars.py", "data_files": "data/table.csv",
         "options": "out=figures/before.png; colour=#8a8a8a; show_axis=false; width=12; ticks=1,2; scale=2; nonsense=1; all others at their defaults",
         "notes": "synthetic data"},
        {"slide_number": 2, "slide_id": "plots", "order_on_slide": 2, "alt_text": "The plot after", "kind": "plot", "how_made": "script you ran",
         "script_file": "plots/bars.py", "data_files": "data/table.csv", "options": "all options at their defaults"},
        {"slide_number": 3, "slide_id": "mock", "alt_text": "The editor, cut from a still", "kind": "screenshot", "how_made": "script you ran",
         "script_file": "composites/make_mock.py; plots/bars.py", "data_files": "uploads/still.png; data/table.csv", "upload_origin": "~/stills"},
        {"slide_number": 3, "slide_id": "mock", "alt_text": "A person at a laptop", "kind": "diagram", "how_made": "the slide's own code"},
        {"slide_number": 3, "slide_id": "mock", "alt_text": "A person at a desk", "kind": "plot", "script_file": "plots/bars.py", "data_files": "data/table.csv"},
        {"slide_number": 3, "slide_id": "mock", "alt_text": "", "kind": "plot", "script_file": "plots/bars.py", "data_files": "data/table.csv"},
        {"slide_number": 4, "slide_id": "twins", "alt_text": "Twice the same words", "kind": "plot", "script_file": "plots/bars.py", "data_files": "data/table.csv"},
        {"slide_number": 9, "slide_id": "nowhere", "alt_text": "The plot after", "kind": "plot", "script_file": "plots/bars.py", "data_files": "data/table.csv"},
        {"slide_number": "two", "slide_id": "plots", "alt_text": "The plot after", "kind": "plot", "script_file": "plots/bars.py"},
        {"slide_number": 2, "slide_id": "plots", "alt_text": "The plot after", "kind": "plot", "script_file": "plots/bars.py", "data_files": "data/table.csv"},
    ])
    capsys.readouterr()
    return deck_dir, hand


def test_fill_matches_rows_by_slide_and_alt_text_and_runs_nothing(handed, tmp_path: Path):
    deck_dir, hand = handed
    before = (deck_dir / "deck.yaml").read_bytes()
    rows = handoff.fill(deck_dir, hand)
    by_line = {r["row"]: r for r in rows}
    assert [(r["row"], r["status"], r["figure"]) for r in rows] == [
        (2, "no script", None), (3, "filled", "image-2-1"), (4, "filled", "image-2-2"), (5, "copied", "image-3-1"),
        (6, "no script", None), (7, "no match", None), (8, "no match", None), (9, "ambiguous", None), (10, "no match", None),
        (11, "no match", None), (12, "ambiguous", "image-2-2")]
    assert "no figure of slide 3 has this alt text (its figures: The editor, cut from a still; A person at a laptop)" == by_line[7]["note"]
    assert "matched by slide number and alt text only" in by_line[8]["note"]
    assert by_line[9]["note"] == "several figures of that slide have this alt text: image-4-1, image-4-2"
    assert "slide 9 has no figure folder" in by_line[10]["note"] and "'two' is not a number" in by_line[11]["note"]
    assert by_line[12]["note"] == "row 4 names the same figure"
    # nothing that was handed over ran, deck.yaml was not written, and the folders of the unmatched figures are as they were
    assert not list(hand.rglob("*.ran")) and not list(deck_dir.rglob("*.ran"))
    assert (deck_dir / "deck.yaml").read_bytes() == before
    for fid in ("image-3-2", "image-4-1", "image-4-2"):
        assert not cache.drawable(deck_dir / "figures" / fid) and not list((deck_dir / "figures" / fid / "code").iterdir())

    # a filled folder: the script and the module beside it that it imports (no other), the table, the options as settings
    folder = deck_dir / "figures" / "image-2-1"
    assert by_line[3]["code"] == ["_helper.py", "bars.py"] and by_line[3]["data"] == ["table.csv"] and by_line[3]["settings"] == 6
    assert sorted(p.name for p in (folder / "code").iterdir()) == ["_helper.py", "bars.py"]
    assert (folder / "code" / "bars.py").read_text(encoding="utf-8") == SCRIPT                       # unchanged
    assert by_line[3]["note"] == "option nonsense is not an option of draw(): ignored"
    settings = cache.read_settings(folder)
    assert {k: v["value"] for k, v in settings.items()} == {
        "fit_slot": False, "font_pt": 20, "width": 12, "colour": "#8a8a8a", "ticks": [1, 2], "show_axis": False, "scale": 2.0, "label": "bars"}
    assert all(v["value"] == v["default"] for v in settings.values())       # the defaults redraw the picture as it was handed over
    assert {k: v["value"] for k, v in cache.read_settings(deck_dir / "figures" / "image-2-2").items() if k in ("width", "colour", "ticks")} == {
        "width": 8, "colour": "black", "ticks": [1, 2, 3]}
    card = cache.read_card(folder)
    assert card["source"]["alt"] == "The plot before" and card.get("python") is None                    # the python is for a person to set
    assert card["code"]["entry"] == {"file": cache._home(hand / "plots" / "bars.py"), "function": "draw", "line": 9}
    assert [f["path"] for f in card["code"]["files"]] == ["code/bars.py", "code/_helper.py"]
    assert card["data"] == [{"file": "data/table.csv", "from": cache._home(hand / "data" / "table.csv"),
                             "sha256": cache._sha256(hand / "data" / "table.csv"), "rule": "copied (from the handoff folder)"}]
    assert card["context"]["what"] == "The plot before" and card["context"]["caveats"] == "synthetic data"
    assert card["handoff"] == {"folder": cache._home(hand), "row": 3, "slide_number": "2", "slide_id": "plots", "order_on_slide": "1",
                               "kind": "plot", "how_made": "script you ran",
                               "options": "out=figures/before.png; colour=#8a8a8a; show_axis=false; width=12; ticks=1,2; scale=2; nonsense=1; all others at their defaults"}

    # a script without draw(data, out, *, options): code, data and card are there, draw.py is still the skeleton
    mock = deck_dir / "figures" / "image-3-1"
    assert sorted(p.name for p in (mock / "code").iterdir()) == ["_helper.py", "bars.py", "make_mock.py"]
    assert sorted(p.name for p in (mock / "data").iterdir()) == ["still.png", "table.csv"]
    assert not cache.drawable(mock) and "has no draw(data, out, *, options) to call: write draw() in image-3-1/draw.py by hand" in by_line[5]["note"]
    assert cache.read_card(mock)["code"]["entry"] is None and cache.read_card(mock)["handoff"]["upload_origin"] == "~/stills"
    assert [f["path"] for f in cache.read_card(mock)["code"]["files"]] == ["code/make_mock.py", "code/bars.py", "code/_helper.py"]
    listed = {row["id"]: row["entry"] for row in cache.listing(deck_dir)}
    assert listed["image-3-1"] is None and listed["image-2-1"]["function"] == "draw"                # copied reads as not built

    # drawing is a separate step, after the word (the next test): then the handed-over script runs, with the settings,
    # from the copied table
    assert cache.drawable(folder) and cache.waits(folder)
    cache.allow(deck_dir, ["image-2-1"])
    report = figs.redraw(deck_dir, "image-2-1", settings_given={"width": 4})
    assert report["diff"]["size"] == [120, 80] and (folder / "code" / "bars.py.ran").is_file()
    assert Image.open(folder / "figure.png").getpixel((8, 70)) == (138, 138, 138)                    # #8a8a8a bars
    # and the card lets `build --pull` bring a changed table in
    (hand / "data" / "table.csv").write_text("step,value\n1,0.9\n", encoding="utf-8")
    pulled = {(r["figure"], r["what"]): r["status"] for r in cache.pull(deck_dir, tmp_path / "kept")}
    assert pulled[("image-2-1", "data/table.csv")] == "copied" and (folder / "data" / "table.csv").read_text() == "step,value\n1,0.9\n"

    # a second run leaves a folder that has drawing code as it is, and copies a folder without one again: the
    # read-only upload did not leave a file in the deck that cannot be replaced
    import os
    assert os.access(mock / "data" / "still.png", os.W_OK)
    again = {r["row"]: r for r in handoff.fill(deck_dir, hand)}
    assert (again[3]["status"], again[4]["status"], again[5]["status"]) == ("has code", "has code", "copied")
    assert cache.read_settings(folder)["width"]["value"] == 4


def test_fill_refuses_what_leaves_the_handoff_folder(handed, tmp_path: Path):
    deck_dir, hand = handed
    (hand / "link.py").symlink_to(tmp_path / "outside.py")
    (hand / "data" / "other").mkdir()
    (hand / "data" / "other" / "table.csv").write_text("step,value\n", encoding="utf-8")
    row = {"slide_number": 2, "alt_text": "The plot before", "kind": "plot", "data_files": "data/table.csv"}
    cases = [("../outside.py", "data/table.csv", "../outside.py leaves the handoff folder"),
             (str(tmp_path / "outside.py"), "data/table.csv", "leaves the handoff folder"),
             ("link.py", "data/table.csv", "link.py leaves the handoff folder"),
             ("plots/bars.py", "../outside.py", "../outside.py leaves the handoff folder"),
             ("plots/none.py", "data/table.csv", "plots/none.py is not a file in the handoff folder"),
             ("plots", "data/table.csv", "plots is not a file in the handoff folder"),
             ("plots/bars.py", "data/table.csv; data/other/table.csv", "two data files are called table.csv")]
    for script, data, why in cases:
        write_manifest(hand, [dict(row, script_file=script, data_files=data)])
        (only,) = handoff.fill(deck_dir, hand)
        assert only["status"] == "refused" and why in only["note"], (script, data, only)
        folder = deck_dir / "figures" / "image-2-1"
        assert not cache.drawable(folder) and not list((folder / "code").iterdir()) and not list((folder / "data").iterdir())
        assert cache.read_card(folder)["code"] is None
    assert not list(tmp_path.rglob("*.ran")) and not list(deck_dir.rglob("outside.py"))

    with pytest.raises(handoff.HandoffError, match="no manifest.csv in"):
        handoff.fill(deck_dir, tmp_path)
    (hand / "manifest.csv").write_text("slide,alt\n1,x\n", encoding="utf-8")
    with pytest.raises(handoff.HandoffError, match="has no column slide_number, alt_text, script_file"):
        handoff.fill(deck_dir, hand)
    with pytest.raises(handoff.HandoffError, match="no deck.yaml"):
        handoff.fill(tmp_path / "nowhere", hand)


def test_fill_reads_the_options_of_a_script_without_running_it(tmp_path: Path):
    script = tmp_path / "plot.py"
    script.write_text("import nothing_installed\n\ndef helper(): pass\n\n\ndef draw(data, out, *, a=1, b=2.5, c='x', d=True, e=(1, 2)):\n    pass\n", encoding="utf-8")
    assert handoff.draw_options(script) == ({"a": 1, "b": 2.5, "c": "x", "d": True, "e": [1, 2]}, 6)
    for source in ("def draw(data, out, **kw): pass\n", "def draw(data, *, a=1): pass\n", "def draw(data, out, *, a=compute()): pass\n",
                   "def draw(data, out, *, a): pass\n", "def main(): pass\n", "def draw(:\n"):
        script.write_text(source, encoding="utf-8")
        assert handoff.draw_options(script) is None, source
    options = {"a": 1, "b": 2.5, "c": "x", "d": True, "e": [1, 2]}
    assert handoff.row_options("out=x.png; a=3; b=4; c='#fff'; d=FALSE; e=5, 6 ;f=1; plot inside it: out=y.png; a=many", options) == (
        {"a": 3, "b": 4.0, "c": "#fff", "d": False, "e": [5, 6]},
        ["option f is not an option of draw(): ignored", "option a=many is not a int: its default is kept"])


def test_fill_then_init_then_build_on_the_command_line(handed, capsys):
    """The path of a handed-over deck: fill, write the source, build; the first build goes through, the second changes
    nothing."""
    deck_dir, hand = handed
    cli.main(["fill", str(deck_dir), str(hand)])
    out = capsys.readouterr().out
    assert "row 3   slide 2   plots            filled     image-2-1      code/ _helper.py, bars.py; data/ table.csv; 6 settings" in out
    assert "2 filled, 1 copied, 4 no match, 2 ambiguous, 2 no script (of 11 rows); nothing that was handed over was run" in out
    assert "name the python that has their packages" in out and "row 2 " not in out     # rows without a script are only counted
    # the word is named as the user's, with the deck's own ld; the copied figure has no draw() yet, and will wait too
    assert f"then runs: {deck_dir}/ld allow {deck_dir} image-2-1 image-2-2 (an agent never runs it)\n" in out
    assert "the filled figures wait for the user's word" in out and "wait for your word" not in out
    assert "the copied figures have no draw() yet; once one is written they wait for the user's word as well: image-3-1\n" in out
    cli.main(["build", str(deck_dir), "--init"])
    assert "deck.py and slides.json written: 4 slides as they are, every id and key kept" in capsys.readouterr().out
    # a build while the figures wait goes through (exit 0), keeps their pictures and says which wait
    with pytest.raises(SystemExit) as done:
        cli.main(["build", str(deck_dir), "--no-export", "--no-measure"])
    out = capsys.readouterr().out
    assert done.value.code == 0 and out.rstrip().endswith("built")
    assert "figure    2 wait for the user's word: image-2-1, image-2-2." in out
    assert f"The word is the user's to give, after reading figures/<id>/draw.py and figures/<id>/code/: {deck_dir}/ld allow {deck_dir} image-2-1 image-2-2 (an agent never runs it)" in out
    assert not list(deck_dir.rglob("*.ran"))
    cli.main(["allow", str(deck_dir), "--all"])
    capsys.readouterr()
    report = build.build(deck_dir, measure=False, export=False)
    assert report["ok"] and report["slides"]["status"] == "unchanged"
    assert {r["figure"]: r["status"] for r in report["figures"]} == {
        "image-2-1": "redrawn", "image-2-2": "redrawn", "image-3-1": "picture only", "image-3-2": "picture only",
        "image-4-1": "picture only", "image-4-2": "picture only"}
    files = {str(p.relative_to(deck_dir)): p.read_bytes() for p in sorted(deck_dir.rglob("*")) if p.is_file()}
    again = build.build(deck_dir, measure=False, export=False)
    assert again["ok"] and {str(p.relative_to(deck_dir)): p.read_bytes() for p in sorted(deck_dir.rglob("*")) if p.is_file()} == files
    with pytest.raises(SystemExit, match="livedeck fill: no manifest.csv in"):
        cli.main(["fill", str(deck_dir), str(deck_dir)])
    assert json.loads((deck_dir / "slides.json").read_text())["slides"][1]["id"] == "plots"


def post(base: str, path: str, body: dict):
    import urllib.error
    import urllib.request
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), headers={"X-Livedeck": "1", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"null")


def test_handed_over_code_waits_for_the_word(handed, tmp_path: Path, capsys):
    """A figure `fill` filled is not drawn by anything until a person gives the word: every path that would start its
    code refuses, and nothing of the script runs, not even its first line."""
    import sys
    from livedeck import server
    deck_dir, hand = handed
    with pytest.raises(handoff.HandoffError, match="--python /no/such/python: no such python"):
        handoff.fill(deck_dir, hand, python="/no/such/python")
    assert not list((deck_dir / "figures" / "image-2-1" / "code").iterdir())          # refused before anything was copied
    rows = {r["row"]: r for r in handoff.fill(deck_dir, hand, python=sys.executable)}
    assert (rows[3]["status"], rows[4]["status"], rows[5]["status"]) == ("filled", "filled", "copied")
    folder, other, mock = (deck_dir / "figures" / name for name in ("image-2-1", "image-2-2", "image-3-1"))
    # --python is in every card it filled or copied into, and it is not the word
    assert [cache.read_card(f)["python"] for f in (folder, other, mock)] == [cache._home(sys.executable)] * 3
    assert all(cache.waits(f) for f in (folder, other, mock)) and "allowed" not in cache.read_card(folder)["handoff"]
    assert not cache.waits(deck_dir / "figures" / "image-3-2")                         # a picture nobody filled does not wait
    text = cache.wait_text(folder)
    assert text == (f"image-2-1 waits for the user's word: its code was handed over with the deck (livedeck fill) and nothing of it "
                    f"has been run. The word is the user's to give, after reading figures/image-2-1/draw.py and "
                    f"figures/image-2-1/code/ (_helper.py, bars.py): {deck_dir}/ld allow {deck_dir} image-2-1 (an agent never runs it)")
    here = Path.cwd()
    os.chdir(deck_dir)                                                                 # named as `.`: still the deck's own ld, in full
    try:
        assert cache.allow_command(Path("."), ["image-2-1"]) == f"{deck_dir.resolve()}/ld allow {deck_dir.resolve()} image-2-1"
    finally:
        os.chdir(here)
    (deck_dir / "ld").rename(deck_dir / "ld.away")                                     # a deck without its ld: plain `livedeck`
    assert cache.wait_text(folder).endswith(f": livedeck allow {deck_dir} image-2-1 (an agent never runs it)")
    (deck_dir / "ld.away").rename(deck_dir / "ld")
    pictures = {f.name: (f / "figure.png").read_bytes() for f in (folder, other)}
    settings = (folder / "settings.json").read_bytes()
    card = (folder / "figure.yaml").read_bytes()

    # every path that would start the script refuses with that text
    for redraw in (dict(settings_given={"width": 4}), dict(settings_given={"width": 4}, dry=True), dict()):
        with pytest.raises(figs.FigError) as refused:
            figs.redraw(deck_dir, "image-2-1", **redraw)                               # `livedeck fig`, with --set and --dry
        assert str(refused.value) == text
    with pytest.raises(cache.CacheError) as refused:
        cache.check(deck_dir, "image-2-1")                                             # `livedeck cache check`
    assert str(refused.value) == text
    with pytest.raises(cache.CacheError, match="image-2-1 waits for the user's word"):
        cache.draw(folder, tmp_path / "out.png")                                       # where draw.py is run
    with pytest.raises(cache.CacheError, match="image-2-1 waits for the user's word"):
        cache.run_python(deck_dir, "image-2-1", code="import bars")                    # `livedeck py`
    with pytest.raises(SystemExit, match="image-2-1 waits for the user's word"):
        cli.main(["fig", str(deck_dir), "image-2-1", "--set", "width=4"])
    with server.Background(deck_dir) as bg:                                            # the editor's figure-settings control
        status, body = post(bg.base, "/api/figure/set", {"slide": "plots", "figure": "image-2-1", "set": {"width": 4}})
        assert status == 409 and body["error"] == text
    report = build.build(deck_dir, measure=False, export=False)                        # `livedeck build`: goes through
    assert report["ok"] and report["failed"] == []
    assert {r["figure"]: r["status"] for r in report["figures"]}["image-2-1"] == "waits"
    assert [r["figure"] for r in report["figures"] if r["status"] == "waits"] == ["image-2-1", "image-2-2"]
    # nothing ran, nothing was written: no trace of the script's first line, the pictures, settings and card as they were
    assert not list(deck_dir.rglob("*.ran")) and not list(hand.rglob("*.ran")) and not (tmp_path / "out.png").exists()
    assert {f.name: (f / "figure.png").read_bytes() for f in (folder, other)} == pictures
    assert (folder / "settings.json").read_bytes() == settings and (folder / "figure.yaml").read_bytes() == card
    assert not (deck_dir / ".livedeck" / "figs").exists()

    # the word is not given by fill, again or with --python, nor by a pull; only by `allow`, for the figures named
    handoff.fill(deck_dir, hand, python=sys.executable)
    cache.pull(deck_dir, tmp_path / "kept")
    assert cache.waits(folder)
    with pytest.raises(SystemExit, match="livedeck allow: name the figures \\(or --all\\): image-2-1 image-2-2 image-3-1"):
        cli.main(["allow", str(deck_dir)])
    assert "image-2-1 waits for the user's word" in capsys.readouterr().out and cache.waits(folder)
    with pytest.raises(cache.CacheError, match="image-3-2 was not filled from a handoff folder: it never waited"):
        cache.allow(deck_dir, ["image-2-1", "image-3-2"])
    assert cache.waits(folder)                                                         # refused whole: nothing written
    cli.main(["allow", str(deck_dir), "image-2-1"])
    assert "image-2-1: allowed by " in capsys.readouterr().out
    word = cache.read_card(folder)["handoff"]["allowed"]
    assert set(word) == {"at", "by"} and not cache.waits(folder) and cache.waits(other)
    assert cache.allow(deck_dir, ["plots/image-2-1"])[0]["status"] == "already allowed"

    # from then on the figure is drawn like any other, and the script runs (its first line leaves its trace)
    report = figs.redraw(deck_dir, "image-2-1", settings_given={"width": 4})
    assert report["diff"]["size"] == [120, 80] and (folder / "code" / "bars.py.ran").is_file()
    assert cache.check(deck_dir, "image-2-1")["python"] == cache._home(sys.executable)
    report = build.build(deck_dir, measure=False, export=False)
    assert report["ok"] and {r["figure"]: r["status"] for r in report["figures"]}["image-2-1"] in ("unchanged", "redrawn")
    assert [r["figure"] for r in report["figures"] if r["status"] == "waits"] == ["image-2-2"]
    assert not (other / "code" / "bars.py.ran").exists()

    # the word stays, and the code it was given for cannot be replaced by a later fill: not in a folder with drawing
    # code, and not in a copied one either
    assert [r["figure"] for r in cache.allow(deck_dir, [], everything=True)] == ["image-2-2", "image-3-1"]
    (hand / "plots" / "bars.py").write_text("raise SystemExit('changed after the word was given')\n", encoding="utf-8")
    (hand / "composites" / "make_mock.py").write_text("raise SystemExit('changed after the word was given')\n", encoding="utf-8")
    again = {r["row"]: r for r in handoff.fill(deck_dir, hand)}
    assert (again[3]["status"], again[5]["status"], again[5]["note"]) == ("has code", "has code", "the word was given for its code: left as it is")
    assert (folder / "code" / "bars.py").read_text(encoding="utf-8") == SCRIPT and (mock / "code" / "make_mock.py").read_text(encoding="utf-8") == COMPOSITE
    assert not any(cache.waits(f) for f in (folder, other, mock))
    capsys.readouterr()


def test_after_the_word_a_pull_takes_plain_tables_only(handed, tmp_path: Path, capsys):
    """Once the word was given for a figure, `build --pull` changes no file of it that could run or be loaded as code:
    a .py, a pickle and a file of no known type listed as its data stay as they were read and the build names them; a
    csv and a picture are copied as before.  A figure that still waits, and one nobody handed over, pull as before."""
    import pickle
    import shutil
    import sys
    deck_dir, hand = handed
    names = ["table.csv", "weights.pkl", "loader.py", "blob", "panel.png"]
    old = {"table.csv": b"step,value\n1,0.2\n2,0.5\n3,0.7\n", "weights.pkl": pickle.dumps({"scale": 1}), "loader.py": b"SCALE = 1\n",
           "blob": b"\x00one", "panel.png": (hand / "uploads" / "still.png").read_bytes()}
    for name in names:
        (hand / "data" / name).write_bytes(old[name])
    row = {"slide_number": 2, "slide_id": "plots", "kind": "plot", "script_file": "plots/bars.py",
           "data_files": "; ".join(f"data/{name}" for name in names)}
    write_manifest(hand, [dict(row, alt_text="The plot before"), dict(row, alt_text="The plot after")])
    assert [r["status"] for r in handoff.fill(deck_dir, hand, python=sys.executable)] == ["filled", "filled"]
    given, waiting, plain = (deck_dir / "figures" / name for name in ("image-2-1", "image-2-2", "image-3-2"))
    cache.allow(deck_dir, ["image-2-1"])                                       # the word for one of the two
    model = tmp_path / "analysis" / "model.pkl"                                # a figure nobody handed over, with a pickle
    model.parent.mkdir()
    model.write_bytes(pickle.dumps([1]))
    (plain / "data").mkdir(exist_ok=True)
    shutil.copyfile(model, plain / "data" / "model.pkl")
    cache.update_card(plain, data=[{"file": "data/model.pkl", "from": str(model), "sha256": cache._sha256(model), "rule": "copied"}])
    assert {r["status"] for r in cache.pull(deck_dir, tmp_path / "kept-0")} == {"unchanged"} and not (tmp_path / "kept-0").exists()

    # every one of them changes in the handoff folder after the word
    new = {"table.csv": b"step,value\n1,0.9\n2,0.1\n", "weights.pkl": pickle.dumps({"scale": 2}),
           "loader.py": b"raise SystemExit('changed after the word was given')\n", "blob": b"\x00two"}
    Image.new("RGB", (60, 40), "red").save(tmp_path / "red.png")
    new["panel.png"] = (tmp_path / "red.png").read_bytes()
    for name in names:
        (hand / "data" / name).write_bytes(new[name])
    model.write_bytes(pickle.dumps([2]))
    record = lambda folder: {r["file"]: r["sha256"] for r in cache.read_card(folder)["data"]}                   # noqa: E731
    before = record(given)
    said = lambda name: (f"image-2-1: data/{name} not pulled from {cache._home(hand / 'data' / name)}: the word was given for "   # noqa: E731
                         f"this figure's code, and {name} is not a plain table or a picture (.csv, .tsv, .txt, .json, .png, .jpg, "
                         f".jpeg, .gif, .webp): it could be loaded as code, so the copy in the folder stays. To take the new one, "
                         f"read it and copy it in by hand\n")
    outs = []
    for _ in range(2):                                                         # the second build says the same of them
        with pytest.raises(SystemExit) as done:
            cli.main(["build", str(deck_dir), "--pull", "--no-export", "--no-measure"])
        out = capsys.readouterr().out
        outs.append(out)
        assert done.value.code == 0 and out.splitlines()[-1].startswith("built")   # listed, never a failure
        for name in ("weights.pkl", "loader.py", "blob"):
            assert "pull      " + said(name) in out
            assert (given / "data" / name).read_bytes() == old[name]           # as it was when the word was given
            assert record(given)[f"data/{name}"] == before[f"data/{name}"]
        for name in ("table.csv", "panel.png"):                                # plain tables and pictures: as before
            assert (given / "data" / name).read_bytes() == new[name]
            assert record(given)[f"data/{name}"] == cache._sha256(hand / "data" / name) != before[f"data/{name}"]
    kept = sorted((deck_dir / ".livedeck" / "build").glob("*/figures/image-2-1/data/*"))
    assert [p.name for p in kept] == ["panel.png", "table.csv"] and kept[1].read_bytes() == old["table.csv"]   # nothing kept: nothing replaced
    # a figure that still waits takes every file (nothing of it runs before the word, which is given for what is there
    # then), and so does a figure nobody handed over
    assert cache.waits(waiting) and {name: (waiting / "data" / name).read_bytes() for name in names} == new
    for name in names:
        assert f"pull      image-2-2: data/{name} copied from {cache._home(hand / 'data' / name)} (the old one: .livedeck/build/" in outs[0]
    assert f"pull      image-3-2: data/model.pkl copied from {cache._home(model)} (the old one: .livedeck/build/" in outs[0]
    assert "pull      image-2-1: data/table.csv copied from " in outs[0] and "pull      image-2-1: data/panel.png copied from " in outs[0]
    assert " copied from " not in outs[1] and "pull      8 table(s) unchanged\n" in outs[1]
    assert (plain / "data" / "model.pkl").read_bytes() == pickle.dumps([2]) and record(plain)["data/model.pkl"] == cache._sha256(model)
    # the script ran for the figure with the word only, on the new table
    assert (given / "code" / "bars.py.ran").is_file() and not (waiting / "code" / "bars.py.ran").exists()
    # by hand: once the person has copied the file in, a pull has nothing to say about it
    shutil.copyfile(hand / "data" / "weights.pkl", given / "data" / "weights.pkl")
    rows = {(r["figure"], r["what"]): r["status"] for r in cache.pull(deck_dir, tmp_path / "kept-1")}
    assert rows[("image-2-1", "data/weights.pkl")] == "unchanged" and rows[("image-2-1", "data/loader.py")] == "not pulled"


def test_a_file_name_from_the_manifest_cannot_change_what_draw_py_does(handed, tmp_path: Path):
    """The script's and the table's names come from the manifest and go into the generated draw.py: as string literals
    and nowhere else, so a quote, a docstring's end, a brace or a backslash in a name changes nothing of that file."""
    import ast
    import sys
    deck_dir, hand = handed
    script = 'ba"""r\'s {x} \\n" + str(open(__file__ + ".injected", "w")) + ".py'
    table = 'ta"b\'le {y} \\t" + str(open(__file__ + ".injected", "w")) + ".csv'
    (hand / "plots" / script).write_text(SCRIPT, encoding="utf-8")
    (hand / "data" / table).write_text("step,value\n1,0.2\n2,0.5\n", encoding="utf-8")
    write_manifest(hand, [{"slide_number": 2, "slide_id": "plots", "alt_text": "The plot before", "kind": "plot",
                           "script_file": f"plots/{script}", "data_files": f"data/{table}", "options": "width=12"}])
    row = handoff.fill(deck_dir, hand, python=sys.executable)[0]
    assert row["status"] == "filled" and row["code"] == sorted(["_helper.py", script]) and row["data"] == [table]
    folder = deck_dir / "figures" / "image-2-1"
    text = (folder / "draw.py").read_text(encoding="utf-8")
    tree = ast.parse(text)                                                     # it is still python
    draw = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "draw")
    strings = [n.value for n in ast.walk(draw) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    assert strings.count(script) == 1 and strings.count(table) == 1            # each name: one literal, whole
    assert not [n for n in ast.walk(draw) if isinstance(n, ast.Call) and getattr(n.func, "id", "") in ("open", "str")]
    assert ast.dump(tree) == ast.dump(ast.parse(handoff._draw_py("bars.py", "table.csv").replace("'bars.py'", repr(script))
                                                .replace("'table.csv'", repr(table))))     # the same file but for the two literals
    cache.allow(deck_dir, ["image-2-1"])
    report = figs.redraw(deck_dir, "image-2-1", settings_given={"width": 4})
    assert report["diff"]["size"] == [120, 80]                                 # the script of that name drew, from the table of that name
    assert (folder / "code" / (script + ".ran")).is_file()
    assert not [p for p in tmp_path.rglob("*") if p.name.endswith(".injected")]


def test_the_editor_shows_the_wait_as_its_red_message(handed):
    """The figure-settings control of the editor on a waiting figure, in a browser: the change is refused, the refusal
    is the editor's red message, the control goes back to what the folder says and nothing of the script ran."""
    import sys
    from livedeck import server
    sync_api = pytest.importorskip("playwright.sync_api")
    deck_dir, hand = handed
    handoff.fill(deck_dir, hand, python=sys.executable)
    folder = deck_dir / "figures" / "image-2-1"
    kept = {name: (folder / name).read_bytes() for name in ("settings.json", "figure.png", "figure.yaml", "draw.py")}
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except sync_api.Error as error:
            try:                                          # no Playwright download: drive the Google Chrome already installed
                browser = p.chromium.launch(channel="chrome")
            except sync_api.Error:
                pytest.skip(f"Playwright's Chromium is not installed: {str(error).splitlines()[0]}")
        with server.Background(deck_dir) as bg:
            page = browser.new_page(viewport={"width": 1600, "height": 1000})
            page.goto(bg.base + "/")
            page.wait_for_selector("#stage .slide")
            page.locator('.thumb[data-id="plots"]').click()
            page.wait_for_selector('#stage .slide[data-slide="plots"]')
            page.locator('#stage .el[data-el="image-2-1"]').click()
            fit = '#figpanel .frow[title^="fit_slot"] input[type="checkbox"]'      # a declared setting of every cached figure
            page.wait_for_selector(fit)
            assert not page.locator(fit).is_checked() and page.locator("#toasts .toast").count() == 0
            page.locator(fit).click()                                              # the user ticks it: POST /api/figure/set
            page.wait_for_selector("#toasts .toast.error")
            assert page.locator("#toasts .toast").evaluate_all("els => els.map(e => [e.className, e.textContent])") == [
                ["toast error", cache.wait_text(folder)]]
            page.wait_for_function("sel => { const e = document.querySelector(sel); return e && !e.checked; }", arg=fit)
            assert page.locator("#figpanel .fstatus.busy").count() == 0            # nothing is being drawn
            page.close()
        browser.close()
    assert not list(deck_dir.rglob("*.ran")) and not list(hand.rglob("*.ran"))    # not even the script's first line
    assert {name: (folder / name).read_bytes() for name in kept} == kept and not (deck_dir / ".livedeck" / "figs").exists()
    assert cache.waits(folder)
