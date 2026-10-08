"""Figures for agents: slides by page, protected folders, and redraws through a figure provider (figs.py, `fig`)."""
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest
from PIL import Image

from livedeck import cli, figs
from livedeck.httpbase import HttpError
from livedeck.model import Deck
from livedeck.server import Session

# A provider in the deck folder: draws a 200 x 100 white image with a black bar `w` px wide (setting `w`, default 10).
PROVIDER = '''\
import json, os, sys
from pathlib import Path
from PIL import Image, ImageDraw

def draw(out, w=10):
    im = Image.new("RGB", (200, 100), "white")
    ImageDraw.Draw(im).rectangle([20, 30, 20 + int(w) - 1, 59], fill="black")
    im.save(out)

cmd, rest = sys.argv[1], sys.argv[2:]
if cmd == "list":
    print(json.dumps({"figures": ["bar.png"]}))
elif cmd == "info":
    print(json.dumps({"name": rest[0], "entry": {"file": __file__, "line": 9, "code": "draw(out, w=10)"},
                      "functions": [{"name": "draw", "file": __file__, "line": 5}], "data": None,
                      "settings": [{"name": "w", "default": 10, "value": 10}]}))
elif cmd == "draw":
    settings = json.loads(rest[rest.index("--set") + 1]) if "--set" in rest else {}
    if rest[0] != "bar.png":
        sys.exit(f"cannot draw {rest[0]}")
    if os.environ.get("EDIT_WHILE_DRAWING"):    # someone edits deck.yaml while the figure is being drawn
        deck = Path("deck.yaml")
        deck.write_text(deck.read_text().replace("title: A talk", "title: Edited meanwhile"))
    draw(rest[1], **settings)
    print("drawing done")             # noise before the JSON line is allowed
    print(json.dumps({"out": rest[1]}))
elif cmd == "edit":
    target = Path("code") / "bar.py"
    target.parent.mkdir(exist_ok=True)
    created = not target.exists()
    target.write_text("# copy")
    print(json.dumps({"path": str(target.resolve()), "line": 1, "copied_from": "/elsewhere/bar.py" if created else None}))
'''

DECK = """\
livedeck: 1
protect: [protected]
figure_provider: {{python: {python}, script: provider.py}}
slides:
  - id: title
    template: title
    title: A talk
  - id: hidden
    template: text
    hidden: true
    title: Not counted
    body: [x]
  - id: bars
    template: figure
    title: One bar says it all
    figures:
      - {{id: bar, src: figures/bar.png, source: provider.py}}
    takeaway: So what?
"""


def sha1(path: Path) -> str:
    return hashlib.sha1(Path(path).read_bytes()).hexdigest()


def run(capsys, *argv) -> str:
    cli.main(list(argv))
    return capsys.readouterr().out


@pytest.fixture
def deck_dir(tmp_path: Path) -> Path:
    """A deck whose only figure is a link into the protected folder, drawn there by the provider (w = 10)."""
    (tmp_path / "provider.py").write_text(PROVIDER)
    (tmp_path / "protected").mkdir()
    (tmp_path / "figures").mkdir()
    Image.new("RGB", (200, 100), "white").save(tmp_path / "protected" / "bar.png")
    run_provider = [sys.executable, str(tmp_path / "provider.py"), "draw", "bar.png", str(tmp_path / "protected" / "bar.png")]
    assert os.spawnv(os.P_WAIT, sys.executable, run_provider) == 0
    os.symlink("../protected/bar.png", tmp_path / "figures" / "bar.png")
    (tmp_path / "deck.yaml").write_text(DECK.format(python=sys.executable), encoding="utf-8")
    return tmp_path


def test_find_slide_by_id_page_and_figure(deck_dir: Path):
    resolved = Deck.load(deck_dir).resolved()
    assert figs.find_slide(resolved, "bars")["id"] == "bars"
    assert figs.find_slide(resolved, "2")["id"] == "bars"            # the hidden slide has no page number
    assert figs.find_slide(resolved, "p2")["id"] == "bars"
    assert figs.find_slide(resolved, "bar")["id"] == "bars"           # figure id, stem, file name or src
    assert figs.find_slide(resolved, "figures/bar.png")["id"] == "bars"
    with pytest.raises(figs.FigError, match="pages 1-2; slides: title, hidden, bars"):
        figs.find_slide(resolved, "7")
    with pytest.raises(figs.FigError, match="has no figure"):
        figs.pick_figure(figs.find_slide(resolved, "1"), "1")


def test_show_by_page_prints_file_link_and_provider(deck_dir: Path, capsys):
    out = run(capsys, "show", str(deck_dir), "2")
    assert out.startswith("bars  (figure, page 2, 1 step(s), deck.yaml line 13)")
    assert "file      link -> ../protected/bar.png (200x100 px" in out and "[protected" in out
    assert "draws     draw provider.py:5" in out and "settings  w=10" in out
    assert "redraw    livedeck fig " in out
    data = json.loads(run(capsys, "show", str(deck_dir), "bars", "--json", "--no-provider"))
    assert data["line"] == 13 and data["figures"][0]["file"]["link"] == "../protected/bar.png"
    assert "provider" not in data["figures"][0]


def test_guard_refuses_writes_into_protected_folders(deck_dir: Path):
    roots = figs.protected_roots(Deck.load(deck_dir))
    entry = deck_dir / "figures" / "bar.png"
    figs.guard(deck_dir, roots, entry)                                # replacing the link itself is fine
    with pytest.raises(figs.FigError, match="protected folder"):
        figs.guard(deck_dir, roots, entry, follow=True)               # writing through it is not
    with pytest.raises(figs.FigError, match="protected folder"):
        figs.guard(deck_dir, roots, deck_dir / "protected" / "new.png")


def test_upload_never_lands_in_a_protected_folder(deck_dir: Path):
    data = "data:image/png;base64," + __import__("base64").b64encode((deck_dir / "protected" / "bar.png").read_bytes()).decode()
    s = Session(deck_dir)
    other = Image.new("RGB", (5, 5), "red")
    other.save(deck_dir / "red.png")
    red = "data:image/png;base64," + __import__("base64").b64encode((deck_dir / "red.png").read_bytes()).decode()
    assert s.upload({"name": "bar.png", "data": data})["path"] == "figures/bar.png"      # same bytes: nothing written
    assert s.upload({"name": "bar.png", "data": red})["path"] == "figures/bar-2.png"     # a new file beside the link
    assert sha1(deck_dir / "protected" / "bar.png") != sha1(deck_dir / "red.png")
    (deck_dir / "figures" / "bar-2.png").unlink()
    os.rename(deck_dir / "figures", deck_dir / "figures-old")
    os.symlink("protected", deck_dir / "figures")                       # the whole folder linked into protected
    with pytest.raises(HttpError, match="protected folder"):
        s.upload({"name": "new.png", "data": red})
    assert not (deck_dir / "protected" / "new.png").exists()


def test_fig_redraws_swaps_the_link_and_undo_restores_it(deck_dir: Path, capsys):
    original = sha1(deck_dir / "protected" / "bar.png")
    out = run(capsys, "fig", str(deck_dir), "2", "--set", "w=30")
    assert "drawn in" in out and "with w=30 (before: none)" in out
    assert "the settings: 600 of 20,000 px changed (3.0%), all inside x 30-49, y 30-59" in out
    assert "against the current file: 600 of 20,000 px changed" in out and "already differs" not in out
    assert "replaced a link to ../protected/bar.png" in out
    dest = deck_dir / "figures" / "bar.png"
    assert not dest.is_symlink() and Image.open(dest).getpixel((40, 40)) == (0, 0, 0)
    assert sha1(deck_dir / "protected" / "bar.png") == original                 # the link's target never written
    fig = Deck.load(deck_dir).plain()["slides"][2]["figures"][0]
    assert fig["recipe"] == {"set": {"w": 30}} and fig["source"] == "provider.py"
    assert "recipe: {set: {w: 30}}" in (deck_dir / "deck.yaml").read_text()
    history = figs.history_dir(deck_dir, {"src": "figures/bar.png"})
    assert history.parent == deck_dir / ".livedeck" / "figs" and history.name.startswith("bar-")
    assert (history / "diff.png").exists() and (history / "001.json").exists()
    assert not list(history.glob(".*"))                                         # no temporary draws left

    out = run(capsys, "fig", str(deck_dir), "bars", "--set", "w=40")          # a second redraw keeps the first one too
    assert "(before: w=30)" in out and "replaced the previous file" in out
    assert Deck.load(deck_dir).plain()["slides"][2]["figures"][0]["recipe"] == {"set": {"w": 40}}

    run(capsys, "fig", str(deck_dir), "2", "--undo")
    assert Image.open(dest).getpixel((55, 40)) == (255, 255, 255) and Image.open(dest).getpixel((45, 40)) == (0, 0, 0)
    assert Deck.load(deck_dir).plain()["slides"][2]["figures"][0]["recipe"] == {"set": {"w": 30}}
    out = run(capsys, "fig", str(deck_dir), "2", "--undo")
    assert "restored the link to ../protected/bar.png; recipe: none" in out
    assert dest.is_symlink() and os.readlink(dest) == "../protected/bar.png"
    assert "recipe" not in Deck.load(deck_dir).plain()["slides"][2]["figures"][0]
    with pytest.raises(SystemExit, match="nothing to undo"):
        cli.main(["fig", str(deck_dir), "2", "--undo"])


def test_fig_dry_run_and_settings(deck_dir: Path, capsys):
    before = (deck_dir / "deck.yaml").read_text()
    out = run(capsys, "fig", str(deck_dir), "bar", "--set", "w=12", "--dry")
    history = figs.history_dir(deck_dir, {"src": "figures/bar.png"})
    assert "(dry run: nothing replaced)" in out and f"drawn file: .livedeck/figs/{history.name}/dry.png" in out
    assert (deck_dir / "figures" / "bar.png").is_symlink() and (deck_dir / "deck.yaml").read_text() == before
    out = run(capsys, "fig", str(deck_dir), "2", "--set", "w=10")               # the same pixels as the file
    assert "the settings: no pixel changed" in out and "against the current file: no pixel changed" in out
    out = run(capsys, "fig", str(deck_dir), "2", "--reset")
    assert "with no settings (before: w=10)" in out
    assert "recipe" not in Deck.load(deck_dir).plain()["slides"][2]["figures"][0]
    assert figs.parse_settings(["a=2", "b=[1, 2]", "c=Unit 315", "d=null"]) == {"a": 2, "b": [1, 2], "c": "Unit 315", "d": None}
    with pytest.raises(figs.FigError, match="KEY=VALUE"):
        figs.parse_settings(["nonsense"])


def test_fig_edit_asks_the_provider(deck_dir: Path, capsys):
    out = run(capsys, "fig", str(deck_dir), "2", "--edit")
    assert out.startswith("edit code/bar.py:1 (copied from /elsewhere/bar.py)\nthen: livedeck fig ")
    assert "(already in the overlay)" in run(capsys, "fig", str(deck_dir), "2", "--edit")


def test_fig_refuses_a_linked_figures_folder_and_a_changed_file(deck_dir: Path, capsys):
    run(capsys, "fig", str(deck_dir), "2", "--set", "w=30")
    Image.new("RGB", (200, 100), "blue").save(deck_dir / "figures" / "bar.png")      # someone else changed it since
    with pytest.raises(SystemExit, match="changed since the redraw"):
        cli.main(["fig", str(deck_dir), "2", "--undo"])
    run(capsys, "fig", str(deck_dir), "2", "--undo", "--force")
    assert (deck_dir / "figures" / "bar.png").is_symlink()

    os.rename(deck_dir / "figures", deck_dir / "figures-old")
    os.symlink("protected", deck_dir / "figures")
    before = (deck_dir / "deck.yaml").read_text(), sha1(deck_dir / "protected" / "bar.png")
    with pytest.raises(SystemExit, match="protected folder"):
        cli.main(["fig", str(deck_dir), "2", "--set", "w=50"])
    assert ((deck_dir / "deck.yaml").read_text(), sha1(deck_dir / "protected" / "bar.png")) == before


def test_fig_keeps_a_free_text_recipe(deck_dir: Path, capsys):
    text = (deck_dir / "deck.yaml").read_text().replace("source: provider.py}", "source: provider.py, recipe: drawn by hand}")
    (deck_dir / "deck.yaml").write_text(text)
    run(capsys, "fig", str(deck_dir), "2", "--set", "w=20")
    assert Deck.load(deck_dir).plain()["slides"][2]["figures"][0]["recipe"] == {"note": "drawn by hand", "set": {"w": 20}}
    run(capsys, "fig", str(deck_dir), "2", "--undo")
    assert Deck.load(deck_dir).plain()["slides"][2]["figures"][0]["recipe"] == "drawn by hand"


def test_fig_with_a_relative_deck_folder(deck_dir: Path, capsys, monkeypatch):
    monkeypatch.chdir(deck_dir.parent)
    assert "draws     draw provider.py:5" in run(capsys, "show", deck_dir.name, "2")
    assert "replaced a link to ../protected/bar.png" in run(capsys, "fig", deck_dir.name, "2", "--set", "w=30")
    assert Image.open(deck_dir / "figures" / "bar.png").getpixel((45, 40)) == (0, 0, 0)


def test_fig_keeps_an_edit_made_while_it_draws(deck_dir: Path, capsys, monkeypatch):
    monkeypatch.setenv("EDIT_WHILE_DRAWING", "1")
    run(capsys, "fig", str(deck_dir), "2", "--set", "w=30")
    slides = Deck.load(deck_dir).plain()["slides"]
    assert slides[0]["title"] == "Edited meanwhile" and slides[2]["figures"][0]["recipe"] == {"set": {"w": 30}}


def test_two_figures_with_one_file_name_keep_separate_histories(deck_dir: Path, capsys):
    (deck_dir / "figures" / "alt").mkdir()
    Image.new("RGB", (200, 100), "white").save(deck_dir / "figures" / "alt" / "bar.png")
    text = (deck_dir / "deck.yaml").read_text() + "  - id: alt\n    template: figure\n    title: The other bar\n" \
        "    figures:\n      - {id: bar2, src: figures/alt/bar.png}\n    takeaway: Again\n"
    (deck_dir / "deck.yaml").write_text(text)
    run(capsys, "fig", str(deck_dir), "2", "--set", "w=30")
    run(capsys, "fig", str(deck_dir), "alt", "--set", "w=40")
    assert "restored the link" in run(capsys, "fig", str(deck_dir), "2", "--undo")
    assert os.readlink(deck_dir / "figures" / "bar.png") == "../protected/bar.png"
    assert Image.open(deck_dir / "figures" / "alt" / "bar.png").getpixel((55, 40)) == (0, 0, 0)     # still w=40
    assert Deck.load(deck_dir).plain()["slides"][3]["figures"][0]["recipe"] == {"set": {"w": 40}}
    assert "restored the file" in run(capsys, "fig", str(deck_dir), "alt", "--undo")


def test_a_failed_swap_leaves_no_history(deck_dir: Path, capsys):
    os.chmod(deck_dir / "figures", 0o555)
    try:
        with pytest.raises(SystemExit, match="could not replace figures/bar.png"):
            cli.main(["fig", str(deck_dir), "2", "--set", "w=30"])
    finally:
        os.chmod(deck_dir / "figures", 0o755)
    history = figs.history_dir(deck_dir, {"src": "figures/bar.png"})
    assert not list(history.glob("*.json")) and not list(history.glob(".*"))
    assert "recipe" not in Deck.load(deck_dir).plain()["slides"][2]["figures"][0]
    with pytest.raises(SystemExit, match="nothing to undo"):
        cli.main(["fig", str(deck_dir), "2", "--undo"])


def test_protect_matches_folders_not_spellings(deck_dir: Path):
    if not (deck_dir / "PROTECTED").exists():
        pytest.skip("the temporary folder is on a case-sensitive volume")
    (deck_dir / "deck.yaml").write_text((deck_dir / "deck.yaml").read_text().replace("protect: [protected]", "protect: [PROTECTED]"))
    with pytest.raises(figs.FigError, match="protected folder"):
        figs.guard(deck_dir, figs.protected_roots(Deck.load(deck_dir)), deck_dir / "protected" / "new.png")


def test_compare_16_bit_and_unreadable_images(tmp_path: Path):
    a, b = Image.new("I;16", (4, 3), 5000), Image.new("I;16", (4, 3), 5000)
    b.putpixel((2, 1), 6000)
    a.save(tmp_path / "a.png")
    b.save(tmp_path / "b.png")
    d = figs.compare(tmp_path / "a.png", tmp_path / "b.png")
    assert (d["changed"], d["bbox"]) == (1, [2, 1, 3, 2])
    figs.before_after(tmp_path / "a.png", tmp_path / "b.png", d["bbox"], tmp_path / "sheet.png")
    (tmp_path / "broken.png").write_bytes(b"")
    assert figs.compare(tmp_path / "broken.png", tmp_path / "b.png")["before"] is None


def test_fig_option_mistakes(deck_dir: Path):
    slide = figs.find_slide(Deck.load(deck_dir).resolved(), "bars")
    with pytest.raises(figs.FigError, match="has no figure 'nope'"):
        figs.pick_figure(slide, "bar", "nope")
    with pytest.raises(SystemExit, match="--edit only copies"):
        cli.main(["fig", str(deck_dir), "2", "--edit", "--set", "w=3"])


def test_fig_reports_provider_failures(deck_dir: Path):
    text = (deck_dir / "deck.yaml").read_text().replace("src: figures/bar.png,", "src: figures/bar.png, recipe: {name: other.png},")
    (deck_dir / "deck.yaml").write_text(text)
    with pytest.raises(SystemExit, match="cannot draw other.png"):
        cli.main(["fig", str(deck_dir), "2", "--set", "w=5"])
    (deck_dir / "deck.yaml").write_text(text.replace("figure_provider", "unused_provider"))
    with pytest.raises(SystemExit, match="no `figure_provider`"):
        cli.main(["fig", str(deck_dir), "2"])


def test_check_reports_bad_protect_and_provider(tmp_path: Path):
    (tmp_path / "deck.yaml").write_text("livedeck: 1\nprotect: [missing, 3]\nfigure_provider: {python: /no/python}\nslides: []\n")
    found = [(f.level, f.message, f.line) for f in Deck.load(tmp_path).findings]
    assert ("error", "`protect` must be a folder or a list of folders", 2) in found
    assert ("error", "`figure_provider` needs `script` (and usually `python`)", 3) in found
    (tmp_path / "deck.yaml").write_text("livedeck: 1\nprotect: missing\nfigure_provider: {script: p.py, python: /no/python}\nslides: []\n")
    found = [(f.level, f.message) for f in Deck.load(tmp_path).findings]
    assert ("warning", "protect: missing does not exist") in found
    assert ("warning", "figure_provider script p.py not found") in found
    assert ("warning", "figure_provider python /no/python not found") in found
