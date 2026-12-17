# Liv — Linked Interactive Visuals

A fast local-first browser editor and offline presentation format for figures and interactive HTML widgets. Slides can
be either a self-contained single-file `<html data-liv="2">` presentation (double-click to present offline in any
browser with zero server, right-click **Open With → Liv** or run `liv open` to edit) or a plain-text `deck.yaml`
folder for code-linked figures.

## What it is

Bring figures (and optional live `type: html` demos); Liv gives you one browser renderer (`web/js/render.js`) across the
editor, the projector window, the standalone `.html` player, and headless-Chrome PDF export—so what you edit is what you
present.

![Liv editor with built-in Agent Mode enabled](docs/agent-mode.png)

*Built-in Agent Mode (`⌘J`): select an element, type a change directly to the agent, and watch live, undoable edits appear in ~2 seconds.*

<p align="center">
  <img src="docs/mobile-review.gif" alt="Liv mobile review running parallel multi-agent edits across slides on iOS" width="340">
</p>

*Mobile review & Lite mode (`⇧⌘L`, automatic on iOS): tap elements (or **Multi** to select several), switch slides to run parallel agent edits in background tabs, and review live undoable updates from your phone.*

## Install

Needs macOS/Linux with Python 3.11+ and a Chromium-family browser (Google Chrome, Chromium, Edge, or Brave) for PDF export and HTML import. Set `LIV_CHROME` to override browser detection.

### PyPI (macOS & Linux — no Xcode CLT needed)

```bash
uv tool install liv-slides     # or: pipx install liv-slides / pip install liv-slides
liv --version
liv install-app                # optional (macOS): installs ~/Applications/Liv.app (Open With -> Liv)
```

### Homebrew (macOS, Apple Silicon)

Prebuilt bottles are published for Apple Silicon macOS (Intel Macs without Xcode CLT should use PyPI above):

```bash
brew install chenruidong/tap/liv
liv --version
liv install-app                # optional: installs ~/Applications/Liv.app (Open With -> Liv)
```

### From source

```bash
git clone https://github.com/chenruidong/liv.git
cd liv
python3 -m venv .venv
.venv/bin/pip install -e '.[test]'
.venv/bin/liv --help           # or: source .venv/bin/activate
```

Without installing, `PYTHONPATH=src .venv/bin/python -m liv ...` runs the same commands.

## Quick start

```bash
# Single-file HTML-first slides (double-click presents offline; `open` launches editor)
liv new talk.html --from path/to/figures                  # self-contained <html data-liv="2">
liv open talk.html                                        # opens editor (reusing running server if any)
liv export talk.html --html --public -o talk-public.html  # zero-leak public HTML
liv export talk.html                                      # PDF beside talk.html

# Folder slides (code-linked figures, git history; auto-syncs <folder>/<folder>.html presenter copy)
liv new myslides --from path/to/figures                   # one figure slide per image, plus myslides/myslides.html
liv serve myslides                                        # editor at http://127.0.0.1:8781/ (keeps myslides.html refreshed)
liv export myslides                                       # PDF to myslides/build/myslides.pdf
liv export myslides --html --public -o talk-public.html   # leak-checked public standalone .html

# macOS Finder integration: double-click .html -> browser; right-click Open With -> Liv -> editor
liv install-app                                           # installs ~/Applications/Liv.app (LSHandlerRank = Alternate)
```

### Built-in Agent Chat (`⌘J`) & Lite Mode (`⇧⌘L`)

Click **Agent** in the editor toolbar (or press `⌘J`) to open the built-in chat panel without leaving the editor. Every
message automatically includes the live slides path, current slide, and selected element(s) (including linked figure code),
and routes edits straight into the running editor so changes appear live and stay undoable with `⌘Z`.

Click **Lite** (or press `⇧⌘L`, or open with `?lite=1`) to switch into a clutter-free workspace built for focused
agent-driven edits: a clean dark top bar with running-job status, horizontal slide pills, the slide canvas, and the
tabbed Agent Chat panel—nothing else. Click **Full editor** (or press `⇧⌘L` again) to restore your full editor layout.

**Phone view** activates automatically on narrow viewports (≤ 768 px, e.g. opening `liv serve` on your iPhone via
`tailscale serve --bg --https=8781 http://127.0.0.1:8781`, or preview with `?phone=1`): it defaults to Lite mode in a
stacked layout with swipeable slides on top (tap to select elements, **Multi** to select several, without accidental
drags) and the agent picker, model/effort toggle, and composer at the bottom. Switching to another slide automatically
opens a fresh agent request while keeping prior slides' running jobs alive in tabs, and **+ New** queues additional
requests on the same slide.

By default it invokes `agy` (Antigravity CLI using a pre-warmed persistent stream with `claude-sonnet-5-5-low` and fast
direct ops, ~2–3 s per edit, escalating to full CLI tools automatically for code-backed figures), with built-in adapters
for `claude` and `codex`. Customize the default provider, flags, model, or add any custom CLI in `~/.config/liv/agent.json`
(or `LIV_AGENT_CONFIG`):

```json
{
  "default": "agy",
  "agents": {
    "agy": { "command": "agy", "args": ["--dangerously-skip-permissions", "--disable-slash-commands"], "model": "claude-sonnet-5-5-low", "warm_stream": true },
    "claude": { "command": "claude", "args": ["--permission-mode", "acceptEdits"] },
    "codex": { "command": "codex", "args": ["-c", "sandbox_mode=\"workspace-write\"", "--skip-git-repo-check"] }
  }
}
```

The **Model** and **Effort** selectors under the agent picker choose what the next turn runs on. The lists come from each
CLI: Claude Code's aliases (`sonnet`, `opus`, `haiku`, `fable`, with `--effort low…max`), `agy models` (agy's ids carry the
level, so *Claude Opus 5.5* at *high* runs `--model claude-opus-5-5-high`), and `codex debug models` (each model with the
reasoning levels it supports, passed as `-c model_reasoning_effort=…`). **Default** adds nothing to the profile above,
and a level the model does not take is refused before anything runs. The choice is kept per agent (in liv's cache
folder, not in `agent.json`), and each reply shows the model it ran on. A profile's `"models": ["id", …]` replaces the list.
Codex runs in any slides folder (`--skip-git-repo-check`), but its sandbox keeps the network off, so its `liv` commands
cannot reach the editor; add `"-c", "sandbox_workspace_write.network_access=true"` to its `args` to allow that.

### Importing from other formats

Importing slides exported from PowerPoint (`.pptx`), Google Slides, Keynote, Claude Slides, and standalone HTML is supported via `liv import FILE -o OUT` (or directly via `liv open` / **Open With → Liv**).

### Interactive `type: html` widgets & Phone Remote

Slides can include first-class `type: html` widget boxes (`@scope`-isolated CSS, optional JS `mount(root, ctx)`, poster,
and declarative controls). Double-click a widget in the editor (or click **Interact** in the inspector) to operate live
controls, and approve downloaded HTML widget scripts via the editor trust banner or `liv allow FILE.html`.

Both `/present` and standalone `.html` slides wire [`ptr`](https://github.com/chenruidong/ptr)
(**P**hone **T**o **R**emote, pronounced *pointer*) natively (`R` or **Remote** button for
phone control, speaker notes, timer, laser pointer, and widget controls). To deploy your own Cloudflare Worker relay
or run a local Tailscale Funnel relay, install the optional companion CLI:

```bash
npm install -g @chenruidong/ptr      # or (Apple Silicon macOS): brew install chenruidong/tap/ptr
ptr init --backup https://slides-remote.<you>.workers.dev
ptr deploy --secret
ptr setup
```

Liv automatically reads `~/.config/liv/remote.json`, `~/.config/ptr/config.json`, environment variables
(`PRIMARY_RELAY`, `BACKUP_RELAY`, `PRESENTER_KEY`), or a legacy `.env`. Use `liv export ... --html --public`
(or **File → Export Public HTML…**) to strip remote secrets with an automated zero-leak check.

## The slide format

```yaml
liv: 1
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

Six templates (`title`, `figure`, `agenda`, `text`, `appendix`, `free`), a top-level `agenda` highlighted via `focus`,
build steps (`step: n`), `extends`, and an optional `theme.yaml`. Full design and protocol specs live in
[docs/DESIGN.md](docs/DESIGN.md) and [docs/CONTRACT.md](docs/CONTRACT.md).

## Tests

```bash
.venv/bin/python tests/run.py -q         # everything, in 3 pytest processes side by side, about 100 s
.venv/bin/pytest -q                      # everything in one process, about 260 s
.venv/bin/pytest -q tests/test_lint.py   # one file
```

`tests/test_ui.py` drives the editor in headless Chromium with Playwright (skips itself if Playwright's Chromium is missing); the PDF test requires Chrome and `pypdf`.

## Layout of the repository

```
src/liv/
  model.py       loads deck.yaml or native .html (dual storage), checks it, resolves every slide into positioned elements
  htmldoc.py     parses #liv-doc / #liv-assets, verifies round-trip equivalence, saves atomically
  bundle.py      bundles <html data-liv="2"> (selective WOFF2, --compact WebP, scoped widget CSS, IIFE runtime)
  agent.py       built-in Agent Chat runner (agy, claude, codex, warm streaming, fast direct ops)
  trust.py       script trust store (~/.config/liv/trusted.json) for type: html widgets (`liv allow FILE.html`)
  remote_cfg.py  relay credential resolution, SHA-256 room/token derivation, and --public leak verification
  remote_sync.py compares/syncs vendored web/remote/ against ptr (Phone To Remote) checkout or Homebrew install
  macos.py       builds Liv.app droplet (`liv install-app`, LSHandlerRank = Alternate for .html)
  layout.py      template geometry: where each element sits, in pt on the 960 x 540 page
  theme.py       type scale, colours, bands, budgets and the other defaults
  ops.py         the edit operations (set_text, set_html, set_box, demote_to_notes, ...), each checked against `expect`
  lint.py        the communication lint (words, floor, takeaway, figure text, overflow, widget_*, ...)
  server.py      the editor server: ops, undo, live updates, Keynote HTML save/recovery, registry, git save, export
  httpbase.py    small stdlib HTTP server and revision counter; watch.py polls the files for changes
  yamlio.py      round-trip YAML with atomic writes
  export.py      PDF, standalone HTML (`--public`, `--compact`, `--no-remote`), screenshots and measured layout
  importer.py    `liv import`: a .pptx, HTML slides, or a v0 slides.py into a folder or standalone .html
  htmlrender.py  sandboxed HTML slide importer (headless Chrome over a pipe); html_read.py, html_build.py
  pptx.py        reads .pptx with the standard library and maps slides onto templates
  figs.py        figures for agents: lookup, `protect`, provider, redraw, pixel diff, undo
  cache.py       the figure cache: `liv add`, `cache check`, `py`, built-in provider, data pull
  writeback.py   `liv build --keep-edits`: writes deck.yaml edits back into deck.py's fixed source
  build.py       `liv build` (`--init`, `--pull`, `--keep-edits`, `--html OUT.html`)
  handoff.py     `liv fill`: populates figure folders from a handoff manifest
  weekly.py      `liv new --weekly` template and helpers
  guide.py       agent guides (`liv guide`) and editor selection hooks
  selection.py   `liv sel`: editor selection state
  cli.py         the `liv` command
  web/           index.html (editor), present.html, print.html, handout.html; js/render.js, js/widgets.js, js/editor.js,
                 js/chat.js; remote/; css/; fonts/ (WOFF2 + TTF, OFL); agent guides
docs/            DESIGN.md (decisions), CONTRACT.md (shapes), agent-mode.png, mobile-review.gif
tests/           pytest suite, including Playwright UI tests
```

## Status and roadmap

- **v2 HTML-first (2026-12-06):** self-contained `<html data-liv="2">` format with selective WOFF2 fonts & `--compact`
  WebP, dual storage + sidecar builds, Keynote-style `⌘S` save & recovery + running-server CLI routing, built-in Agent
  Chat (`⌘J`), first-class `type: html` widgets + trust gate, native `ptr` integration + `--public` leak check,
  `liv open`, `liv import ... -o talk.html`, and macOS `Liv.app`.
- **Core editor & lint (done):** model, theme, one renderer, `/print` export and `/present`, file watcher, lint, ops
  with `expect`, inline text editing, build steps, undo/redo, notes pane, lint badges and dots, a lint pane (click
  the top-bar error / warning count: every finding by slide, click one to see it ringed on its slide), drag/resize/snap,
  filmstrip reorder, git save, weekly slides, PowerPoint import, and HTML import.
- **Planned:** outline view in the editor, designed handout, interactive figure crop tool, PPTX export, multi-select
  align/distribute, commit visual diff, and GUI for figure recipes.
