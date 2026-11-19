"""`livedeck build` (build.py): deck.yaml from deck.py with its stamp, the refusal of an edited deck and what it names,
the figures from their folders, --pull, --discard-edits, the order of the steps and what a failure leaves, a deck
without a deck.py, a build with the editor open, and that nothing but a slide edit makes a build refuse."""
import hashlib
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from PIL import Image

from livedeck import build, cache, chrome, cli, figs, guide, ops, server, weekly, yamlio
from livedeck.model import Deck

DRAW = '''"""Bars from data/table.csv, as wide as the `width` setting (stands in for a figure's draw.py)."""
import argparse, json
from pathlib import Path
from PIL import Image, ImageDraw
HERE = Path(__file__).resolve().parent
p = argparse.ArgumentParser(); p.add_argument("out"); p.add_argument("--set", default="{}"); p.add_argument("--box", nargs=2, type=float)
a = p.parse_args()
s = {k: v.get("value", v.get("default")) for k, v in json.loads((HERE / "settings.json").read_text()).items()}
s.update(json.loads(a.set))
rows = [line.split(",") for line in (HERE / "data" / "table.csv").read_text().split()[1:]]
im = Image.new("RGB", (120, 80), "white")
d = ImageDraw.Draw(im)
for k, (_, value) in enumerate(rows):
    d.rectangle([6 + 18 * k, 79 - int(float(value) * 70), 6 + 18 * k + int(s["width"]), 79], fill="black")
im.save(a.out)
'''

SOURCE = '''"""The slides of the test deck: a free cover with boxes, and a figure slide whose title quotes the table."""
import json
from pathlib import Path
rows = [line.split(",") for line in Path("figures/bars/data/table.csv").read_text().split()[1:]]
last = float(rows[-1][1])
slides = [
    {"id": "cover", "template": "free", "title": "A generated deck", "boxes": {"title": [64, 150, 800, 70]},
     "extras": [{"id": "rule", "type": "rect", "box": [64, 232, 120, 4], "fill": "accent"},
                {"id": "who", "type": "text", "text": "built by deck.py", "box": [64, 252, 600, 30], "style": {"size": 18}}],
     "mykey": {"kept": True}},
    {"id": "result", "template": "figure", "title": f"The last value is {last:.2f} after {len(rows)} steps",
     "figures": [{"id": "bars", "src": "figures/bars/figure.png"}], "takeaway": "It rises", "notes": f"n = {len(rows)}"},
]
print("a line of chatter before the document")
print(json.dumps({"livedeck": 1, "meta": {"title": "A generated deck"}, "theme": "theme.yaml", "x-note": "unknown",
                  "slides": slides}))
'''

TABLE = "step,value\n1,0.2\n2,0.5\n3,0.7\n"
NEW_TABLE = "step,value\n1,0.2\n2,0.5\n3,0.7\n4,0.9\n"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def figure_folder(deck_dir: Path, fid: str, upstream: Path | None, draw: str = DRAW, rule: str = "copied (the plotted values)") -> Path:
    """A figure folder with drawing code and a table but no picture yet."""
    folder = deck_dir / "figures" / fid
    (folder / "data").mkdir(parents=True)
    (folder / "data" / "table.csv").write_text(TABLE, encoding="utf-8")
    card = {"id": fid, "code": {"entry": None, "files": []},
            "data": [{"file": "data/table.csv", "from": str(upstream) if upstream else None,
                      "sha256": sha(folder / "data" / "table.csv"), "rule": rule}]}
    (folder / cache.CARD).write_text("# a card\n" + yamlio.dumps(card), encoding="utf-8")
    cache.write_settings(folder, dict(cache.DEFAULT_SETTINGS, width={"value": 8, "default": 8, "min": 2, "max": 16}))
    (folder / cache.DRAW).write_text(draw, encoding="utf-8")
    return folder


@pytest.fixture()
def made(tmp_path: Path) -> tuple[Path, Path]:
    """(the deck folder with a deck.py, a theme and one figure folder but no deck.yaml and no picture; the table its
    figure was copied from, in an "analysis" folder beside the deck)."""
    upstream = tmp_path / "analysis" / "table.csv"
    upstream.parent.mkdir()
    upstream.write_text(TABLE, encoding="utf-8")
    deck_dir = tmp_path / "deck"
    figure_folder(deck_dir, "bars", upstream)
    (deck_dir / "theme.yaml").write_text("colors: {accent: '#b0440f'}\nfloor: 16\n", encoding="utf-8")
    (deck_dir / build.SOURCE).write_text(SOURCE, encoding="utf-8")
    return deck_dir, upstream


def run(deck_dir: Path, **kw) -> dict:
    """A build without headless Chrome (no measured lint, no PDF) unless asked for."""
    lines: list[str] = []
    report = build.build(deck_dir, **{"measure": False, "export": False, **kw}, say=lambda step, text: lines.append(f"{step:<9} {text}"))
    report["text"] = "\n".join(lines)
    return report


def tree(deck_dir: Path) -> dict:
    """Every file of the folder with its bytes' hash."""
    return {str(p.relative_to(deck_dir)): sha(p) for p in sorted(deck_dir.rglob("*")) if p.is_file()}


def titles(deck_dir: Path) -> list[str]:
    return [s["title"] for s in Deck.load(deck_dir).plain()["slides"]]


def test_build_makes_the_deck_from_its_sources(made):
    deck_dir, _ = made
    report = run(deck_dir)
    assert report["ok"] and report["failed"] == [] and report["source"]
    assert report["slides"]["status"] == "created" and report["slides"]["slides"] == 2
    deck = Deck.load(deck_dir)
    plain = deck.plain()
    assert deck.findings == []                                  # check ran after the figures: the picture is there now
    assert report["check"] == {"errors": []} and [r["status"] for r in report["figures"]] == ["drawn"]
    assert (deck_dir / "figures" / "bars" / "figure.png").is_file()
    assert [s["id"] for s in plain["slides"]] == ["cover", "result"]                 # the ids the source gave
    assert plain["slides"][1]["title"] == "The last value is 0.70 after 3 steps"     # computed from the table
    assert plain["slides"][0]["mykey"] == {"kept": True} and plain["x-note"] == "unknown"   # unknown keys pass through
    assert plain["theme"] == "theme.yaml" and deck.theme["floor"] == 16
    assert build.fits(plain) and plain["meta"]["built"] == {"by": "deck.py", "sha256": build.digest(plain)}
    text = (deck_dir / "deck.yaml").read_text(encoding="utf-8")
    assert "      title: [64, 150, 800, 70]\n" in text and f"  built: {{by: deck.py, sha256: {build.digest(plain)}}}\n" in text
    assert deck.dumps() == text                                 # it round-trips, so an op on it rewrites nothing else
    assert (deck_dir / ".livedeck" / "build" / "last.yaml").read_text(encoding="utf-8") == text
    assert "deck.yaml written from deck.py: 2 slides" in report["text"] and "drawn (there was no picture)" in report["text"]
    assert report["lint"]["measured"] is False and report["lint"]["stored"] is False and "(not measured)" in report["text"]
    assert report["export"] is None and report["kept"] is None


def test_a_second_build_changes_nothing(made):
    deck_dir, _ = made
    assert run(deck_dir)["ok"]
    before = tree(deck_dir)
    report = run(deck_dir, pull=True)
    assert report["ok"] and report["slides"]["status"] == "unchanged"
    assert [r["status"] for r in report["figures"]] == ["unchanged"] and [r["status"] for r in report["pulled"]] == ["unchanged"]
    assert tree(deck_dir) == before                             # no file written, none added: .livedeck/figs/ did not grow
    assert sorted(p.name for p in (deck_dir / ".livedeck" / "build").iterdir()) == ["last.yaml"]
    history = deck_dir / ".livedeck" / "figs"
    assert sorted(p.name for p in history.rglob("*") if p.is_file()) == ["001.json"]      # the first build's swap only


def test_new_data_regenerates_the_slides_and_the_figures(made):
    deck_dir, upstream = made
    run(deck_dir)
    picture = deck_dir / "figures" / "bars" / "figure.png"
    first = picture.read_bytes()
    # a figure tweak as the editor makes it: into settings.json, not into deck.yaml, so the next build is not refused
    yaml_before = (deck_dir / "deck.yaml").read_bytes()
    figs.redraw(deck_dir, "bars", settings_given={"width": 14})
    assert (deck_dir / "deck.yaml").read_bytes() == yaml_before
    upstream.write_text(NEW_TABLE, encoding="utf-8")
    report = run(deck_dir, pull=True)
    assert report["ok"], report["text"]
    row = report["pulled"][0]
    assert (row["figure"], row["what"], row["status"]) == ("bars", "data/table.csv", "copied")
    assert Path(row["kept"]).read_text(encoding="utf-8") == TABLE and Path(report["kept"]) in Path(row["kept"]).parents
    assert (deck_dir / "figures" / "bars" / "data" / "table.csv").read_text(encoding="utf-8") == NEW_TABLE
    card_text = (deck_dir / "figures" / "bars" / cache.CARD).read_text(encoding="utf-8")
    assert card_text.startswith("# a card\n")                                    # the card keeps its comments
    assert cache.read_card(deck_dir / "figures" / "bars")["data"][0]["sha256"] == sha(upstream)
    assert report["slides"]["status"] == "regenerated" and report["slides"]["changed"] == {"changed": ["result"], "new": [], "gone": []}
    assert titles(deck_dir) == ["A generated deck", "The last value is 0.90 after 4 steps"]
    assert [s["id"] for s in Deck.load(deck_dir).plain()["slides"]] == ["cover", "result"]     # no id was renamed
    assert [r["status"] for r in report["figures"]] == ["redrawn"] and picture.read_bytes() != first
    assert cache.read_settings(deck_dir / "figures" / "bars")["width"]["value"] == 14          # the tweak is kept
    assert "data/table.csv copied from" in report["text"] and "the old one: .livedeck/build/" in report["text"]
    figs.undo_redraw(deck_dir, "bars")                          # what the build replaced is in the redraw history


def test_an_edited_deck_is_refused_and_the_message_names_the_edits(made):
    deck_dir, upstream = made
    run(deck_dir)
    ops.commit(Deck.load(deck_dir), [
        {"op": "set_text", "at": "result/title", "text": "My own wording", "expect": "The last value is 0.70 after 3 steps"},
        {"op": "set_box", "at": "cover/who", "box": [64, 300, 600, 30], "expect": [64, 252, 600, 30]},
        {"op": "set_notes", "slide": "result", "text": "a reading guide", "expect": "n = 3"},
        {"op": "add_slide", "after": "result", "slide": {"id": "mine", "template": "text", "title": "Added in the editor"}}])
    edited = (deck_dir / "deck.yaml").read_text(encoding="utf-8")
    upstream.write_text(NEW_TABLE, encoding="utf-8")
    report = run(deck_dir, pull=True)
    assert not report["ok"] and report["failed"] == ["deck.yaml was not replaced"]
    refusal = report["slides"]
    assert refusal["status"] == "refused" and refusal["why"] == "deck.yaml has been edited since the last build"
    assert refusal["against"] == "the last build"
    assert refusal["differs"] == [
        "p3 mine: slide added",
        "p1 cover/who: box [64, 252, 600, 30] -> [64, 300, 600, 30]",
        "p2 result/title: 'The last value is 0.70 after 3 steps' -> 'My own wording'",
        "p2 result/notes: 'n = 3' -> 'a reading guide'"]
    # refused before anything was touched: the deck, the table (although --pull was asked for) and the picture
    assert (deck_dir / "deck.yaml").read_text(encoding="utf-8") == edited
    assert (deck_dir / "figures" / "bars" / "data" / "table.csv").read_text(encoding="utf-8") == TABLE
    assert report["pulled"] == [] and report["figures"] == [] and report["check"] is None and report["kept"] is None
    for needle in ("refused: deck.yaml has been edited since the last build; nothing was written", "p2 result/title:",
                   "Put these edits into the deck's source (deck.py and the files it reads) and build again",
                   "a build goes through once deck.py generates this deck", "--discard-edits", "nothing was changed"):
        assert needle in report["text"]

    # without the last build's copy (another machine, a fresh clone) it is compared with what the source makes now
    (deck_dir / ".livedeck" / "build" / "last.yaml").unlink()
    again = run(deck_dir)["slides"]
    assert again["status"] == "refused" and again["against"].startswith("what deck.py generates now")
    assert "p2 result/title: 'The last value is 0.70 after 3 steps' -> 'My own wording'" in again["differs"]

    # --discard-edits replaces it and says where the edited file is kept
    report = run(deck_dir, pull=True, discard_edits=True)
    assert report["ok"] and report["slides"]["status"] == "regenerated"
    kept = Path(report["slides"]["kept"])
    assert kept == Path(report["kept"]) / "deck.yaml" and kept.read_text(encoding="utf-8") == edited
    assert titles(deck_dir) == ["A generated deck", "The last value is 0.90 after 4 steps"]
    assert "the deck.yaml that was there is kept: .livedeck/build/" in report["text"]
    assert build.fits(Deck.load(deck_dir).plain())


def test_a_deck_no_build_made_is_refused_or_adopted(made):
    deck_dir, _ = made
    run(deck_dir)
    plain = Deck.load(deck_dir).plain()
    # the same deck without its stamp (a deck.yaml written by hand, by `new` or by `import`) that the source makes
    # exactly: it is adopted, only the stamp is written
    del plain["meta"]["built"]
    (deck_dir / "deck.yaml").write_text(yamlio.dumps(plain), encoding="utf-8")
    report = run(deck_dir)
    assert report["ok"] and report["slides"]["status"] == "adopted" and build.fits(Deck.load(deck_dir).plain())
    # another deck in the folder is not replaced
    other = "livedeck: 1\nslides:\n  - {id: only, template: text, title: Another deck}\n"
    (deck_dir / "deck.yaml").write_text(other, encoding="utf-8")
    report = run(deck_dir)
    assert not report["ok"] and report["slides"]["why"] == "deck.yaml was not made by a build (it has no meta.built)"
    assert "p1 only: slide added" in report["slides"]["differs"]
    assert "cover: slide removed" in report["slides"]["differs"]
    assert (deck_dir / "deck.yaml").read_text(encoding="utf-8") == other
    # nor a deck.yaml that does not parse
    (deck_dir / "deck.yaml").write_text("slides: [\n", encoding="utf-8")
    report = run(deck_dir)
    assert not report["ok"] and report["slides"]["why"].startswith("deck.yaml cannot be read")
    assert run(deck_dir, discard_edits=True)["ok"] and Path(deck_dir / "deck.yaml").read_text().startswith("livedeck: 1")


def call(base: str, path: str, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, headers={"X-Livedeck": "1", "Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as error:
        return error.code, None


def test_nothing_but_a_slide_edit_makes_a_build_refuse(made, capsys):
    """The stamp covers the deck's data and nothing else: it still fits after the editor was opened and closed, an edit
    was undone, a figure setting changed, the file was reformatted, the guides were written, and a lint."""
    deck_dir, _ = made
    run(deck_dir)

    def unedited() -> bool:
        return build.fits(Deck.load(deck_dir).plain()) and run(deck_dir)["slides"]["status"] == "unchanged"

    with server.Background(deck_dir) as bg:                     # the editor opened, a selection made, an edit undone
        assert call(bg.base, "/api/deck")[0] == 200
        assert call(bg.base, "/api/state", {"slide": "result", "step": 1, "selection": "bars"})[0] == 200
        seen = (deck_dir / "deck.yaml").read_text(encoding="utf-8")
        assert call(bg.base, "/api/op", {"op": "set_text", "at": "result/title", "text": "Typed", "expect": "The last value is 0.70 after 3 steps"})[0] == 200
        assert not build.fits(Deck.load(deck_dir).plain())      # an edit is an edit
        assert call(bg.base, "/api/undo", {})[0] == 200
        assert (deck_dir / "deck.yaml").read_text(encoding="utf-8") == seen
    assert unedited()
    # an edit taken back by a second edit, and a file written in another style: the data is what counts
    deck = Deck.load(deck_dir)
    ops.commit(deck, [{"op": "set_box", "at": "cover/who", "box": [70, 252, 600, 30], "expect": [64, 252, 600, 30]}])
    ops.commit(Deck.load(deck_dir), [{"op": "set_box", "at": "cover/who", "box": [64.0, 252.0, 600.0, 30.0], "expect": [70, 252, 600, 30]}])
    assert unedited()
    plain = Deck.load(deck_dir).plain()
    (deck_dir / "deck.yaml").write_text("# a comment\n" + json.dumps(plain, indent=1) + "\n", encoding="utf-8")   # JSON is YAML
    assert unedited()
    figs.redraw(deck_dir, "bars", settings_given={"width": 12})                   # `livedeck fig --set`
    assert build.fits(Deck.load(deck_dir).plain())
    guide.install(deck_dir, weekly=False)                                         # `livedeck guide`
    for argv in (["lint", str(deck_dir)], ["check", str(deck_dir)], ["fmt", str(deck_dir)], ["outline", str(deck_dir)]):
        try:
            cli.main(argv)
        except SystemExit:
            pass
    capsys.readouterr()
    assert unedited()


def test_the_editor_is_open_during_a_build(made, monkeypatch):
    deck_dir, upstream = made
    run(deck_dir)
    with server.Background(deck_dir) as bg:
        assert call(bg.base, "/api/deck")[1]["deck"]["slides"][1]["elements"][0]["text"] == "The last value is 0.70 after 3 steps"
        upstream.write_text(NEW_TABLE, encoding="utf-8")
        report = run(deck_dir, pull=True)
        assert report["ok"], report["text"]
        deadline = time.monotonic() + 5                         # the watcher sees the new deck.yaml
        while time.monotonic() < deadline:
            payload = call(bg.base, "/api/deck")[1]
            if build.stamp_of(payload["deck"]) == report["slides"]["stamp"]:
                break
            time.sleep(0.1)
        assert build.stamp_of(payload["deck"]) == report["slides"]["stamp"] and payload["error"] is None
        assert payload["deck"]["slides"][1]["elements"][0]["text"] == "The last value is 0.90 after 4 steps"
        assert Deck.load(deck_dir).findings == [] and build.fits(Deck.load(deck_dir).plain())
        # the editor goes on from the built deck: an op on the new text is applied to the file the build wrote
        status, _ = call(bg.base, "/api/op", {"op": "set_text", "at": "result/title", "text": "Edited after the build",
                                              "expect": "The last value is 0.90 after 4 steps"})
        assert status == 200 and titles(deck_dir)[1] == "Edited after the build"
        assert yamlio.plain(yamlio.load(deck_dir / "deck.yaml"))["slides"][0]["mykey"] == {"kept": True}
        # and that edit is safe from the next build, also when it lands between the build's look and its write
        assert run(deck_dir)["slides"]["status"] == "refused"
        assert call(bg.base, "/api/undo", {})[0] == 200
        upstream.write_text(TABLE, encoding="utf-8")
        look = build._current
        raced = []

        def look_then_edit(folder):
            state = look(folder)
            if not raced and build.fits(state["doc"] or {}):
                raced.append(call(bg.base, "/api/op", {"op": "set_text", "at": "cover/who", "text": "typed meanwhile", "expect": "built by deck.py"})[0])
            return state

        monkeypatch.setattr(build, "_current", look_then_edit)
        report = run(deck_dir, pull=True)
        monkeypatch.setattr(build, "_current", look)
        assert raced == [200]
        assert not report["ok"] and report["slides"]["status"] == "refused"
        plain = Deck.load(deck_dir).plain()
        assert plain["slides"][0]["extras"][1]["text"] == "typed meanwhile"            # the editor's edit is in the file
        assert plain["slides"][1]["title"] == "The last value is 0.90 after 4 steps"   # and the build wrote nothing
        assert "the figures were not redrawn" in report["text"] and "what --pull copied stays copied" in report["text"]


def test_a_deck_without_a_source_keeps_its_deck_yaml(tmp_path: Path, capsys):
    """Weekly decks, imported decks, any deck made before: deck.yaml stays the source, byte for byte."""
    deck_dir = tmp_path / "deck"
    cli.main(["new", str(deck_dir), "--title", "By hand"])
    figure_folder(deck_dir, "bars", None)
    Image.new("RGB", (40, 30), "red").save(tmp_path / "pic.png")
    cache.add_image(deck_dir, tmp_path / "pic.png", "imported", {"presentation": "~/talk.pptx", "part": "ppt/media/image1.png"})
    Image.new("RGB", (40, 30), "blue").save(deck_dir / "figures" / "plain.png")
    ops.commit(Deck.load(deck_dir), [
        {"op": "add_figure", "slide": "first", "src": "figures/bars/figure.png", "id": "bars"},
        {"op": "add_slide", "slide": {"id": "pics", "template": "figure", "title": "Two pictures", "takeaway": "t",
                                      "figures": [{"id": "imported", "src": "figures/imported/figure.png"},
                                                  {"id": "plain", "src": "figures/plain.png"}]}}])
    cache.add_image(deck_dir, tmp_path / "pic.png", "unused", {"presentation": "~/talk.pptx", "part": "ppt/media/image2.png"})
    text = (deck_dir / "deck.yaml").read_bytes()
    report = run(deck_dir, pull=True)
    assert report["ok"], report["text"]
    assert not report["source"] and report["slides"] is None
    assert (deck_dir / "deck.yaml").read_bytes() == text and not (deck_dir / ".livedeck" / "build").exists()
    assert {r["figure"]: r["status"] for r in report["figures"]} == {"bars": "drawn", "imported": "picture only", "unused": "on no slide"}
    assert [(r["what"], r["status"]) for r in report["pulled"]] == [("data/table.csv", "source missing")]
    assert (deck_dir / "figures" / "imported" / "figure.png").read_bytes() == (tmp_path / "pic.png").read_bytes()
    assert run(deck_dir)["figures"][0]["status"] == "unchanged" and (deck_dir / "deck.yaml").read_bytes() == text

    week = tmp_path / "2026-10-15"
    weekly.new_deck(week, previous=False)
    text = (week / "deck.yaml").read_bytes()
    report = run(week)
    assert report["ok"] and report["figures"] == [] and (week / "deck.yaml").read_bytes() == text
    capsys.readouterr()


def test_failures_say_what_was_and_was_not_updated(made):
    deck_dir, upstream = made
    figure_folder(deck_dir, "broken", None, draw="raise SystemExit('this draw.py does not work')\n")
    source = deck_dir / build.SOURCE
    source.write_text(SOURCE.replace('"takeaway": "It rises",', '"takeaway": "It rises"},\n    {"id": "second", "template": "figure", '
                                     '"title": "A figure that cannot be drawn today", "figures": [{"id": "broken", "src": "figures/broken/figure.png"}],'),
                      encoding="utf-8")
    # one figure fails: the slides are written, the other figure is drawn, check names the missing picture, no PDF
    report = run(deck_dir, export=True)
    assert not report["ok"] and report["failed"] == ["a figure could not be drawn", "check found errors"]
    assert {r["figure"]: r["status"] for r in report["figures"]} == {"bars": "drawn", "broken": "failed"}
    assert "this draw.py does not work" in report["figures"][1]["note"]
    assert [e["message"] for e in report["check"]["errors"]] == ["missing figure file figures/broken/figure.png"]
    assert report["export"] is None and not (deck_dir / "build").exists()
    assert "broken: FAILED, the picture is as it was" in report["text"] and "export    not written: a figure could not be drawn" in report["text"]
    assert report["slides"]["status"] == "created" and (deck_dir / "figures" / "bars" / "figure.png").is_file()

    # deck.py fails after --pull copied a table: deck.yaml and the pictures are as they were, and the report says so
    built = (deck_dir / "deck.yaml").read_text(encoding="utf-8")
    picture = (deck_dir / "figures" / "bars" / "figure.png").read_bytes()
    upstream.write_text(NEW_TABLE, encoding="utf-8")
    source.write_text("raise RuntimeError('no such session')\n", encoding="utf-8")
    report = run(deck_dir, pull=True)
    assert not report["ok"] and report["failed"] == ["the slides were not written"]
    assert report["slides"]["status"] == "failed" and "deck.py failed (exit 1)" in report["slides"]["note"] and "no such session" in report["slides"]["note"]
    assert [r["status"] for r in report["pulled"][:1]] == ["copied"] and report["figures"] == [] and report["check"] is None
    assert (deck_dir / "deck.yaml").read_text(encoding="utf-8") == built
    assert (deck_dir / "figures" / "bars" / "figure.png").read_bytes() == picture
    assert "the figures were not redrawn" in report["text"] and "what --pull copied stays copied" in report["text"]

    # a document with an error is not written over a good deck.yaml; a picture this build draws is not such an error
    for body, message in (
            ('import json\nprint(json.dumps({"slides": [{"id": "a", "template": "text"}, {"id": "a", "template": "text"}]}))\n', "duplicate slide id 'a'"),
            ('import json\nprint(json.dumps({"slides": [{"id": "a", "template": "nope"}]}))\n', "unknown template 'nope'"),
            ('import json\nprint(json.dumps({"slides": [{"id": "a", "template": "figure", "figures": [{"id": "f", "src": "figures/none.png"}]}]}))\n',
             "missing figure file figures/none.png"),
            ('print("not a deck")\n', "printed no JSON on its last line"),
            ('print("[1, 2]")\n', "one JSON object with a `slides` list")):
        source.write_text(body, encoding="utf-8")
        report = run(deck_dir)
        assert not report["ok"] and message in report["slides"]["note"], body
        assert (deck_dir / "deck.yaml").read_text(encoding="utf-8") == built
    with pytest.raises(build.BuildError, match="neither a deck.yaml nor a deck.py"):
        build.build(deck_dir / "figures")
    source.write_text("# python: /no/such/python\n" + SOURCE, encoding="utf-8")
    assert "python not found: /no/such/python" in run(deck_dir)["slides"]["note"]
    assert build.source_python(source) == "/no/such/python" and build.source_python(source, "~/x/python").endswith("/x/python")


def test_pull_brings_tables_and_originals_and_keeps_what_it_replaces(tmp_path: Path, capsys):
    deck_dir = tmp_path / "deck"
    cli.main(["new", str(deck_dir)])
    analysis = tmp_path / "analysis"
    analysis.mkdir()
    (analysis / "table.csv").write_text(TABLE, encoding="utf-8")
    # a figure added from a file, its cache built (draw.py redraws the original with the defaults)
    folder = figure_folder(deck_dir, "bars", analysis / "table.csv")
    cache.draw(folder, analysis / "bars.png")
    (folder / "figure.png").write_bytes((analysis / "bars.png").read_bytes())
    (folder / "original.png").write_bytes((analysis / "bars.png").read_bytes())
    cache.update_card(folder, source=cache._source(analysis / "bars.png", sha(analysis / "bars.png")))
    doc = yamlio.load(folder / cache.CARD)
    doc["data"].append({"file": "data/big.npz", "from": str(analysis / "session.nwb"), "rule": "extracted: the trials table"})
    doc["data"].append({"file": "data/gone.csv", "from": str(analysis / "gone.csv"), "rule": "copied"})
    doc["data"].append({"file": "../../outside.csv", "from": str(analysis / "table.csv"), "rule": "copied"})
    yamlio.dump(doc, folder / cache.CARD)
    # a picture with no drawing code, also added from a file
    Image.new("RGB", (40, 30), "red").save(analysis / "photo.png")
    photo = cache.add(deck_dir, [analysis / "photo.png"], leads=False)[0]
    keep = tmp_path / "kept"
    assert [r["status"] for r in cache.pull(deck_dir, keep)] == ["unchanged", "not pulled", "source missing", "not pulled"]
    assert not keep.exists()

    # the pipeline ran again: a new table, a new picture of it, and a new photo
    (analysis / "table.csv").write_text(NEW_TABLE, encoding="utf-8")
    (folder / "data" / "new.csv").write_text(NEW_TABLE, encoding="utf-8")
    old_original = (folder / "original.png").read_bytes()
    (analysis / "bars.png").write_bytes(_drawn_from(folder, NEW_TABLE, tmp_path))
    Image.new("RGB", (40, 30), "green").save(analysis / "photo.png")
    rows = {(r["figure"], r["what"]): r for r in cache.pull(deck_dir, keep)}
    table = rows[("bars", "data/table.csv")]
    assert table["status"] == "copied" and Path(table["kept"]) == keep / "figures" / "bars" / "data" / "table.csv"
    assert Path(table["kept"]).read_text() == TABLE and (folder / "data" / "table.csv").read_text() == NEW_TABLE
    original = rows[("bars", "original")]
    assert original["status"] == "refreshed" and (keep / "figures" / "bars" / "original.png").read_bytes() == old_original
    assert (folder / "original.png").read_bytes() == (analysis / "bars.png").read_bytes()
    assert (folder / "figure.png").read_bytes() == old_original             # figure.* waits for the build's redraw
    assert rows[("bars", "check")]["status"] == "ok"                        # new table and new original agree
    card = cache.read_card(folder)
    assert card["source"]["sha256"] == sha(analysis / "bars.png") and card["refreshed"]["previous_sha256"] and card["check"]["ok"]
    assert card["data"][0]["sha256"] == sha(analysis / "table.csv")
    snap = rows[(photo["id"], "original")]                                  # no code can redraw it: it is its figure too
    assert snap["status"] == "refreshed" and "the new picture is its figure too" in snap["note"]
    assert (deck_dir / photo["src"]).read_bytes() == (analysis / "photo.png").read_bytes()
    assert sorted(p.name for p in (keep / "figures" / photo["id"]).iterdir()) == ["figure.png", "original.png"]
    assert not (tmp_path / "outside.csv").exists() and not (deck_dir.parent / "outside.csv").exists()
    # a table changed but the picture of it was not made again: the check says they differ, and nothing fails
    (analysis / "table.csv").write_text(TABLE, encoding="utf-8")
    rows = {(r["figure"], r["what"]): r for r in cache.pull(deck_dir, tmp_path / "kept2")}
    assert rows[("bars", "data/table.csv")]["status"] == "copied" and rows[("bars", "check")]["status"] == "differs"
    capsys.readouterr()


def _drawn_from(folder: Path, table: str, tmp_path: Path) -> bytes:
    """The picture the folder's draw.py makes of another table, without leaving a trace in the folder."""
    held = (folder / "data" / "table.csv").read_text(encoding="utf-8")
    (folder / "data" / "table.csv").write_text(table, encoding="utf-8")
    try:
        cache.draw(folder, tmp_path / "again.png")
    finally:
        (folder / "data" / "table.csv").write_text(held, encoding="utf-8")
    return (tmp_path / "again.png").read_bytes()


def test_the_stamp_covers_the_data_of_the_deck_and_nothing_else():
    doc = {"livedeck": 1, "slides": [{"id": "a", "boxes": {"title": [1, 2, 3, 4]}, "title": "T"}]}
    assert build.digest(doc) == build.digest({"slides": [{"title": "T", "id": "a", "boxes": {"title": [1.0, 2.0, 3.0, 4.0]}}], "livedeck": 1})
    assert build.digest(doc) == build.digest(dict(doc, meta={"built": {"by": "deck.py", "sha256": "x"}})) == build.digest(dict(doc, meta={}))
    assert build.digest(doc) != build.digest(dict(doc, meta={"title": "A"}))
    assert build.digest(doc) != build.digest({"livedeck": 1, "slides": [{"id": "a", "boxes": {"title": [1, 2, 3, 4.5]}, "title": "T"}]})
    made = build.stamped(doc)
    assert list(made) == ["livedeck", "meta", "slides"] and build.fits(made) and not build.fits(doc)
    assert not build.fits(dict(made, slides=[]))
    assert list(build.stamped({"slides": []})) == ["meta", "slides"] and "built" in build.stamped({"meta": {"title": "x"}, "slides": []})["meta"]
    assert build.differences(made, made) == [] and build.differences(doc, dict(doc, agenda=[{"id": "x", "text": "y"}])) == ['agenda: nothing -> [{"id": "x", "text": "y"}]']
    renamed = build.differences({"slides": [{"id": "cover", "title": "T"}, {"id": "gone", "title": "G"}, {"id": "same", "title": "S"}]},
                                {"slides": [{"id": "making-slides", "title": "T"}, {"id": "same", "title": "S"}, {"id": "mine", "title": "M"}]})
    assert renamed == ["p1 making-slides: slide added (it is cover under another id)", "p3 mine: slide added",
                       "cover: slide removed (it is making-slides now)", "gone: slide removed"]
    many = build.differences({"slides": []}, {"slides": [{"id": f"s{k}"} for k in range(60)]})
    assert len(many) == 60 and many[-1] == "p60 s59: slide added"              # the list leaves nothing out
    body = build.differences({"slides": [{"id": "a", "body": ["one", {"text": "two", "step": 2}], "takeaway": "x", "styles": {"title": {"size": 40}}}]},
                             {"slides": [{"id": "a", "body": ["one", {"text": "two", "step": 3}, "three"], "takeaway": {"text": "y"}, "figures": [{"id": "f", "src": "a.png"}]}]})
    assert body == ['p1 a/body: ["one", {"text": "two", "step": 2}] -> ["one", {"text": "two", "step": 3}, "three"]',
                    "p1 a/takeaway: 'x' -> {\"text\": \"y\"}", 'p1 a/figures: nothing -> [{"id": "f", "src": "a.png"}]',
                    'p1 a/styles: {"title": {"size": 40}} -> nothing']


def test_build_on_the_command_line(made, capsys):
    deck_dir, _ = made
    with pytest.raises(SystemExit) as done:
        cli.main(["build", str(deck_dir), "--no-export", "--no-measure"])
    out = capsys.readouterr().out
    assert done.value.code == 0 and out.rstrip().endswith("built")
    steps = [line.split()[0] for line in out.splitlines() if not line.startswith(" ")]
    assert steps == ["slides", "figure", "check", "lint", "built"]          # in this order: check comes after the figures
    ops.commit(Deck.load(deck_dir), [{"op": "set_text", "at": "cover/title", "text": "Mine", "expect": "A generated deck"}])
    with pytest.raises(SystemExit) as done:
        cli.main(["build", str(deck_dir), "--no-export", "--no-measure"])
    out = capsys.readouterr().out
    assert done.value.code == 1 and "p1 cover/title: 'A generated deck' -> 'Mine'" in out and out.rstrip().endswith("NOT BUILT: deck.yaml was not replaced")
    with pytest.raises(SystemExit) as done:
        cli.main(["build", str(deck_dir), "--no-export", "--no-measure", "--discard-edits", "--json"])
    report = json.loads(capsys.readouterr().out)
    assert done.value.code == 0 and report["ok"] and report["slides"]["status"] == "regenerated" and report["lines"][0].startswith("slides")
    with pytest.raises(SystemExit, match="livedeck build: .* holds neither a deck.yaml nor a deck.py"):
        cli.main(["build", str(deck_dir / "figures"), "--no-export"])


def test_build_measures_lints_and_exports(made, capsys):
    """The whole command with headless Chrome: lint never fails it, the PDF is written once, and lint --measure, export
    and shot leave the deck a build's own."""
    try:
        chrome.find_browser()
    except chrome.ChromeNotFound as error:
        pytest.skip(str(error))
    deck_dir, _ = made
    source = deck_dir / build.SOURCE
    source.write_text(SOURCE.replace("built by deck.py", "a line far too long for the box it was given " * 6), encoding="utf-8")
    with pytest.raises(SystemExit) as done:
        cli.main(["build", str(deck_dir)])
    out = capsys.readouterr().out
    assert done.value.code == 0, out                            # an overflow and a word budget are findings, not failures
    assert "overflow" in out and "export    wrote build/deck.pdf" in out and out.rstrip().endswith("built")
    pdf = deck_dir / "build" / "deck.pdf"
    first = pdf.read_bytes()
    assert first.startswith(b"%PDF") and (deck_dir / ".livedeck" / "layout.json").is_file()
    before = tree(deck_dir)
    report = run(deck_dir, measure=True, export=True)
    assert report["ok"] and report["export"]["status"] == "unchanged" and report["lint"]["measured"] and report["lint"]["errors"] >= 1
    assert tree(deck_dir) == before                             # the second build wrote nothing here either
    quick = run(deck_dir)                                       # without Chrome the last measurement still counts
    assert quick["lint"]["stored"] and not quick["lint"]["measured"] and quick["lint"]["errors"] == report["lint"]["errors"]
    assert "the last measurement (.livedeck/layout.json) is used" in quick["text"]
    for argv in (["lint", str(deck_dir), "--measure"], ["export", str(deck_dir), "-o", str(deck_dir / "build" / "other.pdf")],
                 ["shot", str(deck_dir), "2", "-o", str(deck_dir / "build" / "p2.png")]):
        try:
            cli.main(argv)
        except SystemExit:
            pass
    capsys.readouterr()
    assert build.fits(Deck.load(deck_dir).plain()) and run(deck_dir)["slides"]["status"] == "unchanged"


def test_opening_the_editor_and_selecting_is_not_an_edit(made):
    """The editor's page in a browser: it renders, measures and posts the layout, a click records the selection, the
    page closes.  None of it writes deck.yaml, so the next build is not refused."""
    sync_api = pytest.importorskip("playwright.sync_api")
    deck_dir, _ = made
    run(deck_dir)
    text = (deck_dir / "deck.yaml").read_bytes()
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except sync_api.Error as error:
            try:
                browser = p.chromium.launch(channel="chrome")
            except sync_api.Error:
                pytest.skip(f"Playwright's Chromium is not installed: {str(error).splitlines()[0]}")
        with server.Background(deck_dir) as bg:
            page = browser.new_page(viewport={"width": 1600, "height": 1000})
            page.goto(bg.base + "/")
            page.wait_for_selector('#stage .el[data-el="who"]')
            page.click('#stage .el[data-el="who"]')
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and (call(bg.base, "/api/state")[1].get("state") or {}).get("selection") != "who":
                time.sleep(0.1)
            assert call(bg.base, "/api/state")[1]["state"]["selection"] == "who"
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not (deck_dir / ".livedeck" / "layout.json").is_file():
                time.sleep(0.1)
            assert (deck_dir / ".livedeck" / "layout.json").is_file()         # the page measured the slides and posted them
            page.close()
        browser.close()
    assert (deck_dir / "deck.yaml").read_bytes() == text
    assert build.fits(Deck.load(deck_dir).plain()) and run(deck_dir)["slides"]["status"] == "unchanged"


def test_a_build_exports_what_it_wrote_not_what_a_running_editor_holds(made, capsys):
    """With the deck's editor running, lint and the PDF still come from the files the build wrote: the regenerated
    title, and, after --discard-edits, not the edit the editor had in memory (whose deck carries the same stamp)."""
    pypdf = pytest.importorskip("pypdf")
    try:
        chrome.find_browser()
    except chrome.ChromeNotFound as error:
        pytest.skip(str(error))
    deck_dir, upstream = made
    run(deck_dir)
    with server.Background(deck_dir, port=8930) as bg:
        (deck_dir / ".claude").mkdir()
        port = int(bg.base.rsplit(":", 1)[1])
        (deck_dir / ".claude" / "launch.json").write_text(json.dumps({"configurations": [{"name": "deck", "port": port}]}), encoding="utf-8")
        assert server.find_running(deck_dir) == bg.base
        assert call(bg.base, "/api/deck")[1]["deck"]["slides"][1]["elements"][0]["text"] == "The last value is 0.70 after 3 steps"
        upstream.write_text(NEW_TABLE, encoding="utf-8")
        report = run(deck_dir, pull=True, measure=True, export=True)
        assert report["ok"] and report["export"]["status"] == "wrote" and report["lint"]["measured"], report["text"]
        text = " ".join(page.extract_text() for page in pypdf.PdfReader(report["export"]["pdf"]).pages)
        assert "The last value is 0.90 after 4 steps" in " ".join(text.split()) and "0.70" not in text
        # an edit made in the editor, then --discard-edits with the source unchanged: the editor's copy and the file
        # the build writes have one and the same stamp, and the PDF must still be the file's
        assert call(bg.base, "/api/op", {"op": "set_text", "at": "cover/who", "text": "TYPED IN THE EDITOR", "expect": "built by deck.py"})[0] == 200
        stamp = build.stamp_of(call(bg.base, "/api/deck")[1]["deck"])
        report = run(deck_dir, discard_edits=True, measure=True, export=True, out=deck_dir / "build" / "again.pdf")
        assert report["ok"] and report["slides"]["status"] == "regenerated" and report["slides"]["stamp"] == stamp, report["text"]
        text = " ".join(" ".join(page.extract_text() for page in pypdf.PdfReader(report["export"]["pdf"]).pages).split())
        assert "built by deck.py" in text and "TYPED IN THE EDITOR" not in text
        deadline = time.monotonic() + 5                         # and the editor comes round to the file by its watcher
        while time.monotonic() < deadline and "TYPED" in json.dumps(call(bg.base, "/api/deck")[1]["deck"]["slides"][0]):
            time.sleep(0.1)
        payload = call(bg.base, "/api/deck")[1]
        assert payload["error"] is None and "TYPED" not in json.dumps(payload["deck"]["slides"][0])
    capsys.readouterr()


def by_hand(tmp_path: Path) -> Path:
    """A deck made without a source: `new`, edits through ops, a comment, a YAML date, keys livedeck does not know,
    and one figure folder with drawing code."""
    deck_dir = tmp_path / "talk"
    cli.main(["new", str(deck_dir), "--title", "By hand"])
    figure_folder(deck_dir, "bars", None)
    ops.commit(Deck.load(deck_dir), [
        {"op": "add_figure", "slide": "first", "src": "figures/bars/figure.png", "id": "bars"},
        {"op": "add_slide", "slide": {"id": "free", "template": "free", "title": "A free slide", "mykey": {"kept": [1, 2.5]},
                                      "extras": [{"id": "who", "type": "text", "text": "a note", "box": [64, 252.5, 600, 30], "style": {"size": 18}}]}},
        {"op": "set_meta", "meta": {"x-status": "draft"}}])
    path = deck_dir / "deck.yaml"
    text = path.read_text(encoding="utf-8").replace("meta:\n", "# my own comment\nmeta:\n  date: 2026-10-14\n", 1)
    path.write_text(text + "x-top: {a: 1}\n", encoding="utf-8")
    return deck_dir


def test_init_gives_a_deck_its_source_and_the_next_build_writes_nothing(tmp_path: Path, capsys):
    deck_dir = by_hand(tmp_path)
    before = (deck_dir / "deck.yaml").read_text(encoding="utf-8")
    plain = Deck.load(deck_dir).plain()
    cli.main(["build", str(deck_dir), "--init"])
    out = capsys.readouterr().out
    assert "deck.py and slides.json written: 3 slides as they are, every id and key kept" in out
    assert "deck.yaml marked as built (meta.built); what it replaced is kept in .livedeck/build/" in out
    # deck.yaml: one line more, the stamp; its comment, its date and its layout are as they were
    after = (deck_dir / "deck.yaml").read_text(encoding="utf-8")
    added = [line for line in after.splitlines() if line not in before.splitlines()]
    assert len(added) == 1 and added[0].startswith("  built: {by: deck.py, sha256: ") and len(after.splitlines()) == len(before.splitlines()) + 1
    assert "# my own comment\n" in after and "  date: 2026-10-14\n" in after
    assert build.fits(Deck.load(deck_dir).plain())
    kept = sorted((deck_dir / ".livedeck" / "build").glob("2*/deck.yaml"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == before
    # the source: the fixed slides as data a person can edit, and a script that prints them and says where they are
    script = (deck_dir / "deck.py").read_text(encoding="utf-8")
    assert script.startswith("# fixed: slides.json\n") and 'print(json.dumps(deck))' in script
    fixed = (deck_dir / "slides.json").read_text(encoding="utf-8")
    data = json.loads(fixed)
    assert [s["id"] for s in data["slides"]] == [s["id"] for s in plain["slides"]] == ["title", "first", "free"]     # ids as found
    assert data["slides"][2]["mykey"] == {"kept": [1, 2.5]} and data["x-top"] == {"a": 1} and data["meta"]["x-status"] == "draft"
    assert data["meta"]["date"] == "2026-10-14" and "built" not in data["meta"]
    assert '     "box": [64, 252.5, 600, 30],\n' in fixed and '     "style": {"size": 18}\n' in fixed          # one line each
    # the next build goes through without --discard-edits and writes nothing but the picture that was not there
    report = run(deck_dir)
    assert report["ok"] and report["slides"]["status"] == "unchanged" and [r["status"] for r in report["figures"]] == ["drawn"]
    assert (deck_dir / "deck.yaml").read_text(encoding="utf-8") == after
    snapshot = tree(deck_dir)
    assert run(deck_dir)["ok"] and tree(deck_dir) == snapshot
    # from here it is a generated deck: an editor edit is refused and named against the deck as --init found it...
    ops.commit(Deck.load(deck_dir), [{"op": "set_text", "at": "free/title", "text": "Typed", "expect": "A free slide"}])
    refusal = run(deck_dir)["slides"]
    assert refusal["status"] == "refused" and refusal["against"] == "the last build"
    assert refusal["differs"] == ["p3 free/title: 'A free slide' -> 'Typed'"]
    # ...and the same change in the fixed file makes the build go through again
    (deck_dir / "slides.json").write_text(fixed.replace('"title": "A free slide"', '"title": "Typed"'), encoding="utf-8")
    assert run(deck_dir)["slides"]["status"] == "adopted"
    (deck_dir / "slides.json").write_text(fixed.replace('"title": "A free slide"', '"title": "Typed again"'), encoding="utf-8")
    report = run(deck_dir)
    assert report["slides"]["status"] == "regenerated" and titles(deck_dir)[2] == "Typed again"
    assert Deck.load(deck_dir).plain()["x-top"] == {"a": 1}


def test_init_refuses_and_leaves_nothing_behind(tmp_path: Path, monkeypatch, capsys):
    deck_dir = by_hand(tmp_path)
    before = tree(deck_dir)
    for argv in (["--init", "--pull"], ["--init", "--discard-edits"], ["--init", "--no-export"], ["--init", "-o", "x.pdf"]):
        with pytest.raises(SystemExit, match="--init only writes the deck's source"):
            cli.main(["build", str(deck_dir), *argv])
    with pytest.raises(build.BuildError, match="holds no deck.yaml"):
        build.init(deck_dir / "figures")
    # a source that would not print the deck back is taken away again, and a slides.json that was there is put back
    (deck_dir / "slides.json").write_text("mine\n", encoding="utf-8")
    monkeypatch.setattr(build, "run_source", lambda folder, python=None: {"slides": []})
    with pytest.raises(build.BuildError, match="the deck.py it wrote does not print this deck back"):
        build.init(deck_dir)
    monkeypatch.undo()
    assert (deck_dir / "slides.json").read_text(encoding="utf-8") == "mine\n" and not (deck_dir / "deck.py").exists()
    outside_state = lambda files: {k: v for k, v in files.items() if k != "slides.json" and not k.startswith(".livedeck/")}   # noqa: E731
    assert outside_state(tree(deck_dir)) == outside_state(before)
    # a deck.yaml that does not load: no source
    good = (deck_dir / "deck.yaml").read_text(encoding="utf-8")
    (deck_dir / "deck.yaml").write_text("slides: [\n", encoding="utf-8")
    with pytest.raises(build.BuildError, match="deck.yaml does not load"):
        build.init(deck_dir)
    (deck_dir / "deck.yaml").write_text(good, encoding="utf-8")
    assert not (deck_dir / "deck.py").exists()
    # it goes through; the slides.json that was there is kept; a second --init is refused, as is one on a generated deck
    made = build.init(deck_dir)
    assert (Path(made["kept"]) / "slides.json").read_text(encoding="utf-8") == "mine\n" and (Path(made["kept"]) / "deck.yaml").read_text() == good
    assert made["slides"] == 3 and made["fixed"] == "slides.json" and made["stamp"] == Deck.load(deck_dir).plain()["meta"]["built"]["sha256"]
    with pytest.raises(SystemExit, match="livedeck build --init: talk has a deck.py already"):
        cli.main(["build", str(deck_dir), "--init"])
    capsys.readouterr()
    # two runs in one second never share a keep folder
    first = build.keep_dir(deck_dir)
    first.mkdir(parents=True)
    assert build.keep_dir(deck_dir) != first


def test_init_on_a_weekly_deck_and_on_one_without_meta(tmp_path: Path):
    week = tmp_path / "2026-10-15"
    weekly.new_deck(week, previous=False)
    before = (week / "deck.yaml").read_text(encoding="utf-8")
    build.init(week)
    after = (week / "deck.yaml").read_text(encoding="utf-8")
    assert after.startswith(before.split("livedeck: 1")[0]) and len(after.splitlines()) == len(before.splitlines()) + 1   # its header comment stays
    assert json.loads((week / "slides.json").read_text())["kind"] == "weekly"
    report = run(week)
    assert report["ok"] and report["slides"]["status"] == "unchanged" and (week / "deck.yaml").read_text(encoding="utf-8") == after
    bare = tmp_path / "bare"
    bare.mkdir()
    (bare / "deck.yaml").write_text("livedeck: 1\nslides:\n  - {id: only, template: text, title: No meta at all}\n", encoding="utf-8")
    build.init(bare)
    text = (bare / "deck.yaml").read_text(encoding="utf-8")
    assert text.startswith("livedeck: 1\nmeta:\n  built: {by: deck.py, sha256: ") and "  - {id: only, template: text, title: No meta at all}\n" in text
    assert "meta" not in json.loads((bare / "slides.json").read_text()) and run(bare)["slides"]["status"] == "unchanged"


def test_init_and_an_edit_that_lands_while_it_writes(tmp_path: Path, monkeypatch):
    """An edit of deck.yaml between --init's read and its stamp: no deck.py is left beside an unstamped deck.yaml, no
    stamp is written that does not fit the source, the edit is kept, and nothing is recorded as replaced."""
    deck_dir = by_hand(tmp_path)

    def state() -> tuple:
        plain = Deck.load(deck_dir).plain()
        return ((deck_dir / "deck.py").exists(), (deck_dir / "slides.json").exists(), "built" in plain["meta"],
                plain["slides"][2]["title"], sorted(p.name for p in (deck_dir / ".livedeck").glob("build/*")))

    # the edit lands after the deck was read and the source written, before the stamp
    printed = build.run_source

    def edit_then_print(folder, python=None):
        ops.commit(Deck.load(folder), [{"op": "set_text", "at": "free/title", "text": "Typed meanwhile", "expect": "A free slide"}])
        return printed(folder, python)

    monkeypatch.setattr(build, "run_source", edit_then_print)
    with pytest.raises(build.BuildError, match="deck.yaml changed while its source was written: run --init again"):
        build.init(deck_dir)
    monkeypatch.undo()
    assert state() == (False, False, False, "Typed meanwhile", [])

    # the edit lands between the look at deck.yaml and the write of the stamp: Deck.save() refuses, --init looks again
    save, raced = Deck.save, []

    def edit_then_save(self):
        if not raced:
            raced.append(True)
            ops.commit(Deck.load(deck_dir), [{"op": "set_text", "at": "free/title", "text": "Typed again", "expect": "Typed meanwhile"}])
        return save(self)

    monkeypatch.setattr(Deck, "save", edit_then_save)
    with pytest.raises(build.BuildError, match="deck.yaml changed while its source was written: run --init again"):
        build.init(deck_dir)
    monkeypatch.undo()
    assert raced and state() == (False, False, False, "Typed again", [])

    # anything else that stops it before the stamp is written (an interrupt, once) takes the source back too
    fits, stopped = build.fits, []

    def stop_once(document):
        if not stopped:
            stopped.append(True)
            raise KeyboardInterrupt()
        return fits(document)

    monkeypatch.setattr(build, "fits", stop_once)
    with pytest.raises(KeyboardInterrupt):
        build.init(deck_dir)
    monkeypatch.undo()
    assert stopped and state() == (False, False, False, "Typed again", [])

    # stopped right after the stamp was written: the deck is stamped, so its source stays, and so does the kept copy
    unstamped = (deck_dir / "deck.yaml").read_text(encoding="utf-8")

    def save_then_stop(self):
        save(self)
        raise KeyboardInterrupt()

    monkeypatch.setattr(Deck, "save", save_then_stop)
    with pytest.raises(KeyboardInterrupt):
        build.init(deck_dir)
    monkeypatch.undo()
    assert state()[:4] == (True, True, True, "Typed again") and len(state()[4]) == 1
    assert next((deck_dir / ".livedeck" / "build").glob("2*/deck.yaml")).read_text(encoding="utf-8") == unstamped
    # the source is of the deck as edited: the stamp fits it, and the next build has nothing to write
    assert json.loads((deck_dir / "slides.json").read_text())["slides"][2]["title"] == "Typed again"
    assert build.fits(Deck.load(deck_dir).plain())
    assert Deck.load(deck_dir).plain()["meta"]["built"]["sha256"] == build.digest(build.run_source(deck_dir))
    assert run(deck_dir)["slides"]["status"] == "unchanged"
