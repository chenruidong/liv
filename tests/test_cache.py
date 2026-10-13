"""The figure cache (cache.py): `livedeck add` and its leads, the check that a cache redraws its original, redraws
through the built-in provider (settings kept in settings.json, undo), quick analyses, reuse in next week's deck, a
refreshed or stale original, and callouts."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from livedeck import cache, cli, figs, lint, ops, weekly
from livedeck.model import Deck
from livedeck.server import Session

PLOT = '''"""The analysis package's plotting code (stands in for imitation_phys)."""
from PIL import Image, ImageDraw


def plot_auc(rows, out, color="black", width=6):
    im = Image.new("RGB", (200, 100), "white")
    d = ImageDraw.Draw(im)
    for t, auc in rows:
        x = 20 + int(float(t) * 100)
        d.rectangle([x, 100 - int(float(auc) * 100), x + width, 99], fill=color)
    im.save(out)


def run(session, rows, folder):
    plot_auc(rows, folder / f"auc_curve_{session}.png")
'''

DRAW = '''import argparse, json, sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "code"))


def settings(over):
    spec = json.loads((HERE / "settings.json").read_text())
    values = {k: s.get("value", s.get("default")) for k, s in spec.items()}
    values.update(over)
    return values


def draw(out, s, box):
    from decoding import plot_auc
    rows = [line.split(",") for line in (HERE / "data" / "auc.csv").read_text().splitlines()[1:]]
    plot_auc(rows, out, color=s["color"], width=s["width"])


p = argparse.ArgumentParser(); p.add_argument("out"); p.add_argument("--set", default="{}"); p.add_argument("--box", nargs=2, type=float)
a = p.parse_args()
draw(Path(a.out), settings(json.loads(a.set)), a.box)
'''

ROWS = [("0", "0.5"), ("0.5", "0.62"), ("1", "0.71")]


def git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env=env).stdout.strip()


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A code clone whose output/ links into a Dropbox-like project, a figure its code drew, a README naming one module
    that is in no commit, a provenance file and a table beside the figure, a thread that mentions it, a weekly deck."""
    project = tmp_path / "Dropbox" / "projects" / "proj"
    stage = project / "data" / "output" / "decoding"
    figures = stage / "sub-1" / "figures"
    tables = stage / "sub-1" / "tables"
    figures.mkdir(parents=True)
    tables.mkdir()
    (tables / "auc.csv").write_text("t,auc\n" + "".join(f"{t},{a}\n" for t, a in ROWS))
    (tables / "decoding_provenance.json").write_text(json.dumps({"seed": 0}))
    (stage / "README.md").write_text("# decode (draft): can the population tell the world?\n\n"
                                     "    python -m pkg decode --all-sessions\n\nCode `pkg/decoding.py`, `pkg/missing_mod.py`, "
                                     "`audit_auc.py`.\n")
    (stage / "audit_auc.py").write_text("# kept with the outputs, in no commit\nOUT = 'auc_curve_sub-1.png'\n")
    entries = project / "threads" / "2026-10-01-imac-decoding-auc" / "entries"
    entries.mkdir(parents=True)
    (entries / "20261001T120000Z-imac-claude-code-log.md").write_text("- Drew auc_curve_sub-1.png from tables/auc.csv.\n")
    repo = tmp_path / "code" / "analysis"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "decoding.py").write_text(PLOT)
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "decoding")
    os.symlink(project / "data" / "output", repo / "output")
    monkeypatch.setenv(cache.CODE_ROOTS, str(tmp_path / "code"))
    sys.path.insert(0, str(repo / "pkg"))
    try:
        import decoding
        decoding.plot_auc(ROWS, figures / "auc_curve_sub-1.png")
    finally:
        sys.path.remove(str(repo / "pkg"))
        sys.modules.pop("decoding", None)
    deck = Path(weekly.new_deck(tmp_path / "Dropbox" / "projects" / "presentation" / "weekly" / "2026-10-15")["dir"])
    return {"tmp": tmp_path, "repo": repo, "figure": figures / "auc_curve_sub-1.png", "tables": tables, "deck": deck}


def build(world, fid: str) -> Path:
    """What the cache subagent does: code, data, draw.py, settings, the card's code and python."""
    folder = world["deck"] / "figures" / fid
    (folder / "code" / "decoding.py").write_text(PLOT)
    (folder / "data" / "auc.csv").write_text((world["tables"] / "auc.csv").read_text())
    (folder / "draw.py").write_text(DRAW)
    settings = cache.read_settings(folder)
    settings.update({"color": {"value": "black", "default": "black", "choices": ["black", "red", "blue"], "label": "bar colour"},
                     "width": {"value": 6, "default": 6, "min": 1, "max": 20, "step": 1, "label": "bar width"}})
    cache.write_settings(folder, settings)
    cache.update_card(folder, python=sys.executable,
                      code={"entry": {"file": "pkg/decoding.py", "function": "plot_auc", "line": 5}, "files": [{"path": "code/decoding.py", "from": "pkg/decoding.py"}]},
                      data=[{"file": "data/auc.csv", "from": str(world["tables"] / "auc.csv"), "rule": "copied"}])
    return folder


def place(world, fid: str) -> None:
    deck = Deck.load(world["deck"])
    ops.apply_all(deck, [{"op": "remove_section", "section": "example"},
                         {"op": "add_section", "title": "Neural analysis", "id": "neural"},
                         {"op": "add_point", "section": "neural", "id": "auc", "label": "Decoding AUC",
                          "slide": {"body": ["What we did"], "figures": [{"id": "auc", "src": f"figures/{fid}/figure.png", "step": 2}]}}])
    deck.save()


# ----------------------------------------------------------------------------------------------------- add ---
def test_add_copies_the_figure_and_finds_the_leads(world):
    [r] = cache.add(world["deck"], [world["figure"]])
    assert r["status"] == "added" and r["id"] == "auc-curve-sub-1" and r["src"] == "figures/auc-curve-sub-1/figure.png"
    folder = world["deck"] / r["dir"]
    assert (folder / "original.png").read_bytes() == world["figure"].read_bytes() == (folder / "figure.png").read_bytes()
    assert (folder / "draw.py").exists() and json.loads((folder / "settings.json").read_text())["fit_slot"]["default"] is False
    card = cache.read_card(folder)
    assert card["source"]["size"] == [200, 100] and len(card["source"]["sha256"]) == 64
    assert card["project"] == "proj"
    assert card["repo"]["figure_path"] == "output/decoding/sub-1/figures/auc_curve_sub-1.png"
    assert card["repo"]["commit"] == git(world["repo"], "rev-parse", "HEAD") and card["repo"]["dirty"] is False
    leads = card["leads"]
    assert leads["code"][0]["file"] == "pkg/decoding.py" and leads["code_term"] == "auc_curve"
    assert leads["modules"] == ["pkg/decoding.py"]
    assert leads["readme"][0]["commands"] == ["python -m pkg decode --all-sessions"]
    assert leads["missing_code"] == ["pkg/missing_mod.py"]
    assert leads["scripts"][0]["path"].endswith("decoding/audit_auc.py") and leads["scripts"][0]["names_figure"] is True
    assert Path(leads["tables"][0]["path"]).name == "decoding_provenance.json"       # provenance first
    assert leads["threads"][0]["id"] == "2026-10-01-imac-decoding-auc"
    again = cache.add(world["deck"], [world["figure"]])[0]
    assert again["status"] == "cached" and again["id"] == r["id"]


def test_add_refuses_what_it_cannot_show(world):
    (world["tmp"] / "notes.txt").write_text("x")
    with pytest.raises(cache.CacheError, match="figures"):
        cache.add(world["deck"], [world["tmp"] / "notes.txt"])
    with pytest.raises(cache.CacheError, match="no such file"):
        cache.add(world["deck"], [world["tmp"] / "missing.png"])


# --------------------------------------------------------------------------------- check, redraw, undo ---
def test_check_redraw_and_undo_through_the_cache(world):
    [r] = cache.add(world["deck"], [world["figure"]])
    unbuilt = cache.check(world["deck"], r["id"])
    assert unbuilt["ok"] is False and "not filled in" in unbuilt["error"]
    folder = build(world, r["id"])
    result = cache.check(world["deck"], r["id"])
    assert result["ok"] is True and result["pixels_changed"] == 0
    assert cache.read_card(folder)["check"]["ok"] is True
    place(world, r["id"])
    slide = figs.find_slide(Deck.load(world["deck"]).resolved(), "neural-auc")
    el = figs.pick_figure(slide, "neural-auc")
    assert el["cache"]["id"] == r["id"] and el["cache"]["built"] is True and el["cache"]["check"]["ok"] is True
    assert figs.provider_for(Deck.load(world["deck"]), el)["builtin"] is True
    report = figs.redraw(world["deck"], "neural-auc", "auc", settings_given={"color": "red"})
    assert report["kept_in"] == "code" and report["effect"]["changed"] > 0 and report["drift"]["changed"] == 0
    assert cache.read_settings(folder)["color"]["value"] == "red"
    point = next(s for s in Deck.load(world["deck"]).plain()["slides"] if s["id"] == "neural-auc")
    assert "recipe" not in point["figures"][0]                                          # nothing in deck.yaml
    assert (folder / "figure.png").read_bytes() != (folder / "original.png").read_bytes()
    figs.undo_redraw(world["deck"], "neural-auc", "auc")
    assert cache.read_settings(folder)["color"]["value"] == "black"
    assert (folder / "figure.png").read_bytes() == (folder / "original.png").read_bytes()


def test_the_editor_reads_cached_settings(world):
    [r] = cache.add(world["deck"], [world["figure"]])
    build(world, r["id"])
    place(world, r["id"])
    info = Session(world["deck"]).figure_info({"slide": "neural-auc", "figure": "auc"})
    assert info["kept_in"] == "code"
    names = {s["name"]: s for s in info["provider"]["settings"]}
    assert names["color"]["choices"] == ["black", "red", "blue"] and names["width"]["max"] == 20
    assert info["provider"]["entry"]["file"].endswith("draw.py") and info["provider"]["cache"]["built"] is True


def test_show_names_an_entry_kept_beside_the_outputs(world, monkeypatch, capsys):
    """A card's entry file may be ~/... or absolute (a script kept beside the outputs, outside the clone): show it as it
    is, and join only a relative entry to the repo."""
    [r] = cache.add(world["deck"], [world["figure"]])
    folder = build(world, r["id"])
    place(world, r["id"])
    assert cache.provider_command(world["deck"], ["info", r["id"]])["functions"][0]["file"] == str(world["repo"] / "pkg" / "decoding.py")
    home = world["tmp"] / "home"
    monkeypatch.setenv("HOME", str(home))
    for raw, want in ((str(world["tmp"] / "y" / "make_figures.py"), world["tmp"] / "y" / "make_figures.py"),
                      ("~/x/make_figures.py", home / "x" / "make_figures.py")):
        cache.update_card(folder, code={"entry": {"file": raw, "function": "plot_units_depth", "line": 407}, "in_repo": False})
        assert cache.provider_command(world["deck"], ["info", r["id"]])["functions"][0]["file"] == str(want)
    cli.main(["show", str(world["deck"]), "neural-auc"])
    draws = next(line for line in capsys.readouterr().out.splitlines() if line.lstrip().startswith("draws"))
    assert f"plot_units_depth {home / 'x' / 'make_figures.py'}:407 -> " in draws and "~" not in draws


# ---------------------------------------------------------------------------------------- quick analysis ---
def test_run_python_in_the_figure_folder(world, capfd):
    [r] = cache.add(world["deck"], [world["figure"]])
    build(world, r["id"])
    code = "import decoding, csv; rows = list(csv.DictReader(open('data/auc.csv'))); print(max(float(x['auc']) for x in rows))"
    assert cache.run_python(world["deck"], r["id"], code=code, save="peak auc") == 0
    assert capfd.readouterr().out.strip() == "0.71"
    folder = world["deck"] / "figures" / r["id"]
    assert (folder / "analysis" / "peak-auc.py").read_text().startswith("import decoding")
    assert (folder / "analysis" / "peak-auc.out.txt").read_text().strip() == "0.71"
    runs = [json.loads(line) for line in (folder / "analysis" / "RUNS.jsonl").read_text().splitlines()]
    assert runs[-1]["script"] == "analysis/peak-auc.py" and runs[-1]["exit"] == 0
    assert cache.run_python(world["deck"], r["id"], code="import sys; sys.exit(3)") == 3
    script = world["tmp"] / "numbers.py"                 # named like Python's own numbers module, which numpy imports
    script.write_text("import fractions, sys\nprint('runs', fractions.Fraction(1, 3), sys.argv[1:])\n")
    capfd.readouterr()
    assert cache.run_python(world["deck"], r["id"], script=str(script), args=["--x", "1"]) == 0
    assert capfd.readouterr().out.strip() == "runs 1/3 ['--x', '1']"
    assert (folder / "analysis" / "numbers.py").exists() and (folder / "analysis" / "numbers.out.txt").exists()


# ------------------------------------------------------------------------------------ weeks, staleness ---
def test_next_week_reuses_the_cache(world):
    [r] = cache.add(world["deck"], [world["figure"]])
    build(world, r["id"])
    nxt = Path(weekly.new_deck(world["deck"].parent / "2026-10-22")["dir"])
    [again] = cache.add(nxt, [world["deck"] / "figures" / r["id"] / "figure.png"])
    assert again["status"] == "reused" and again["built"] is True
    copied = nxt / "figures" / again["id"]
    assert (copied / "data" / "auc.csv").exists() and cache.read_card(copied)["reused_from"]["folder"]
    assert cache.check(nxt, again["id"])["ok"] is True


def test_a_changed_original_is_stale_then_refreshed(world):
    [r] = cache.add(world["deck"], [world["figure"]])
    place(world, r["id"])
    Image.new("RGB", (200, 100), "gray").save(world["figure"])
    found = [f for f in lint.lint(Deck.load(world["deck"]).resolved()) if f["rule"] == "stale_figure"]
    assert found and found[0]["level"] == "warning"
    [again] = cache.add(world["deck"], [world["figure"]])
    assert again["status"] == "refreshed" and again["id"] == r["id"]
    folder = world["deck"] / "figures" / r["id"]
    assert (folder / "original.png").read_bytes() == world["figure"].read_bytes()
    assert cache.read_card(folder)["refreshed"]["previous_sha256"]
    assert not [f for f in lint.lint(Deck.load(world["deck"]).resolved()) if f["rule"] == "stale_figure"]


# ---------------------------------------------------------------------------------------------- callouts ---
def test_callout_highlights_part_of_a_figure(world, capsys):
    [r] = cache.add(world["deck"], [world["figure"]])
    place(world, r["id"])
    cli.main(["callout", str(world["deck"]), "neural-auc", "--frac", "0.5", "0", "1", "0.5", "--text", "the late epoch", "--step", "3"])
    slide = figs.find_slide(Deck.load(world["deck"]).resolved(), "neural-auc")
    el = {e["id"]: e for e in slide["elements"]}
    drawn = cli.drawn_rect(el["auc"])
    box = el["auc-callout"]["box"]
    assert box[0] == pytest.approx(drawn[0] + drawn[2] / 2 - 3, abs=0.1) and box[1] == pytest.approx(drawn[1] - 3, abs=0.1)
    assert box[2] == pytest.approx(drawn[2] / 2 + 6, abs=0.1) and el["auc-callout"]["step"] == 3
    assert el["auc-callout"]["stroke"] == "#8c8c8c"                                  # the theme's callout colour
    note = el["auc-callout-note"]
    assert note["role"] == "annotation" and note["text"] == "the late epoch" and note["step"] == 3
    assert slide["steps"] == 3


def test_a_plot_made_in_the_chat_is_derived_from_its_figure(world):
    [r] = cache.add(world["deck"], [world["figure"]])
    folder = build(world, r["id"])
    code = "from PIL import Image; Image.new('RGB', (120, 80), 'navy').save('analysis/peak.png')"
    assert cache.run_python(world["deck"], r["id"], code=code, save="peak plot") == 0
    [new] = cache.add(world["deck"], [folder / "analysis" / "peak.png"])
    assert new["status"] == "added" and new["id"] == "peak"
    card = cache.read_card(world["deck"] / new["dir"])
    assert card["derived_from"]["figure"] == r["id"] and card["derived_from"]["scripts"] == ["peak-plot.py"]
    assert card["python"] == sys.executable and not card.get("leads")


def test_cli_add_cache_and_py(world, capsys):
    cli.main(["add", str(world["deck"]), str(world["figure"]), "--json"])
    [r] = json.loads(capsys.readouterr().out)
    assert r["status"] == "added" and r["leads"]["code"][0]["file"] == "pkg/decoding.py"
    cli.main(["add", str(world["deck"]), str(world["figure"])])
    assert capsys.readouterr().out.startswith("cached")
    build(world, r["id"])
    with pytest.raises(SystemExit) as done:
        cli.main(["cache", "check", str(world["deck"]), r["id"]])
    assert done.value.code == 0 and "redraws the original exactly" in capsys.readouterr().out
    cli.main(["cache", "list", str(world["deck"])])
    listing = capsys.readouterr().out
    assert r["id"] in listing and "ok" in listing and "1 cached figure(s)" in listing
    with pytest.raises(SystemExit) as done:
        cli.main(["py", str(world["deck"]), r["id"], "-c", "print(open('data/auc.csv').read().count(chr(10)))"])
    assert done.value.code == 0 and capsys.readouterr().out.strip() == "4"


def test_a_second_view_of_the_same_figure_gets_its_own_folder(world):
    [r] = cache.add(world["deck"], [world["figure"]])
    folder = build(world, r["id"])
    [view] = cache.add(world["deck"], [world["figure"]], ids=["auc-late-epoch"])
    assert view["status"] == "copied" and view["id"] == "auc-late-epoch"
    copy = world["deck"] / view["dir"]
    assert (copy / "data" / "auc.csv").exists() and cache.read_card(copy)["view_of"]["figure"] == r["id"]
    assert cache.add(world["deck"], [world["figure"]])[0]["id"] == r["id"]          # without --id: the first one
    assert (folder / "figure.yaml").exists() and cache.check(world["deck"], view["id"])["ok"] is True
