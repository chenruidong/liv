# This folder is a liv deck

(A weekly-meeting deck, `kind: weekly`, has its own guide: liv's `web/CLAUDE_WEEKLY.md`, copied by
`liv new --weekly`.)

In Claude Code the main conversation sends every request to a background subagent (`.claude/agents/`: `deck-edit`,
`figure-cache`, `liv-dev`) and stays free for the next one; the subagent follows the rest of this guide.
`liv guide .` brings these files up to date in a deck made before them.

Run liv as `./ld ...` where this folder has an `ld` (`liv new` and `liv guide` write one); `liv`
below stands for it. **Making this deck from analysis code and data** (a plot with its code and data in
`figures/<id>/`, the slides' source, a .pptx brought in with the files that came with it) is the making guide:
`./ld guide --print making`.

@.claude/orchestrator.md

**If this folder has a `deck.py`, the slides are generated:** `liv build .` writes `deck.yaml` from what `deck.py`
prints, and refuses to run over a `deck.yaml` that was edited since: it changes nothing and lists the edits. A change
to a slide that should last (text, a box, a style, a step, notes, a new or removed element or slide, the order) is
made in one of two ways:

- **With ops, then `liv build . --keep-edits`**, when `deck.py` names its fixed file (`# fixed: slides.json` in
  its first five lines). Make the edit with ops as in any deck (it shows in the editor at once), run `liv build .`
  (it refuses and lists every edit deck.yaml holds, yours and any other), and then `liv build . --keep-edits`,
  which writes the edits into that file and builds. It keeps all the edits or none, and says of each it cannot keep
  why: `computed by deck.py` (change `deck.py` or the table it reads instead, and undo the op), `made by deck.py` (a
  slide from a loop: the same), `conflict with a changed source` (the source changed that same value since the last
  build: undo the op, build, and make it again), `kind not supported` (an agenda item added, removed or moved; in
  a weekly deck a point or a section added, removed or moved: make that change in the fixed file by hand).
- **In the source by hand** (`deck.py` and the files it reads), followed by `liv build .`: for anything `deck.py`
  computes, and when `deck.py` names no fixed file.

**Run `--keep-edits` on your own only when every edit the plain build lists is one the user asked for in this
request.** If the list holds anything else (an edit the user made in the editor, another agent's), report the list and
ask: keeping makes an edit part of the deck's source. After a keep, read the keep's own list (`keep N edits written
into ...`) and report any edit in it that the plain build's list did not show: an edit can still land between the two
commands. Never use `--discard-edits` on your own. An op without a build is a trial: it lasts until the next build,
which lists it and stops. A figure's settings (`liv fig . N --set`) live in its folder and are not affected.
Without a `deck.py` the rest of this guide applies as it is; `liv build . --init` gives such a deck a source
(`slides.json` and a `deck.py` that prints it), when the user asks for a generated deck or the deck is being made by
the making guide (its steps A6 and B3).

`deck.yaml` (in a folder deck) or `<script id="liv-doc">` (in a self-contained `<html data-liv="2">` deck) is the
whole presentation; `figures/` holds the images (or `#liv-assets` in standalone `.html` decks); `theme.yaml` (optional)
overrides sizes and colours. Edit via `liv op TARGET '{...}'` (where `TARGET` is `.` or `talk.html`); a running
editor (`liv serve` / `liv open`) picks up folder edits within a second, and for `.html` decks CLI `op`,
`callout`, `show`, `sel`, `lint`, `export`, `shot`, and sidecar `fig` automatically route through the running server so
agent edits and unsaved browser edits (`• Edited` before `⌘S`) never collide. Never write into `.liv/` (editor
state) or `build/` (exports).

## Self-contained `.html` decks, widgets & sidecar folders

- **Standalone `.html` (`<html data-liv="2">`):** Double-clicking opens the browser directly to present offline;
  right-click **Open With → Liv** or `liv open FILE.html` opens the editor. In the editor, `.html` decks use
  Keynote-style explicit `⌘S` Save / `⇧⌘S` Save As (with crash recovery in `~/.cache/liv/recovery/`), never writing
  `.liv/` beside your `.html` file.
- **Sidecar folder mode:** A folder deck can export standalone HTML with a `sidecar: {dir}` link
  (`liv build . --html talk.html` or `liv export . --html -o talk.html`). Running `liv fig talk.html ...`
  or `liv build talk.html` redraws cached figures in the sidecar folder, refreshes `#liv-assets`, and updates
  a running editor via `/api/fig-refresh`.
- **Interactive `type: html` widgets:** Live demos (sliders, canvases, phone-controlled widgets) live in `extras` with
  `type: "html"`, `box`, `html`, scoped `css` (`@scope`), optional `js` (`export function mount(root, ctx)` returning
  `{ onStep, onAction, destroy }`), optional `poster`, and optional `controls` for `SlideRemote`. Edit widget code with
  `set_html` (carrying `expect`, e.g. `{"html": "...", "css": "...", "js": "..."}`) and appearance with `set_deco`.
- **Trust gate:** Downloaded or externally edited `.html` files with widget `html`/`js` start untrusted until the user
  clicks **Allow & Run Scripts** or runs `liv allow FILE.html`. As with handed-over figure code, tell the user what
  the widget script does and let the user run `liv allow FILE.html`—never run `allow` on your own.
- **Public HTML export:** `liv export TARGET --html --public [-o OUT.html] [--strip-notes] [--compact]` strips
  remote relay URLs/tokens and verifies zero leaks before writing. (`--no-remote` omits `remote.js` completely.)

## Fast path: "page N" requests

**"This figure", "this slide", "here"** mean what the user has selected in the editor (recorded in `/api/state` and
shown in the Agent panel's `Sees:` chip). `liv sel .` prints it: page, slide, step and element, and for a figure its cache, `draw.py` line,
data, settings and the redraw command, with the record's age. Exit 0 only when an element is selected and the record
is current; otherwise it lists candidates: ask the user with them, never guess. In Claude Code a hook adds the same
to each prompt as a `liv selection:` line (the SELECTION of an agent's brief). `sel` names the element as
`slide/element`, which `show`, `fig` and `callout` take as it is (several selected at once, "3 elements: ...", are each
named so, and "these" means all of them); a figure the user names instead goes by any of its
names (the note under `fig` in Commands).

1. **Start with `liv show . N`** (N = the page number the user says, or a slide id). One call prints the slide
   and its line in `deck.yaml`, its elements and, for each figure, the file (a real file, or a link and where it goes),
   whether it is protected, and, if the deck has a `figure_provider`, the code that draws it (`entry` and `draws` with
   file:line), its data folder and its settings with their current values. Do not search for this by hand.
2. **Text, layout, steps:** one `liv op` with `expect` (below).
3. **The inside of a figure** (tick width, colours, bin, window, panel height): never edit the figure's code or data
   in place, and never write into a folder listed under `protect:` in deck.yaml.
   - If the setting is listed: `liv fig . N --set KEY=VALUE` (several allowed; JSON values, e.g. `state.win=[-2,1]`).
     With `figure_provider: {..., settings: code}` the value is written into the figure's code, not deck.yaml.
   - If it is not: `liv fig . N --edit` copies the drawing module into the deck's overlay and prints `file:line`.
     Add a keyword argument there with a default that keeps the old drawing, then run `fig --set`. The editor's
     "Figure settings" panel shows it as a control once the provider reports it (hints: `min max step choices label`).
   - Read the report. "the settings: ... all inside x .., y .." is what the change touched. A note that a redraw with
     the old settings already differs means this machine draws the figure differently from the one that made the file.
     Read the `diff.png` it names (old | new) before saying it worked. `--dry` draws without replacing,
     `--undo` puts the previous file or link back, and `recipe.set` in deck.yaml (or, in code mode, the code) keeps what
     the figure was drawn with.
4. Look at the slide: `liv shot . N -o /tmp/pN.png`. A running editor reloads by itself.

## Linking a picture to its code (only when the user asks)

A deck made by `liv import` from a .pptx, or from an HTML deck (the page was run and read press by press: a live
demo is its opening state and a note), keeps every slide as it was (every slide `free`, its texts, shapes and
pictures as extras at their boxes, `theme.yaml` with the typefaces, palette and title band; `--map` maps a .pptx onto
templates instead). It shows every plot as a picture in the figure cache (icons, rules and
images repeated on a slide stay plain image extras, `figures/<name>.png`, with no folder). A figure's folder
`figures/<id>/` holds:

- `original.png` and `figure.png`: the picture;
- `figure.yaml`: where it was found (`source.presentation`, `source.part`, `source.alt`), with `code`, `data` and
  `python` empty;
- `settings.json` and a `draw.py` skeleton.

Nothing has to be linked: the deck works as it is. liv never looks for a picture's code, and neither do you
unless the user asks you to link one. When they do, and the deck came with a handoff folder (a `manifest.csv` that
names, per picture, its slide number, alt text, script and data), `liv fill . HANDOFF` does step 2 below for every
row that names a script and reports the rows it could not place (`--python PY` names their python in the cards). A
figure it filled **waits for the user's word**: `fig`, `build`, `cache check` and the editor refuse to run its code
until `liv allow . ID` has been given. Read `figures/<id>/draw.py` and `code/`, tell the user what the scripts do
(what they read, what they write, anything that is not drawing), and let the user give the word; never run `liv
allow` on your own, as you never use `--discard-edits` on your own. A figure reported as `copied` waits as well:
write its `draw()` first (step 2), for the user to read with the scripts, and name that figure too in the command
you give them. After the word, go on with steps 3 and 4. Without such a folder:

1. **Find the script with the user.** Show them the picture (`liv show . N`, `figures/<id>/original.png`) and
   ask which script or notebook made it, with which python (conda env) and data. Do not guess from file names. If
   nobody knows, say so and stop: the picture stays a picture.
2. **Write the entry in `figures/<id>/`.** Never write into the analysis repository or its outputs.
   - `figure.yaml`: `python:` (that environment's python), `code: {entry: {file, function, line}, files: [{path,
     from, lines}], command}` and `data: [{file, from, sha256, rule}]`.
   - `draw.py`: fill `draw(out, s, box)` so it draws the figure into `out` from `code/` (the plotting function and
     the helpers it needs, copied) and `data/` (the tables it reads, copied). Keep `fit_slot` and `font_pt` as the
     skeleton has them.
3. **Redraw it.** `liv fig . N --figure ID --dry` draws and compares without swapping anything; read the
   `diff.png` it names. Then `liv fig . N --figure ID` swaps the drawing in, and `--undo` puts the picture back.
4. **Compare by eye.** Put `liv shot . N -o /tmp/pN.png` beside `figures/<id>/original.png`. The app that made
   the .pptx often resized or compressed the picture, so the pixels never match exactly (`liv cache check . ID`
   counts them). What matters is the same data, axes and labels. Tell the user what differs.

## Slide-creation & editing defaults

Apply these defaults whenever creating or editing slides (unless the user explicitly asks otherwise):

- **Split editable text from visual/figure/art:** Whenever creating or replacing any visual artifact (figure, diagram, plot, screenshot, illustration), keep titles, subtitles, callouts, card text, and—for custom plots where feasible—axis labels as native editable Liv text/shape elements (`extras` / `label`) rather than baking text into raster PNGs. Prefer native Liv shapes + editable text over static PNG cards or diagrams. Render images/plots with transparent backgrounds (`transparent=True`), tight margins, and no unnecessary outer box border or status chrome.
- **Split multi-panel visuals & step 2–3 panels:** Whenever a visual has multiple panels (e.g. left/right image sets), split them into separate panel image files and separate figure/extra elements rather than one composite PNG. When a slide has 2 or 3 panels (or sequential cards), reveal them across build steps (`step: 1`, `step: 2`, `[step: 3]`) by default.
- **Takeaway is always the last step:** On any multi-step slide that has a `takeaway`, place `takeaway` on the final build step (`max_content_step + 1`).
- **Repeated highlighted agenda slides:** Whenever a deck includes an `agenda:` / agenda slide, show the agenda slide repeatedly before each agenda section (`template: agenda`, `focus: <item-id>`, or `insert_section_slide` / `ensure_section_slides`) with that section's item highlighted; use `sync_agenda_layout` to keep layout consistent across repeats.
- **Speaker notes are optional (default off):** Do not populate `notes` when creating new slides or making agentic edits unless the user explicitly asks for speaker notes (or asks to demote text to notes). Leave `notes` empty by default.
- **Declutter by default & match deck style:** Avoid unnecessary card boxes, status pills, URL badges, and microtext subtitles unless requested; match existing header/divider geometry when adding slides.

## The slide format

```yaml
liv: 1
meta: {title: ..., author: ..., date: ...}
agenda: [{id: a, text: ...}, {id: b, text: ...}]     # agenda slides render this list; `focus: b` highlights one
protect: [../analysis]            # optional: folders liv never writes into (fig, image drops, exports)
figure_provider: {python: ~/env/bin/python, script: figure_provider.py}   # optional: lets `liv fig` redraw
slides:
  - id: slug                      # unique; ops address elements as "slug/element"
    template: figure              # title | figure | agenda | text | appendix | free
    title: A full-sentence claim   # the one thing the audience should remember
    figures:                      # 1-3; `figure: path` is the one-figure shorthand
      - {id: f1, src: figures/x.png, label: Monkey R, source: where it came from, step: 1}
      - {id: f2, src: figures/y.png, recipe: {set: {tick_w_scale: 2}}}    # recipe.set: written by `liv fig`
    takeaway: {text: So what?, kind: question, step: 3}    # or a plain string (kind claim); on multi-step slides, final step (max_content_step + 1)
    cite: Author, 2026
    boxes: {f1: [48, 116, 500, 312]}        # pinned [x, y, w, h] pt on a 960 x 540 page; omit = template layout
    styles: {title: {size: 40}}             # per-element style: size weight italic color align family leading valign nowrap tracking
    background: '#f5f5f0'                   # a colour or CSS gradient, or {image: figures/bg.png, fit: cover}; omit = theme paper
    extras:                                 # free elements, always with a box
      - {id: note, type: text, text: ..., box: [600, 240, 220, 40], style: {size: 22, italic: true}, step: 2}
      - {id: arr, type: arrow, from: [300, 380], to: [420, 300]}
      - {id: demo, type: html, box: [48, 110, 864, 320], html: "<div class=\"card\">...</div>", css: ".card{font-size:20pt;}", js: "export function mount(root, ctx){ return { onStep(s){}, onAction(a,p){}, destroy(){} }; }"}
      # a shape: `rect` (fill, stroke, width, dash, radius, shadow, rotate), `path` (d + view), and a `text` extra with a
      # fill/stroke is a shape with text (one element; `inset` [l, t, r, b]); `lines` gives a text's lines bullets,
      # margin/indent, spacing; `z: -1` puts an extra under the figures; `type: html` is a scoped interactive widget
    notes: |                                # optional speaker layer, never projected; leave empty unless requested
      Dense reading guide goes here when requested.
  - id: section-b
    extends: agenda-slide-id                # copy that slide, then apply these keys (null deletes a key)
    focus: b
    asides: [a sub-question, another]
  - id: summary
    template: text
    body: [one line, {text: another, step: 2}]     # at most 6 lines
```

- Element ids: `title subtitle byline hero takeaway cite number`, figure ids, `label.<figure id>`, `body.<k>`,
  `asides.<k>`, `items.<agenda id>`, extra ids. `step: n` shows an element from build step n; `until: m` hides it
  from step m. Export writes one PDF page per step.
- Quote YAML strings that contain `: ` or `, ` inside `{...}` flow mappings.

## The rules the lint enforces (`liv lint --json`)

Audience text is at most 30 words per view (build step; error above 50); nothing below the deck's floor (18 pt unless `theme.yaml`
sets `floor`: a deck imported from a .pptx has its original's smallest size; appendix slides 14 or less); titles at
most two lines (a warning); every figure slide has a takeaway; figure text must print at 14 pt or more. Fix by moving detail to
`notes` (op `demote_to_notes`), to an appendix slide (`spill_to_appendix`), or by splitting into steps or slides.
Never fix by shrinking type: the editor cannot go below the deck's floor and neither should you.

## Commands

```bash
liv open talk.html              # open a .html deck (or folder) in the editor, reusing a running server
liv check .                    # schema and files, with line numbers (accepts . or FILE.html)
liv lint . --json              # findings {slide, el, rule, level, value, message, fix}; exit 1 on errors
liv lint . --measure           # also measure text overflow in headless Chrome
liv show . 8 [--json]          # page 8 (or a slide id): elements, boxes, steps, lint, figure files and code
liv sel . [--json]             # what is selected in the editor ("this figure"): page, element, code, redraw command
liv fig . 8 --set KEY=VALUE    # redraw page 8's figure with a setting; --dry, --edit, --undo (works on sidecar .html)
                                    # for 8 (show, shot, fig, callout, lint --slide): a page, a slide id,
                                    # slide/element (as in an op's `at`) or a figure's id; a slide with two
                                    # figures: --figure ITS_ID. A name that fits several is refused with the list
                                    # to pick from; none is guessed.
liv outline .                  # titles, takeaways and lint per slide
liv op . '{"op": "set_text", "at": "slug/title", "text": "...", "expect": "old text"}'
liv op talk.html '{"op": "set_html", "at": "s1/w1", "html": "...", "expect": {"html": "old"}}'
liv op . - < ops.jsonl          # many ops, one JSON per line, applied atomically (routes via running server)
liv op . --dry-run '...'        # print the diff instead of writing
liv export . -o build/deck.pdf [--final]
liv export . --html -o talk.html [--public] [--no-remote] [--strip-notes] [--compact] [--system-fonts]
liv shot . 8 -o out.png [--step 2]   # page 8 (or a slide id) as a PNG
liv allow FILE.html            # trust widget scripts in a downloaded/modified .html deck (user only)
liv save . -m "message"        # git commit of the deck files (folder mode)
```

Ops (each with its fields: `liv guide --print ops`): set_text, set_html, set_box, set_points, reset_box, set_style, set_deco,
set_background, reorder_element, set_step, set_notes,
set_takeaway, set_cite, set_figure, set_recipe, add_figure, add_element, remove_element, set_template, set_focus, set_agenda,
set_meta, set_theme, set_hidden, add_slide, duplicate_slide, remove_slide, move_slide, insert_section_slide,
ensure_section_slides, sync_agenda_layout, demote_to_notes,
promote_to_takeaway, spill_to_appendix, split_steps, add_line, dismiss_lint, restore_lint; for weekly decks also set_sections,
add_section, remove_section, add_point, set_level, move_point, move_section; set_body (a slide's bullets at once). Pass `expect` (the text, box, or widget HTML/CSS/JS you saw) so a stale edit is
refused instead of overwriting someone else's change. A `\n` in a text is a line break on the slide (what Enter types
in the editor's text boxes); a bullet holding one is still one bullet.

`.liv/state.json` is the selection record behind `liv sel` (use `sel`: it checks the record against the
deck and says when it is stale); `.liv/lint.json` and `.liv/layout.json` hold the latest lint and measured
boxes.
