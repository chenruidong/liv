"""The server session without HTTP: apply, undo/redo with external-change protection, state and lint files."""
import json
from pathlib import Path

import pytest
from PIL import Image

from livedeck.httpbase import HttpError
from livedeck.server import Session, build_app


@pytest.fixture
def deck_dir(tmp_path: Path) -> Path:
    (tmp_path / "figures").mkdir()
    Image.new("RGB", (1200, 800), "white").save(tmp_path / "figures" / "a.png", dpi=(150, 150))
    (tmp_path / "deck.yaml").write_text("livedeck: 1\nslides:\n  - id: f\n    template: figure\n    title: Claim\n    figure: figures/a.png\n", encoding="utf-8")
    return tmp_path


def test_apply_undo_redo_and_journal(deck_dir: Path):
    s = Session(deck_dir)
    rev0 = s.rev.rev
    out = s.apply({"op": "set_text", "at": "f/title", "text": "Better", "expect": "Claim"})
    assert out["rev"] > rev0 and "Better" in (deck_dir / "deck.yaml").read_text()
    assert s.payload()["can_undo"] and not s.payload()["can_redo"]
    s.step("undo")
    assert "title: Claim" in (deck_dir / "deck.yaml").read_text()
    s.step("redo")
    assert "Better" in (deck_dir / "deck.yaml").read_text()
    lines = (deck_dir / ".livedeck" / "journal.jsonl").read_text().splitlines()
    assert len(lines) == 3 and json.loads(lines[0])["op"]["op"] == "set_text"


def test_undo_refuses_after_external_edit(deck_dir: Path):
    s = Session(deck_dir)
    s.apply({"op": "set_text", "at": "f/title", "text": "Better"})
    path = deck_dir / "deck.yaml"
    path.write_text(path.read_text().replace("Better", "Edited by hand"))
    with pytest.raises(HttpError):
        s.step("undo")
    assert "Edited by hand" in path.read_text()


def test_stale_expect_is_409(deck_dir: Path):
    s = Session(deck_dir)
    with pytest.raises(HttpError) as info:
        s.apply({"op": "set_text", "at": "f/title", "text": "x", "expect": "not the title"})
    assert info.value.status == 409


def test_watcher_picks_up_disk_edits_and_errors(deck_dir: Path):
    s = Session(deck_dir)
    path = deck_dir / "deck.yaml"
    path.write_text(path.read_text().replace("Claim", "From disk"))
    s.watcher.poll()
    assert s.payload()["deck"]["slides"][0]["title"] == "From disk" and s.payload()["error"] is None
    path.write_text("livedeck: 1\nslides:\n  - {id: f, title: a: b}\n")
    s.watcher.poll()
    p = s.payload()
    assert p["error"] and "line" in p["error"] and p["deck"]["slides"][0]["title"] == "From disk"   # last good deck stays


def test_state_and_layout_files(deck_dir: Path):
    s = Session(deck_dir)
    s.set_state({"slide": "f", "step": 1, "selection": "title"})
    assert json.loads((deck_dir / ".livedeck" / "state.json").read_text())["slide"] == "f"
    rev = s.rev.rev
    result = s.set_layout({"slides": {"f": {"steps": 1, "elements": {"title": {"box": [48, 20, 864, 88], "content_h": 200, "lines": 5, "overflow": True}}}}})
    assert any(f["rule"] == "overflow" for f in result["lint"])
    assert s.rev.rev > rev                                   # the new lint was pushed
    assert (deck_dir / ".livedeck" / "layout.json").exists() and (deck_dir / ".livedeck" / "lint.json").exists()


def test_files_route_serves_a_linked_figures_folder_but_not_escapes(deck_dir: Path, tmp_path_factory):
    """The examples keep their figures in Dropbox and link them in: `figures` is a symlink out of the deck folder."""
    outside = tmp_path_factory.mktemp("dropbox")
    (outside / "b.png").write_bytes((deck_dir / "figures" / "a.png").read_bytes())
    (outside / "secret.txt").write_text("not a deck file")
    (deck_dir / "linked").symlink_to(outside, target_is_directory=True)
    files = build_app(Session(deck_dir)).raw["/files/"]
    assert files("figures/a.png", {})[0] == 200
    status, body, ctype, _ = files("linked/b.png", {})
    assert status == 200 and ctype == "image/png" and body.startswith(b"\x89PNG")
    for rest in ("../secret.txt", "linked/../../secret.txt", "/etc/hosts", "linked/missing.png", "linked"):
        assert files(rest, {})[0] == 404, rest
