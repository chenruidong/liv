"""Settings kept in the code (`figure_provider.settings: code`): `fig --set`, its undo, and the editor's figure routes."""
import json
import sys
from pathlib import Path

import pytest
from PIL import Image

from livedeck import cli, figs
from livedeck.httpbase import HttpError
from livedeck.server import Session

# A provider whose "code" is code.json: draw reads it (and --set on top), set writes it and says what it held before.
PROVIDER = '''\
import json, sys
from pathlib import Path
from PIL import Image, ImageDraw

CODE = Path("code.json")
code = json.loads(CODE.read_text()) if CODE.exists() else {}
cmd, rest = sys.argv[1], sys.argv[2:]
arg = lambda flag, default: json.loads(rest[rest.index(flag) + 1]) if flag in rest else default
if cmd == "info":
    print(json.dumps({"name": rest[0], "entry": {"file": str(CODE.resolve()), "line": 1, "code": json.dumps(code)},
                      "settings": [{"name": "w", "default": 10, "value": code.get("w", 10), "min": 1, "max": 100, "label": "bar"}]}))
elif cmd == "draw":
    w = {**code, **arg("--set", {})}.get("w", 10)
    if not isinstance(w, int):
        sys.exit(f"w must be a number, not {w!r}")
    im = Image.new("RGB", (200, 100), "white")
    ImageDraw.Draw(im).rectangle([20, 30, 20 + w - 1, 59], fill="black")
    im.save(rest[1])
    print(json.dumps({"out": rest[1]}))
elif cmd == "set":
    values, unset = arg("--set", {}), arg("--unset", [])
    before = {k: code[k] for k in [*values, *unset] if k in code}
    code.update(values)
    for k in unset:
        code.pop(k, None)
    CODE.write_text(json.dumps(code))
    print(json.dumps({"file": str(CODE.resolve()), "line": 1, "code": json.dumps(code), "before": before, "set": values}))
'''

DECK = """\
livedeck: 1
protect: [protected]
figure_provider: {{python: {python}, script: provider.py, settings: code}}
slides:
  - id: bars
    template: figure
    title: One bar says it all
    figures:
      - {{id: bar, src: figures/bar.png}}
"""


@pytest.fixture
def deck_dir(tmp_path: Path) -> Path:
    (tmp_path / "provider.py").write_text(PROVIDER)
    (tmp_path / "protected").mkdir()
    (tmp_path / "figures").mkdir()
    im = Image.new("RGB", (200, 100), "white")
    im.paste((0, 0, 0), (20, 30, 30, 60))                                 # w = 10, as the provider draws it
    im.save(tmp_path / "protected" / "bar.png")
    (tmp_path / "figures" / "bar.png").symlink_to("../protected/bar.png")
    (tmp_path / "deck.yaml").write_text(DECK.format(python=sys.executable), encoding="utf-8")
    return tmp_path


def code(deck_dir: Path) -> dict:
    path = deck_dir / "code.json"
    return json.loads(path.read_text()) if path.exists() else {}


def test_fig_set_writes_the_code_not_the_recipe_and_undo_takes_both_back(deck_dir: Path, capsys):
    yaml_before = (deck_dir / "deck.yaml").read_text()
    cli.main(["fig", str(deck_dir), "1", "--set", "w=30"])
    out = capsys.readouterr().out
    assert "the settings: 600 of 20,000 px changed" in out and "code: " in out and "recipe:" not in out
    assert code(deck_dir) == {"w": 30}
    assert (deck_dir / "deck.yaml").read_text() == yaml_before                       # nothing in deck.yaml
    assert not (deck_dir / "figures" / "bar.png").is_symlink()
    cli.main(["fig", str(deck_dir), "1", "--set", "w=50"])
    cli.main(["fig", str(deck_dir), "1", "--undo"])
    assert code(deck_dir) == {"w": 30}                                               # back one step
    cli.main(["fig", str(deck_dir), "1", "--undo"])
    capsys.readouterr()
    assert code(deck_dir) == {} and (deck_dir / "figures" / "bar.png").is_symlink()  # the key is gone again
    with pytest.raises(SystemExit, match="keeps settings in the code"):
        cli.main(["fig", str(deck_dir), "1", "--unset", "w"])


def test_editor_routes_redraw_into_the_code_show_before_and_undo(deck_dir: Path):
    s = Session(deck_dir)
    info = s.figure_info({"slide": "bars"})
    assert info["kept_in"] == "code" and info["provider"]["settings"][0]["label"] == "bar" and info["history"] == 0
    report = s.figure_set({"slide": "bars", "figure": "bar", "set": {"w": 40}})["report"]
    assert report["code"]["before"] == {} and report["diff"]["changed"] == 900 and report["before_after"] is None
    assert code(deck_dir) == {"w": 40}
    assert s.payload()["messages"][-1]["text"].startswith("p1 bar: w=40 · redrawn in")
    status, body, ctype, _ = s.figure_before({"slide": "bars"})
    assert status == 200 and ctype == "image/png" and body == (deck_dir / "protected" / "bar.png").read_bytes()
    s.figure_undo({"slide": "bars"})
    assert code(deck_dir) == {} and (deck_dir / "figures" / "bar.png").is_symlink()


def test_a_failed_editor_redraw_leaves_the_code_as_it_was(deck_dir: Path):
    s = Session(deck_dir)
    s.figure_set({"slide": "bars", "set": {"w": 20}})
    with pytest.raises(HttpError, match="w must be a number"):
        s.figure_set({"slide": "bars", "set": {"w": "wide"}})        # the code was written while it drew: taken back
    assert code(deck_dir) == {"w": 20}
    assert figs.history_count(s.deck, figs.figures_of(s.deck.resolved()["slides"][0])[0]) == 1
    with pytest.raises(HttpError, match="needs an object"):
        s.figure_set({"slide": "bars", "set": {}})
