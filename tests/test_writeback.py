"""`livedeck build --keep-edits` (writeback.py): the edits made in the editor are written into the file deck.py names
as the fixed part of its slides, all of them or none, and deck.yaml from what deck.py then prints.  What is carried
(a text, a box, notes, a style, an element or a slide added or removed, the slides in another order), what is refused
by slide and element (computed by deck.py, made by it, a conflict with a changed source, a kind not supported), the
layout of the fixed file, what every stop leaves behind, an editor open during the build, an op that lands meanwhile."""
import difflib
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from livedeck import build, cli, ops, server, weekly, writeback
from livedeck.model import Deck

FIXED = {"livedeck": 1, "meta": {"title": "A deck with a source"}, "slides": [
    {"id": "cover", "template": "free", "title": "A deck with a source", "boxes": {"title": [64, 150, 800, 70]},
     "extras": [{"id": "who", "type": "text", "text": "typed by hand · in slides.json", "box": [64, 252, 600, 30], "style": {"size": 18}},
                {"id": "rule", "type": "rect", "box": [64, 232, 120, 4], "fill": "accent"}],
     "mykey": {"kept": True}},
    {"id": "result", "template": "free", "title": "What came out",
     "extras": [{"id": "count", "type": "text", "text": "3 sessions", "box": [64, 200, 400, 40]},
                {"id": "note", "type": "text", "text": "a typed remark", "box": [64, 260, 400, 40]}],
     "notes": "say it slowly"}]}

SOURCE = '''# fixed: slides.json
"""A source written by hand: slides.json holds the slides as typed, one text is computed from a table, and one slide
is made for every row of it."""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
rows = [line.split(",") for line in (HERE / "table.csv").read_text().split()[1:]]
deck = json.loads((HERE / "slides.json").read_text(encoding="utf-8"))
slides = {slide["id"]: slide for slide in deck["slides"]}
next(e for e in slides["result"]["extras"] if e["id"] == "count")["text"] = f"{len(rows)} sessions"
for step, value in rows:
    deck["slides"].append({"id": f"row-{step}", "template": "text", "title": f"Step {step} gave {value}"})
if "BOOM" in json.dumps(deck):
    raise SystemExit("this deck.py cannot take BOOM")
print(json.dumps(deck))
'''
TABLE = "step,value\n1,0.2\n2,0.5\n3,0.7\n"


def run(deck_dir: Path, **kw) -> dict:
    """A build without headless Chrome (no measured lint, no PDF)."""
    lines: list[str] = []
    report = build.build(deck_dir, **{"measure": False, "export": False, **kw}, say=lambda step, text: lines.append(f"{step:<9} {text}"))
    report["text"] = "\n".join(lines)
    return report


def edit(deck_dir: Path, *changes: dict) -> None:
    """Edits as the editor makes them: ops, with `expect`, through ops.commit."""
    ops.commit(Deck.load(deck_dir), list(changes))


def files(deck_dir: Path) -> dict:
    """Every file of the folder with its bytes (the lock file aside)."""
    return {str(p.relative_to(deck_dir)): p.read_bytes() for p in sorted(deck_dir.rglob("*")) if p.is_file() and p.name != "lock"}


def changed_lines(before: str, after: str) -> list[str]:
    return [line for line in difflib.unified_diff(before.splitlines(), after.splitlines(), n=0, lineterm="")
            if line[:1] in "+-" and line[:3] not in ("+++", "---")]


def fixed(deck_dir: Path) -> dict:
    return json.loads((deck_dir / "slides.json").read_text(encoding="utf-8"))


def extra(document: dict, slide: str, element: str) -> dict:
    return next(e for e in next(s for s in document["slides"] if s["id"] == slide)["extras"] if e["id"] == element)


@pytest.fixture()
def computed(tmp_path: Path) -> Path:
    """A built deck with a hand-written source: slides.json as `json.dumps(indent=1)` writes it, a deck.py that names
    it, computes result/count from table.csv and makes a slide for every row."""
    deck_dir = tmp_path / "deck"
    deck_dir.mkdir()
    (deck_dir / "slides.json").write_text(json.dumps(FIXED, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    (deck_dir / "table.csv").write_text(TABLE, encoding="utf-8")
    (deck_dir / "deck.py").write_text(SOURCE, encoding="utf-8")
    assert run(deck_dir)["slides"]["status"] == "created"
    return deck_dir


@pytest.fixture()
def inited(tmp_path: Path, capsys) -> Path:
    """A built deck whose source `build --init` wrote: slides.json in --init's own layout."""
    deck_dir = tmp_path / "deck"
    cli.main(["new", str(deck_dir), "--title", "Made by hand"])
    edit(deck_dir, {"op": "add_slide", "slide": dict(FIXED["slides"][0])}, {"op": "add_slide", "slide": dict(FIXED["slides"][1])})
    build.init(deck_dir)
    assert run(deck_dir)["slides"]["status"] == "unchanged"
    capsys.readouterr()
    return deck_dir


BASICS = [{"op": "set_text", "at": "cover/who", "text": "typed in the editor", "expect": "typed by hand · in slides.json"},
          {"op": "set_box", "at": "cover/who", "box": [70, 260.5, 600, 30], "expect": [64, 252, 600, 30]},
          {"op": "set_box", "at": "result/title", "box": [48, 20, 700, 60]},                       # a box pinned: a key added
          {"op": "set_style", "at": "cover/who", "style": {"size": 22}},
          {"op": "set_notes", "slide": "cover", "text": "new notes\non two lines", "expect": ""},  # notes where there were none
          {"op": "set_notes", "slide": "result", "text": "", "expect": "say it slowly"}]            # notes removed


# what BASICS changes in slides.json, line by line: the edited values, the comma a new last key needs, nothing else
CHANGED_LINES = {
    "computed": [                                       # json.dumps(indent=1): a box is four lines
        '-     "text": "typed by hand · in slides.json",', '+     "text": "typed in the editor",',
        "-      64,", "-      252,", "+      70,", "+      260.5,",
        '-      "size": 18', '+      "size": 22',
        "-   }", "+   },", '+   "notes": "new notes\\non two lines\\n"',
        '-   "notes": "say it slowly"', '+   "boxes": {', '+    "title": [', "+     48,", "+     20,", "+     700,", "+     60", "+    ]", "+   }"],
    "inited": [                                         # --init's layout: a box is one line
        '-     "text": "typed by hand · in slides.json",', '-     "box": [64, 252, 600, 30],', '-     "style": {"size": 18}',
        '+     "text": "typed in the editor",', '+     "box": [70, 260.5, 600, 30],', '+     "style": {"size": 22}',
        '-   "mykey": {"kept": true}', '+   "mykey": {"kept": true},', '+   "notes": "new notes\\non two lines\\n"',
        '-   "notes": "say it slowly"', '+   "boxes": {', '+    "title": [48, 20, 700, 60]', "+   }"],
}


@pytest.mark.parametrize("deck", ["computed", "inited"])
def test_keep_writes_a_text_a_box_and_notes_into_the_fixed_file(deck, request):
    """The edits of existing elements go into slides.json, deck.py prints the deck with them, and from then on a plain
    build has nothing to write.  The fixed file changes only in the edited values, in either layout."""
    deck_dir = request.getfixturevalue(deck)
    before = (deck_dir / "slides.json").read_text(encoding="utf-8")
    edit(deck_dir, *BASICS)
    edited = Deck.load(deck_dir).plain()
    untouched = files(deck_dir)
    plain = run(deck_dir)
    assert not plain["ok"] and plain["slides"]["status"] == "refused" and plain["slides"]["fixed"] == "slides.json"
    assert ("Or run the build with --keep-edits: it writes these edits into slides.json (the file deck.py names as the fixed "
            "part of its slides) when every one of them can be carried, and builds.") in plain["text"]
    assert files(deck_dir) == untouched                                        # a plain build still changes nothing

    report = run(deck_dir, keep_edits=True)
    assert report["ok"] and report["failed"] == [] and report["keep"]["status"] == "kept" and report["keep"]["written"]
    assert report["slides"]["status"] == "unchanged"
    page = {s["id"]: k + 1 for k, s in enumerate(edited["slides"])}
    c, r = page["cover"], page["result"]
    assert report["keep"]["edits"] == [
        f"p{c} cover/who: text 'typed by hand · in slides.json' -> 'typed in the editor'",
        f"p{c} cover/who: box [64, 252, 600, 30] -> [70, 260.5, 600, 30]",
        f"p{c} cover/who: style.size 18 -> 22",
        f"p{c} cover/notes: nothing -> 'new notes\\non two lines\\n'",
        f"p{r} result/boxes: nothing -> {{\"title\": [48, 20, 700, 60]}}",
        f"p{r} result/notes: 'say it slowly' -> nothing"]
    assert "keep      6 edits written into slides.json; deck.py prints the deck with them:" in report["text"]
    now = Deck.load(deck_dir).plain()
    assert build.fits(now) and build.digest(now) == build.digest(edited)       # the deck that was edited, now built
    held = fixed(deck_dir)
    assert extra(held, "cover", "who") == {"id": "who", "type": "text", "text": "typed in the editor", "box": [70, 260.5, 600, 30],
                                           "style": {"size": 22}}
    cover, result = (next(s for s in held["slides"] if s["id"] == sid) for sid in ("cover", "result"))
    assert cover["notes"] == "new notes\non two lines\n" and cover["mykey"] == {"kept": True}
    assert result["boxes"] == {"title": [48, 20, 700, 60]} and "notes" not in result
    # only the edited values changed in the file: its other lines, its indent and its key order are as they were
    after = (deck_dir / "slides.json").read_text(encoding="utf-8")
    lines = changed_lines(before, after)
    assert lines == CHANGED_LINES[deck]
    assert [line for line in before.splitlines() if "rule" in line or "accent" in line] == \
           [line for line in after.splitlines() if "rule" in line or "accent" in line]
    # what was replaced is kept, and a build from here on writes nothing
    kept = Path(report["kept"])
    assert (kept / "slides.json").read_text(encoding="utf-8") == before
    assert Deck.from_text((kept / "deck.yaml").read_text(encoding="utf-8"), kept / "deck.yaml").plain() == edited
    built = files(deck_dir)
    again = run(deck_dir)
    assert again["ok"] and again["slides"]["status"] == "unchanged" and again["keep"] is None and files(deck_dir) == built
    nothing = run(deck_dir, keep_edits=True)
    assert nothing["ok"] and nothing["keep"] == {"status": "nothing"} and files(deck_dir) == built
    assert "keep      nothing to keep: deck.yaml holds no edit since the last build" in nothing["text"]


LAYOUTS = {
    "init": lambda data: build.fixed_text(data) + "\n",
    "indent-1": lambda data: json.dumps(data, indent=1, ensure_ascii=False) + "\n",
    "crlf-indent-4-escaped": lambda data: json.dumps(data, indent=4).replace("\n", "\r\n") + "\r\n",
    "tabs-no-final-newline": lambda data: json.dumps(data, indent="\t", ensure_ascii=False),
    "one-line": lambda data: json.dumps(data, ensure_ascii=False),
}


@pytest.mark.parametrize("layout", list(LAYOUTS))
def test_the_fixed_file_keeps_its_layout(layout):
    """update_text changes only the edited values: every other character of the file stays, a new value is written
    the way the file writes such a value, and writing the same file again in its layout gives the same text."""
    write = LAYOUTS[layout]
    text = write(FIXED)
    assert writeback.update_text(text, FIXED) == text                          # nothing to change: not a character moves
    data = json.loads(text)
    cover, result = data["slides"]
    cover["extras"][0]["text"] = 'typed “again” with a "quote" and a \\ backslash'
    cover["extras"][0]["box"][1] = 260.5
    cover["boxes"]["title"] = [48, 20, 700, 60]
    cover["notes"] = "a new key\nwith a line break"
    del cover["mykey"]
    cover["extras"].insert(1, {"id": "new", "type": "text", "text": "an element added", "box": [1, 2, 3, 4], "style": {"size": 20, "color": "ink"}})
    del result["extras"][0]
    result["styles"] = {"title": {"size": 40}}
    data["slides"].append({"id": "more", "template": "text", "title": "A slide added", "body": ["one", {"text": "two", "level": 2}]})
    data["slides"].insert(0, data["slides"].pop(1))                            # result before cover
    out = writeback.update_text(text, data)
    assert json.loads(out) == data and [s["id"] for s in json.loads(out)["slides"]] == ["result", "cover", "more"]
    assert out == write(data) or layout in ("init", "one-line")                # a serializer's own layout comes out exactly
    crlf = "\r\n" in text
    assert ("\n" not in out.replace("\r\n", "")) if crlf else ("\r" not in out)
    assert out.endswith("\n") == text.endswith("\n")
    if layout == "crlf-indent-4-escaped":
        assert "\\u201c" in out and "“" not in out                             # the file escapes non-ASCII: so does a new value
    else:
        assert "“again”" in out
    if layout == "init":                                                       # --init's layout: what fixed_text would write
        assert '   {"id": "new", "type": "text", "text": "an element added", "box": [1, 2, 3, 4], "style": {"size": 20, "color": "ink"}}' \
            not in out and '"style": {"size": 20, "color": "ink"}' in out and '"box": [1, 2, 3, 4],' in out
        assert writeback.update_text(build.fixed_text(FIXED), data) == build.fixed_text(data)
    # a single value changed: a single line of the file changes, whatever the layout
    one = json.loads(text)
    one["slides"][1]["extras"][1]["text"] = "only this"
    lines = changed_lines(text, writeback.update_text(text, one))
    assert len(lines) == 2 or layout == "one-line"
    assert writeback.update_text(out, data) == out


def test_update_text_refuses_what_is_not_json_and_keeps_odd_files_readable():
    with pytest.raises(ValueError):
        writeback.update_text("{not json", {})
    with pytest.raises(ValueError):
        writeback.update_text('{"a": 1} trailing', {"a": 2})
    odd = '﻿{ "a" :1,\n\n      "b":[ 1,2 ,3 ],"c":{}, "c2": [],\n "d": {"x":true,"y":null}}\n'
    out = writeback.update_text(odd, {"a": 1, "b": [1, 5, 3], "c": {"k": [1, {"z": 2}]}, "c2": ["s"], "d": {"y": None, "w": 1.0}, "e": "new"})
    assert json.loads(out[1:]) == {"a": 1, "b": [1, 5, 3], "c": {"k": [1, {"z": 2}]}, "c2": ["s"], "d": {"y": None, "w": 1}, "e": "new"}
    assert out.startswith('﻿{ "a" :1,\n\n      "b":[ 1,5 ,3 ],')            # what stays keeps every character
    assert writeback.update_text('{"a": true}', {"a": 1}) == '{"a": 1}'        # true is not 1


def test_edits_list_every_difference_and_give_the_deck_back():
    base = {"livedeck": 1, "meta": {"title": "T", "built": {"by": "deck.py", "sha256": "x"}}, "slides": [
        {"id": "a", "title": "A", "body": ["one", "two"], "extras": [{"id": "x", "type": "text", "text": "t", "box": [1, 2, 3, 4]},
                                                                     {"id": "y", "type": "rect", "box": [0, 0, 1, 1]}]},
        {"id": "b", "title": "B", "figures": [{"id": "f", "src": "f.png"}]}, {"id": "c", "title": "C"}]}
    now = {"livedeck": 1, "meta": {"title": "T2"}, "slides": [
        {"id": "c", "title": "C"},
        {"id": "a", "title": "A", "body": ["one", "two", "three"], "notes": "n",
         "extras": [{"id": "z", "type": "text", "text": "new"}, {"id": "x", "type": "text", "text": "t!", "box": [1, 2.5, 3, 4.0]}]},
        {"id": "d", "title": "D"}]}
    found = writeback.edits(base, now)
    pages = {"c": 1, "a": 2, "d": 3}
    assert [writeback.describe(e, pages) for e in found] == [
        "meta.title: 'T' -> 'T2'",
        "p3 d: slide added", "b: slide removed", "the slides are in another order: c, a, d",
        "p2 a/body: [\"one\", \"two\"] -> [\"one\", \"two\", \"three\"]", "p2 a/notes: nothing -> 'n'",
        "p2 a/z: added", "p2 a/y: removed", "p2 a/x: text 't' -> 't!'", "p2 a/x: box [1, 2, 3, 4] -> [1, 2.5, 3, 4]"]
    doc = writeback._body(base)
    assert [writeback.apply(doc, e)[0] for e in found] == ["ok"] * len(found) and doc == writeback._body(now)
    assert [writeback.apply(doc, e)[0] for e in found] == ["already"] * len(found)             # a second time: nothing to do
    assert [writeback.unsupported(e) for e in found] == [None] * len(found)
    # an edit applies only where the value it replaces is: its expect
    other = writeback._body(base)
    other["slides"][0]["extras"][0]["text"] = "changed by someone else"
    text = next(e for e in found if e.path[-1] == ("key", "text"))
    assert writeback.apply(other, text) == ("mismatch", "changed by someone else")
    del other["slides"][0]
    assert writeback.apply(other, text) == ("missing", 1)
    # kinds the write-back does not carry
    swapped = writeback.edits(base, dict(base, slides=[dict(base["slides"][0], extras=base["slides"][0]["extras"][::-1]), *base["slides"][1:]]))
    assert [writeback.unsupported(e) for e in swapped] == ["another order of the items of slides.a.extras"]
    points = writeback.edits({"points": [{"id": "p1"}], "slides": []}, {"points": [{"id": "p1"}, {"id": "p2"}], "slides": []})
    assert [writeback.unsupported(e) for e in points] == ["an item added to points"]


def test_all_the_edits_or_none(computed):
    """One edit that cannot be carried keeps every edit out of the source: nothing is written, and the refusal says of
    each edit whether it could be kept and, if not, why."""
    deck_dir = computed
    (deck_dir / "table.csv").write_text(TABLE + "4,0.9\n", encoding="utf-8")
    assert run(deck_dir)["slides"]["status"] == "regenerated"                  # count is now '4 sessions', slides.json says 3
    edit(deck_dir,
         {"op": "set_text", "at": "cover/who", "text": "typed in the editor", "expect": "typed by hand · in slides.json"},
         {"op": "set_text", "at": "result/count", "text": "four sessions", "expect": "4 sessions"},      # computed by deck.py
         {"op": "set_text", "at": "row-2/title", "text": "The second step", "expect": "Step 2 gave 0.5"},  # a slide deck.py makes
         {"op": "set_notes", "slide": "row-4", "text": "made in a loop"})
    doc = Deck.load(deck_dir)                                                  # a kind no op makes: the elements in another order
    doc.doc["slides"][0]["extras"].reverse()
    doc.save()
    before = files(deck_dir)
    report = run(deck_dir, keep_edits=True)
    assert not report["ok"] and report["failed"] == ["the edits were not kept"] and report["slides"] is None and report["kept"] is None
    assert files(deck_dir) == before                                           # nothing was written, not even a kept copy
    keep = report["keep"]
    assert keep["status"] == "refused" and not keep["written"] and keep["why"] == "4 of 5 edits cannot be written into slides.json"
    assert keep["refused"] == [
        {"edit": "p1 cover/extras: another order: rule, who", "why": "kind not supported: another order of the items of slides.cover.extras"},
        {"edit": "p2 result/count: text '4 sessions' -> 'four sessions'",
         "why": "computed by deck.py: slides.json holds '3 sessions' there, not what the last build printed"},
        {"edit": "p4 row-2/title: 'Step 2 gave 0.5' -> 'The second step'",
         "why": "made by deck.py (in a loop or a computation): this slide is not in slides.json"},
        {"edit": "p6 row-4/notes: nothing -> 'made in a loop'",
         "why": "made by deck.py (in a loop or a computation): this slide is not in slides.json"}]
    assert keep["edits"] == ["p1 cover/who: text 'typed by hand · in slides.json' -> 'typed in the editor'"] and keep["already"] == []
    assert report["text"] == "\n".join([
        "keep      refused, nothing was changed: 4 of 5 edits cannot be written into slides.json",
        "          cannot be kept:",
        "            p1 cover/extras: another order: rule, who",
        "                kind not supported: another order of the items of slides.cover.extras",
        "            p2 result/count: text '4 sessions' -> 'four sessions'",
        "                computed by deck.py: slides.json holds '3 sessions' there, not what the last build printed",
        "            p4 row-2/title: 'Step 2 gave 0.5' -> 'The second step'",
        "                made by deck.py (in a loop or a computation): this slide is not in slides.json",
        "            p6 row-4/notes: nothing -> 'made in a loop'",
        "                made by deck.py (in a loop or a computation): this slide is not in slides.json",
        "          can be kept:",
        "            p1 cover/who: text 'typed by hand · in slides.json' -> 'typed in the editor'",
        "          All the edits are kept or none. Undo the ones that cannot be kept in the editor, or carry them into deck.py (and the "
        "files it reads) by hand, and build with --keep-edits again.",
        "          Or run the build with --discard-edits: it replaces deck.yaml and keeps the one that is there now under "
        ".livedeck/build/<time>/deck.yaml.",
        "not done  nothing was changed"])


def test_a_computed_text_the_fixed_file_also_holds_is_caught_by_the_build(computed):
    """slides.json holds '3 sessions' where deck.py computes '3 sessions': the edit can be written there, but deck.py
    then does not print it.  The fixed file is put back, byte for byte, and nothing is kept."""
    deck_dir = computed
    edit(deck_dir, {"op": "set_text", "at": "result/count", "text": "three sessions", "expect": "3 sessions"},
         {"op": "set_text", "at": "result/note", "text": "a remark, edited", "expect": "a typed remark"})
    before = files(deck_dir)
    report = run(deck_dir, keep_edits=True)
    assert not report["ok"] and files(deck_dir) == before and report["kept"] is None
    keep = report["keep"]
    assert keep["why"] == "with the edits written into slides.json, deck.py did not print the deck wanted; slides.json was put back"
    assert keep["refused"] == [{"edit": "p2 result/count: text '3 sessions' -> 'three sessions'",
                                "why": "computed by deck.py: with the edit in slides.json it still prints '3 sessions' there"}]
    assert keep["edits"] == ["p2 result/note: text 'a typed remark' -> 'a remark, edited'"]
    # undone in the editor, the other edit is kept
    edit(deck_dir, {"op": "set_text", "at": "result/count", "text": "3 sessions", "expect": "three sessions"})
    assert run(deck_dir, keep_edits=True)["ok"] and extra(fixed(deck_dir), "result", "note")["text"] == "a remark, edited"
    assert extra(fixed(deck_dir), "result", "count")["text"] == "3 sessions"


def test_a_changed_source_and_editor_edits_in_one_build(computed):
    """The table changed since the last build and the deck was edited: the deck wanted is what deck.py prints now with
    the edits in it.  The box of the element whose text the table changed is kept with that new text (another value of
    the element); an edit of the very value the source changed is a conflict; one the source already holds is kept."""
    deck_dir = computed
    edit(deck_dir, {"op": "set_text", "at": "cover/who", "text": "typed in the editor", "expect": "typed by hand · in slides.json"},
         {"op": "set_box", "at": "result/note", "box": [64, 300, 400, 40], "expect": [64, 260, 400, 40]},
         {"op": "set_box", "at": "result/count", "box": [64, 180, 400, 40], "expect": [64, 200, 400, 40]},
         {"op": "set_style", "at": "result/count", "style": {"size": 30}})
    (deck_dir / "table.csv").write_text(TABLE + "4,0.9\n", encoding="utf-8")   # the source changes: count's text, and a slide more
    # one of the edits is carried by hand meanwhile: the source prints it already
    text = (deck_dir / "slides.json").read_text(encoding="utf-8")
    (deck_dir / "slides.json").write_text(text.replace("typed by hand · in slides.json", "typed in the editor"), encoding="utf-8")
    plain = run(deck_dir)
    assert not plain["ok"] and plain["slides"]["status"] == "refused"          # still not the deck deck.py prints
    report = run(deck_dir, keep_edits=True)
    assert report["ok"] and report["keep"]["status"] == "kept", report["text"]
    assert report["keep"]["edits"] == ["p2 result/count: box [64, 200, 400, 40] -> [64, 180, 400, 40]",
                                       "p2 result/count: style nothing -> {\"size\": 30}",
                                       "p2 result/note: box [64, 260, 400, 40] -> [64, 300, 400, 40]"]
    assert report["keep"]["already"] == ["p1 cover/who: text 'typed by hand · in slides.json' -> 'typed in the editor'"]
    now = Deck.load(deck_dir).plain()
    count = extra(now, "result", "count")
    assert count["text"] == "4 sessions" and count["box"] == [64, 180, 400, 40] and count["style"] == {"size": 30}
    assert extra(now, "result", "note")["box"] == [64, 300, 400, 40]
    assert extra(now, "cover", "who")["text"] == "typed in the editor" and [s["id"] for s in now["slides"]][-1] == "row-4"
    held = extra(fixed(deck_dir), "result", "count")
    assert held["text"] == "3 sessions" and held["box"] == [64, 180, 400, 40]   # the computed text was not written, its box was
    built = files(deck_dir)
    assert run(deck_dir)["slides"]["status"] == "unchanged" and files(deck_dir) == built

    # the value the source itself changed: a conflict, and nothing is written
    edit(deck_dir, {"op": "set_text", "at": "result/count", "text": "four sessions", "expect": "4 sessions"},
         {"op": "set_box", "at": "result/count", "box": [64, 170, 400, 40], "expect": [64, 180, 400, 40]})
    (deck_dir / "table.csv").write_text(TABLE + "4,0.9\n5,1.0\n", encoding="utf-8")
    before = files(deck_dir)
    refused = run(deck_dir, keep_edits=True)
    assert not refused["ok"] and files(deck_dir) == before
    assert refused["keep"]["refused"] == [{
        "edit": "p2 result/count: text '4 sessions' -> 'four sessions'",
        "why": "conflict with a changed source: since the last build the source changed p2 result/count: text '4 sessions' -> '5 sessions'"}]
    assert refused["keep"]["edits"] == ["p2 result/count: box [64, 180, 400, 40] -> [64, 170, 400, 40]"]


def test_every_edit_in_the_source_already_and_a_changed_table(computed):
    """Edits carried into slides.json by hand, and a table that changed: a plain build still refuses (deck.py does not
    print deck.yaml), --keep-edits has nothing to write into the source and builds."""
    deck_dir = computed
    edit(deck_dir, {"op": "set_text", "at": "result/note", "text": "a remark, edited", "expect": "a typed remark"})
    text = (deck_dir / "slides.json").read_text(encoding="utf-8")
    (deck_dir / "slides.json").write_text(text.replace("a typed remark", "a remark, edited"), encoding="utf-8")
    (deck_dir / "table.csv").write_text(TABLE + "4,0.9\n", encoding="utf-8")
    assert not run(deck_dir)["ok"]
    source = (deck_dir / "slides.json").read_bytes()
    report = run(deck_dir, keep_edits=True)
    assert report["ok"] and report["keep"]["edits"] == [] and not report["keep"]["written"]
    assert report["keep"]["already"] == ["p2 result/note: text 'a typed remark' -> 'a remark, edited'"]
    assert "keep      1 edit was in the source already:" in report["text"]
    assert (deck_dir / "slides.json").read_bytes() == source and extra(Deck.load(deck_dir).plain(), "result", "count")["text"] == "4 sessions"
    assert [p.name for p in Path(report["kept"]).iterdir()] == ["deck.yaml"]


def test_elements_and_slides_added_removed_and_moved(inited):
    """The structural edits the editor makes: an element added and one removed, a slide added, duplicated, removed and
    moved.  Each goes into slides.json at its place, and deck.py prints the deck that was edited."""
    deck_dir = inited
    first = [s["id"] for s in Deck.load(deck_dir).plain()["slides"]]
    edit(deck_dir,
         {"op": "set_meta", "meta": {"title": "Retitled in the editor"}},
         {"op": "add_element", "slide": "cover", "element": {"type": "text", "text": "an element added", "box": [64, 300, 300, 30]}},
         {"op": "remove_element", "at": "cover/rule"},
         {"op": "add_slide", "slide": {"id": "added", "template": "text", "title": "A slide added in the editor", "body": ["one", "two"]},
          "after": "cover"},
         {"op": "duplicate_slide", "slide": "result"},
         {"op": "remove_slide", "slide": first[1]},
         {"op": "move_slide", "slide": "result", "to": 0})
    edited = Deck.load(deck_dir).plain()
    order = [s["id"] for s in edited["slides"]]
    assert order == ["result", first[0], "cover", "added", "result-copy"]
    before = (deck_dir / "slides.json").read_text(encoding="utf-8")
    report = run(deck_dir, keep_edits=True)
    assert report["ok"] and report["keep"]["status"] == "kept", report["text"]
    assert report["keep"]["edits"] == [
        "meta.title: 'Made by hand' -> 'Retitled in the editor'",
        "p4 added: slide added", "p5 result-copy: slide added", f"{first[1]}: slide removed",
        "the slides are in another order: " + ", ".join(order),
        "p3 cover/text: added", "p3 cover/rule: removed"]
    now = Deck.load(deck_dir).plain()
    assert build.fits(now) and build.digest(now) == build.digest(edited)
    held = fixed(deck_dir)
    assert [s["id"] for s in held["slides"]] == order
    assert [e["id"] for e in next(s for s in held["slides"] if s["id"] == "cover")["extras"]] == ["who", "text"]
    # the slides that only moved keep their text in the file; the new ones are written as --init writes a slide
    after = (deck_dir / "slides.json").read_text(encoding="utf-8")
    assert after == build.fixed_text(held) + "\n"
    block = lambda text, sid: text[text.index(f'"id": "{sid}"'):].split("\n  }")[0]                  # noqa: E731
    assert block(before, "result") == block(after, "result")
    assert [line for line in before.splitlines() if f'"id": "{first[0]}"' in line] == [line for line in after.splitlines() if f'"id": "{first[0]}"' in line]
    built = files(deck_dir)
    assert run(deck_dir)["slides"]["status"] == "unchanged" and files(deck_dir) == built


def test_an_edit_that_changes_what_deck_py_prints_elsewhere_is_put_back(computed):
    """A slide added after the slides deck.py makes: the fixed file can only hold it before them, so deck.py prints the
    slides in another order than the deck wanted.  Each edit is in what it printed, the deck is not the one wanted:
    the fixed file is put back and nothing is kept."""
    deck_dir = computed
    edit(deck_dir, {"op": "add_slide", "slide": {"id": "last", "template": "text", "title": "A slide after the rows"}, "after": "row-3"},
         {"op": "set_text", "at": "result/note", "text": "a remark, edited", "expect": "a typed remark"})
    before = files(deck_dir)
    report = run(deck_dir, keep_edits=True)
    assert not report["ok"] and files(deck_dir) == before and report["kept"] is None
    keep = report["keep"]
    assert keep["refused"] == [] and keep["also"] == ["the slides are in another order: cover, result, last, row-1, row-2, row-3"]
    assert report["text"].splitlines()[:6] == [
        "keep      refused, nothing was changed: with the edits written into slides.json, deck.py did not print the deck wanted; "
        "slides.json was put back",
        "          every edit is in the deck deck.py then printed, but that deck also differs from the one wanted in:",
        "            the slides are in another order: cover, result, last, row-1, row-2, row-3",
        "          the edits:",
        "            p6 last: slide added",
        "            p2 result/note: text 'a typed remark' -> 'a remark, edited'"]


def test_a_moved_slide_is_refused_when_the_source_changed_its_slides(computed):
    """The slides in another order, and a source that makes another slide than at the last build: a conflict.  And
    the order is refused when the source makes slides the fixed file does not hold (deck.py puts them where it will)."""
    deck_dir = computed
    edit(deck_dir, {"op": "move_slide", "slide": "result", "to": 0})
    before = files(deck_dir)
    report = run(deck_dir, keep_edits=True)                                    # slides.json has two of the five slides
    assert not report["ok"] and files(deck_dir) == before
    assert report["keep"]["refused"] == [{"edit": "the slides are in another order: result, cover, row-1, row-2, row-3",
                                          "why": "made by deck.py (in a loop or a computation): slides.json holds only cover, result of these, "
                                                 "so the place of the others is deck.py's"}]
    (deck_dir / "table.csv").write_text(TABLE + "4,0.9\n", encoding="utf-8")
    report = run(deck_dir, keep_edits=True)
    assert report["keep"]["refused"] == [{"edit": "the slides are in another order: result, cover, row-1, row-2, row-3",
                                          "why": "conflict with a changed source: since the last build the source changed p6 row-4: slide added"}]
    assert files(deck_dir) == before | {"table.csv": (TABLE + "4,0.9\n").encode()}


def test_what_a_stop_leaves_behind(computed, monkeypatch):
    """Whatever stops a keep build, the folder is as it was (the edited deck.yaml, the source and the stamp untouched,
    nothing kept) or the built deck with the changed source and the kept copies: never the one with the other."""
    deck_dir = computed
    edit(deck_dir, {"op": "set_text", "at": "result/note", "text": "a remark, edited", "expect": "a typed remark"})
    before = files(deck_dir)
    real = writeback.run_source

    # deck.py fails before anything is written
    (deck_dir / "deck.py").write_text(SOURCE.replace('if "BOOM"', 'raise SystemExit("broken")\nif "BOOM"'), encoding="utf-8")
    report = run(deck_dir, keep_edits=True)
    assert not report["ok"] and report["failed"] == ["deck.py failed"] and report["keep"] is None
    (deck_dir / "deck.py").write_text(SOURCE, encoding="utf-8")
    assert files(deck_dir) == before

    # deck.py fails on the changed source: the fixed file is put back
    edit(deck_dir, {"op": "set_text", "at": "cover/who", "text": "BOOM", "expect": "typed by hand · in slides.json"})
    edited = files(deck_dir)
    report = run(deck_dir, keep_edits=True)
    assert not report["ok"] and report["failed"] == ["the edits were not kept"] and report["keep"]["status"] == "failed"
    assert "with the edits written into slides.json, deck.py failed (exit 1):\nthis deck.py cannot take BOOM\nslides.json was put back; " \
           "nothing is changed" in report["text"]
    assert files(deck_dir) == edited and report["kept"] is None
    edit(deck_dir, {"op": "set_text", "at": "cover/who", "text": "typed by hand · in slides.json", "expect": "BOOM"})
    assert files(deck_dir) == before

    # an interrupt while deck.py runs on the changed source (the fixed file is written, deck.yaml is not yet)
    seen = {}

    def interrupted(*args, **kw):
        seen["fixed"] = (deck_dir / "slides.json").read_bytes()
        raise KeyboardInterrupt

    monkeypatch.setattr(writeback, "run_source", interrupted)
    with pytest.raises(KeyboardInterrupt):
        writeback.keep(deck_dir, deck_dir / ".livedeck" / "build" / "a-run", generated=real(deck_dir))
    assert b"a remark, edited" in seen["fixed"] and seen["fixed"] != before["slides.json"]       # it was written
    assert files(deck_dir) == before and not (deck_dir / ".livedeck" / "build" / "a-run").exists()

    # an error of the file system while deck.yaml is written
    monkeypatch.setattr(writeback, "run_source", real)
    monkeypatch.setattr(Deck, "save", lambda self: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(build.BuildError, match="the edits were not kept: disk full"):
        writeback.keep(deck_dir, deck_dir / ".livedeck" / "build" / "a-run")
    monkeypatch.undo()
    assert files(deck_dir) == before and not (deck_dir / ".livedeck" / "build" / "a-run").exists()

    # a stop right after deck.yaml is written: the built deck, the changed source, the kept copies
    monkeypatch.setattr(writeback, "_remember", lambda deck_dir: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        writeback.keep(deck_dir, deck_dir / ".livedeck" / "build" / "a-run")
    monkeypatch.undo()
    now = Deck.load(deck_dir).plain()
    assert build.fits(now) and extra(now, "result", "note")["text"] == "a remark, edited"
    assert extra(fixed(deck_dir), "result", "note")["text"] == "a remark, edited"
    kept = deck_dir / ".livedeck" / "build" / "a-run"
    assert (kept / "slides.json").read_bytes() == before["slides.json"] and (kept / "deck.yaml").read_bytes() == before["deck.yaml"]
    built = files(deck_dir)
    report = run(deck_dir)                                                     # and the next build has nothing to write
    assert report["ok"] and report["slides"]["status"] == "unchanged"
    assert {k: v for k, v in files(deck_dir).items() if not k.endswith("last.yaml")} == {k: v for k, v in built.items() if not k.endswith("last.yaml")}


def test_a_kill_between_the_two_writes_is_finished_by_a_second_keep(computed, tmp_path: Path):
    """The one state a kill can leave that is neither of the two: the fixed file holds the edits, deck.yaml is still the
    edited one.  A second keep build finds every edit in the source already and writes deck.yaml; with a table that
    changed as well, too."""
    import shutil
    deck_dir = computed
    edit(deck_dir, {"op": "set_text", "at": "result/note", "text": "a remark, edited", "expect": "a typed remark"},
         {"op": "set_notes", "slide": "cover", "text": "new notes"})
    twin = tmp_path / "twin"
    shutil.copytree(deck_dir, twin)
    assert run(twin, keep_edits=True)["keep"]["written"]
    shutil.copyfile(twin / "slides.json", deck_dir / "slides.json")            # as if the build had been killed right here
    (deck_dir / "table.csv").write_text(TABLE + "4,0.9\n", encoding="utf-8")
    source = (deck_dir / "slides.json").read_bytes()
    assert not run(deck_dir)["ok"]
    report = run(deck_dir, keep_edits=True)
    assert report["ok"] and report["keep"]["edits"] == [] and not report["keep"]["written"] and len(report["keep"]["already"]) == 2
    now = Deck.load(deck_dir).plain()
    assert build.fits(now) and extra(now, "result", "note")["text"] == "a remark, edited" and extra(now, "result", "count")["text"] == "4 sessions"
    assert (deck_dir / "slides.json").read_bytes() == source and run(deck_dir)["slides"]["status"] == "unchanged"


def test_an_op_that_lands_while_the_edits_are_kept_is_refused(computed, monkeypatch):
    """An edit made in the editor between the keep build's read of deck.yaml and its write: it was in no list anyone
    saw, so nothing is kept.  The write of deck.yaml is refused (Deck.save), the fixed file is taken back, the folder
    is as it was with that edit in deck.yaml, and the build says to build again."""
    deck_dir = computed
    edit(deck_dir, {"op": "set_text", "at": "result/note", "text": "a remark, edited", "expect": "a typed remark"})
    source = (deck_dir / "slides.json").read_bytes()
    real, calls = writeback.run_source, []

    def run_and_edit(*args, **kw):
        calls.append((deck_dir / "slides.json").read_bytes())
        if len(calls) == 2:                                                    # the run on the changed source
            edit(deck_dir, {"op": "set_text", "at": "cover/who", "text": "typed meanwhile", "expect": "typed by hand · in slides.json"})
        return real(*args, **kw)

    monkeypatch.setattr(writeback, "run_source", run_and_edit)
    monkeypatch.setattr(build, "run_source", run_and_edit)
    report = run(deck_dir, keep_edits=True)
    monkeypatch.undo()
    assert not report["ok"] and report["failed"] == ["the edits were not kept"] and report["kept"] is None
    assert report["keep"]["status"] == "refused" and report["keep"]["edits"] == [] and not report["keep"]["written"]
    assert report["text"].splitlines()[0] == (
        "keep      refused, nothing was changed: deck.yaml changed while its edits were being kept (an edit landed meanwhile), so nothing "
        "was kept: build again to see the edits it holds now")
    assert len(calls) == 2 and calls[1] != source and b"a remark, edited" in calls[1]             # the source was written, then
    assert (deck_dir / "slides.json").read_bytes() == source                                     # put back, byte for byte
    now = Deck.load(deck_dir).plain()
    assert not build.fits(now) and extra(now, "cover", "who")["text"] == "typed meanwhile" and extra(now, "result", "note")["text"] == "a remark, edited"
    assert not [p for p in (deck_dir / ".livedeck" / "build").iterdir() if p.name != "last.yaml" and (p / "slides.json").exists()]
    # the next plain build lists both edits; the next keep writes both
    plain = run(deck_dir)
    assert plain["slides"]["differs"] == ["p1 cover/who: text 'typed by hand · in slides.json' -> 'typed meanwhile'",
                                         "p2 result/note: text 'a typed remark' -> 'a remark, edited'"]
    report = run(deck_dir, keep_edits=True)
    assert report["ok"] and report["keep"]["edits"] == plain["slides"]["differs"]
    assert run(deck_dir)["slides"]["status"] == "unchanged"


def call(base: str, path: str, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, headers={"X-Livedeck": "1", "Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as error:
        return error.code, None


def test_the_editor_is_open_during_a_keep_build(computed):
    """Edits made through a running editor's op route, a keep build beside it, and the editor afterwards: it shows the
    built deck, its next op lands on it, and the next build names that op alone."""
    deck_dir = computed

    def shown(bg, slide: int, element: str) -> str:
        return next(e for e in call(bg.base, "/api/deck")[1]["deck"]["slides"][slide]["elements"] if e["id"] == element)["text"]

    with server.Background(deck_dir) as bg:
        assert call(bg.base, "/api/op", {"op": "set_text", "at": "cover/who", "text": "typed in the editor", "expect": "typed by hand · in slides.json"})[0] == 200
        assert call(bg.base, "/api/op", {"op": "set_notes", "slide": "result", "text": "said in the editor", "expect": "say it slowly"})[0] == 200
        report = run(deck_dir, keep_edits=True)
        assert report["ok"] and len(report["keep"]["edits"]) == 2
        stamp = Deck.load(deck_dir).plain()["meta"]["built"]["sha256"]
        deadline = time.monotonic() + 5                                        # the editor's watcher reloads the built file
        while time.monotonic() < deadline and ((call(bg.base, "/api/deck")[1]["deck"].get("meta") or {}).get("built") or {}).get("sha256") != stamp:
            time.sleep(0.1)
        assert call(bg.base, "/api/deck")[1]["deck"]["meta"]["built"]["sha256"] == stamp and shown(bg, 0, "who") == "typed in the editor"
        assert call(bg.base, "/api/op", {"op": "set_text", "at": "cover/who", "text": "typed after the build", "expect": "typed in the editor"})[0] == 200
        plain = run(deck_dir)
        assert not plain["ok"] and plain["slides"]["differs"] == ["p1 cover/who: text 'typed in the editor' -> 'typed after the build'"]
        report = run(deck_dir, keep_edits=True)
        assert report["ok"] and report["keep"]["edits"] == ["p1 cover/who: text 'typed in the editor' -> 'typed after the build'"]
    assert extra(fixed(deck_dir), "cover", "who")["text"] == "typed after the build"
    assert next(s for s in fixed(deck_dir)["slides"] if s["id"] == "result")["notes"] == "said in the editor"
    assert run(deck_dir)["slides"]["status"] == "unchanged"


def test_keep_needs_a_fixed_file_and_a_last_build(computed, tmp_path: Path):
    deck_dir = computed
    edit(deck_dir, {"op": "set_text", "at": "result/note", "text": "a remark, edited", "expect": "a typed remark"})
    before = files(deck_dir)

    def refused(first_line: str) -> str:
        (deck_dir / "deck.py").write_text(SOURCE.replace("# fixed: slides.json\n", first_line), encoding="utf-8")
        report = run(deck_dir, keep_edits=True)
        assert not report["ok"] and report["keep"]["status"] == "refused" and report["keep"]["refused"] == []
        mine = ("deck.py", "list.json")                                        # what this test itself writes
        assert {k: v for k, v in files(deck_dir).items() if k not in mine} == {k: v for k, v in before.items() if k not in mine}
        return report["keep"]["why"]

    assert refused("") == (
        "deck.py does not say which file holds the slides it does not compute, so --keep-edits has nowhere to write. Name that file in a "
        "comment on one of the first five lines of deck.py, `# fixed: slides.json` (a JSON file in deck.yaml's format that deck.py reads "
        "and prints), and build with --keep-edits again.")
    plain = run(deck_dir)
    assert plain["slides"]["fixed"] is None and "--keep-edits" not in plain["text"]              # no fixed file: not offered
    (tmp_path / "outside.json").write_text("{}", encoding="utf-8")
    assert refused("# fixed: ../outside.json\n") == \
        "`# fixed: ../outside.json` in deck.py names a file outside the deck folder: --keep-edits writes only inside it"
    assert refused("# fixed: gone.json\n") == "`# fixed: gone.json` in deck.py names a file that is not there"
    assert refused("# fixed: table.csv\n") == \
        "`# fixed: table.csv` in deck.py names a file that is not .json: --keep-edits writes a JSON file in deck.yaml's format"
    (deck_dir / "list.json").write_text("[1, 2]", encoding="utf-8")
    assert refused("# fixed: list.json\n") == \
        "list.json does not hold a deck (one JSON object in deck.yaml's format): nothing can be written into it"
    (deck_dir / "list.json").write_text("{not json", encoding="utf-8")
    assert refused("# fixed: list.json\n").startswith("list.json is not JSON (")
    (deck_dir / "list.json").unlink()
    (deck_dir / "deck.py").write_text(SOURCE, encoding="utf-8")
    assert files(deck_dir) == before

    # no copy of the last build on this machine: the source still prints the deck it built, so that is the last build
    last = deck_dir / ".livedeck" / "build" / "last.yaml"
    held = last.read_bytes()
    last.unlink()
    assert writeback.keep(deck_dir, tmp_path / "kept-1")["edits"] == ["p2 result/note: text 'a typed remark' -> 'a remark, edited'"]
    # ... but not when the source changed as well: what was edited cannot be told from what the source changed
    edit(deck_dir, {"op": "set_text", "at": "cover/who", "text": "typed in the editor", "expect": "typed by hand · in slides.json"})
    (deck_dir / "table.csv").write_text(TABLE + "4,0.9\n", encoding="utf-8")
    last.unlink()
    result = writeback.keep(deck_dir, tmp_path / "kept-2")
    assert result["status"] == "refused" and result["why"].startswith("what was edited since the last build cannot be told: the last build's copy")
    assert not (tmp_path / "kept-2").exists() and held
    # a deck.yaml no build made
    doc = Deck.load(deck_dir)
    del doc.doc["meta"]["built"]
    doc.save()
    assert writeback.keep(deck_dir, tmp_path / "kept-3")["why"] == \
        "deck.yaml was not made by a build (it has no meta.built), so there is no last build to tell its edits from"


def test_a_fixed_file_in_a_protected_folder_is_not_written(tmp_path: Path):
    """`protect` names folders livedeck never writes into: a fixed file there is refused, and stays as it is."""
    deck_dir = tmp_path / "deck"
    (deck_dir / "live").mkdir(parents=True)
    data = dict(FIXED, protect=["live"])
    (deck_dir / "live" / "slides.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
    (deck_dir / "deck.py").write_text('# fixed: live/slides.json\nimport json\nprint(json.dumps(json.load(open("live/slides.json"))))\n', encoding="utf-8")
    assert run(deck_dir)["slides"]["status"] == "created"
    edit(deck_dir, {"op": "set_text", "at": "cover/who", "text": "typed in the editor", "expect": "typed by hand · in slides.json"})
    before = files(deck_dir)
    report = run(deck_dir, keep_edits=True)
    assert not report["ok"] and report["keep"]["status"] == "refused" and files(deck_dir) == before
    assert report["keep"]["why"].startswith("`# fixed: live/slides.json` in deck.py: ") and "protect" in report["keep"]["why"]
    # the same file in a folder that is not protected: written, and its copy kept under the same path
    edit(deck_dir, {"op": "set_text", "at": "cover/who", "text": "typed by hand · in slides.json", "expect": "typed in the editor"})
    (deck_dir / "live" / "slides.json").write_text(json.dumps(FIXED, indent=1), encoding="utf-8")
    assert run(deck_dir)["slides"]["status"] == "regenerated"
    edit(deck_dir, {"op": "set_text", "at": "cover/who", "text": "typed in the editor", "expect": "typed by hand · in slides.json"})
    report = run(deck_dir, keep_edits=True)
    assert report["ok"] and report["keep"]["fixed"] == "live/slides.json"
    assert json.loads((deck_dir / "live" / "slides.json").read_text())["slides"][0]["extras"][0]["text"] == "typed in the editor"
    assert (Path(report["kept"]) / "live" / "slides.json").read_text() == json.dumps(FIXED, indent=1)


def test_keep_writes_the_fixed_file_with_its_own_line_endings(computed):
    """Through the whole keep build, not only the text function: a fixed file with CRLF line endings and no final
    newline keeps both, byte for byte, and only the edited line differs."""
    deck_dir = computed
    path = deck_dir / "slides.json"
    crlf = path.read_bytes().rstrip(b"\n").replace(b"\n", b"\r\n")
    path.write_bytes(crlf)
    assert run(deck_dir)["slides"]["status"] == "unchanged"                    # the same data: nothing to build
    edit(deck_dir, {"op": "set_text", "at": "result/note", "text": "a remark, edited", "expect": "a typed remark"},
         {"op": "add_slide", "slide": {"id": "added", "template": "text", "title": "A slide added", "body": ["one"]}, "after": "cover"})
    assert run(deck_dir, keep_edits=True)["ok"]
    after = path.read_bytes()
    assert b"\n" not in after.replace(b"\r\n", b"") and not after.endswith(b"\n") and after.count(b"\r\n") == crlf.count(b"\r\n") + 8
    old, new = crlf.split(b"\r\n"), after.split(b"\r\n")
    assert [line for line in old if line not in new] == [b'     "text": "a typed remark",']
    assert json.loads(after)["slides"][1] == {"id": "added", "template": "text", "title": "A slide added", "body": ["one"]}
    assert run(deck_dir)["slides"]["status"] == "unchanged"


def test_the_kinds_an_op_makes_that_are_not_carried(inited, tmp_path: Path):
    """The editor's ops that end in a kind the write-back does not carry: an agenda item added, removed or moved, and
    in a weekly deck a point or a section added, removed or moved.  Each is refused by name and nothing is written;
    the first agenda of a deck is a key added, and is carried."""
    deck_dir = inited
    two = [{"id": "intro", "text": "Intro"}, {"id": "results", "text": "Results"}]
    edit(deck_dir, {"op": "set_agenda", "agenda": two})
    report = run(deck_dir, keep_edits=True)
    assert report["ok"] and report["keep"]["edits"] == ['agenda: nothing -> [{"id": "intro", "text": "Intro"}, {"id": "results", "text"…']
    edit(deck_dir, {"op": "set_agenda", "agenda": [{"id": "intro", "text": "Introduction"}, *two[1:], {"id": "more", "text": "More"}]})
    before = files(deck_dir)
    report = run(deck_dir, keep_edits=True)
    assert not report["ok"] and files(deck_dir) == before
    assert report["keep"]["refused"] == [{"edit": "agenda.more: added", "why": "kind not supported: an item added to agenda"}]
    assert report["keep"]["edits"] == ["agenda.intro.text: 'Intro' -> 'Introduction'"]         # a changed value of an item is carried
    edit(deck_dir, {"op": "set_agenda", "agenda": [{"id": "results", "text": "Results"}, {"id": "intro", "text": "Intro"}]})
    assert run(deck_dir, keep_edits=True)["keep"]["refused"] == [
        {"edit": "agenda: another order: results, intro", "why": "kind not supported: another order of the items of agenda"}]

    week = tmp_path / "2026-10-15"
    weekly.new_deck(week, previous=False)
    build.init(week)
    assert run(week)["ok"]
    section = Deck.load(week).plain()["sections"][0]["id"]
    edit(week, {"op": "add_point", "section": section, "label": "A point"})
    before = files(week)
    report = run(week, keep_edits=True)
    assert not report["ok"] and files(week) == before
    assert [r["why"] for r in report["keep"]["refused"]] == [f"kind not supported: an item added to sections.{section}.points"]
    assert len(report["keep"]["edits"]) == 1 and report["keep"]["edits"][0].endswith(": slide added")     # the point's slide could be


def test_keep_and_pull_in_one_build(tmp_path: Path):
    """--keep-edits with --pull: the edits are written first (so a refused keep changes nothing, not even a table),
    then the table is pulled and deck.yaml is made again from the source with the edits in it.  For the two edits
    tried here it makes no difference whether the changed table arrives through --pull in this build or is in the
    folder already: the box of the element whose text it changes is kept either way, with the same deck and the same
    fixed file; an edit of the text it computes is refused either way, with another reason.  (A value deck.py
    computes only once the new table is there does differ: docs/CONTRACT.md §6.)"""
    import shutil
    from test_build import NEW_TABLE, figure_folder
    upstream = tmp_path / "analysis" / "table.csv"
    upstream.parent.mkdir()
    upstream.write_text(TABLE, encoding="utf-8")
    deck_dir = tmp_path / "deck"
    figure_folder(deck_dir, "bars", upstream)
    (deck_dir / "slides.json").write_text(json.dumps(FIXED, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    (deck_dir / "deck.py").write_text(SOURCE.replace('HERE / "table.csv"', 'HERE / "figures" / "bars" / "data" / "table.csv"'), encoding="utf-8")
    assert run(deck_dir)["slides"]["status"] == "created"
    edit(deck_dir, {"op": "set_box", "at": "result/count", "box": [64, 180, 400, 40], "expect": [64, 200, 400, 40]})
    upstream.write_text(NEW_TABLE, encoding="utf-8")
    there = tmp_path / "there"                                                 # a twin whose folder holds the new table already
    shutil.copytree(deck_dir, there)
    (there / "figures" / "bars" / "data" / "table.csv").write_text(NEW_TABLE, encoding="utf-8")

    report = run(deck_dir, keep_edits=True, pull=True)                         # the table arrives through --pull, after the keep
    assert report["ok"] and report["keep"]["edits"] == ["p2 result/count: box [64, 200, 400, 40] -> [64, 180, 400, 40]"]
    assert [r["status"] for r in report["pulled"] if r["what"] == "data/table.csv"] == ["copied"]
    assert report["slides"]["status"] == "regenerated"
    assert [line[:9].strip() for line in report["text"].splitlines() if line[:9].strip()][:3] == ["keep", "pull", "slides"]
    other = run(there, keep_edits=True)                                        # the table is in the folder already
    assert other["ok"] and other["keep"]["edits"] == report["keep"]["edits"] and other["slides"]["status"] == "unchanged"
    for folder in (deck_dir, there):                                           # the same deck and the same source either way
        count = extra(Deck.load(folder).plain(), "result", "count")
        assert count["text"] == "4 sessions" and count["box"] == [64, 180, 400, 40] and extra(fixed(folder), "result", "count")["box"] == [64, 180, 400, 40]
        assert run(folder)["slides"]["status"] == "unchanged"
    assert build.digest(Deck.load(deck_dir).plain()) == build.digest(Deck.load(there).plain())
    assert (deck_dir / "slides.json").read_bytes() == (there / "slides.json").read_bytes()

    # an edit of the text the table computes is refused either way, and nothing is written; the reason differs
    upstream.write_text(NEW_TABLE + "5,1.0\n", encoding="utf-8")
    (there / "figures" / "bars" / "data" / "table.csv").write_text(NEW_TABLE + "5,1.0\n", encoding="utf-8")
    why = {}
    for folder in (deck_dir, there):
        edit(folder, {"op": "set_text", "at": "result/count", "text": "four sessions", "expect": "4 sessions"})
        before = files(folder)
        refused = run(folder, keep_edits=True, pull=folder is deck_dir)
        assert not refused["ok"] and files(folder) == before and len(refused["keep"]["refused"]) == 1
        why[folder.name] = refused["keep"]["refused"][0]["why"]
    assert why == {"deck": "computed by deck.py: slides.json holds '3 sessions' there, not what the last build printed",
                   "there": "conflict with a changed source: since the last build the source changed p2 result/count: text '4 sessions' -> "
                            "'5 sessions'"}
    assert (deck_dir / "figures" / "bars" / "data" / "table.csv").read_text(encoding="utf-8") == NEW_TABLE   # refused before the pull


def test_the_plain_list_and_the_keep_list_read_the_same_and_leave_nothing_out(inited, tmp_path: Path):
    """A keep follows a list someone has seen, so the refusal of a plain build and the keep build print each edit the
    same way (a long text from where it parts, a box as a box), and the plain list of a deck a build made is never cut:
    an edit past line 40 is listed too."""
    deck_dir = inited
    long = ("A long note that begins the same way before and after the edit, so that a list which cut both sides at sixty "
            "characters would show nothing of what changed.")
    edit(deck_dir, {"op": "set_notes", "slide": "cover", "text": long})
    assert run(deck_dir, keep_edits=True)["ok"]
    edit(deck_dir, {"op": "set_notes", "slide": "cover", "text": long + " And one sentence more.", "expect": long},
         {"op": "set_box", "at": "cover/title", "box": [48, 20, 700, 60], "expect": [64, 150, 800, 70]},     # a box kept in `boxes`
         {"op": "set_style", "at": "cover/who", "style": {"size": 22}},
         *[{"op": "add_element", "slide": "result", "element": {"type": "text", "text": f"element {k}", "box": [10, 10 * k, 100, 9]}}
           for k in range(45)])
    plain = run(deck_dir)
    listed = plain["slides"]["differs"]
    page = {s["id"]: k + 1 for k, s in enumerate(Deck.load(deck_dir).plain()["slides"])}
    c = page["cover"]
    assert listed[:3] == [f"p{c} cover/title: box [64, 150, 800, 70] -> [48, 20, 700, 60]", f"p{c} cover/who: style.size 18 -> 22",
                          f"p{c} cover/notes: '…of what changed.' -> '…of what changed. And one sentence more.'"]
    assert len(listed) == 48 and listed[-1].endswith("/text-45: added")
    shown = plain["text"].split("          Put these edits")[0]
    assert all(f"            {line}\n" in shown for line in listed) and "more" not in shown.replace("one sentence more", "")
    report = run(deck_dir, keep_edits=True)
    assert report["ok"] and report["keep"]["edits"] == listed                  # the same lines, in the same order
    assert all(f"            {line}\n" in report["text"] for line in listed)

    # a deck.yaml no build made cannot be kept: only there the printed list is cut short, and it says so
    other = tmp_path / "other"
    other.mkdir()
    (other / "deck.py").write_text('# fixed: slides.json\nimport json\nprint(json.dumps({"livedeck": 1, "slides": [{"id": "only", "template": "text", "title": "T"}]}))\n',
                                   encoding="utf-8")
    (other / "deck.yaml").write_text("livedeck: 1\nslides:\n" + "".join(f"  - {{id: s{k}, template: text, title: Slide {k}}}\n" for k in range(60)),
                                     encoding="utf-8")
    report = run(other)
    assert not report["ok"] and len(report["slides"]["differs"]) == 61 and not report["slides"]["stamped"]
    assert "            ... and 21 more, not shown: `livedeck build --json` lists every one (slides.differs)" in report["text"]
    assert report["text"].count(": slide added") == 40


def test_keep_runs_deck_py_with_the_python_given(computed, tmp_path: Path):
    """--python, and the `# python:` line of deck.py, reach every run of deck.py a keep build makes: the first look, the
    run on the changed source, and the build's own."""
    import sys
    deck_dir = computed
    log = tmp_path / "runs.log"
    wrapper = tmp_path / "its-python"
    wrapper.write_text(f'#!/bin/sh\necho run >> "{log}"\nWB_PYTHON=1 exec "{sys.executable}" "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    needs = SOURCE.replace("import json\n", 'import json\nimport os\nif not os.environ.get("WB_PYTHON"):\n    raise SystemExit("this deck.py needs its own python")\n', 1)
    (deck_dir / "deck.py").write_text(needs, encoding="utf-8")
    edit(deck_dir, {"op": "set_text", "at": "result/note", "text": "a remark, edited", "expect": "a typed remark"})
    before = files(deck_dir)
    report = run(deck_dir, keep_edits=True)                                    # livedeck's own python: deck.py fails
    assert not report["ok"] and report["failed"] == ["deck.py failed"] and "this deck.py needs its own python" in report["text"]
    report = run(deck_dir, keep_edits=True, python="/no/such/python")
    assert not report["ok"] and "python not found: /no/such/python" in report["text"]
    assert files(deck_dir) == before and not log.exists()
    report = run(deck_dir, keep_edits=True, python=str(wrapper))
    assert report["ok"] and report["keep"]["edits"] == ["p2 result/note: text 'a typed remark' -> 'a remark, edited'"]
    assert log.read_text().splitlines() == ["run"] * 3                         # the first look, the changed source, the build
    assert extra(fixed(deck_dir), "result", "note")["text"] == "a remark, edited"
    # the same through the line in deck.py, with no flag
    (deck_dir / "deck.py").write_text(needs.replace("# fixed: slides.json\n", f"# fixed: slides.json\n# python: {wrapper}\n"), encoding="utf-8")
    edit(deck_dir, {"op": "set_text", "at": "result/note", "text": "edited again", "expect": "a remark, edited"})
    report = run(deck_dir, keep_edits=True)
    assert report["ok"] and len(report["keep"]["edits"]) == 1 and log.read_text().splitlines() == ["run"] * 6
    assert run(deck_dir)["slides"]["status"] == "unchanged"


def test_a_deck_with_check_errors_is_not_kept(computed, monkeypatch):
    """The deck with the edits has a check error (a figure whose file is not there): deck.py printed the deck wanted,
    but a deck with errors is not written.  It lands on the first side of the take-back: the fixed file, written for
    the run, is put back, and the folder is as it was, nothing kept.  With the error gone the same edits are kept."""
    from PIL import Image
    deck_dir = computed
    edit(deck_dir, {"op": "set_text", "at": "result/note", "text": "a remark, edited", "expect": "a typed remark"},
         {"op": "add_figure", "slide": "cover", "src": "figures/missing.png"})
    assert [f.message for f in Deck.load(deck_dir).findings if f.level == "error"] == ["missing figure file figures/missing.png"]
    before = files(deck_dir)
    real, seen = writeback.run_source, []

    def watched(*args, **kw):
        seen.append((deck_dir / "slides.json").read_bytes())
        return real(*args, **kw)

    monkeypatch.setattr(writeback, "run_source", watched)
    report = run(deck_dir, keep_edits=True)
    monkeypatch.undo()
    assert not report["ok"] and report["failed"] == ["the edits were not kept"] and report["keep"]["status"] == "failed"
    assert report["keep"]["note"] == ("the deck with these edits has 1 error(s), so the edits are not kept and nothing is changed:\n"
                                      "  cover: missing figure file figures/missing.png")
    assert len(seen) == 1 and b"figures/missing.png" in seen[0] and seen[0] != before["slides.json"]   # written for the run ...
    assert files(deck_dir) == before and report["kept"] is None                                    # ... and put back: as it was
    assert not build.fits(Deck.load(deck_dir).plain())
    (deck_dir / "figures").mkdir()
    Image.new("RGB", (40, 30), "white").save(deck_dir / "figures" / "missing.png")
    report = run(deck_dir, keep_edits=True)
    assert report["ok"] and len(report["keep"]["edits"]) == 2 and build.fits(Deck.load(deck_dir).plain())
    assert fixed(deck_dir)["slides"][0]["figures"] == [{"id": "figure", "src": "figures/missing.png"}]


def test_keep_edits_on_the_command_line(inited, capsys):
    deck_dir = inited
    with pytest.raises(SystemExit, match="--keep-edits and --discard-edits answer the same question in opposite ways: give one of them"):
        cli.main(["build", str(deck_dir), "--keep-edits", "--discard-edits"])
    with pytest.raises(SystemExit, match="livedeck build --init only writes the deck's source"):
        cli.main(["build", str(deck_dir), "--init", "--keep-edits"])
    edit(deck_dir, {"op": "set_text", "at": "cover/who", "text": "typed in the editor", "expect": "typed by hand · in slides.json"})
    with pytest.raises(SystemExit) as done:
        cli.main(["build", str(deck_dir), "--no-export", "--no-measure"])
    out = capsys.readouterr().out
    assert done.value.code == 1 and "Or run the build with --keep-edits: it writes these edits into slides.json" in out
    with pytest.raises(SystemExit) as done:
        cli.main(["build", str(deck_dir), "--keep-edits", "--no-export", "--no-measure"])
    out = capsys.readouterr().out
    assert done.value.code == 0 and out.splitlines()[0] == "keep      1 edit written into slides.json; deck.py prints the deck with it:"
    assert out.splitlines()[-1].startswith("built; what it replaced is kept in .livedeck/build/")
    with pytest.raises(SystemExit) as done:
        cli.main(["build", str(deck_dir), "--keep-edits", "--no-export", "--no-measure", "--json"])
    report = json.loads(capsys.readouterr().out)
    assert done.value.code == 0 and report["keep"] == {"status": "nothing"} and report["slides"]["status"] == "unchanged"


def test_keep_in_a_deck_without_a_source_and_in_a_weekly_deck(tmp_path: Path, capsys):
    plain = tmp_path / "plain"
    cli.main(["new", str(plain), "--title", "No deck.py"])
    report = run(plain, keep_edits=True)
    assert report["ok"] and report["keep"] == {"status": "nothing"}
    assert "keep      deck.yaml is this deck's source (it has no deck.py): every edit is kept as it is made" in report["text"]
    week = tmp_path / "2026-10-15"
    weekly.new_deck(week, previous=False)
    build.init(week)
    assert run(week)["ok"]
    slide = Deck.load(week).plain()["slides"][0]["id"]
    edit(week, {"op": "set_notes", "slide": slide, "text": "said at the meeting"})
    report = run(week, keep_edits=True)
    assert report["ok"] and report["keep"]["edits"] == [f"p1 {slide}/notes: nothing -> 'said at the meeting'"]
    assert json.loads((week / "slides.json").read_text())["slides"][0]["notes"] == "said at the meeting"
    assert run(week)["slides"]["status"] == "unchanged"
