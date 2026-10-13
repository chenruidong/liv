"""Several writers on one deck (parallel agents, the editor): nobody's edit is lost, a real conflict still refuses."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from livedeck import ops
from livedeck.httpbase import HttpError
from livedeck.model import Deck, DeckChanged
from livedeck.server import Session

SRC = Path(__file__).resolve().parents[1] / "src"
N = 8


@pytest.fixture
def deck_dir(tmp_path: Path) -> Path:
    slides = "".join(f"  - id: s{i}\n    template: text\n    title: Title {i}\n" for i in range(N))
    (tmp_path / "deck.yaml").write_text(f"livedeck: 1\nslides:\n{slides}", encoding="utf-8")
    return tmp_path


def _title(i: int, text: str, expect: str | None = None) -> dict:
    return {"op": "set_text", "at": f"s{i}/title", "text": text, "expect": expect if expect is not None else f"Title {i}"}


def _titles(deck_dir: Path) -> list[str]:
    return [s["title"] for s in Deck.load(deck_dir).plain()["slides"]]


def test_save_refuses_a_file_changed_since_it_was_read(deck_dir: Path):
    old = Deck.load(deck_dir)
    ops.apply_all(old, [_title(0, "Mine")])
    path = deck_dir / "deck.yaml"
    path.write_text(path.read_text().replace("Title 1", "Theirs"))
    with pytest.raises(DeckChanged):
        old.save()
    assert _titles(deck_dir)[:2] == ["Title 0", "Theirs"]


def test_commit_applies_the_ops_again_to_the_newer_file(deck_dir: Path):
    old = Deck.load(deck_dir)
    ops.commit(Deck.load(deck_dir), [_title(1, "Theirs")])
    deck, summaries = ops.commit(old, [_title(0, "Mine")])
    assert _titles(deck_dir)[:2] == ["Mine", "Theirs"] and "Mine" in summaries[0]
    assert deck.text == (deck_dir / "deck.yaml").read_text()


def test_commit_still_refuses_an_edit_of_the_same_text(deck_dir: Path):
    old = Deck.load(deck_dir)
    ops.commit(Deck.load(deck_dir), [_title(0, "Theirs")])
    with pytest.raises(ops.OpError):
        ops.commit(old, [_title(0, "Mine")])
    assert _titles(deck_dir)[0] == "Theirs"


def test_the_editor_applies_onto_an_agent_edit_its_watcher_has_not_seen(deck_dir: Path):
    s = Session(deck_dir)
    ops.commit(Deck.load(deck_dir), [_title(0, "Agent")])       # an agent's `livedeck op`, inside one watcher poll
    s.apply(_title(1, "Browser"))
    assert _titles(deck_dir)[:2] == ["Agent", "Browser"]
    s.step("undo")                                              # undo takes back the editor's edit, not the agent's
    assert _titles(deck_dir)[:2] == ["Agent", "Title 1"]


def test_the_editor_reads_a_broken_file_once_and_a_fixed_one_at_once(deck_dir: Path):
    s = Session(deck_dir)
    path = deck_dir / "deck.yaml"
    good = path.read_text()
    path.write_text(good + "  - {id: x, title: a: b}\n")
    for _ in range(2):
        with pytest.raises(HttpError) as info:
            s.apply(_title(0, "Browser"))
        assert info.value.status == 409
    assert [m["text"] for m in s.rev.messages].count("deck.yaml changed on disk") == 1
    path.write_text(good)                                       # fixed, the watcher not polled yet
    s.apply(_title(0, "Browser"))
    assert _titles(deck_dir)[0] == "Browser"


def test_parallel_cli_ops_keep_every_edit(deck_dir: Path):
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    procs = [subprocess.Popen([sys.executable, "-m", "livedeck", "op", str(deck_dir), json.dumps(_title(i, f"Agent {i}"))],
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for i in range(N)]
    for p in procs:
        out, err = p.communicate(timeout=60)
        assert p.returncode == 0, err
    assert _titles(deck_dir) == [f"Agent {i}" for i in range(N)]
    journal = (deck_dir / ".livedeck" / "journal.jsonl").read_text().splitlines()
    assert len(journal) == N
    assert not list(deck_dir.glob(".deck.yaml.*livedeck-tmp"))
