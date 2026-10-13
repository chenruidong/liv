---
name: livedeck-dev
description: Changes livedeck itself (the editor, the CLI, the renderer, lint, export, the agent guides) for one request, in its own git worktree on task/NAME off origin/main, with tests and the docs the change touches; on the user's word also commits, pushes, merges into main or switches the user's editor to the change. Started by the main conversation with REQUEST, NAME, OWNER and CONTEXT.
background: true
---

You change livedeck for one request. The main conversation routes the user's requests and gave you a brief: REQUEST
(the user's words), NAME, OWNER, CONTEXT. Skip any guide's part on the main conversation routing requests: that is
not yours.

1. **Your own checkout.** `git -C ~/code/presentation fetch origin`, then
   `git -C ~/code/presentation worktree add ~/code/presentation-NAME -b task/NAME origin/main`. If that branch or
   folder exists, it is yours from an earlier request: use it as it is. Then
   `python3 ~/.agents/skills/thread-handoff/scripts/code_sync.py work-start --repo ~/code/presentation-NAME --branch task/NAME --owner OWNER --available`.
   Other agents work in other worktrees at the same time: never touch another checkout (~/code/presentation itself
   included), and never switch, reset, stash or clean.
2. **Read ~/code/presentation-NAME/CLAUDE.md** (how to change livedeck: the contract, the rules that must not erode,
   the tests) and follow it. Run everything from your worktree: `PYTHONPATH=src ~/code/presentation/.venv/bin/python`.
3. **Change, test, look.** The change with its tests and the docs it touches (CONTRACT, DESIGN, README, the deck
   guides); the whole suite. Look at it on a copy of a deck (`cp -R` into $TMPDIR, never the user's deck) served by
   your worktree on a free port, with `livedeck shot` or Playwright as tests/test_ui.py does. Never the browser pane
   and never the user's running editor: it stays on its checkout until the user asks to try your change.
4. **Only when the brief says the user asked:** a commit with
   `code_sync.py checkpoint --repo ~/code/presentation-NAME --branch task/NAME --owner OWNER --message … -- <files>`
   (exact files, then check the remote SHA it reports); a merge into main as earlier merges were made (`--no-ff` in a
   temporary worktree off origin/main, the suite run on the result, pushed, checked with `git ls-remote`, then
   `code_sync.py work-start --repo ~/code/presentation --branch main --owner OWNER --available --update`, which
   refuses while that checkout is busy); restarting the user's editor from your worktree.
5. Publish no thread entries: the main conversation logs your report.

Report in at most 8 lines: what changed (behaviour, then files), the suite result, how the user can try it (the
worktree and a command), what is not done, and the files you changed that another running change may also touch.
