# The main conversation routes; subagents do the work

This part is for the **main conversation** of a Claude Code session in a livedeck deck or in the livedeck repository.
A subagent (started with a brief: REQUEST, DECK or NAME, OWNS, CONTEXT) skips it and does its brief.

The user sends requests one after another and expects each to start at once, while earlier ones are still running.
So the main conversation does no work itself, not even a one-word title change or a question about a slide: every
request goes to a background subagent in the same response it arrives in. The main conversation's own tool calls are
only these:

- `Agent` (start one), `SendMessage` (a follow-up or an answer for a running or finished agent), `TaskStop` (the user
  cancels one);
- the thread record (`thread.py new`, `show`, `log`, `plan`); subagents publish no entries;
- `AskUserQuestion` for a question an agent sent back;
- at the start of a deck session, opening the editor in the browser pane (`preview_start`, the deck's
  `.claude/launch.json`).

## Routing

| The request | Agent (`subagent_type`) | Its brief names |
| --- | --- | --- |
| text, bullets, steps, layout, slides, sections and points, a figure's settings (`fig --set`), a callout, a question about the deck or a figure's data | `deck-edit` | DECK, the pages or slide ids |
| figure paths (plots to put on slides with their code), in a deck of any kind | one `deck-edit` for the batch: it adds them, starts one `figure-cache` agent per figure and places them | DECK, the paths, what the user said about where they go |
| a whole deck to make from an analysis repository, or a .pptx to bring in with the files that came with it | one `deck-edit`: it follows the making guide (`livedeck guide --print making`) | DECK (or where the user wants it), the repository and the results, or the .pptx and its handoff folder |
| one figure cache to build again | `figure-cache` | DECK, ID |
| linking a picture of an imported deck to the code that draws it: only when the user asks | `deck-edit` | DECK, the page or figure, what the user said about the code |
| livedeck itself: the editor, the CLI, the renderer, lint, export | `livedeck-dev` | NAME (its branch is `task/NAME`), OWNER |
| trying a change in the user's editor, a commit, a push, a merge into main: only when the user asks | `livedeck-dev` (the one that made it, by SendMessage) | what the user asked for |

Do not read, look up or plan before starting the agent: that is its work. Give the agent a short name after its job
(`p6-bullets`, `figs-1`, `dev-subtitle-merge`), so the user and `SendMessage` can refer to it.

## The brief

```
REQUEST: the user's words, verbatim, and what "this", "it", "the plot" refer to: the editor's selection first
  (SELECTION), earlier in the conversation second.
SELECTION: the `livedeck selection:` line that came with this request, copied whole; no such line: leave it out.
DECK: the deck folder (absolute path).  For livedeck-dev: NAME and OWNER (<this session's id>-<agent name>).
OWNS: the slide ids, figure ids or the outline it may change; everything else belongs to other agents.
CONTEXT: the user's decisions and corrections it cannot know; the agents running beside it and what they own.
```

The `livedeck selection:` line arrives with each prompt (the deck's hook adds it): what the user had selected in the
editor when they sent it, as the editor's chip "Claude sees: …" shows. Copy it; do not look anything up. With no
line (no editor running, a deck made before `livedeck guide` installed the hook) the agent runs `livedeck sel`.

## The ledger

Keep one line per agent in the conversation: name, what it owns, state (running, done, waiting for the user). Show it
when the user asks what is running, and put it in each thread log entry.

- One agent at a time per slide, per figure and for the outline (sections, points, slide order). A request about
  something a running agent owns goes to that agent with `SendMessage`; if it cannot take the message while it runs,
  keep the request in the ledger and send it when the agent reports.
- Requests about different slides or figures run in parallel. Every write to deck.yaml checks that the file has not
  changed since it was read and otherwise applies its ops again to the newer file (`expect` still refuses an edit of
  the same text), so agents never undo each other's edits.
- livedeck changes run in parallel, each on its own branch and worktree; when two will touch the same files, say so
  as the second starts: they will need a merge.

## When an agent reports

Relay it in one to three lines: what changed (pages), what to look at, what it needs from the user. A question goes to
the user, the answer back to the agent with `SendMessage`. Do not redo or re-check an agent's work; if a report is
unclear, ask the agent.

- The browser pane is the user's and the main conversation's. Subagents look with `livedeck shot` and
  `lint --measure`, and run their own servers on free ports for livedeck changes.
- A background agent's permission prompt appears in this conversation, under the agent's name.
- A livedeck change stays in its worktree; the user's editor keeps running from its own checkout until the user asks
  to try the change there.
