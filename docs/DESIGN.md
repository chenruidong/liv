# livedeck: design (v1, 2026-10-06)

Decided from a three-way design panel (speed / communication coach / ownership) and two judges; the panel's full
synthesis is in `docs/DESIGN_PANEL.md`. Changes the lead made are marked *(lead)*.

## What it is for

Weekly meeting decks and conference talks that communicate one message per slide: big type, one figure, a takeaway,
the dense material in speaker notes. It must correct, by construction, the feedback on the v0 deck: too much text,
font too small, built for the author's own iteration rather than for an audience.

## Decisions

1. **One renderer.** `render(slide, step, theme)` in the browser produces the DOM for the editor, the projector, the
   PDF (headless Chrome prints the same page) and the measured page model. CSS is the only layout engine.
2. **Audience layer / speaker layer.** `notes`, `source`, `recipe` are never projected; they sit beside the stage in
   the editor and in presenter view, and in the handout.
3. **No shrink, no "(cont.)" pages, no body paragraph on the figure template.** Overflow is a red outline and a lint
   badge whose fixes are: fewer words, demote to notes (N), promote to takeaway (T), spill to an appendix slide (A),
   split into steps.
4. **Floor 18 pt.** The font stepper stops at 18; a smaller size in the spec is a lint error, never a shrink.
   Cite (16) and page number (12) are exempt; appendix slides have a 14 pt floor.
5. **The server is off the hot path.** Typing is local; a commit (Enter, blur, drop) posts one op; the server applies
   it to the ruamel model, writes `deck.yaml` atomically, journals it and pushes the resolved deck over SSE (~10 ms on
   localhost). Drags move the DOM directly and post `set_box` on drop.
6. **Every op carries `expect`** (the old text or box) and is refused when stale, so the GUI and Claude Code never
   clobber each other silently. Undo/redo restore the exact previous file text and refuse if the file moved meanwhile.
7. **Export = one-shot headless Chrome printing the static `/print` page** (no SSE on that page), `@page 960pt 540pt`,
   one page per (slide, step). Measured 0.8 s warm. `CreationDate`/`ModDate` are rewritten so same-host exports are
   byte-identical; cross-version reproducibility is the page model (`layout.json`) plus a pixel diff.
8. **Type scale** (pt on a 960 x 540 page): display 48 · title 36 · agenda 32 · body 26 · takeaway 24 · label 22 ·
   aside 24 · cite 16 · number 12 · appendix 18 · floor 18. About 1.3x the talk the user liked.
9. **Word budgets** on the audience layer: warn above 30 words, error above 50; `text` and `appendix` templates are
   exempt from the count but not from the line limit. Calibration test: the talk passes, every v0 slide fails.
10. **Figure text lint.** Printed text size of a raster figure = assumed 10 pt (or the PNG's dpi metadata) scaled by
    box width / figure width; below 14 pt printed is an error with fixes "crop one panel" or "split into n slides".
11. **Provenance inline on the figure** (`source`, `recipe`, `sha`); `cite` auto-fills from `source` when absent.
12. **Deck-level `agenda`;** agenda slides pick `focus` by id; `extends` copies a slide for variants.
13. **Fonts** *(lead)*: Liberation Serif (Times metrics) for titles and Liberation Sans (Helvetica metrics) for the
    rest, vendored under `web/fonts/` (OFL). They reproduce the talk's look exactly, so nothing changes visibly, and
    Chrome embeds them in the PDF. Carlito is bundled for the v0 (Calibri) theme.
14. **Dependencies.** Runtime: Python 3.11+, ruamel.yaml, Pillow, a Chromium-family browser. Dev only *(lead)*: pytest,
    pypdf (page-size assertions), Playwright (UI tests). Nothing to build for the web page: vanilla ES modules.
15. **Layout by computed boxes** *(lead)*: every template computes a box in pt for each of its elements; a pinned box
    replaces the computed one without reflowing siblings; everything is absolutely positioned on a 960 x 540 pt stage
    scaled with `transform: scale(k)`. The measured page model is therefore the boxes plus measured text overflow.
16. **A figure tweak is one command** *(2026-10-07)*. A one-parameter change to a figure ("page 8: ticks 2x") used
    to cost about 30 tool calls, all of them for finding and setting up the change, not for making it. Now `show`
    takes a page number and prints the figure's file, its link and the code that draws it. `protect` makes livedeck
    refuse writes into the analysis folders, so nobody has to check afterwards. `fig` redraws through the deck's
    **figure provider** and reports what changed in pixels. livedeck does not
    know how figures are drawn and keeps no second manifest: the provider is the deck's own script, run with its own
    python, and it reads the project's existing figure registry and overlay (for the imported decks, `live/
    figure_specs.py` and a `layers.py` layer). Settings live in `recipe.set`; a redraw is compared against a control
    with the old settings, because a figure drawn on another machine already differs in its antialiasing.

## Spec: `deck.yaml`

```yaml
livedeck: 1
meta: {title: Learning by watching, author: Ruidong Chen, date: 2026-10-14}
theme: theme.yaml                      # optional: a file, or an inline mapping of theme overrides
protect: [../live]                     # optional: folders livedeck never writes into (CONTRACT.md §8)
figure_provider: {python: ~/env/bin/python, script: figure_provider.py}   # optional: how `livedeck fig` redraws
agenda:                                # every agenda slide renders this list
  - {id: watch, text: Can a monkey learn by watching?}
  - {id: acc, text: How does ACC weigh self against other?}
slides:
  - id: title
    template: title
    title: Learning by watching
    subtitle: How a monkey borrows another's evidence
    hero: figures/hero.jpg
    byline: Ruidong Chen · MIT McGovern Institute
    notes: Thank the hosts. 20 s.
  - id: switching
    template: figure
    section: acc
    title: Switching behavior shows biased integration of self and other evidence
    figures:
      - {id: monkey, src: figures/switching_monkey.png, label: Monkey R, source: imitation_phys switching stage 2026-09-30,
         recipe: {set: {tick_w_scale: 2}}}   # recipe.set: the provider settings `livedeck fig` drew it with
      - {id: model, src: figures/switching_model.png, label: Model, step: 2}
    takeaway: {text: Is RL used for motor learning?, kind: question, step: 3}
    cite: Gadagkar et al., 2016
    boxes:
      monkey: [48, 116, 500, 312]      # pinned [x, y, w, h] in pt from the top-left; absent = the template's box
    extras:
      - {id: bias, type: text, text: bias toward self, box: [600, 240, 220, 40], style: {size: 22, italic: true}, step: 2}
    notes: |
      Reading guide (speaker only): blue = self, orange = other.
  - id: agenda_acc
    template: agenda
    focus: acc                         # the focused item in ink, the others muted
    asides: [Observation-locked firing?, Same cells as self-movement?]
  - id: summary
    template: text
    title: What the five sessions say
    body:
      - 53% of stable units carry an intention term
      - {text: PM sits off the PP–MM line, weakly but generally, step: 2}
```

Rules
- Templates: `title`, `figure` (1-3 figures), `agenda`, `text` (<= 6 lines), `appendix` (floor 14), `free`.
- Element ids are fixed per template: `title`, `subtitle`, `byline`, `hero`, `takeaway`, `cite`, `number`, `body`
  (container) and `body.<k>` (lines), `items.<agenda id>`, `asides.<k>`, `label.<figure id>`; figures and extras
  carry their own `id`. `figure: path` is shorthand for `figures: [{id: figure, src: path}]`. An op address is
  `slide/element`. Ids are never renamed by the tool; unknown keys survive the round trip.
- `boxes:` maps an element id to `[x, y, w, h]` pt; removing the key resets it to the template. Extras always carry a
  box (or `from`/`to` for `line` and `arrow`). Figures keep their aspect ratio inside their box; `crop: [x0, y0, x1, y1]`
  in fractions of the image.
- `step: n` shows an element from step n (default 1); `until: m` hides it from step m on. The slide's step count is
  derived. Export writes one page per step; `--final` writes only the last.
- `style:` on an element is `{size, weight, italic, color, align, family}` or a theme token name; `styles:` on a
  slide maps element ids to such styles.
- `extends: <slide id>` copies that slide, then applies this slide's keys; a `null` value deletes a key.
- `notes` is Markdown, the only unbounded field. `hidden: true` keeps a slide out of present and export.

## Theme (`theme.yaml`, every value optional)

Margins 48, content width 864. Bands: title 20-108; content 116-428 (116-500 without a takeaway); takeaway bar
440-512; cite 494-516; page number 516-534. Colours: ink `#111`, paper `#fff`, muted `#8a8a8a`, accent `#b42318`,
bar `#5a5a5a`, bar_ink `#fff`. Fonts: serif Liberation Serif, sans Liberation Sans.

## Lint (badges, never blockers; `livedeck lint` exits 1 on errors)

| rule | threshold | fix |
| --- | --- | --- |
| words | > 30 warn, > 50 error on the audience layer | demote, spill |
| overflow | measured text taller than its box | demote, spill, split steps |
| min_pt | any audience text under 18 (appendix 14) | reset style |
| title_lines | 3 lines error; > 14 words warn | shorten |
| label_not_claim | title under 4 words and no takeaway | add a takeaway |
| missing_takeaway | figure slide with no takeaway | insert "So what…" |
| figure_text | printed text under 14 pt | crop, split, min_font |
| figure_area | figures cover under 50% of the content band | reset boxes |
| too_many | > 3 figures or > 5 agenda items | split |
| missing_source | a figure with neither source nor recipe | fill source |
| stale_figure | recipe or inputs newer than `sha` | redraw |

## Phases

1. Model, theme, render.js (all templates, steps, focus, pins, extras, extends), /print export, /present, watcher,
   lint v1, importer from slides.py, the two examples.
2. Editing loop: ops with expect, inline text, N/T/A, steps, agenda focus, font stepper, undo/redo, notes pane, lint
   panel, filmstrip reorder, add/duplicate/delete slides, Save = git commit.
3. Geometry: drag, resize, snap, inspector, extras, figure drop and crop; outline view; handout; shot/show for agents.
4. Later: PPTX export from the page model, multi-select align/distribute, visual diff between commits, recipes GUI.

## Cut

The Python layout engine and matplotlib PDF renderer, FreeType wrapping, shrink-to-fit, "(cont.)" pages, the
side/below reading-guide templates, folder-overlay versions (git replaces them), editing figure text through source
mapping, PPTX import with three-way merge, Google Slides, Keynote scripting, Moveable/Selecto.
