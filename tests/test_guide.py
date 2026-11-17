"""The agent guides a deck carries (guide.py): CLAUDE.md, the orchestrator guide it imports, the subagents, and the
hook that gives Claude Code and Codex the editor selection with each prompt."""
import json
import os
import subprocess
from pathlib import Path

import pytest

from livedeck import cli, guide, weekly
from livedeck.server import Background

ROOT = Path(__file__).resolve().parents[1]
AGENTS = ("deck-edit", "figure-cache", "livedeck-dev")


def _frontmatter(path: Path) -> dict:
    head = path.read_text().split("---\n")[1]
    return dict(line.split(": ", 1) for line in head.strip().splitlines())


def test_new_decks_get_the_guide_the_orchestrator_and_the_agents(tmp_path: Path):
    folder = Path(weekly.new_deck(tmp_path / "2026-10-15")["dir"])
    assert "@.claude/orchestrator.md" in (folder / "CLAUDE.md").read_text()
    assert (folder / ".claude" / "orchestrator.md").read_text() == (guide.WEB / "CLAUDE_ORCHESTRATOR.md").read_text()
    assert sorted(p.stem for p in (folder / ".claude" / "agents").glob("*.md")) == list(AGENTS)
    (tmp_path / "figs").mkdir()
    cli.main(["new", str(tmp_path / "plain"), "--from", str(tmp_path / "figs")])
    plain = tmp_path / "plain"
    assert (plain / "CLAUDE.md").read_text() == (guide.WEB / "CLAUDE_DECK.md").read_text()
    assert (plain / ".claude" / "agents" / "deck-edit.md").is_file()


def test_guide_updates_an_older_deck_and_keeps_what_it_replaced(tmp_path: Path, capsys):
    folder = Path(weekly.new_deck(tmp_path / "2026-10-15")["dir"])
    (folder / "CLAUDE.md").write_text("# an older guide\n")
    for p in (folder / ".claude").glob("**/*.md"):
        if p.name != "deck-edit.md":
            p.unlink()
    cli.main(["guide", str(folder)])
    out = capsys.readouterr().out
    assert "CLAUDE.md: replaced" in out and ".claude/orchestrator.md: written" in out
    assert ".claude/agents/deck-edit.md: unchanged" in out
    assert (folder / "CLAUDE.md").read_text() == (guide.WEB / "CLAUDE_WEEKLY.md").read_text()
    kept = list((folder / ".livedeck").glob("guide-*/CLAUDE.md"))
    assert len(kept) == 1 and kept[0].read_text() == "# an older guide\n"
    assert all(what == "unchanged" for _, what in guide.install(folder, weekly=True))


def test_import_keeps_a_deck_guide_that_is_there(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("# mine\n")
    out = dict(guide.install(tmp_path, weekly=False, replace=False))
    assert out["CLAUDE.md"] == "kept" and (tmp_path / "CLAUDE.md").read_text() == "# mine\n"
    assert out[".claude/agents/livedeck-dev.md"] == "written"


def test_the_agents_and_where_the_guides_import_them():
    for name in AGENTS:
        shipped = guide.WEB / "agents" / f"{name}.md"
        meta = _frontmatter(shipped)
        assert meta["name"] == name and meta["background"] == "true" and len(meta["description"]) > 80
        link = ROOT / ".claude" / "agents" / f"{name}.md"         # this repo's sessions use the same files
        assert link.is_symlink() and link.resolve() == shipped.resolve()
    for deck_guide in ("CLAUDE_DECK.md", "CLAUDE_WEEKLY.md"):
        assert "\n@.claude/orchestrator.md\n" in (guide.WEB / deck_guide).read_text()
    assert "\n@src/livedeck/web/CLAUDE_ORCHESTRATOR.md\n" in (ROOT / "CLAUDE.md").read_text()


# ------------------------------------------------------------------------------------------ the selection hook ---
def _ours(settings: dict) -> list[dict]:
    return [h for group in settings["hooks"]["UserPromptSubmit"] for h in group["hooks"] if "livedeck-selection" in h["command"]]


def test_new_decks_get_the_selection_hook(tmp_path: Path):
    """Both kinds of deck: a script that runs `livedeck sel DECK --hook` and a UserPromptSubmit entry naming it."""
    weekly_deck = Path(weekly.new_deck(tmp_path / "2026-11-17")["dir"])
    (tmp_path / "figs").mkdir()
    cli.main(["new", str(tmp_path / "talk"), "--from", str(tmp_path / "figs")])
    for folder in (weekly_deck, tmp_path / "talk"):
        settings = json.loads((folder / ".claude" / "settings.json").read_text())
        assert settings == {"hooks": {"UserPromptSubmit": [{"hooks": [{
            "type": "command", "command": '"$CLAUDE_PROJECT_DIR"/.claude/hooks/livedeck-selection.sh', "timeout": 10}]}]}}
        codex = json.loads((folder / ".codex" / "hooks.json").read_text())
        assert codex == {"hooks": {"UserPromptSubmit": [{"hooks": [guide.CODEX_HOOK_ENTRY]}]}}
        script = folder / ".claude" / "hooks" / "livedeck-selection.sh"
        assert os.access(script, os.X_OK) and '-m livedeck sel "$DECK" --hook' in script.read_text()


@pytest.mark.parametrize(("settings", "entry"), [(guide.SETTINGS, guide.HOOK_ENTRY), (guide.CODEX_SETTINGS, guide.CODEX_HOOK_ENTRY)])
def test_the_hook_is_merged_into_settings_that_are_there_and_added_once(tmp_path: Path, capsys, settings, entry):
    folder = Path(weekly.new_deck(tmp_path / "2026-11-17")["dir"])
    mine = {"permissions": {"allow": ["Bash(./ld:*)"], "deny": ["Read(./secrets/**)"]}, "env": {"FOO": "1"}, "something_new": [1, {"a": None}],
            "hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": "~/bin/my-hook.sh", "timeout": 3}]}],
                      "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo pre"}]}]}}
    path = folder / settings
    before = json.dumps(mine, indent=4)
    path.write_text(before)
    (folder / ".claude" / "hooks" / "livedeck-selection.sh").unlink()
    cli.main(["guide", str(folder)])
    out = capsys.readouterr().out
    assert ".claude/hooks/livedeck-selection.sh: written" in out and f"{settings}: selection hook added, the rest kept" in out
    merged = json.loads(path.read_text())
    assert len(_ours(merged)) == 1 and merged["hooks"]["UserPromptSubmit"][0] == mine["hooks"]["UserPromptSubmit"][0]
    assert merged["hooks"]["UserPromptSubmit"][1] == {"hooks": [entry]}
    rest = {**merged, "hooks": {**merged["hooks"], "UserPromptSubmit": merged["hooks"]["UserPromptSubmit"][:1]}}
    assert rest == mine and list(merged) == list(mine), "everything else is as it was, in its order"
    kept = list((folder / ".livedeck").glob(f"guide-*/{settings}"))
    assert len(kept) == 1 and kept[0].read_text() == before
    # again: nothing changes, nothing is added twice
    text = path.read_text()
    cli.main(["guide", str(folder)])
    assert f"{settings}: unchanged" in capsys.readouterr().out and path.read_text() == text
    assert all(what == "unchanged" for _, what in guide.install(folder, weekly=True))
    # an entry of ours from an older livedeck is brought up to date where it is, with what the user added to it
    merged["hooks"]["UserPromptSubmit"][1]["hooks"][0].update(timeout=99, statusMessage="reading the selection")
    path.write_text(json.dumps(merged))
    guide.install(folder, weekly=True)
    ours = _ours(json.loads(path.read_text()))
    assert ours == [{**entry, "statusMessage": "reading the selection"}]


@pytest.mark.parametrize("settings", [guide.SETTINGS, guide.CODEX_SETTINGS])
def test_settings_that_cannot_be_merged_are_left_alone(tmp_path: Path, settings):
    folder = Path(weekly.new_deck(tmp_path / "2026-11-17")["dir"])
    path = folder / settings
    for text in ("{ not json", '["a list"]', '{"hooks": {"UserPromptSubmit": {"hooks": []}}}'):
        path.write_text(text)
        result = dict(guide.install(folder, weekly=True))
        assert result[settings].startswith("kept as it is: ") and path.read_text() == text
    path.write_text("")                                             # an empty file is no settings yet
    assert dict(guide.install(folder, weekly=True))[settings].startswith("selection hook added")
    assert len(_ours(json.loads(path.read_text()))) == 1


@pytest.mark.parametrize("settings", [guide.SETTINGS, guide.CODEX_SETTINGS])
def test_the_hook_script_prints_the_selection_or_nothing_and_never_fails(tmp_path: Path, settings):
    """Run the registered command from each agent's working directory against a live editor."""
    folder = Path(weekly.new_deck(tmp_path / "deck with spaces" / "2026-11-17")["dir"])
    script = folder / guide.HOOK
    cwd = folder if settings == guide.CODEX_SETTINGS else tmp_path
    command = json.loads((folder / settings).read_text())["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
    env = os.environ.copy()
    env.pop("CLAUDE_PROJECT_DIR", None)
    if settings == guide.SETTINGS:
        env["CLAUDE_PROJECT_DIR"] = str(folder)

    def run(path: Path | None = None) -> tuple[int, str, str]:
        stdin = json.dumps({"hook_event_name": "UserPromptSubmit", "cwd": str(cwd), "prompt": "make this bigger"})
        done = subprocess.run([str(path)] if path else ["/bin/sh", "-c", command], input=stdin,
                              capture_output=True, text=True, cwd=cwd, env=env, timeout=30)
        return done.returncode, done.stdout, done.stderr

    assert run() == (0, "", "")                                    # no editor is running
    with Background(folder, port=8950) as bg:
        (folder / ".claude" / "launch.json").write_text(json.dumps({"configurations": [{"name": "t", "port": bg.server.server_port}]}))
        assert run() == (0, "", "")                                # an editor, nothing selected yet
        bg.session.page_stream("A", True)
        bg.session.set_state({"slide": "this-week", "step": 1, "selection": "title", "tab": "A", "ago": 90_000})
        code, out, err = run()
        assert (code, err) == (0, "") and out == (f"livedeck selection: p2 this-week / title (title), selected 1 min ago; the editor page "
                                                  f"is open. Details: '{folder}/ld' sel '{folder}'\n")
        (folder / "deck.yaml").write_text("livedeck: 1\nslides: [")
        assert run() == (0, "", "")                                # a deck that does not load
    stray = tmp_path / "stray" / ".claude" / "hooks" / "livedeck-selection.sh"       # a copy with no deck around it
    stray.parent.mkdir(parents=True)
    stray.write_text(script.read_text())
    stray.chmod(0o755)
    assert run(stray) == (0, "", "")
