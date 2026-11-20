"""The making guide's route (web/CLAUDE_MAKING.md, part A), command by command, on a throwaway analysis repository:
new, add, the figure's code and data, the slides by the guide's own ops, build --init, a computed text, build twice,
an op kept with --keep-edits, new data with --pull.  And the request the guide gives for a chat: a script written in
the form it asks for is one `fill` can wire."""
import hashlib
import io
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from livedeck import build, cache, cli, guide, handoff
from livedeck.model import Deck

PLOT = '''"""Bars of accuracy by session: reads data/sessions.csv, saves output/accuracy.png."""
import csv
from pathlib import Path
from PIL import Image, ImageDraw
HERE = Path(__file__).resolve().parents[1]


def plot_accuracy(table, out, width=10, colour="black"):
    rows = list(csv.DictReader(open(table, newline="")))
    im = Image.new("RGB", (160, 100), "white")
    d = ImageDraw.Draw(im)
    for k, row in enumerate(rows):
        d.rectangle([8 + 20 * k, 99 - int(float(row["accuracy"]) * 90), 8 + 20 * k + int(width), 99], fill=colour)
    im.save(out)


if __name__ == "__main__":
    plot_accuracy(HERE / "data" / "sessions.csv", HERE / "output" / "accuracy.png")
'''
TABLE = "session,accuracy\n1,0.52\n2,0.66\n3,0.78\n"


def ld(*args: str) -> None:
    try:
        cli.main(list(args))
    except SystemExit as done:
        assert not done.code, done.code


def tree(folder: Path) -> dict:
    return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file() and p.name != "lock"}


@pytest.fixture()
def analysis(tmp_path: Path) -> Path:
    """A small analysis repository: a table, a plotting script, the picture it saved, under git."""
    repo = tmp_path / "analysis"
    for sub in ("data", "plots", "output"):
        (repo / sub).mkdir(parents=True)
    (repo / "data" / "sessions.csv").write_text(TABLE)
    (repo / "plots" / "accuracy.py").write_text(PLOT)
    subprocess.run([sys.executable, "plots/accuracy.py"], cwd=repo, check=True)
    subprocess.run("git init -q . && git add -A && git -c user.name=t -c user.email=t@example.com commit -q -m toy", cwd=repo, shell=True, check=True)
    return repo


def test_the_making_route_end_to_end(analysis: Path, tmp_path: Path, capsys, monkeypatch):
    deck = tmp_path / "deck"
    D = str(deck)
    making = guide.text("making")
    repository = tree(analysis)
    ld("new", D, "--title", "Learning across sessions")                                   # A1
    ld("add", D, str(analysis / "output" / "accuracy.png"))                               # A2
    out = capsys.readouterr().out
    assert "added     figures/accuracy/" in out and "plots/accuracy.py" in out
    assert f"  next       build the cache (its brief: {D}/ld guide --print cache-brief), then: {D}/ld cache check {D} accuracy" in out
    folder = deck / "figures" / "accuracy"
    # A3, as the cache brief says: the plotting function into code/, the table into data/, draw(), a setting, the card
    code = (analysis / "plots" / "accuracy.py").read_text().split('if __name__')[0].replace('HERE = Path(__file__).resolve().parents[1]\n', "")
    (folder / "code" / "accuracy.py").write_text(code)
    (folder / "data" / "sessions.csv").write_text(TABLE)
    text = (folder / "draw.py").read_text()
    start, end = text.index("def draw(out: Path, s: dict, box) -> None:"), text.index("def main() -> None:")
    (folder / "draw.py").write_text(text[:start] + 'def draw(out: Path, s: dict, box) -> None:\n    from accuracy import plot_accuracy\n'
                                    '    plot_accuracy(DATA / "sessions.csv", out, width=s["width"])\n\n\n' + text[end:])
    settings = cache.read_settings(folder)
    cache.write_settings(folder, dict(settings, width={"value": 10, "default": 10, "min": 2, "max": 18, "label": "bar width"}))
    card = (folder / "figure.yaml").read_text()
    assert card.count("\ncode:\n") == 1 and card.count("\ndata:\n") == 1                # the keys are there to fill, once
    card = card.replace("\ncode:\n", "\ncode:\n  entry: {file: plots/accuracy.py, function: plot_accuracy, line: 8}\n"
                                     "  files:\n    - {path: code/accuracy.py, from: plots/accuracy.py, lines: 1-15}\n")
    card = card.replace("\ndata:\n", "\ndata:\n  - file: data/sessions.csv\n    from: data/sessions.csv\n"       # relative to the repository (repo.path)
                                     f"    sha256: {hashlib.sha256(TABLE.encode()).hexdigest()}\n    rule: copied (the plotted values)\n")
    (folder / "figure.yaml").write_text(card)
    ld("cache", "check", D, "accuracy")
    assert "accuracy: redraws the original exactly" in capsys.readouterr().out
    # A4: the ops block of the guide itself, with its placeholder id filled in
    block = making.split("DECK/ld op DECK - <<'EOF'\n")[1].split("   EOF")[0]
    lines = [line.strip().replace('"ID"', '"accuracy"').replace("figures/ID/", "figures/accuracy/") for line in block.splitlines() if line.strip()]
    assert len(lines) == 3 and all(json.loads(line)["op"] for line in lines)
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join(lines) + "\n"))
    ld("op", D, "-")
    assert [s["id"] for s in Deck.load(deck).plain()["slides"]] == ["title", "learning"]
    ld("build", D, "--init")                                                              # A6
    source = (deck / "deck.py").read_text()
    assert source.startswith("# fixed: slides.json\n")
    computed = re.search(r"```python\n(.*?)```", making, re.S).group(1).replace("   ", "", 1).replace("\n   ", "\n")
    computed = computed.replace('"ID"', '"accuracy"').replace("TABLE.csv", "sessions.csv")
    anchor = 'slides = {slide["id"]: slide for slide in deck["slides"]}\n'
    (deck / "deck.py").write_text(source.replace(anchor, anchor + computed))
    capsys.readouterr()
    ld("build", D, "--no-export", "--no-measure")                                         # A7
    assert capsys.readouterr().out.rstrip().endswith("built")
    assert Deck.load(deck).plain()["slides"][1]["title"] == "Accuracy reaches 0.78 by session 3"
    before = tree(deck)
    ld("build", D, "--no-export", "--no-measure")
    out = capsys.readouterr().out
    assert "deck.yaml unchanged" in out and "left as it is" in out and tree(deck) == before
    # afterwards: an edit kept, then new data pulled
    ld("op", D, json.dumps({"op": "set_takeaway", "slide": "learning", "text": "Still rising", "expect": "So what"}))
    with pytest.raises(SystemExit) as refused:
        cli.main(["build", D, "--no-export", "--no-measure"])
    assert refused.value.code == 1 and "p2 learning/takeaway: 'So what' -> 'Still rising'" in capsys.readouterr().out
    ld("build", D, "--keep-edits", "--no-export", "--no-measure")
    assert "keep      1 edit written into slides.json" in capsys.readouterr().out
    (analysis / "data" / "sessions.csv").write_text(TABLE + "4,0.86\n")
    ld("build", D, "--pull", "--no-export", "--no-measure")
    out = capsys.readouterr().out
    assert "accuracy: data/sessions.csv copied from" in out and "accuracy: redrawn" in out
    now = Deck.load(deck).plain()["slides"][1]
    assert now["title"] == "Accuracy reaches 0.86 by session 4" and now["takeaway"] == "Still rising"
    assert build.fits(Deck.load(deck).plain())
    # nothing was written into the analysis repository: only the table this test itself changed differs
    after = tree(analysis)
    assert after.keys() == repository.keys()
    assert [name for name in after if after[name] != repository[name]] == ["data/sessions.csv"]


def test_a_script_in_the_form_the_request_asks_for_can_be_wired(tmp_path: Path):
    """The request for a chat (part B of the guide) words the script's form; `fill` reads exactly that form."""
    making = guide.text("making")
    assert "The script has one function, draw(data, out, *, option=default, ...)" in making
    assert "slide_numbers.py" in making and "Do not call the script numbers.py" in making
    assert 'layout="constrained"' in making and "smaller than 14 pt" in making and "the src of every picture is the path" in making
    script = tmp_path / "curve.py"
    script.write_text('import csv\n\n\ndef draw(data, out, *, linewidth=2.0, colour="#1b6ca8", ylim=[0.4, 1.0], grid=False):\n    pass\n')
    options, line = handoff.draw_options(script)
    assert options == {"linewidth": 2.0, "colour": "#1b6ca8", "ylim": [0.4, 1.0], "grid": False} and line == 4
    main_only = tmp_path / "composite.py"
    main_only.write_text('OUT = "x.png"\n\n\ndef main():\n    pass\n')
    assert handoff.draw_options(main_only) is None                             # the form the request now rules out


COMPOSITE = '''"""A still with a bar drawn over it: the form the request asks of a composite."""
from pathlib import Path
from PIL import Image, ImageDraw


def draw(data, out, *, still="still.png", colour="red", height=20):
    im = Image.open(Path(data).parent / still).convert("RGB")
    rows = Path(data).read_text().split()[1:]
    ImageDraw.Draw(im).rectangle([0, 0, 10 * len(rows), int(height)], fill=colour)
    im.save(out)
'''


def test_a_composite_in_the_form_the_request_asks_for_is_filled_and_draws(tmp_path: Path, capsys):
    """A composite whose first file is `data` and whose other file is an option holding a file name, looked for
    beside `data`: `fill` copies both into the figure's data/ and wires it, and after the word it draws from there."""
    deck = tmp_path / "deck"
    ld("new", str(deck), "--title", "Imported")
    Image.new("RGB", (60, 40), "grey").save(tmp_path / "pic.png")
    cache.add_image(deck, tmp_path / "pic.png", "image-2-1", {"presentation": "~/talk.pptx", "part": "ppt/media/image1.png", "alt": "The editor"})
    ld("op", str(deck), json.dumps({"op": "add_figure", "slide": "first", "src": "figures/image-2-1/figure.png", "id": "image-2-1"}))
    hand = tmp_path / "handoff"
    (hand / "composites").mkdir(parents=True)
    (hand / "data").mkdir()
    (hand / "composites" / "mock.py").write_text(COMPOSITE)
    (hand / "data" / "table.csv").write_text("step\n1\n2\n3\n")
    Image.new("RGB", (60, 40), "blue").save(hand / "data" / "still.png")
    (hand / "manifest.csv").write_text("slide_number,alt_text,script_file,data_files,options\n"
                                       "2,The editor,composites/mock.py,data/table.csv; data/still.png,colour=green\n")
    row = handoff.fill(deck, hand, python=sys.executable)[0]
    assert row["status"] == "filled" and row["data"] == ["still.png", "table.csv"]
    folder = deck / "figures" / "image-2-1"
    assert cache.read_settings(folder)["still"]["value"] == "still.png" and cache.read_settings(folder)["colour"]["value"] == "green"
    assert cache.waits(folder)
    cache.allow(deck, ["image-2-1"])                                          # the suite's own word, on its own tmp deck
    cache.draw(folder, tmp_path / "out.png")
    drawn = Image.open(tmp_path / "out.png").convert("RGB")
    assert drawn.size == (60, 40) and drawn.getpixel((5, 5)) == (0, 128, 0) and drawn.getpixel((50, 30)) == (0, 0, 255)
