# livedeck

A fast browser editor and offline presentation format that turns figures and interactive HTML widgets into a
presentation. A deck can be either a self-contained single-file `<html data-livedeck="2">` presentation (double-click to
present offline in any browser with zero server, right-click **Open With → Livedeck** or run `livedeck open` to edit)
or a plain-text `deck.yaml` folder for code-linked figures and weekly meetings.

## What it is

You bring figures (and optional live `type: html` demos); livedeck gives you a presentation with one message per slide:
a claim as the title, one big figure, a takeaway bar, and everything dense in the speaker notes. The browser is the
layout engine: one renderer (`web/js/render.js`) draws the editor, the projector window, the standalone `.html` player,
and the PDF, so what you edit is what you present. The PDF is printed by headless Chrome from that same page, in a
second or two.

## Why it looks the way it does

The first version of the neural-analysis deck (v0) got three pieces of feedback: too much text, font too small, and
it was built for the author's own iteration rather than for an audience. The tool makes those hard to repeat:

- **One message per slide.** The title is a full-sentence claim; a figure slide has a takeaway ("So what...").
- **A floor under the text.** The font stepper stops at the deck's floor: 18 pt (14 pt on appendix slides) unless the deck's
  `theme.yaml` sets `floor`, which `livedeck import` does when the original has smaller text. A smaller size in `deck.yaml`
  is a lint error. Only the citation (16 pt) and the page number (12 pt) are exempt.
- **Word budget.** The audience layer (everything projected) warns above 30 words and errors above 50.
- **Speaker layer.** `notes`, `source` and `recipe` are never projected. They sit beside the slide in the editor and
  go into the handout. Demote text to the notes with `N`, promote it to the takeaway with `T`.
- **No shrink.** Text that does not fit is never scaled down and never continues on a "(cont.)" page. It gets a red
  outline and a lint badge, and you fix it with fewer words, a demotion, an appendix slide or build steps.
- **Figures must be readable.** The lint estimates the printed size of the text inside a raster figure and errors
  below 14 pt, suggesting you crop one panel or split the figure over two slides.

The full rationale is in [docs/DESIGN.md](docs/DESIGN.md).

## Install

Needs Python 3.11 or newer and a Chromium-family browser (Google Chrome, Chromium, Edge or Brave). Without one, run
`playwright install chromium`; set `LIVEDECK_CHROME` to a browser binary to override the search.

```bash
cd /Users/rc/code/presentation
python3 -m venv .venv
.venv/bin/pip install -e '.[test]'
.venv/bin/livedeck --help          # or: source .venv/bin/activate
```

Without installing, `PYTHONPATH=src .venv/bin/python -m livedeck ...` runs the same commands.

## Quick start

```bash
# Single-file HTML-first deck (double-click presents offline; `open` launches editor)
livedeck new talk.html --from path/to/figures  # self-contained <html data-livedeck="2">
livedeck open talk.html                         # opens editor (reusing running server if any)
livedeck export talk.html --html --public -o talk-public.html  # zero-leak public HTML
livedeck export talk.html                       # PDF beside talk.html

# Folder deck (code-linked figures, weekly template, git history)
livedeck new mydeck --from path/to/figures      # one figure slide per image, plus a title slide
livedeck serve mydeck                           # editor at http://127.0.0.1:8781/ (opens your browser)
livedeck export mydeck                          # PDF to mydeck/build/mydeck.pdf
livedeck export mydeck --html -o talk.html      # export folder deck to self-contained .html

# macOS Finder integration: double-click .html -> browser; right-click Open With -> Livedeck -> editor
livedeck install-app                            # installs ~/Applications/Livedeck.app (LSHandlerRank = Alternate)
```

### From a PowerPoint, Google Slides, Keynote or Claude Slides deck

```bash
livedeck import talk.pptx -o mydeck           # a new deck folder: deck.yaml, figures/, the agent guides
livedeck lint mydeck --measure                # what does not fit livedeck's rules, measured in its own renderer
```

Every app exports a `.pptx`:

- **PowerPoint:** the file itself (File > Save As > PowerPoint Presentation for an old `.ppt`).
- **Google Slides:** File > Download > Microsoft PowerPoint (.pptx).
- **Keynote:** File > Export To > PowerPoint (untested: no Keynote file was at hand).
- **Claude Slides:** its `.pptx` download.

The .pptx import executes nothing in the file and follows no link out of it. Every slide stays as it is: text where it was, in its
typeface, size, colour and line spacing (bullets and indents too), shapes (rectangles, rounded boxes, ellipses, arrows,
triangles, custom shapes, lines with arrow heads, gradients, shadows, rotation) as editable shapes, backgrounds, and what the
layout and master draw on every slide. A shape with text is one element you click and move. Typefaces the file embeds
(Claude Slides embeds Inter and Space Grotesk) are written to `fonts/` and used; any other typeface is drawn in a vendored
look-alike (Calibri as Carlito, Arial as Liberation Sans, ...), and the import names it. The deck's `theme.yaml` holds the
typefaces, the palette, the title's look and place and the page number, so a slide pins only what differs. Speaker notes
stay notes, word for word, hidden slides stay hidden and sections become the agenda. Text is never shrunk and never moved
off the slide, so too many words or too small a type shows up as lint findings. Tables come in as one text per cell (a
table style chosen by name is not applied). Charts, SmartArt, animations and a style that changes inside one line do not
come in. The import prints what it kept and what it left out. On a 22-slide Claude Slides talk the result differs from the
original render by 0.7 % of the page's luminance (the earlier template mapping: 5.5 %, a blank page: 5.9 %).
`livedeck import talk.pptx -o mydeck --map` maps the slides onto livedeck's templates instead (a cover becomes the title
slide, a title with one to three pictures the figure slide, a title with bullets the text slide, the rest free slides).

Every picture is a plain image in the figure cache, `figures/<id>/` (see Weekly decks), and the deck works without
anything else: editor, lint, export. **Which code draws a picture is not something livedeck works out:** it never
looks for, matches or hashes a figure against analysis code. A picture is linked by filling its folder: `figure.yaml`
(`code`, `python`, `data`) and `draw.py`, by hand, by asking Claude to walk you through it (the deck's `CLAUDE.md`,
"Linking a picture to its code"), or, when the deck came with a handoff folder whose manifest names each plot's
script, with `livedeck fill` (see "A deck that came with its scripts"), which copies what the manifest names and
searches nothing. `livedeck fig` then redraws it from code. A slides.py of the v0 deck
still imports the same way. Either import makes a new deck: a folder that already holds a `deck.yaml` is refused, so an
import never replaces a deck you have edited.

### From an HTML deck

```bash
livedeck import external.html -o talk.html    # runs in sandbox and outputs a self-contained <html data-livedeck="2">
livedeck import external.html -o mydeck       # runs the page, presses its key, writes a deck folder
livedeck import external.html -o mydeck --stage '#frame' --key PageDown     # when it cannot tell which box or which key
```

A deck made as one HTML file (a script draws the slides) is run to be read, so the page runs in a sandbox that reaches
nothing: its own made-up address served by the browser itself, a policy that allows no request to anywhere, no window, no
download, a clock and a random-number generator the importer controls. It is pressed (`ArrowRight` unless `--key` says
otherwise) until nothing new shows, and every slide, with its reveals as steps, comes in as the audience sees it:
text, shapes, gradients, pictures, inline SVG, a canvas as a picture, a dark page as the slide's background. The result is
the same free-slide deck a .pptx gives, checked in the same way. Importing twice gives the same deck. What is live (a demo
that starts, a counter) is not a step: the slide shows how it opens and its notes name what changed. A monospace stack is
drawn in the vendored Liberation Mono, a weight or colour that changes inside one line takes the largest part's, and
the import prints each of these. It needs Chrome or Chromium (the same one `livedeck export` uses) on macOS or Linux.

**Auto-import on open:** opening an eligible multi-slide foreign `.html` deck (≥ 2 slides) directly via **Open With → Livedeck** (`Livedeck.app`), `livedeck open FILE.html`, or **File → Open…** automatically runs the sandboxed importer under the hood, saves a new native `<name>.livedeck.html` file in the same folder (without overwriting existing files), and switches the editor directly into that new file. Non-deck HTML pages are refused cleanly with an error banner.

### Built-in Agent Chat (`⌘J`)

Click **Agent** in the editor toolbar (or press `⌘J`) to open the built-in chat panel without opening a separate terminal or workspace folder. Every message automatically includes the live deck path, current slide, and selected element(s) (including figure cache / `draw.py` info), and routes edits straight into the running editor so changes appear live and stay undoable with `⌘Z`.

By default it invokes `agy` (Antigravity CLI using a pre-warmed persistent stream with `claude-sonnet-5-5-low` and fast direct ops, ~2–3 s per edit, escalating to full CLI tools automatically for code-backed figures), with built-in adapters for `claude` and `codex`. Customize the default provider, flags, model, or add any custom CLI in `~/.config/livedeck/agent.json` (or `LIVEDECK_AGENT_CONFIG`):

```json
{
  "default": "agy",
  "agents": {
    "agy": { "command": "agy", "args": ["--dangerously-skip-permissions", "--disable-slash-commands"], "model": "claude-sonnet-5-5-low", "warm_stream": true },
    "claude": { "command": "claude", "args": ["--permission-mode", "acceptEdits"] },
    "codex": { "command": "codex", "args": ["--full-auto"] }
  }
}
```

### Interactive `type: html` widgets & Phone Remote

Slides can include first-class `type: html` widget boxes (`extras` with `type: "html"`, `box`, `html`, `@scope`-isolated
`css`, optional `js` exporting `mount(root, ctx)`, optional `poster`, and `controls`). In the editor, widgets have a
selection shield by default for clicking/dragging/resizing; **double-click** (or click **Interact** in the inspector)
to operate live sliders, buttons, and canvases, and press **Esc** (or click outside) to exit Interact mode. Edit
widget code directly in the inspector (`HTML`, `CSS`, `JS` → **Apply Code**), or via `livedeck op ... set_html`.
Downloaded `.html` files containing widget scripts or markup start untrusted until approved via the editor trust
banner (**Allow & Run Scripts**) or `livedeck allow FILE.html`.

Both `/present` and standalone `.html` decks wire [`slides-remote`](https://github.com/chenruidong/slides-remote)
(`SlideRemote.init`) natively (`R` or **Remote** button + status dot `#remote-dot`, slide picker, speaker notes, timer,
touchpad laser/spotlight, Phone Simulator drawer, and declarative widget `controls`). Configure local relay credentials
via env (`PRIMARY_RELAY`, `BACKUP_RELAY`, `PRESENTER_KEY`) or `~/.config/livedeck/remote.json`; `⌘S` embeds only relay
URLs and derived `room`/`token` (never raw `PRESENTER_KEY`), and `livedeck export ... --html --public` (or **File →
Export Public HTML…**) strips remote secrets and enforces an automated zero-leak check before writing.

### The projector

The projector window is at `http://127.0.0.1:8781/present` (or press `P` in the editor). If port 8781 is busy, the
server says what holds it (another deck's editor, or another program) and takes the next free one (8782, ...); if
this deck's own editor is already there, it says so and starts no second one. `livedeck serve --no-open` does not
open a browser; `--port P` asks for another port. `export` and the other commands work without a running editor (they
use one that is running: on the port the deck's `.claude/launch.json` names, on 8781 to 8800, or on the earlier
defaults 8765 to 8780). `export --final` prints only the last build step of each slide.

The server listens on 127.0.0.1 only. To open the editor from your other devices, publish its port on your tailnet:
`tailscale serve --bg --https=8781 http://127.0.0.1:8781` gives `https://<this-mac>.<tailnet>.ts.net:8781/`, open to
this Mac's tailnet owner only (other tailnet users get 403); `tailscale serve --https=8781 off` takes it down. 8781 is
the editor's default port (and the one `new --weekly` writes into `.claude/launch.json`), so the address shows
whichever deck is served there; a deck moved on to 8782 is not on it. On a Mac whose apps dashboard keeps usage logs,
the editor on 8781 logs which kind of request came from which device (never what was asked for or sent).

## The editor in one screen

- **Filmstrip (left):** thumbnails with a lint dot per slide. Click to go to a slide, drag to reorder, `+ slide` adds
  one, and dropping an image from the Finder adds a figure (on the slide) or a new slide (on the filmstrip).
- **Stage (centre):** the slide at the size you will project. Click selects, a second click (or a double-click) edits text, a click inside
  a selected text box edits all its bullets, drag moves,
  handles resize, snap guides appear against other elements. A drag from empty stage (or from the grey around the
  slide) selects every element with a part in its rectangle, and Shift-click adds or drops one: several selected move
  together (drag any of them, or the arrow keys) and Delete removes them all, each in one undo. Red outline means overflow. The strip below has the build
  steps; what other steps show stays on the stage, faint (figures tagged with their step), so nothing seems missing
  at step 1. The projector and the PDF show only the step.
- **Inspector (right, top):** position, size, font size (the deck's floor, 18 unless its theme says), alignment, bold and italic, step and until, the
  figure's source, and "To notes" / "To takeaway".
- **Slide menu (above the stage):** `+ text`, `+ takeaway`, `+ arrow`, `+ figure`, duplicate, hide, delete. The takeaway
  is optional, so a slide shows no empty bar for it: `+ takeaway` adds one (figure and free slides) and opens it for typing.
- **Lint:** there is no panel. The pill in the top bar counts the findings of the whole deck, the filmstrip and the slide
  menu show a dot or a badge per slide, and a dot on the stage marks the element (just outside its top-right corner).
  **Click a dot** and the element is selected and a note opens beside it: each finding's level, rule and message, and a
  button for its fix when it has one (reset the size, move the text to the notes, ...; Cmd-Z undoes it). **Click the
  error or warning badge above the stage** for the same note listing the whole slide, including findings that have no
  element, such as the word budget. Esc, a click anywhere else, another slide or the x closes the note. Lint stays a
  badge: nothing in the note blocks editing, presenting or export.
- **Speaker notes (right, bottom):** never projected; dense material belongs here.
- **Messages (bottom left):** only failures, in red. An edit that works says nothing (the slide shows it, Cmd-Z or
  Undo takes it back), and neither does an undo, a redo, a change Claude or another editor writes, a save, an export
  or a key that does nothing (Cmd-Z with nothing to undo, N with no text selected, `[` at the floor). A red message
  says why an edit was not saved (deck.yaml changed under it: your text and "Apply anyway"; deck.yaml does not load)
  or why an undo, a redraw, an upload, a save or an export failed.
- **Top bar:** `File ▾` menu (`New…`, `Open… ⌘O`, `Save ⌘S`, `Save As… ⇧⌘S`, `Export Public HTML…`, `Export PDF ⌘E`),
  `• Edited` / `Saved` indicator (HTML decks use Keynote-style explicit `⌘S` Save with local crash recovery), Undo,
  Redo, Present, Remote (`R`), Export PDF, Save, Talk view, and `?`.
  Export PDF reads "Exporting…" while it prints, then "Open PDF" beside it opens the file (`build/` for folders, or
  beside the `.html` file).
  The chip "Claude sees: p6 · auc" is what "this" means to Claude Code: the page and the element you last selected
  (the slide alone after Esc). With two editor windows it follows the one you last clicked in, and the other says so.

| Key | Action |
| --- | --- |
| Double-click text, or click it again when selected | edit; Enter starts a new line (in a bullet: a new bullet below it with the caret in it, split at the caret, and typing goes on there; on This week and Overview: a new point), Shift-Enter a line break inside a bullet; Esc, Cmd-Enter or a click outside: done, the text kept, and after Enter in a bullet the bullet you were typing is selected; Ctrl-Z or Cmd-Z: backs the whole edit out (right after it: undoes it); Tab: done, the next text |
| Click inside a selected text box | edit all its bullets as one text: Enter a new bullet, Shift-Enter a line break inside the bullet, Backspace at a line's start joins it to the line above, Tab / Shift-Tab in and out (weekly), Esc, Cmd-Enter or a click outside: done (one undo); Ctrl-Z or Cmd-Z backs it all out |
| Arrows / Shift | nudge 1 pt / 10 pt; Cmd-arrows resize |
| `[` `]` | font size -2 / +2 (the deck's floor, 18 unless its theme says) |
| `0` | reset the box to the template |
| `1`-`9` | show the element from this step |
| `N` `T` `A` | demote to notes; promote to takeaway; spill slide notes to an appendix |
| `,` `.` | previous / next step (rolls over to the previous / next slide); Up / Down with nothing selected: slides |
| Alt-`1`-`6`, Alt-N | template: title, figure, agenda, text, appendix, free (weekly decks: last week, this week, overview, point, summary, free); add a slide (weekly: a point of this section) |
| Shift-S | split the body lines into one step each |
| Double-click widget, `Esc` | enter Interact mode on a `type: html` widget (or click Interact in the inspector) to operate live controls; `Esc` (or click outside) exits Interact mode |
| Cmd-Z (or Ctrl-Z), Shift-Cmd-Z | undo, redo |
| Cmd-S, Shift-Cmd-S, Cmd-O, Cmd-E, Cmd-D | save (`⌘S`: writes `.html` or git commit), Save As…, Open…, export PDF, duplicate selected element(s) or slide |
| Cmd-C, Cmd-X, Cmd-V, Cmd-A | copy / cut / paste selected element(s) across slides; select all unlocked elements on the slide |
| Cmd-B, Cmd-I, Cmd-U, Alt-Cmd-C/V | bold, italic, underline; copy style / paste style |
| Cmd-G, Shift-Cmd-G, Cmd-L | group / ungroup elements; lock / unlock selected element(s) |
| Cmd-], Cmd-[, Shift-Cmd-], Shift-Cmd-[ | bring forward, send backward, bring to front, send to back |
| Cmd-F, Cmd-K, Cmd-J, Cmd-= / -, Cmd-0 | deck-wide find & replace; command palette; agent chat panel; zoom in / out / fit (Cmd+wheel zooms, Space+drag pans) |
| Alt-drag, Shift-drag, Right-click | duplicate on drag; constrain move to horizontal/vertical axis (Shift snaps rotate 15°, line endpoints 45°); context menu on elements and filmstrip slides |
| Drag an arrow / endpoints | moves it, or drags its start/end handles (arrow keys nudge it) |
| `P`, `R`, Tab, `Z` | projector window (`G` go to slide, `O` slide overview grid, `N` presenter notes + timer + next preview, `P` laser pointer, `R` phone remote, `B` blackout, `W` whiteout); phone remote status & simulator; talk view; back-row preview |
| Tab, Shift-Tab | weekly decks, with a bullet selected or being edited: one level in or out (on This week a point becomes a section and back; + bullet there adds a point below the selected line) |
| Alt-Up, Alt-Down, drag | a This week or Overview line one place up or down, or dragged where the bar shows: the point (into the next section at the ends) or section moves, and its slides with it. Dragging a point slide in the filmstrip into another section moves its point there |
| `B` | selected figure: the drawing before its last redraw, and back |
| Backspace | remove the selected element (or all the selected ones) |
| Drag on empty stage, Shift-click | select every element with a part in the rectangle (Shift: add to the selection); add or drop one. Several selected: a drag of any of them, or the arrows, moves them all; Backspace removes them all; one undo each |
| Click a lint dot, or the error / warning badge above the stage | read the finding (rule, message, fix); Esc or a click elsewhere closes it |
| Alt-click an agenda item | focus it (on an agenda slide; the focus menu next to the template does the same) |

In the projector: Right, Space or click on the right half advance; Left or Backspace go back; `B` blanks the screen,
`F` is full screen, `L` stops it following the editor's slide.

## The deck format

```yaml
livedeck: 1
meta: {title: Learning by watching, author: Ruidong Chen}
agenda: [{id: cost, text: Multiple cost functions}, {id: agency, text: Internal model of agency}]
slides:
  - id: title
    template: title
    title: Learning by watching
    hero: figures/monkey_fruit_ninja.png
    byline: Ruidong Chen · MIT McGovern Institute
  - id: songbird
    template: figure
    title: Songbirds are driven by more than one cost function
    figures: [{id: setup, src: figures/songbird_setup.png, source: "Murdoch et al. 2017, Fig. 1"}]
    takeaway: {text: Do noise and strobe reinforce the same way?, kind: question, step: 2}
    cite: Murdoch, Chen, Goldberg, 2017
    boxes: {setup: [120, 116, 720, 312]}     # pinned [x, y, w, h] in pt; delete the line to reset
    notes: Two reinforcers, two effectors, four pairings. Dense detail lives here.
  - {id: agenda-agency, template: agenda, focus: agency, asides: [What is the format of the self model?]}
  - id: summary
    template: text
    title: What to remember
    body: [One rewarded object updates the rule, {text: The animal tests hypotheses, step: 2}]
```

Six templates (`title`, `figure`, `agenda`, `text`, `appendix`, `free`), a deck-level `agenda` that agenda slides
highlight with `focus`, build steps (`step: n` shows an element from step n; the PDF gets one page per step),
`extends` to copy a slide, and an optional `theme.yaml`. Element ids, ops and the lint rules are specified in
[docs/DESIGN.md](docs/DESIGN.md); the JSON and HTTP shapes in [docs/CONTRACT.md](docs/CONTRACT.md).

## Working with Claude Code

`deck.yaml` is the source of truth, so Claude Code edits it directly and a running editor shows the change within a
second. If the YAML does not parse, the editor shows a banner with the line number and keeps the last good deck on
screen. `livedeck new` puts a `CLAUDE.md` in the deck folder, so a Claude Code session opened there already knows the
format and the rules ([src/livedeck/web/CLAUDE_DECK.md](src/livedeck/web/CLAUDE_DECK.md)).

```bash
livedeck lint mydeck --json                 # findings: slide, element, rule, level, fix
livedeck lint mydeck --measure              # also measure text overflow in headless Chrome
livedeck outline mydeck                     # titles, takeaways and lint per slide
livedeck show mydeck 8 [--json]             # page 8 (or a slide id): elements, boxes, lint, figure files and code
livedeck sel mydeck [--json]                # what is selected in the editor: page, element, a figure's code and redraw command
livedeck op mydeck '{"op": "set_text", "at": "songbird/title", "text": "...", "expect": "old title"}'
livedeck shot mydeck 8 -o /tmp/p8.png       # look at one slide as a PNG
livedeck fig mydeck 8 --set tick_w_scale=2  # redraw page 8's figure with one setting changed (needs a figure provider)
```

A figure tweak ("page 8: make the spike ticks twice as wide") is one command when the deck declares a figure provider,
a small script of the deck's own that knows how its figures are drawn:

```yaml
protect: [../live]                     # livedeck never writes here, not even through a link in figures/
figure_provider: {python: ~/miniconda/envs/imitation-phys/bin/python, script: figure_provider.py}
```

`livedeck show mydeck 8` then also prints the code that draws each figure (file:line), its data and its settings.
`livedeck fig mydeck 8 --set KEY=VALUE` redraws the figure and checks what changed in pixels against a redraw with the
old settings. It writes the changed region old | new to a `diff.png` under `.livedeck/figs/`, then replaces the figure
file (a link is replaced, its target is never written) and keeps the setting in the figure's `recipe.set`. `--dry`
replaces nothing, `--undo` puts the previous file or link back, and `--edit` copies the drawing code into the
deck's overlay when a setting does not exist yet. The protocol is in [docs/CONTRACT.md](docs/CONTRACT.md) §8.

`8` is a page number. Wherever a command takes a slide or a figure (`show`, `shot`, `fig`, `callout`, `lint --slide`,
`cache`, `py`) it also takes a slide id, `slide/element` (the address ops use) or a figure's name: its id on the
slide, its cache id, its file name. All of them go through one lookup, which matches names exactly and takes no first
match: a name that fits several slides or figures (`figure`, on four slides of `examples/talk`) is refused with the
list, each line starting with what to type instead.

`op` takes `expect` (the text or box you saw) and refuses a stale edit, so Claude Code and your mouse never overwrite
each other silently. Every write also checks that deck.yaml has not changed since it was read and otherwise applies
its ops again to the newer file, so several agents can edit one deck at once. `--dry-run` prints the YAML diff first; `op mydeck -` reads one JSON op per line from stdin.
**"This figure" is what you selected.** Click a plot in the editor and ask Claude Code, Codex or Antigravity to “make this line thicker.”
LiveDeck includes the selected slide and element with each prompt, so you can leave out the slide number.
For Codex or Antigravity, open the chat in the deck folder (in Codex, trust the project and review/enable the LiveDeck
`UserPromptSubmit` hook with `/hooks`; Antigravity discovers `.agents/hooks.json` automatically). For an existing deck, run `livedeck guide mydeck` first.
The editor’s top bar shows the selection. `livedeck sel mydeck` prints the same in full (for a figure: its cache folder,
the `draw.py` line, the data, the settings and the exact redraw command) for agents without the hook; several
elements selected at once (a drag across the stage, Shift-click) are listed one by one, and “these” means all of them. It exits
non-zero with the candidates when nothing is selected, when the element is gone, or when the record is stale (the
editor page that made it is closed and the selection is more than 10 minutes old); the agents then ask instead of
guessing.
Good prompts are goal-shaped: "make every lint error on this deck go away without making any text smaller" or "turn
slide `switching` into a three-step build".

**One conversation, many agents.** The main conversation never does the work itself: it sends each request to a
background subagent the moment you send it, so you can send the next request while earlier ones run.

- `deck-edit` handles text, steps, slides and figure settings, and a weekly batch of figure paths.
- `figure-cache` builds one figure's cache.
- `livedeck-dev` makes a livedeck change in its own worktree on `task/<name>`.

The main conversation tracks what each agent is changing. A request about a slide an agent is already working on
goes to that agent. Each agent reports back in a few lines, and its questions come back to you through the main
conversation. The guide is [src/livedeck/web/CLAUDE_ORCHESTRATOR.md](src/livedeck/web/CLAUDE_ORCHESTRATOR.md); the
agents are in [src/livedeck/web/agents/](src/livedeck/web/agents/). `livedeck new` puts both into the deck's
`.claude/`. `livedeck guide mydeck` adds or updates them in a deck made earlier, and keeps any file it replaces under
`.livedeck/`. It also installs the selection hook, merging it into Claude Code’s `.claude/settings.json`, Codex’s
`.codex/hooks.json` and Antigravity’s `.agents/hooks.json` alongside any existing hooks.

## Making a deck from your analysis repository

Ask Claude Code, in the repository that holds your analysis, for a deck. With the `livedeck` skill of your agent
kit it reads livedeck's making guide ([src/livedeck/web/CLAUDE_MAKING.md](src/livedeck/web/CLAUDE_MAKING.md);
`livedeck guide --print making` prints it anywhere, before any deck exists) and makes one folder that is the whole
artifact: the plots your code saved, each as `figures/<id>/` with its copied plotting function, its tables and its
settings; the slides, with every number that quotes the data computed in `deck.py`; and the PDF. It writes only into
that folder, never into your repository. From then on the deck is yours: `livedeck build` makes it again with no
agent, `--pull` brings in new data, and what you change in the editor goes into its source with `--keep-edits` (all
below). The same guide's part B brings in a deck that was made elsewhere, with the request to give the chat that
makes it.

## Building a deck without Claude

```bash
livedeck build mydeck                 # deck.yaml from deck.py, every figure from its folder, check, lint, the PDF
livedeck build mydeck --pull          # first copy again every table whose source file changed
livedeck build mydeck --keep-edits    # first write the edits made in the editor into the deck's source
```

A deck folder holds its own sources, and `livedeck build` makes again everything they derive, with no agent: each
figure from its folder (`figures/<id>/draw.py`, `code/`, `data/`, `settings.json`), the PDF, and, when the folder has a
`deck.py`, the slides. `deck.py` is the deck's own script. It prints the deck as JSON in `deck.yaml`'s own format, so a
title can quote a number it computes from a table and a loop can make one slide per session; it is run with the python
its first line names (`# python: ~/miniconda/envs/x/bin/python`):

```python
# python: ~/miniconda/envs/x/bin/python
import csv, json
acc = [float(r["accuracy"]) for r in csv.DictReader(open("figures/learning-curve/data/curve.csv"))]
slides = [
    {"id": "cover", "template": "free", "title": "Learning after a rule change",
     "boxes": {"title": [64, 150, 800, 70]},
     "extras": [{"id": "who", "type": "text", "text": "Toy data", "box": [64, 252, 600, 30], "style": {"size": 18}}]},
    {"id": "learning", "template": "figure", "title": f"Accuracy reaches {acc[-1]:.2f} by trial {len(acc)}",
     "figures": [{"id": "learning-curve", "src": "figures/learning-curve/figure.png"}]},
]
print(json.dumps({"livedeck": 1, "meta": {"title": "Learning"}, "theme": "theme.yaml", "slides": slides}))
```

The script gives text and boxes and measures nothing: the browser lays the text out, and what does not fit is a lint
finding after the build (lint never fails a build). With `--pull`, the tables a figure folder copied from your analysis
outputs (`figure.yaml`, `data`, rule `copied`) are copied again when their source changed; an extracted table is listed
for you to bring in. In a figure whose code was handed over and has your word (below), a pull takes only plain tables
and pictures (`.csv`, `.tsv`, `.txt`, `.json`, `.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`): a changed file of any other
type could be loaded as code, so the build names it and leaves the copy you read; read the new one and copy it in
yourself. Every file a build replaces is kept under `.livedeck/build/<time>/`, and the build says where.

**Edits made in the editor and a rebuild.** A rebuild writes what `deck.py` prints, so it would drop a slide edit made
in the editor. It never does that silently: the build marks the `deck.yaml` it writes (`meta.built`, a hash of the
deck) and replaces a `deck.yaml` only while it is still exactly what a build wrote. After an edit it stops, changes
nothing, and lists what differs (`p2 learning/title: 'old' -> 'new'`), so you can put the edit into the deck's source
(`deck.py` and the files it reads; or ask Claude to); once `deck.py` prints the deck as edited, the build goes through.
`--discard-edits` replaces the file and keeps the edited one. **`--keep-edits` carries the edits into the source for
you**, when `deck.py` names the file that holds the slides it does not compute (a comment on one of its first five
lines, `# fixed: slides.json`; `--init` below writes it): each edit is written to the same place in that file, `deck.py`
is run on it and must print exactly the deck you edited (with whatever else the source changed since, a new table for
instance), and then the build goes on. It carries a changed text, box, style, step or notes, an element or a slide
added or removed, and the slides in another order, all of them or none (not yet: an agenda item added, removed or
moved, and in a weekly deck a point or a section added, removed or moved). An edit of a text `deck.py` computes, of a
slide it makes in a loop, or of a value the source itself changed since the last build is not carried: the build
names it with the reason and writes nothing, so you undo that one edit or put it into `deck.py` yourself. The file
changes only in the edited values (its layout stays), and the one it replaces is kept under `.livedeck/build/<time>/`
beside the edited `deck.yaml`. A plain build never writes your source. So: what `deck.py` computes belongs in
`deck.py`; anything else you can change in the editor and keep with `--keep-edits`, or type into the fixed file; and
figure settings live in the figure folder and survive every rebuild. A deck without a `deck.py` (a weekly deck, an
imported one) is unaffected: its `deck.yaml` stays the source and a build only redraws its figures. Opening the
editor, selecting, undoing an edit, `fig --set`, `lint`, `export` and `shot` are not edits. The exit code is 1 when
the deck was not built (the script failed, an edited deck was refused, a figure did not draw, `check` found errors).
Details: [docs/CONTRACT.md](docs/CONTRACT.md) §6.

**A source for a deck that has none.** `livedeck build mydeck --init` turns a deck that has only a `deck.yaml` (an
imported one, one made by hand) into a generated one: it writes `slides.json`, the slides exactly as they are, with
their ids and every key, in a form you can edit, and a small `deck.py` that prints that file, and it marks `deck.yaml`
as built. Nothing else changes, and the next `livedeck build` has nothing to write. From then on a slide change that
should last goes into `slides.json`, and a text that quotes a number can be computed in `deck.py`. It refuses a deck
that already has a `deck.py`.

**A deck that came with its scripts.** A deck made elsewhere (a chat that cannot run livedeck) can arrive as a `.pptx`
plus a handoff folder: the scripts that drew its plots, their tables, and a `manifest.csv` with one row per picture
(`slide_number`, `alt_text`, `script_file`, `data_files`, `options`). After `livedeck import`, `livedeck fill mydeck
HANDOFF` puts each script and its tables into the folder of the figure the row names, by slide number and alt text
exactly, with the script's named options as the figure's settings:

```bash
livedeck import talk.pptx -o mydeck
livedeck build mydeck --init
livedeck fill mydeck handoff/ --python ~/miniconda/envs/x/bin/python   # 3 filled, 2 copied, 41 no script (of 46 rows)
livedeck build mydeck                 # goes through: "3 wait for the user's word", their handed-over pictures are shown
# read mydeck/figures/<id>/draw.py and code/ for each figure that waits, then:
livedeck allow mydeck image-13-1 image-13-4 image-23-1
livedeck build mydeck                 # now their scripts run and the three figures are redrawn
```

`fill` only copies files and writes each figure's card: it runs none of the scripts, refuses a path that leaves the
handoff folder, and leaves a folder that already has drawing code. `--python` names the python that has the scripts'
packages in each card it fills. **Handed-over code waits for your word.** Until you give it with `livedeck allow`,
nothing runs a filled figure's code: `livedeck fig`, the figure settings in the editor and `livedeck cache check`
refuse and say where the code is to read, and a build goes through with the picture the figure came with. `livedeck
allow mydeck` lists the figures that wait; `--all` takes them all. The word is recorded in the figure's card and
stays; neither `fill` (with `--python` or run again) nor `--pull` gives it. The wait has three known limits: the
refusal names `draw.py` and `code/` to read, but not the files in `data/` that a script could load as code (a pickle,
a `.py`); it prints file names as they are, so a crafted name could reword the instruction; and your word is not tied
to file contents, so a `--pull` between your reading and `livedeck allow` can still change a file of a figure that
waits. A script that has no `draw(data, out, *, options)` function is copied but its `draw.py` is left for you to
write. A row that fits no figure, or several, is reported and nothing is guessed.

## Weekly decks

The lab's weekly-meeting template (`projects/presentation/reference/weekly_template.pdf` in Dropbox) is a kind of deck
of its own, built in one Claude conversation from figure paths:

```bash
livedeck new --weekly "$DROPBOX/projects/presentation/weekly/2026-10-15"   # only the template; Last week from last week's deck
cd "$DROPBOX/projects/presentation/weekly/2026-10-15" && ./ld serve .     # or the browser pane: .claude/launch.json
./ld add . PATH1 PATH2                    # each figure into figures/<id>/, with leads to its code, data and threads
./ld cache list .                         # every cached figure: its check, and the page and slide/element showing it
./ld cache check . ID                     # does the cached code redraw the original pixel for pixel?
./ld fig . ID --set fit_slot=true         # redraw it for its slot in the presentation style
./ld py . ID -c "..."                     # a quick analysis against the figure's cached data
./ld callout . ID --frac 0.6 0.1 0.9 0.4 --text "this epoch" --step 3
```

`ID` is the figure's cache id (its folder, `figures/<id>/`). A figure may be called something else on its slide
(`id:` under `figures:`), so every command that takes a figure or a slide takes any of its names: the cache id, the
id on the slide, a page (`6`), a slide id, or `slide/element` as in an op. `--figure NAME` picks one figure of a slide
that has two.

The deck looks like the template (Helvetica Neue on grey, Section / Point headers, italic sentence bullets, figures on
the right, builds of one new thing each) and lints by it instead of the talk's rules. Its sections and points are one
list in `deck.yaml` (`sections:`) that This week, the overviews and every point slide draw from. Each figure's
folder holds the original, the drawing code and the data it reads (copied from the analysis repository at a recorded
commit, which is never written), its settings, and what it shows; livedeck redraws it from there, so a tweak, a
redraw for the slide, the numbers in a bullet and next week's refresher never go back to the analysis. The deck's
`CLAUDE.md` (from `src/livedeck/web/CLAUDE_WEEKLY.md`) is the procedure a Claude session follows, with the brief for
the one subagent per figure that builds its cache. Slot redraws use the poster profile of
[aidapiccato/figure-style](https://github.com/aidapiccato/figure-style) when it is installed in the figure's python,
the same values otherwise.

## Examples

- `examples/talk`: the conference style. Thirteen slides, an agenda that comes back three times with a different
  `focus` and asides (`extends` copies the first agenda), a four-step build (`timeline`), a three-line build
  (`yardstick`), takeaway bars and citations. It exports to 18 pages (13 with `--final`). `livedeck lint` shows only
  notes about missing figure sources.
- `examples/initial_neural_analysis`: the v0 deck, imported with `livedeck import` (the dense reading guides moved to
  the notes). `livedeck lint examples/initial_neural_analysis` reports 14 errors and 11 warnings: figures whose text
  would print at 7.5 to 12.5 pt and titles of 15 to 29 words. That list is the work left to turn it into a talk. A
  figure slide without a takeaway is fine: the takeaway is optional (a title of under four words without one is flagged).

```bash
livedeck serve examples/talk
livedeck lint examples/initial_neural_analysis
```

## Tests

```bash
.venv/bin/pytest -q                      # everything, about 20 s
.venv/bin/pytest -q tests/test_lint.py   # one file
```

`tests/test_ui.py` drives the editor in headless Chromium with Playwright (type, drag, steps, undo, an edit made on
disk); it skips itself when Playwright's Chromium is missing (`.venv/bin/playwright install chromium`). The
PDF test needs Chrome and `pypdf`.

## Layout of the repository

```
src/livedeck/
  model.py       loads deck.yaml or native .html (dual storage), checks it, resolves every slide into positioned elements
  htmldoc.py     parses #livedeck-doc / #livedeck-assets, verifies round-trip equivalence, saves atomically
  bundle.py      bundles <html data-livedeck="2"> (selective WOFF2, --compact WebP, scoped widget CSS, IIFE runtime)
  trust.py       script trust store (~/.config/livedeck/trusted.json) for type: html widgets (`livedeck allow FILE.html`)
  remote_cfg.py  relay credential resolution, SHA-256 room/token derivation, and --public leak verification
  remote_sync.py compares/syncs vendored web/remote/ against sibling slides-remote checkout
  macos.py       builds Livedeck.app droplet (`livedeck install-app`, LSHandlerRank = Alternate for .html)
  layout.py      template geometry: where each element sits, in pt on the 960 x 540 page
  theme.py       type scale, colours, bands, budgets and the other defaults
  ops.py         the edit operations (set_text, set_html, set_box, demote_to_notes, ...), each checked against `expect`
  lint.py        the communication lint (words, floor, takeaway, figure text, overflow, widget_*, ...)
  server.py      the editor server: ops, undo, live updates, Keynote HTML save/recovery, registry, git save, export
  httpbase.py    small stdlib HTTP server and revision counter; watch.py polls the files for changes
  yamlio.py      round-trip YAML with atomic writes
  export.py      PDF, standalone HTML (`--public`, `--compact`, `--no-remote`), screenshots and measured layout
  importer.py    `livedeck import`: a .pptx, an HTML deck, or a v0 slides.py into a folder or standalone .html
  htmlrender.py  the sandbox that runs an HTML deck (headless Chrome over a pipe, every request refused, its own clock); html_read.py
                 presses the deck's key and reads each press (web/import/extract.js, in the page); html_build.py writes the deck
  pptx.py        reads a .pptx with the standard library and maps its slides onto the templates; pictures into the cache
  figs.py        figures for agents: the lookup of slides and figures, `protect`, the provider, redraw, pixel diff, undo
  cache.py       the figure cache: `livedeck add` and its leads, `cache check`, `py`, the built-in provider, the pull of new tables
  writeback.py   `livedeck build --keep-edits`: the edits of deck.yaml written into the file deck.py names as its fixed part
  build.py       `livedeck build`: deck.yaml from deck.py, the figures, check, lint, PDF, and optional `--html OUT.html`;
                 `--init`: the source (slides.json, deck.py) of a deck that has none
  handoff.py     `livedeck fill`: figure folders filled from a handoff folder's manifest (scripts, tables, settings); runs nothing
  weekly.py      `livedeck new --weekly`: the template, last week carried over, ./ld, .claude/launch.json (both also for a plain deck)
  guide.py       the agent guides a deck carries: CLAUDE.md, .claude/orchestrator.md, .claude/agents/ (`livedeck guide`; `--print making`: the making guide),
                 and the editor selection hook for Claude Code, Codex and Antigravity (.claude/settings.json, .codex/hooks.json, .agents/hooks.json)
  selection.py   `livedeck sel`: the editor's selection record, how current it is, the hook's one line
  cli.py         the `livedeck` command
  web/           index.html (editor), present.html, print.html, handout.html; CLAUDE_WEEKLY.md; js/render.js (the one
                 renderer), js/widgets.js, js/editor.js; remote/ (vendored remote.js); css/; fonts/ (WOFF2 + TTF, OFL);
                 CLAUDE_DECK.md; CLAUDE_ORCHESTRATOR.md and agents/ (the main conversation routes, subagents work)
docs/            DESIGN.md (decisions), CONTRACT.md (shapes), DESIGN_BRIEF.md, DESIGN_PANEL.md
examples/        talk, initial_neural_analysis          tests/   pytest, including Playwright UI tests
```

## Status and roadmap

- **v2 HTML-first (2026-12-06):** self-contained `<html data-livedeck="2">` format with selective WOFF2 fonts & `--compact`
  WebP, dual storage + sidecar builds, Keynote-style `⌘S` save & recovery + running-server CLI routing, first-class
  `type: html` widgets + trust gate, native `slides-remote` integration + `--public` leak check, `livedeck open`,
  `livedeck import ... -o talk.html`, and macOS `Livedeck.app` (`LSHandlerRank = Alternate`).

- **Phases 1 and 2, done:** model, theme, the one renderer, `/print` export and `/present`, file watcher, lint, the v0
  importer, both examples; the editing loop with ops and `expect`, inline text, N/T/A, build steps, agenda focus,
  font stepper, undo and redo, notes pane, lint badges and dots, filmstrip reorder, add/duplicate/delete, Save as git commit.
- **Phase 3, partly:** drag, resize, snap and the inspector exist. Still to do: an outline view in the editor (the
  `outline` command exists), a designed handout (`export --handout` already prints each slide with its notes and
  sources), and figure crop (`crop:` is in the format but has no editor tool).
- **Phase 4, later:** PPTX export from the measured page model, multi-select align and distribute, a visual diff
  between commits, and a GUI for figure recipes.
- **Weekly decks (2026-10-08):** the weekly template as `kind: weekly`, `new --weekly`, the figure cache (`add`,
  `cache`, `py`, the built-in provider for `fig` and the editor's figure settings), `callout`, and the weekly lint.
- **PowerPoint import (2026-11-17):** `livedeck import FILE.pptx` (DESIGN 24). Importing an edited .pptx again into
  the same deck is not planned.
- **HTML import (2026-12-05):** `livedeck import FILE.html` (DESIGN 31): the page is run in a sandbox and read press by press.
