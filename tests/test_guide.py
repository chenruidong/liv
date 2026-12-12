"""The agent guides a deck carries (guide.py): CLAUDE.md, the orchestrator guide it imports, the subagents, and the
hook that gives Claude Code, Codex and Antigravity the editor selection with each prompt."""
import json
import os
import subprocess
from pathlib import Path

import pytest

from liv import cli, guide, weekly
from liv.server import Background

ROOT = Path(__file__).resolve().parents[1]
AGENTS = ("deck-edit", "figure-cache", "liv-dev")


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
    kept = list((folder / ".liv").glob("guide-*/CLAUDE.md"))
    assert len(kept) == 1 and kept[0].read_text() == "# an older guide\n"
    assert all(what == "unchanged" for _, what in guide.install(folder, weekly=True))


def test_import_keeps_a_deck_guide_that_is_there(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("# mine\n")
    out = dict(guide.install(tmp_path, weekly=False, replace=False))
    assert out["CLAUDE.md"] == "kept" and (tmp_path / "CLAUDE.md").read_text() == "# mine\n"
    assert out[".claude/agents/liv-dev.md"] == "written"


def test_the_agents_and_where_the_guides_import_them():
    for name in AGENTS:
        shipped = guide.WEB / "agents" / f"{name}.md"
        meta = _frontmatter(shipped)
        assert meta["name"] == name and meta["background"] == "true" and len(meta["description"]) > 80
        link = ROOT / ".claude" / "agents" / f"{name}.md"         # this repo's sessions use the same files
        assert link.is_symlink() and link.resolve() == shipped.resolve()
    for deck_guide in ("CLAUDE_DECK.md", "CLAUDE_WEEKLY.md"):
        assert "\n@.claude/orchestrator.md\n" in (guide.WEB / deck_guide).read_text()
    assert (ROOT / "CLAUDE.md").read_text() == "@AGENTS.md\n" and (ROOT / "AGENTS.md").is_file()


# ------------------------------------------------------------------------------------------ the selection hook ---
def _ours(settings: dict) -> list[dict]:
    return [h for group in settings["hooks"]["UserPromptSubmit"] for h in group["hooks"] if "liv-selection" in h["command"]]


def test_new_decks_get_the_selection_hook(tmp_path: Path):
    """Both kinds of deck: a script that runs `liv sel DECK --hook` and a UserPromptSubmit entry naming it."""
    weekly_deck = Path(weekly.new_deck(tmp_path / "2026-11-17")["dir"])
    (tmp_path / "figs").mkdir()
    cli.main(["new", str(tmp_path / "talk"), "--from", str(tmp_path / "figs")])
    for folder in (weekly_deck, tmp_path / "talk"):
        settings = json.loads((folder / ".claude" / "settings.json").read_text())
        assert settings == {"hooks": {"UserPromptSubmit": [{"hooks": [{
            "type": "command", "command": '"$CLAUDE_PROJECT_DIR"/.claude/hooks/liv-selection.sh', "timeout": 10}]}]}}
        codex = json.loads((folder / ".codex" / "hooks.json").read_text())
        assert codex == {"hooks": {"UserPromptSubmit": [{"hooks": [guide.CODEX_HOOK_ENTRY]}]}}
        agy = json.loads((folder / ".agents" / "hooks.json").read_text())
        assert agy == {guide.AGY_HOOK_NAME: {"PreInvocation": [guide.AGY_HOOK_ENTRY]}}
        script = folder / ".claude" / "hooks" / "liv-selection.sh"
        assert os.access(script, os.X_OK) and '-m liv sel "$DECK" --hook' in script.read_text()
        assert '-m liv sel "$DECK" --hook --antigravity' in script.read_text()


@pytest.mark.parametrize(("settings", "entry"), [(guide.SETTINGS, guide.HOOK_ENTRY), (guide.CODEX_SETTINGS, guide.CODEX_HOOK_ENTRY)])
def test_the_hook_is_merged_into_settings_that_are_there_and_added_once(tmp_path: Path, capsys, settings, entry):
    folder = Path(weekly.new_deck(tmp_path / "2026-11-17")["dir"])
    mine = {"permissions": {"allow": ["Bash(./ld:*)"], "deny": ["Read(./secrets/**)"]}, "env": {"FOO": "1"}, "something_new": [1, {"a": None}],
            "hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": "~/bin/my-hook.sh", "timeout": 3}]}],
                      "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo pre"}]}]}}
    path = folder / settings
    before = json.dumps(mine, indent=4)
    path.write_text(before)
    (folder / ".claude" / "hooks" / "liv-selection.sh").unlink()
    cli.main(["guide", str(folder)])
    out = capsys.readouterr().out
    assert ".claude/hooks/liv-selection.sh: written" in out and f"{settings}: selection hook added, the rest kept" in out
    merged = json.loads(path.read_text())
    assert len(_ours(merged)) == 1 and merged["hooks"]["UserPromptSubmit"][0] == mine["hooks"]["UserPromptSubmit"][0]
    assert merged["hooks"]["UserPromptSubmit"][1] == {"hooks": [entry]}
    rest = {**merged, "hooks": {**merged["hooks"], "UserPromptSubmit": merged["hooks"]["UserPromptSubmit"][:1]}}
    assert rest == mine and list(merged) == list(mine), "everything else is as it was, in its order"
    kept = list((folder / ".liv").glob(f"guide-*/{settings}"))
    assert len(kept) == 1 and kept[0].read_text() == before
    # again: nothing changes, nothing is added twice
    text = path.read_text()
    cli.main(["guide", str(folder)])
    assert f"{settings}: unchanged" in capsys.readouterr().out and path.read_text() == text
    assert all(what == "unchanged" for _, what in guide.install(folder, weekly=True))
    # an entry of ours from an older liv is brought up to date where it is, with what the user added to it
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
        assert (code, err) == (0, "") and out == (f"liv selection: p2 this-week / title (title), selected 1 min ago; the editor page "
                                                  f"is open. Details: '{folder}/ld' sel '{folder}'\n")
        (folder / "deck.yaml").write_text("liv: 1\nslides: [")
        assert run() == (0, "", "")                                # a deck that does not load
    stray = tmp_path / "stray" / ".claude" / "hooks" / "liv-selection.sh"       # a copy with no deck around it
    stray.parent.mkdir(parents=True)
    stray.write_text(script.read_text())
    stray.chmod(0o755)
    assert run(stray) == (0, "", "")


def test_antigravity_hook_merges_and_leaves_unmergeable_alone(tmp_path: Path, capsys):
    folder = Path(weekly.new_deck(tmp_path / "2026-11-17")["dir"])
    path = folder / guide.AGY_SETTINGS
    mine = {
        "lint-checker": {"PostToolUse": [{"matcher": "run_command", "hooks": [{"type": "command", "command": "./lint.sh"}]}]},
        "other": {"PreInvocation": [{"type": "command", "command": "./other.sh"}]},
    }
    before = json.dumps(mine, indent=4)
    path.write_text(before)
    cli.main(["guide", str(folder)])
    out = capsys.readouterr().out
    assert f"{guide.AGY_SETTINGS}: selection hook added, the rest kept" in out
    merged = json.loads(path.read_text())
    assert list(merged) == [*mine, guide.AGY_HOOK_NAME]
    assert {k: merged[k] for k in mine} == mine
    assert merged[guide.AGY_HOOK_NAME] == {"PreInvocation": [guide.AGY_HOOK_ENTRY]}
    kept = list((folder / ".liv").glob(f"guide-*/{guide.AGY_SETTINGS}"))
    assert len(kept) == 1 and kept[0].read_text() == before
    # idempotent on re-run
    text = path.read_text()
    cli.main(["guide", str(folder)])
    assert f"{guide.AGY_SETTINGS}: unchanged" in capsys.readouterr().out and path.read_text() == text
    # preserves user keys on the named hook and updates our entry in place
    merged[guide.AGY_HOOK_NAME]["enabled"] = False
    merged[guide.AGY_HOOK_NAME]["PreInvocation"][0].update(timeout=99, note="mine")
    path.write_text(json.dumps(merged))
    guide.install(folder, weekly=True)
    updated = json.loads(path.read_text())
    assert updated[guide.AGY_HOOK_NAME] == {"enabled": False, "PreInvocation": [{**guide.AGY_HOOK_ENTRY, "note": "mine"}]}
    # unmergeable files are left alone; empty file gets the hook
    for bad in ("{ not json", '["a list"]', '{"liv-selection": []}', '{"liv-selection": {"PreInvocation": {}}}'):
        path.write_text(bad)
        result = dict(guide.install(folder, weekly=True))
        assert result[guide.AGY_SETTINGS].startswith("kept as it is: ") and path.read_text() == bad
    path.write_text("")
    assert dict(guide.install(folder, weekly=True))[guide.AGY_SETTINGS].startswith("selection hook added")
    assert json.loads(path.read_text()) == {guide.AGY_HOOK_NAME: {"PreInvocation": [guide.AGY_HOOK_ENTRY]}}


def test_antigravity_hook_command_runs_from_agents_dir_and_emits_json(tmp_path: Path):
    """Run the registered .agents/hooks.json command with cwd=.agents/ against a live editor."""
    folder = Path(weekly.new_deck(tmp_path / "deck with spaces" / "2026-11-17")["dir"])
    agents_dir = folder / ".agents"
    command = json.loads((folder / guide.AGY_SETTINGS).read_text())[guide.AGY_HOOK_NAME]["PreInvocation"][0]["command"]

    def run(invocation_num: int = 0) -> tuple[int, dict, str]:
        stdin = json.dumps({"hookEventName": "PreInvocation", "invocationNum": invocation_num, "cwd": str(folder),
                            "conversationId": "conv-1", "lastUserInput": "make this bigger"})
        done = subprocess.run(["/bin/sh", "-c", command], input=stdin, capture_output=True, text=True,
                              cwd=agents_dir, timeout=30)
        return done.returncode, json.loads(done.stdout), done.stderr

    assert run(0) == (0, {}, "")                                    # no editor running
    with Background(folder, port=8951) as bg:
        (folder / ".claude" / "launch.json").write_text(json.dumps({"configurations": [{"name": "t", "port": bg.server.server_port}]}))
        assert run(0) == (0, {}, "")                                # editor running, nothing selected
        bg.session.page_stream("A", True)
        bg.session.set_state({"slide": "this-week", "step": 1, "selection": "title", "tab": "A", "ago": 90_000})
        code, data, err = run(0)
        expected = (f"liv selection: p2 this-week / title (title), selected 1 min ago; the editor page "
                    f"is open. Details: '{folder}/ld' sel '{folder}'")
        assert (code, err) == (0, "") and data == {"injectSteps": [{"systemMessage": {"systemMessage": expected}}]}
        assert run(1) == (0, {}, "")                                # mid-turn invocation skipped
        (folder / "deck.yaml").write_text("liv: 1\nslides: [")
        assert run(0) == (0, {}, "")                                # broken deck still emits {}
    (folder / guide.HOOK).unlink()
    assert run(0) == (0, {}, "")                                    # missing script still emits {}


def test_guide_print_needs_no_deck(tmp_path: Path, capsys, monkeypatch):
    """`guide --print NAME` is how a session reads a guide before any deck folder exists: it prints and writes
    nothing.  `cache-brief` is the brief of the weekly guide, its one source, for a deck of any kind."""
    monkeypatch.chdir(tmp_path)
    cli.main(["guide", "--print", "making"])
    out = capsys.readouterr().out
    assert out == (guide.WEB / "CLAUDE_MAKING.md").read_text() and out.startswith("# Making a liv deck")
    cli.main(["guide", "--print", "cache-brief"])
    brief = capsys.readouterr().out
    weekly_text = (guide.WEB / "CLAUDE_WEEKLY.md").read_text()
    assert brief.startswith(guide.BRIEF_HEADING) and brief in weekly_text and brief.count("\n## ") == 0
    assert "> Build the liv figure cache for one figure." in brief and "> 8. Reply in at most 12 lines" in brief
    assert weekly_text.count(guide.BRIEF_HEADING) == 1                       # the heading the extraction rests on
    cli.main(["guide", "--print", "deck"])
    assert capsys.readouterr().out == (guide.WEB / "CLAUDE_DECK.md").read_text()
    assert list(tmp_path.iterdir()) == []
    with pytest.raises(SystemExit):
        cli.main(["guide", "--print", "no-such-guide"])
    assert guide.names() == ["making", "deck", "weekly", "orchestrator", "cache-brief", "ops", "figures"]
    # the op shapes and the figure folder's contract, from printed text alone (docs/CONTRACT.md, sections 2 and 8)
    cli.main(["guide", "--print", "ops"])
    printed = capsys.readouterr().out
    assert printed.startswith("## 2. Ops") and "\n| set_text | at, text, expect? |" in printed and "\n## 3." not in printed
    assert "`at` is `\"<slide id>/<element id>\"`" in printed and "\n| add_slide | after?, slide? |" in printed
    cli.main(["guide", "--print", "figures"])
    printed = capsys.readouterr().out
    assert printed.startswith("## 8. Figures") and "figure.yaml" in printed and "\n## 7." not in printed
    assert list(tmp_path.iterdir()) == []


def test_a_plain_deck_gets_ld_and_a_launch_entry(tmp_path: Path, capsys):
    """`liv new` gives a plain deck what a weekly one has: ./ld (this liv, from inside the deck) and a
    .claude/launch.json for the browser pane; `guide DIR` gives an `ld` to a deck that has none and leaves one alone."""
    plain = tmp_path / "plain"
    cli.main(["new", str(plain), "--title", "A plain deck"])
    assert os.access(plain / "ld", os.X_OK) and "(written by `liv new`)" in (plain / "ld").read_text()
    run = subprocess.run([str(plain / "ld"), "check", str(plain)], capture_output=True, text=True, cwd=tmp_path)
    assert run.returncode == 0 and "2 slides" in run.stdout
    launch = json.loads((plain / ".claude" / "launch.json").read_text())["configurations"][0]
    assert launch["name"] == "deck-plain" and launch["runtimeArgs"][:4] == ["-m", "liv", "serve", str(plain)]
    week = Path(weekly.new_deck(tmp_path / "2026-10-15")["dir"])          # a weekly deck's are as they were
    assert "(written by `liv new --weekly`)" in (week / "ld").read_text()
    assert json.loads((week / ".claude" / "launch.json").read_text())["configurations"][0]["name"] == "weekly-2026-10-15"
    assert (week / "ld").read_text().splitlines()[2:] == (plain / "ld").read_text().splitlines()[2:]
    bare = tmp_path / "bare"
    bare.mkdir()
    (bare / "deck.yaml").write_text("liv: 1\nslides:\n  - {id: only, template: text, title: One slide}\n")
    capsys.readouterr()
    cli.main(["guide", str(bare)])
    assert "ld: written" in capsys.readouterr().out and "(written by `liv guide`)" in (bare / "ld").read_text()
    (bare / "ld").write_text("#!/bin/sh\n# mine\n")
    cli.main(["guide", str(bare)])
    assert "ld:" not in capsys.readouterr().out and (bare / "ld").read_text() == "#!/bin/sh\n# mine\n"
    assert not (bare / ".claude" / "launch.json").exists()                  # `guide` writes no launch entry


def test_ld_and_the_hook_fall_back_to_the_clone_the_making_guide_names(tmp_path: Path):
    """Where the python and the source that wrote a deck are gone (another machine, a removed checkout), its ``ld`` and
    its selection hook run the standard clone that CLAUDE_MAKING.md names, ~/code/liv."""
    assert "the standard clone `~/code/liv`" in " ".join((guide.WEB / "CLAUDE_MAKING.md").read_text().split())
    clone = tmp_path / "home" / "code" / "liv"
    (clone / "src").mkdir(parents=True)
    python = clone / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text('#!/bin/sh\necho "the clone: $PYTHONPATH $*"\n')
    python.chmod(0o755)
    deck = (tmp_path / "deck").resolve()
    (deck / ".claude" / "hooks").mkdir(parents=True)
    (deck / "deck.yaml").write_text("liv: 1\nslides: []\n")
    gone = {"python": str(tmp_path / "gone" / "bin" / "python"), "src": str(tmp_path / "gone" / "src")}
    (deck / "ld").write_text(weekly.WRAPPER.format(made_by="liv new", **gone))
    (deck / guide.HOOK).write_text(guide.HOOK_SCRIPT.format(**gone))
    env = {"HOME": str(tmp_path / "home"), "PATH": os.environ["PATH"]}
    for script, expected in (("ld", "-m liv lint ."), (guide.HOOK, f"-m liv sel {deck} --hook")):
        (deck / script).chmod(0o755)
        args = [str(deck / script)] + (["lint", "."] if script == "ld" else [])
        done = subprocess.run(args, cwd=deck, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
        assert done.stdout == f"the clone: {clone / 'src'} {expected}\n", (script, done.stdout, done.stderr)


def test_the_guides_name_no_path_of_one_machine_and_keep_the_rules():
    """The making guide goes to other machines with the kit skill: no home folder, no clone path.  It states the
    rules the deck guide has, in the same sense, and adds none about direct edits of deck.yaml."""
    making = (guide.WEB / "CLAUDE_MAKING.md").read_text()
    for name in ("CLAUDE_MAKING.md", "CLAUDE_DECK.md", "CLAUDE_ORCHESTRATOR.md", "agents/deck-edit.md", "agents/figure-cache.md"):
        text = (guide.WEB / name).read_text()
        assert "/Users/" not in text, name
        # the standard clone is named once, where the making guide says what a deck's ld falls back to
        assert text.count("~/code/liv") == (1 if name == "CLAUDE_MAKING.md" else 0), name
        assert "code/presentation" not in text, name                  # the clone's old folder
    flat = " ".join(making.split())
    for rule in ("`liv allow` is the user's; you never run it", "--keep-edits` when every edit in that list is one the user asked for",
                 "Never `--discard-edits` on your own", "Read anything, write only inside DECK", "nothing shrinks to fit",
                 "Lint is a badge and never stops a build", "Ids are never renamed"):
        assert rule in flat, rule
    assert "by writing deck.yaml" not in making and "direct edit" not in making
    for step in ("LD new DECK", "DECK/ld add DECK", "guide --print cache-brief", "DECK/ld build DECK --init", "DECK/ld build DECK --pull",
                 "LD import FILE.pptx -o DECK", "DECK/ld fill DECK HANDOFF --python PY", "DECK/ld allow DECK ID"):
        assert step in making, step
    assert "`ld guide --print making`" in (guide.WEB / "agents" / "deck-edit.md").read_text()
    for step in ("`--weekly`", "DECK/ld guide --print ops", "SCRATCH", "begins with the word `copied`", "filled` and `copied` alike",
                 "Never run `allow` yourself, in any form", "Without the word the deck is whole", "reported, not fixed"):
        assert step in flat, step
    deck_guide = (guide.WEB / "CLAUDE_DECK.md").read_text()
    assert "`liv guide --print ops`" in deck_guide and "A figure reported as `copied` waits as well" in deck_guide
    assert "`DECK/ld guide --print cache-brief`" in " ".join((guide.WEB / "agents" / "figure-cache.md").read_text().split())
    assert "`./ld guide --print making`" in (guide.WEB / "CLAUDE_DECK.md").read_text()
