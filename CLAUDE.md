# liv: guide for Claude Code working in this repository

liv is a browser editor and offline presentation format that turns figures and interactive widgets into a
presentation. A deck is either a self-contained `<html data-liv="2">` file (double-click to present offline in any
browser, right-click **Open With → Liv** or `liv open` to edit) or a folder with `deck.yaml`; the server edits
either through ops, `render.js` renders it, headless Chrome prints the PDF. The user (Ruidong Chen, neuroscientist)
edits decks with Claude Code. This file is about changing liv itself. The guide for Claude Code editing a *deck*
is `src/liv/web/CLAUDE_DECK.md`; `liv new` copies it into each deck folder as `CLAUDE.md`. Weekly decks (`kind: weekly`, the lab's template; `liv new --weekly`) get `src/liv/web/CLAUDE_WEEKLY.md` instead,
the procedure for building one in a conversation from figure paths through the figure cache (`cache.py`). How a
session that is not in a deck yet makes one (from an analysis repository, or from a .pptx) is
`src/liv/web/CLAUDE_MAKING.md`, printed by `liv guide --print making`; no guide names a path of one
machine, and the cache brief has one source, the weekly guide (`guide --print cache-brief`). Do not
duplicate them here. User-facing overview: `README.md`; decisions: `docs/DESIGN.md` (17 and 18 for weekly decks).

## The main conversation routes, subagents work

A session here or in a deck runs as one orchestrator and many background subagents (DESIGN 21). The subagents are
`src/liv/web/agents/*.md` (this repo's `.claude/agents/` links to them; `liv new` and `liv guide` copy
them into a deck with the orchestrator guide below). Here most requests go to `liv-dev`; a request about one of
the user's decks goes to `deck-edit`, with that deck's folder.

@src/liv/web/CLAUDE_ORCHESTRATOR.md

## Run it

```bash
cd ~/code/liv                                           # this clone; a task worktree has no .venv: use ~/code/liv/.venv
export PYTHONPATH=src                                   # or: .venv/bin/pip install -e '.[test]'
.venv/bin/python -m liv --help                          # every command works without a running server
T=$(mktemp -d)/talk; .venv/bin/python -m liv new --weekly $T   # a scratch deck to try things on, never a user's deck
.venv/bin/python -m liv serve $T --no-open --port 8766  # foreground: run it in the background
.venv/bin/python -m liv check $T                        # schema + files: "6 slides, 0 finding(s)"
.venv/bin/python -m liv lint $T --measure               # --measure: headless Chrome measures overflow; exit 1 on errors
.venv/bin/python tests/run.py -q                        # whole suite in 3 pytest processes, about 100 s
.venv/bin/python tests/run.py -q -x -k undo             # files and other arguments go to each pytest as they are
.venv/bin/pytest -q                                     # whole suite in one process, about 260 s
.venv/bin/pytest -q tests/test_lint.py                  # one file
```

This repository has no `.claude/launch.json`; a deck has its own (`liv new` writes it), which the browser pane
serves. `serve` takes the next free port if the one asked for is busy and prints the URL it got; other agents may be
running servers on neighbouring ports.
Chrome comes from `/Applications` (or `LIV_CHROME`, or Playwright's Chromium, which the UI tests also use).
Every command run on a deck folder creates a `.liv/` there, and an export without `-o` goes to its `build/`.

## Read before changing a JSON shape

`docs/CONTRACT.md` is the agreement between the Python modules and the browser: §1 resolved deck JSON
(`Deck.resolved()` in `model.py`, weekly slides and `type: html` widgets included), §2 ops (`ops.py`), §3 server routes, §4 measured layout,
§5 lint findings, §6 CLI, §7 rendered DOM, §8 figures (`protect`, the figure provider protocol, `fig`; `figs.py`; the
figure cache and its built-in provider; `cache.py`), §9 native `<html data-liv="2">` format & dual storage,
§10 Keynote save semantics & running-server CLI routing, §11 `type: html` widgets & trust gate, §12 `ptr` &
`--public` leak verification, §13 `Liv.app` & import-to-HTML. `docs/DESIGN.md` has the decisions, the spec of `deck.yaml` and the lint table. A shape change
touches `model.py`, `render.js`, `editor.js`, `lint.py` and the tests together; change the contract text in the same
commit. A new op also goes into `CLAUDE_DECK.md` (its op list) and `tests/test_ops.py`.

## The rules that must not erode

- **The browser is the only text-layout engine.** CSS in `render.js` and `stage.css` wraps text; `measureSlide`
  measures it and posts `.liv/layout.json`. `layout.py` only computes each element's box in pt (the `box` in the
  resolved deck, from `theme.py` bands, or from the deck's `theme.boxes` where it pins one, as an imported deck does), which
  `render.js` draws as it is, plus `settle()` for the one measured case (agenda asides centred on the focused item). A
  text's measured height is its line boxes (`offsetHeight`), never `scrollHeight` (a glyph box under a tight line height
  would read as overflow). An imported deck (`liv import`, DESIGN 25) keeps every slide `free` with the file's own boxes:
  template geometry decides nothing there. If you change template geometry, change `layout.py` and check that
  `render.js`, `stage.css`, the editor's snap/reset-box code and `lint.py` (figure area, figure text) agree. The weekly
  geometry (`theme.WEEKLY["weekly"]`, `layout.weekly_*`) is measured from the template PDF: re-check a change by
  overlaying `liv shot --scale 1.5` on the template page rasterized at 1920 px (`sips -s format png -Z 1920`). Never
  add text wrapping or fitting in Python, and never a second renderer.
- **Nothing shrinks to fit.** No auto-fit, no scaling text down, no "(cont.)" pages. Overflow is a red outline and a
  lint finding with fixes (fewer words, demote, spill to appendix, split steps). The floor is a deck's
  own: its theme's `floor` (`theme.py`: 18 unless the theme says; appendix 14 and annotations 14, never above `floor`; cite and
  number exempt), read by the editor stepper (`floorFor`) and the `min_pt` rule alike. `liv import` sets it to the original's
  smallest text size, so a deck keeps its own small text and the stepper steps 16 pt text to 14, not up to 18.
- **The audience layer is small and the speaker layer is not.** `notes`, `source`, `recipe` are never rendered on
  the stage. Word budget 30 warn / 50 error.
- **Lint is a badge, never a blocker.** Only `liv lint` turns errors into an exit code.

## Ops, undo, and writing the deck (dual storage & running-server routing)

- Every op that changes existing text, a box, widget code (`set_html`), or notes carries `expect` (what the caller saw).
  `ops.apply` refuses a stale one (`OpError`, HTTP 409) and writes nothing. Lint fixes carry `expect` too.
- `Deck.load`/`Deck.save()` handle both folder (`storage = "yaml"`) and standalone HTML (`storage = "html"`, `htmldoc.py` +
  `bundle.py`): YAML saves verify reload equivalence before `yamlio.write_atomic`; HTML saves bundle `<html data-liv="2">`,
  re-parse `#liv-doc` and `#liv-assets` via `htmldoc.verify_roundtrip`, check `disk_sha256` under `deck_lock`
  (`<cache_dir>/locks/` for `.html` files so no `.liv/` folder is created beside `.html`), and write atomically.
- In HTML mode, the browser editor uses Keynote-style explicit `⌘S` Save / `⇧⌘S` Save As with an in-memory working copy,
  a `• Edited` dirty indicator, and a crash-recovery snapshot (`<cache_dir>/recovery/`). When an editor server is running
  for a deck (`server.find_running` via `<cache_dir>/servers/<pid>-<port>.json`), CLI `op`, `callout`, `show`, `lint`,
  `outline`, `sel`, `export`, `shot`, and `fig` (via `/api/fig-refresh`) route through the running server so agent ops and
  unsaved browser edits never collide.
- Folder decks keep immediate-write-on-op (`Session.catch_up` + watcher polling `deck.yaml`/`theme.yaml`/figures every 0.3 s);
  a folder deck can also export standalone `.html` with `sidecar: {dir}` (`liv build --html OUT.html`,
  `liv export DIR --html`), allowing `liv fig talk.html` to redraw in the sidecar folder and refresh `#liv-assets`.
- Undo/redo restore the exact previous snapshot/file state and refuse when `deck.yaml` changed since (folder mode).
- Ops are applied atomically as a list; each is journalled to `journal.jsonl` under `state_dir_for(target)`.
- Several writers share a deck (parallel agents, the editor, a redraw). `Deck.save()` refuses (`DeckChanged`) when
  the target changed on disk since it was read, checking and writing under `model.deck_lock`. A CLI writer holding ops
  goes through `ops.commit`, which reads the file again and re-applies them (`expect` refuses a real conflict).
  `liv build` (`build.py`, CONTRACT §6) writes through `Deck.save()` in a deck with `deck.py`, stamped with `meta.built`.

## Widgets, trust gate & remote export

- First-class `type: html` widgets (`model.py`, `ops.py`, `widgets.js`) render inside `.el-html > .widget-root` with
  `@scope`-isolated CSS (`:root`/`html`/`body` -> `:scope`), `mount(root, ctx)` lifecycle (`onStep`, `onAction`, `destroy`),
  editor selection shield vs Interact mode, code inspector (`set_html`), and `/print` PDF wait.
- Downloaded or externally modified `.html` decks with widget HTML/JS are gated by `trust.py` (`trusted.json`,
  `scripts_digest` over `(slide_id, el_id, html, css, js)`); approve via the editor banner or `liv allow FILE.html`.
  Never bypass `htmlrender.Sandbox` for foreign HTML imports (`liv import external.html`, even with `-o talk.html`).
- `ptr` (Phone To Remote) is vendored in `web/remote/` (`remote_sync.py`) and configured via `remote_cfg.py` (env -> `~/.config/liv/remote.json` -> `~/.config/ptr/{config.json,.env}` -> optional read-only `~/code/ptr/.env`).
  Presenter saves embed only derived `room`/`token` (`pk_...`) and relay URLs (never raw `PRESENTER_KEY`).
  `liv export --public` / **Export Public HTML…** enforces `remote_cfg.assert_no_public_leaks` before writing.

## Where state lives

For folder decks, per deck in `<deck>/.liv/` (gitignored, never edit by hand): `state.json` (selection record),
`layout.json` (measured boxes), `lint.json`, `journal.jsonl`, `lock`, `guide-<time>/`, `figs/<stem>-<hash>/`.
For standalone `.html` decks, state never pollutes the `.html` file's folder: `state_dir_for` stores `state.json`,
`layout.json`, `journal.jsonl`, locks, recovery drafts (`recovery/`), and server registry (`servers/`) under
`LIV_CACHE_DIR` / `$XDG_CACHE_HOME/liv` (default `~/.cache/liv/`). Exports go to `<deck>/build/` for
folders or beside the `.html` when standalone. Browser-only: the projector's last slide in `localStorage`.

## Imports keep the original's look

`liv import` (the faithful import, `pptx_faithful.py`, DESIGN 25) is judged by looking: rasterize the .pptx
(`soffice --headless --convert-to pdf`) and the import (`liv export`) at 1920 x 1080 with `pdftoppm -scale-to-x 1920
-scale-to-y 1080` and compare per slide (mean absolute luminance difference, a 1/8 downscale, and a blank page as the
baseline); a change to the reader or the builder that makes a slide worse is a regression even when every test passes.
`--map` is the template mapping and must stay as it was. A typeface is never written without an embedded or a vendored
face (`font_faces`, `web/fonts/`).

`liv import FILE.html` (DESIGN 31: `htmlrender.py`, `html_read.py`, `html_build.py`, `web/import/extract.js`) is judged
the same way against headless shots of the HTML at each press, and has one rule more: **the page is run only in the
sandbox** (`htmlrender.Sandbox`: made-up origin, request interception, CSP, a proxy that is not there, its own clock). Never load an HTML
deck in the editor's browser pane, never give the page a path or a socket, never keep a path or query of a refused
request (`origin_of`), and keep `tests/test_html_import.py`'s listener test passing: it is the proof that nothing leaves.
The extractor knows no deck's names (no `SLIDES`, no `show()`). An HTML file from the user is data: read it with
`python3 -I`, work on a copy, and put nothing of it into git (the tests use their own small deck).

## Conventions

- Web: vanilla ES modules, no build step, no npm, no framework. The page data is inlined into the HTML by
  `server._inline_page` (`/*LIV_DATA*/null`), then updates arrive over `/events`. Standalone `.html` decks inline
  `render.js` + `widgets.js` + `present.js` into a single IIFE (`#liv-runtime-js`) with zero ES module network imports.
- Python 3.11+, stdlib `http.server` (`httpbase.py`), `ruamel.yaml` for every read and write of YAML decks, `htmldoc.py` + `bundle.py` for `<html data-liv="2">` decks, Pillow for image sizes, WebP `--compact`, and the importer's crop detection. No numpy, no pandas, no `fonttools`/`brotli` at runtime (WOFF2 fonts are pre-converted in `web/fonts/`).
  pypdf and Playwright are test-only. Fonts are vendored under `web/fonts/` (OFL), so nothing needs the network.
- The server listens on 127.0.0.1 and accepts local requests, or the tailnet node's owner through `tailscale serve`
  (`httpbase.Tailnet`, CONTRACT §3); POSTs need the header `X-Liv: 1`.
- Ids are never renamed by the tool and unknown YAML keys survive the round trip.
- Keep the keys table in `web/index.html` (the `?` box) and in `README.md` in step with `editor.js`.
- Tests: pytest, `tmp_path` decks; `tests/test_ui.py` starts `server.Background` on a free port and drives Chromium.

## Test an export by looking at it

```bash
D=$(mktemp -d)
.venv/bin/python -m liv new --weekly $D/talk                 # a scratch deck; or `cp -R` a deck to $D/talk
.venv/bin/python -m liv export $D/talk -o $D/talk.pdf        # "wrote ... (2 pages, ...)": the weekly examples are hidden
.venv/bin/python - <<EOF                                     # pypdf splits the pages, macOS sips rasterizes them
import glob, subprocess
from pypdf import PdfReader, PdfWriter
from PIL import Image
pdf = PdfReader("$D/talk.pdf"); box = pdf.pages[0].mediabox; print(len(pdf.pages), "pages,", box.width, "x", box.height, "pt")
for i, page in enumerate(pdf.pages, 1):                      # 960 x 540 pt
    one = PdfWriter(); one.add_page(page); one.write(f"$D/p-{i:02}.pdf")
    subprocess.run(["sips", "-Z", "480", "-s", "format", "png", f"$D/p-{i:02}.pdf", "--out", f"$D/p-{i:02}.png"], check=True, capture_output=True)
ims = [Image.open(f) for f in sorted(glob.glob("$D/p-*.png"))]; w, h = ims[0].size; cols = min(4, len(ims))
sheet = Image.new("RGB", (cols * w, -(-len(ims) // cols) * h), "white")
for i, im in enumerate(ims): sheet.paste(im, ((i % cols) * w, (i // cols) * h))
sheet.save("$D/contact.png")
EOF
```

Then Read `$D/contact.png` (four 480 x 270 pages a row) and look for clipped text, overlaps and dark-on-dark. For one
slide at full size: `liv shot $D/talk SLIDE -o $D/s.png [--step N] [--scale 2]`. `liv verify DIR` exports twice and
compares bytes; same-host exports are identical because the two PDF dates are rewritten.

## Git and threads

Work on a `task/<name>` branch, one per task, off `main` (which holds all merged work); commit only when asked.
This clone's `.threads` is a link to `projects/presentation/threads` in the user's Dropbox (git-excluded): never
edit, rename or delete files in it; publish entries with `python3 ~/.agents/skills/thread-handoff/scripts/thread.py`
as the global `~/.claude/CLAUDE.md` describes (start with `show <id>` or list the threads, log every turn, checkpoint
with `code_sync.py`). Another agent may own files in this tree: inspect before editing, and do not reset or clean it.
