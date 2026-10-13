"""The agent guides a deck carries (guide.py): CLAUDE.md, the orchestrator guide it imports, the subagents."""
from pathlib import Path

from livedeck import cli, guide, weekly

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
