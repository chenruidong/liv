"""`livedeck sel` (selection.py, cli.cmd_sel): what the user has selected in the editor, how far the record can be
trusted, and for a figure its cache, draw.py line, data, settings and the command that redraws it; the one-line form
the prompt hook prints."""
import datetime as dt
import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from livedeck import cache, cli, figs, ops, selection, weekly
from livedeck.model import Deck
from livedeck.server import Background

DRAW = '''import argparse, json
from pathlib import Path
from PIL import Image
HERE = Path(__file__).resolve().parent


def draw(out, s, box):
    Image.new("RGB", (400, 300), s["color"]).save(out)


p = argparse.ArgumentParser(); p.add_argument("out"); p.add_argument("--set", default="{}"); p.add_argument("--box", nargs=2, type=float)
a = p.parse_args()
spec = json.loads((HERE / "settings.json").read_text())
values = {k: v.get("value", v.get("default")) for k, v in spec.items()}
values.update(json.loads(a.set))
draw(Path(a.out), values, a.box)
'''
TWO, ONE = "neural-decoding", "neural-raster"            # a slide with two figures (auc: built, time: leads only), one with one


@pytest.fixture
def deck(tmp_path: Path) -> Path:
    return make_deck(tmp_path)


def make_deck(tmp_path: Path, name: str = "2026-11-17") -> Path:
    """A weekly deck with three cached figures: `auc` is built (draw.py draws), `time` and `raster` hold leads only."""
    folder = Path(weekly.new_deck(tmp_path / name)["dir"])
    for name in ("auc", "time", "raster"):
        Image.new("RGB", (400, 300), "white").save(tmp_path / f"{name}.png")
    cache.add(folder, [tmp_path / f"{name}.png" for name in ("auc", "time", "raster")], leads=False)
    built = folder / "figures" / "auc"
    (built / "draw.py").write_text(DRAW)
    cache.write_settings(built, {**cache.read_settings(built), "color": {"value": "white", "default": "white", "label": "paper"}})
    cache.update_card(built, code={"entry": {"file": "pkg/plots.py", "function": "plot_auc", "line": 12}})
    fig = lambda name, **more: {"id": name, "src": f"figures/{name}/figure.png", **more}   # noqa: E731
    ops.commit(Deck.load(folder), [
        {"op": "add_section", "title": "Neural"},
        {"op": "add_point", "section": "neural", "label": "Decoding", "text": "ACC tells the worlds apart.",
         "slide": {"body": ["What we did."], "figures": [fig("auc", step=2), fig("time", step=3)]}},
        {"op": "add_point", "section": "neural", "label": "Raster", "text": "One unit.", "slide": {"figures": [fig("raster")]}},
    ])
    assert {TWO, ONE} <= {s["id"] for s in Deck.load(folder).resolved()["slides"]}
    return folder


@pytest.fixture
def editor(deck: Path):
    """An editor of the deck on a port its launch.json names, as `livedeck serve` runs one."""
    bg = Background(deck, port=8940)
    (deck / ".claude" / "launch.json").write_text(json.dumps({"configurations": [{"name": "t", "port": bg.server.server_port}]}))
    yield bg
    bg.close()


def page(deck: Path, sid: str) -> int:
    return next(s["number"] for s in Deck.load(deck).resolved()["slides"] if s["id"] == sid)


def record(deck: Path, slide, selection=None, step=1, ago: float = 5, **more) -> None:
    """state.json as an editor left it ``ago`` seconds ago."""
    at = (dt.datetime.now().astimezone() - dt.timedelta(seconds=ago)).isoformat(timespec="seconds")
    (deck / ".livedeck").mkdir(exist_ok=True)
    (deck / ".livedeck" / "state.json").write_text(json.dumps({"slide": slide, "step": step, "selection": selection, "at": at, **more}))


def select(bg: Background, slide, selection=None, step=1, ago: float = 5, tab: str = "A", opened: bool = True) -> None:
    """The user selects something in an editor page (``opened``: that page is still open)."""
    if opened and not bg.session.pages.get(tab):
        bg.session.page_stream(tab, True)
    bg.session.set_state({"slide": slide, "step": step, "selection": selection, "tab": tab, "ago": ago * 1000})


def sel(capsys, deck: Path, *options: str) -> tuple[int, str]:
    capsys.readouterr()
    try:
        cli.main(["sel", str(deck), *options])
        code = 0
    except SystemExit as stop:
        code = stop.code
    return code, capsys.readouterr().out


def test_a_selected_figure_with_its_cache_code_data_and_redraw_command(deck: Path, editor: Background, capsys):
    select(editor, TWO, "auc", step=2, ago=90)
    code, out = sel(capsys, deck)
    n = page(deck, TWO)
    assert code == 0
    assert out.startswith(f"selected   p{n} {TWO} / auc, step 2 of 3  (1 min ago; the editor page is open ({editor.base}))")
    for line in ("element    figure  figures/auc/figure.png  op address neural-decoding/auc", "cache      figures/auc/  (built; ",
                 "draw       figures/auc/draw.py:7", "draws      plot_auc ", "data       figures/auc/data", 'color="white"'):
        assert line in out, line
    command = f"{deck}/ld fig {deck} {n} --figure auc --set KEY=VALUE"
    assert f"redraw     {command}   (" in out and "candidates" not in out
    info = json.loads(sel(capsys, deck, "--json")[1])
    assert (info["status"], info["exit"], info["open"], info["editor"], info["source"]) == ("selected", 0, True, editor.base, "editor")
    assert info["slide"] == {"id": TWO, "page": n, "template": "point", "steps": 3, "title": "Neural", "hidden": False,
                             "line": info["slide"]["line"]} and info["slide"]["line"] > 1
    assert info["element"] == {"id": "auc", "kind": "image", "role": "figure", "at": f"{TWO}/auc", "src": "figures/auc/figure.png"}
    assert info["figure"]["redraw"] == command and info["figure"]["redraw_missing"] is None
    assert info["figure"]["cache"]["dir"] == "figures/auc" and info["figure"]["provider"]["data"].endswith("figures/auc/data")
    # what it prints names that one figure for the lookup every command uses (figs.resolve): the page with --figure,
    # and the op address as it stands
    resolved = Deck.load(deck).resolved()
    for key, figure in ((str(n), "auc"), (info["element"]["at"], None)):
        ref = figs.resolve(resolved, key, figure, want="figure", deck_dir=deck)
        assert (ref.slide["id"], ref.el["id"]) == (TWO, "auc"), (key, figure)
    # the command it prints is one that works: the same words, with a setting, redraw the figure
    words = shlex.split(command.replace("KEY=VALUE", 'color="red"'))[1:]
    cli.main([*words, "--dry"])
    assert "drawn in" in capsys.readouterr().out


def test_a_cache_that_was_never_built_gets_no_redraw_command(deck: Path, editor: Background, capsys):
    """`show` prints a redraw hint for a cache holding leads only although `fig` then fails; `sel` says what is missing."""
    select(editor, TWO, "time", step=3)
    code, out = sel(capsys, deck)
    assert code == 0 and "cache      figures/time/  (not built; " in out
    assert "redraw     not possible yet: figures/time/draw.py is not filled in yet" in out and "ID time" in out
    assert "--set KEY=VALUE" not in out and "draw       " not in out
    info = json.loads(sel(capsys, deck, "--json")[1])
    assert info["figure"]["redraw"] is None and "not filled in" in info["figure"]["redraw_missing"]
    with pytest.raises(SystemExit) as stop:                 # and indeed the redraw cannot work
        cli.main(["fig", str(deck), str(page(deck, TWO)), "--figure", "time", "--set", "font_pt=22", "--dry"])
    assert "not filled in yet" in str(stop.value)


def test_no_element_selected_names_the_open_slides_figures(deck: Path, editor: Background, capsys):
    select(editor, ONE, ago=90)
    code, out = sel(capsys, deck)
    assert code == 3
    assert out.startswith(f"slide      p{page(deck, ONE)} {ONE}: no element is selected  (recorded 1 min ago; the editor page is open")
    assert "candidates raster  figures/raster/figure.png   (the only figure on this slide)" in out
    select(editor, TWO, step=2)
    code, out = sel(capsys, deck)
    assert code == 3 and "step 2 of 3: no element is selected" in out
    assert "candidates auc  figures/auc/figure.png\n           time  figures/time/figure.png\n" in out + "\n" and "only figure" not in out
    info = json.loads(sel(capsys, deck, "--json")[1])
    assert info["status"] == "slide" and info["candidates_from"] == "slide" and [c["figure"] for c in info["candidates"]] == ["auc", "time"]


def test_a_text_element(deck: Path, editor: Background, capsys):
    select(editor, TWO, "body.0")
    code, out = sel(capsys, deck)
    assert code == 0 and "element    text (body)  op address neural-decoding/body.0" in out and 'text       "What we did."' in out


def test_a_record_is_current_while_its_page_is_open_and_for_ten_minutes_after(deck: Path, editor: Background, capsys):
    select(editor, TWO, "auc", ago=3 * 3600)                               # selected hours ago, the page still open
    code, out = sel(capsys, deck)
    assert code == 0 and "(3 h ago; the editor page is open" in out
    editor.session.page_stream("A", False)                                 # the page closes
    code, out = sel(capsys, deck)
    assert code == 4 and out.startswith("stale      the editor page that made it is closed, and the record is from 3 h ago (current for 10 min)")
    assert f"last       p{page(deck, TWO)} {TWO} / auc" in out and "candidates auc  figures/auc/figure.png" in out
    assert "ask the user whether they mean the last selection; do not assume it" in out and "redraw" not in out
    select(editor, TWO, "auc", ago=60, tab="B", opened=False)              # closed, but a minute ago
    code, out = sel(capsys, deck)
    assert code == 0 and "(1 min ago; the editor runs" in out and "but the page that made the record is closed)" in out


def test_without_an_editor_the_file_is_read_and_an_old_record_is_stale(deck: Path, capsys):
    record(deck, TWO, "auc", ago=4 * 86400)
    code, out = sel(capsys, deck)
    assert code == 4 and out.startswith("stale      no editor of this deck is running, and the record is from 4 days ago")
    assert "last       " in out and "/ auc" in out
    assert json.loads(sel(capsys, deck, "--json")[1])["source"] == "file"
    record(deck, TWO, "auc", ago=90)
    code, out = sel(capsys, deck)
    assert code == 0 and "(1 min ago; no editor of this deck is running now)" in out and "--figure auc --set KEY=VALUE" in out


def test_a_selection_that_is_gone_is_not_passed_on(deck: Path, editor: Background, capsys):
    select(editor, TWO, "auc")
    ops.commit(Deck.load(deck), [{"op": "remove_element", "at": f"{TWO}/auc"}])
    code, out = sel(capsys, deck)
    assert code == 4 and out.startswith(f"gone       the recorded element 'auc' is no longer on slide {TWO}")
    assert "candidates time  figures/time/figure.png   (the only figure on this slide)" in out and "ask the user which one" in out
    select(editor, "a-slide-that-was-removed", "auc")
    code, out = sel(capsys, deck)
    assert code == 4 and "the recorded slide 'a-slide-that-was-removed' is no longer in the deck" in out
    assert f"p{page(deck, ONE)} {ONE} / raster  figures/raster/figure.png" in out            # the deck's figures


def test_several_elements_selected_at_once(deck: Path, editor: Background, capsys):
    """A drag across the stage (or Shift-click) selects several elements: `sel` names each with its op address, the
    hook's line lists them, and one of them gone makes the record gone, as a single element would."""
    editor.session.page_stream("A", True)
    editor.session.set_state({"slide": TWO, "step": 1, "selection": None, "selections": ["auc", "time", "body"], "tab": "A", "ago": 5000})
    n = page(deck, TWO)
    code, out = sel(capsys, deck)
    assert code == 0 and out.startswith(f"selected   p{n} {TWO} / 3 elements: auc, time, body, step 1 of 3  ("), out
    assert f"element    auc: figure  figures/auc/figure.png  op address {TWO}/auc\n" in out
    assert f"element    time: figure  figures/time/figure.png  op address {TWO}/time\n" in out
    assert f"element    body: group (body)  op address {TWO}/body\n" in out and "redraw" not in out
    info = json.loads(sel(capsys, deck, "--json")[1])
    assert info["status"] == "selected" and info["exit"] == 0 and info["element"] is None and "figure" not in info
    assert [e["at"] for e in info["elements"]] == [f"{TWO}/auc", f"{TWO}/time", f"{TWO}/body"]
    line = sel(capsys, deck, "--hook")[1]
    assert line.startswith(f"livedeck selection: p{n} {TWO} / 3 elements: auc (figure, figures/auc/figure.png), "
                           f"time (figure, figures/time/figure.png), body (body), step 1 of 3, selected "), line
    ops.commit(Deck.load(deck), [{"op": "remove_element", "at": f"{TWO}/time"}])
    code, out = sel(capsys, deck)
    assert code == 4 and out.startswith(f"gone       the recorded element 'time' is no longer on slide {TWO}")


def test_nothing_recorded(deck: Path, capsys):
    code, out = sel(capsys, deck)
    assert code == 5 and out.startswith("none       nothing has been selected in the editor of this deck yet")
    n = page(deck, TWO)
    assert f"candidates p{n} {TWO} / auc  figures/auc/figure.png\n           p{n} {TWO} / time  figures/time/figure.png" in out
    info = json.loads(sel(capsys, deck, "--json")[1])
    assert info["status"] == "none" and info["slide"] is None and info["candidates_from"] == "deck" and len(info["candidates"]) == 3


def test_the_hook_line(deck: Path, editor: Background, capsys):
    """`sel --hook`: one line while an editor runs and the record is current; otherwise nothing; always exit 0."""
    assert sel(capsys, deck, "--hook") == (0, "")                          # nothing recorded yet
    select(editor, TWO, "auc", step=2, ago=90)
    n = page(deck, TWO)
    code, out = sel(capsys, deck, "--hook")
    assert code == 0 and out == (f"livedeck selection: p{n} {TWO} / auc (figure, figures/auc/figure.png), step 2 of 3, selected 1 min ago; "
                                 f"the editor page is open. Details: {deck}/ld sel {deck}\n")
    select(editor, ONE, ago=80)
    assert sel(capsys, deck, "--hook")[1] == (f"livedeck selection: p{page(deck, ONE)} {ONE}, no element selected (figures on it: raster); "
                                             f"recorded 1 min ago; the editor page is open. Details: {deck}/ld sel {deck}\n")
    select(editor, TWO, "auc", ago=3 * 3600)
    assert "selected 3 h ago; the editor page is open" in sel(capsys, deck, "--hook")[1]
    editor.session.page_stream("A", False)                                 # stale: said by `sel`, not passed on with a prompt
    assert sel(capsys, deck, "--hook") == (0, "") and sel(capsys, deck)[0] == 4
    select(editor, TWO, "auc")
    (deck / "deck.yaml").write_text("livedeck: 1\nslides: [")              # a deck that does not load
    assert sel(capsys, deck, "--hook") == (0, "")
    assert sel(capsys, deck.parent / "no-such-deck", "--hook") == (0, "")


def test_the_hook_says_nothing_without_an_editor(deck: Path, capsys):
    record(deck, TWO, "auc", ago=5)
    assert sel(capsys, deck)[0] == 0                                       # `sel` reads the file ...
    assert sel(capsys, deck, "--hook") == (0, "")                          # ... the hook needs someone looking at an editor
    assert sel(capsys, deck, "--hook", "--antigravity") == (0, "{}\n")


def test_the_antigravity_hook_json(deck: Path, editor: Background, capsys, monkeypatch):
    """`sel --hook --antigravity` emits valid PreInvocation JSON and skips mid-turn invocationNum != 0."""
    import io
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"invocationNum": 0})))
    assert sel(capsys, deck, "--hook", "--antigravity") == (0, "{}\n")     # nothing recorded yet
    select(editor, TWO, "auc", step=2, ago=90)
    n = page(deck, TWO)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"invocationNum": 0})))
    code, out = sel(capsys, deck, "--hook", "--antigravity")
    assert code == 0 and json.loads(out) == {"injectSteps": [{"systemMessage": {"systemMessage": (
        f"livedeck selection: p{n} {TWO} / auc (figure, figures/auc/figure.png), step 2 of 3, selected 1 min ago; "
        f"the editor page is open. Details: {deck}/ld sel {deck}")}}]}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"invocationNum": 1})))
    assert sel(capsys, deck, "--hook", "--antigravity") == (0, "{}\n")     # mid-turn model call skipped
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"invocationNum": 0})))
    assert sel(capsys, deck.parent / "no-such-deck", "--hook", "--antigravity") == (0, "{}\n")


def test_the_printed_commands_run_as_they_stand_in_a_path_with_spaces(tmp_path: Path, capsys, monkeypatch):
    """The user's decks live under "MIT Dropbox/Ruidong Chen/...": the redraw command `sel` prints and the command the
    hook's line names are pasted into a shell, so they are quoted."""
    spaced = make_deck(tmp_path, "MIT Dropbox/Ruidong Chen's decks/2026-11-17")
    with Background(spaced, port=8940) as bg:
        (spaced / ".claude" / "launch.json").write_text(json.dumps({"configurations": [{"name": "t", "port": bg.server.server_port}]}))
        select(bg, TWO, "auc", step=2)
        code, out = sel(capsys, spaced)
        redraw = next(line for line in out.splitlines() if line.startswith("redraw     ")).removeprefix("redraw     ").split("   (")[0]
        assert code == 0 and redraw == f"{shlex.quote(str(spaced / 'ld'))} fig {shlex.quote(str(spaced))} {page(spaced, TWO)} --figure auc --set KEY=VALUE"
        assert "'" in redraw or "\\" in redraw, "a path with spaces is quoted"
        run = lambda command: subprocess.run(["/bin/sh", "-c", command], capture_output=True, text=True, cwd="/", stdin=subprocess.DEVNULL)   # noqa: E731
        done = run(redraw.replace("KEY=VALUE", "color=red") + " --dry")
        assert done.returncode == 0 and "drawn in" in done.stdout, done.stdout + done.stderr
        hook = sel(capsys, spaced, "--hook")[1]
        details = hook.strip().split("Details: ", 1)[1]
        done = run(details)
        assert done.returncode == 0 and done.stdout.startswith(f"selected   p{page(spaced, TWO)} {TWO} / auc"), done.stdout + done.stderr
    # a talk deck has no wrapper: this python and source, quoted too
    monkeypatch.setattr("shutil.which", lambda name: None)
    monkeypatch.setattr(cli.sys, "executable", "/opt/my python/bin/python")
    src = Path(cli.__file__).resolve().parents[1]
    (spaced / "ld").unlink()
    assert cli._program(Deck.load(spaced), str(spaced)) == f"PYTHONPATH={shlex.quote(str(src))} '/opt/my python/bin/python' -m livedeck"


def test_a_talk_deck_without_cache_or_provider(tmp_path: Path, capsys, monkeypatch):
    """A talk deck's figures have no cache: `sel` still names the figure, says why no redraw is possible, and the
    commands it prints run as they stand: through the deck's `ld` (`livedeck new` writes one), and in a deck without
    one through `livedeck` where it is installed, else this python and source."""
    (tmp_path / "figs").mkdir()
    Image.new("RGB", (400, 300), "white").save(tmp_path / "figs" / "spikes.png")
    talk = tmp_path / "talk"
    cli.main(["new", str(talk), "--from", str(tmp_path / "figs")])
    record(talk, "spikes", "figure")
    code, out = sel(capsys, talk)
    assert code == 0 and "selected   p2 spikes / figure" in out and "element    figure  figures/spikes.png  op address spikes/figure" in out
    assert "redraw     not possible yet: the figure is not in the figure cache and deck.yaml has no figure_provider" in out
    assert cli._program(Deck.load(talk), "DIR") == "DIR/ld"
    (talk / "ld").unlink()                                                     # a deck made before `new` wrote one
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert cli._program(Deck.load(talk), "DIR") == f"PYTHONPATH={Path(cli.__file__).resolve().parents[1]} {sys.executable} -m livedeck"
    monkeypatch.setattr("shutil.which", lambda name: "/usr/local/bin/livedeck")
    assert cli._program(Deck.load(talk), "DIR") == "livedeck"


def test_resolve_and_ages():
    assert [selection.age(s) for s in (None, 0, 59.9, 60, 3599, 7200, 86400, 3 * 86400)] == [
        "at an unknown time", "0 s ago", "59 s ago", "1 min ago", "59 min ago", "2 h ago", "1 day ago", "3 days ago"]
    slide = {"id": "s", "number": None, "template": "figure", "steps": 1, "title": "T", "hidden": True,
             "elements": [{"id": "f", "kind": "image", "role": "figure", "src": "figures/f.png"}]}
    rec = {"state": {"slide": "s", "step": 1, "selection": "f", "at": "not a time"}, "editor": "http://x", "open": None, "source": "file"}
    info = selection.resolve({"slides": [slide]}, rec)
    assert info["status"] == "stale" and "an older livedeck" in info["why"] and info["age_s"] is None   # no time: never current
    info = selection.resolve({"slides": [slide]}, dict(rec, open=True))
    assert info["status"] == "selected" and selection.where(info) == "s (hidden, no page)"
    assert selection.EXIT == {"selected": 0, "slide": 3, "gone": 4, "stale": 4, "none": 5}
