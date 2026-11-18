# livedeck: design v1

Speed's architecture, coach's communication model, owner's safety and provenance; judge disagreements settled in Decisions 7, 9, 12.

## Decisions

1. **One render function; CSS is the only layout engine.** `render(slide, step) -> DOM` serves editor, projector, print and snapshot. Why: two renderers that had to agree is where the 4-5 s and the shrink logic came from.
2. **Audience layer / speaker layer is the data model.** Notes, reading guide and provenance are always visible beside the stage and in presenter view, never projected. Why: dense material stays one keystroke away without reaching the slide.
3. **No shrink, no continuation pages, no body element on the figure template.** Overflow is a red outline plus a badge whose only fixes are fewer words, demote, spill, split. Why: shrink-to-fit plus "(cont.)" pages produced v0's 10-14 pt body.
4. **Floor 18 pt; the GUI cannot go lower.** Why: the talk's 18-20 pt body and takeaway are the smallest sizes the user has been happy with.
5. **Optimistic apply; the server is off the hot path.** A keystroke mutates one DOM node in the same frame; the server applies the op afterwards, fans it out over SSE and writes YAML on a 300 ms debounce. Why: 100 ms cannot wait for Python.
6. **Every op carries `expect` and is refused when stale; undo is an op with `expect`.** Why: browser and Claude Code edit the same file and must never clobber each other silently.
7. **Export is one-shot headless Chrome printing a static `/print` page** with no SSE open; persistent CDP Chrome is the fallback if Risk 1 fails. Why: measured at 0.7-1.25 s; coach's hang is most plausibly a held-open connection.
8. **Reproducibility is the measured page model plus a pixel diff, not PDF bytes across Chrome versions**; same-host PDFs are byte-identical after the CreationDate/ModDate rewrite. Why: `layout.json` is what tests, lint and the agent read.
9. **Type scale 36/32/26/24/22, about 1.3x the measured talk.** Why: the talk's 28 pt title drew no complaint; push larger while a 70-character claim still fits two lines, which speed's 40 breaks.
10. **Budgets measured: words warn > 30, error > 50; the talk must pass and every v0 slide must fail, as a regression test.** Why: talk p75 = 28 words, v0 median = 156.
11. **Figure text floor lint**, `printed_pt = figure_pt x box_w / (figure_width_in x 72)`, 10 pt default for bare PNGs, red below 14. Why: the weekly deck's 8-panel grids print at 6 pt and nothing else catches it.
12. **Provenance inline on the figure; no figures.yaml.** `cite` auto-fills from `source`. Why: a second file is ceremony for an 8-PNG weekly deck.
13. **Deck-level `agenda`; agenda slides focus by id; `extends` for variant slides.** Why: revisits stay in sync when an item is reworded.
14. **Vendored OFL fonts (Source Serif 4, Source Sans 3); stdlib Python + ruamel + Pillow; Chrome and poppler as binaries; no Playwright, Moveable, PyMuPDF, pypdf.** Why: nothing to install or build; the font change from the talk is visible and accepted.

## Architecture

**Renderers.** `web/js/render.js`: `renderSlide(slide, step, theme)`, keyed by element id and diffed per element, so a keystroke touches one node. The stage is 960x540 in pt units scaled by `transform: scale(k)`, never laid out in px. Templates are fixed-height CSS grid bands; an auto element sits in its band, a pinned one is `position:absolute`, so pinning never reflows siblings; remaining auto figures share the row equally. Figures use `object-fit: contain`; steps are `data-step`. Views: `/` editor (stage, notes, filmstrip from live DOM at 0.15, lint, next step, timer); `/present` projector (fullscreen, committed ops only, deck in memory, survives server loss, resyncs); `/print?steps=all|final&appendix=1` (one page per slide-step, `break-after: page`, `@page {size: 960pt 540pt; margin: 0}`, `print-color-adjust: exact`, no transforms, no SSE); `/snapshot` (all pages at scale 1, waits for `document.fonts.ready` and images, writes layout JSON into `<pre id=layout>`); `/handout` (960x720 pages: slide, notes, provenance).

**Export.** `export.py` starts a temporary server if none runs, runs `chrome --headless=new --print-to-pdf=OUT --no-pdf-header-footer --virtual-time-budget=5000 http://127.0.0.1:PORT/print?...`, then rewrites `/CreationDate` and `/ModDate` to fixed bytes; `layout.json` comes from `--dump-dom` of `/snapshot`; `shot` uses `--screenshot`. Rasters downsample to 2x box width into `.livedeck/cache/<sha>.png`; SVG stays vector through `<img>`; PDF figures convert once at import with `pdftocairo -svg`.

**Server.** `ThreadingHTTPServer`: `GET /api/deck`; `POST /api/op` (validate, check `expect`, apply to the ruamel model, append `.livedeck/journal.jsonl`, bump `rev`, broadcast); `GET /events` (SSE: `op`, `replace_slide`, `error`, `rev`); `POST /api/layout` (measured model after each layout settles); `POST /api/state` (slide, step, selection). Writer: 300 ms debounce, dump to tmp, reload, deep-compare with the intended model, rename; a mismatch is refused with a banner. Watcher: stat `deck.yaml`, `theme.yaml` and the figures listing every 300 ms; own writes recognized by content hash; schema check first (syntax error = banner with its line, last good state stays); diff by slide id and broadcast `replace_slide` only for changed slides, so an open inline edit survives.

**Files.**
```
livedeck/   cli.py server.py model.py ops.py lint.py export.py figures.py importer.py watcher.py
web/        index.html present.html print.html snapshot.html handout.html js/ css/
fonts/      SourceSerif4-*.woff2 SourceSans3-*.woff2
tests/      fixtures/talk_calibration/ fixtures/v0/ golden/
<deck>/     deck.yaml theme.yaml figures/ recipes/ CLAUDE.md .livedeck/{state,layout,lint}.json journal.jsonl cache/  build/
```

## deck.yaml

```yaml
livedeck: 1
meta: {title: Learning by watching, author: Ruidong Chen, date: 2026-10-14}
theme: theme.yaml
agenda:                               # every agenda slide renders this list
  - {id: watch, text: Can a monkey learn by watching?}
  - {id: pmd, text: What does PMd carry while it watches?}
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
      - id: monkey
        src: figures/switching_monkey.svg
        label: Monkey R
        source: imitation_phys switching stage, trials.csv 2026-09-30
        recipe: {python: recipes/switching.py:plot_psychometric, min_font: 14}
        sha: 3f1c9a...                 # written by the tool at import and redraw
      - {id: model, src: figures/switching_model.png, label: Model, step: 2}
    takeaway: {text: Is RL used for motor learning?, kind: question, step: 3}
    cite: Gadagkar et al., 2016       # auto-filled from the first figure's source when omitted
    boxes:
      monkey: [48, 116, 500, 312]     # pinned [x, y, w, h] pt from top-left; absent = template
    extras:
      - {id: bias, type: text, text: bias toward self, box: [600, 240, 220, 40], style: {size: 22, italic: true}, step: 2}
    notes: |
      Reading guide (speaker only): blue = self, orange = other; the model has w_self > w_other.

  - id: agenda_acc
    template: agenda
    focus: acc                        # focused item in ink, others at 55%
    asides: [Observation-locked firing?, Same cells as self-movement?]

  - id: timeline
    template: figure
    title: One trial, four moments
    figures: [{id: tl, src: figures/timeline_base.svg}]
    extras:
      - {id: start, type: text, text: Start, box: [96, 400, 120, 36], step: 1}
      - {id: choose, type: text, text: Choose, box: [336, 400, 120, 36], step: 2}
      - {id: outcome, type: text, text: Outcome, box: [576, 400, 160, 36], step: 3}
      - {id: reward, type: text, text: "Reward!", box: [760, 380, 140, 48], style: {weight: bold, color: accent}, step: 3}
```

**Rules.**
- *Ids.* Slide ids are unique slugs; element ids unique within a slide; template elements have fixed ids (`title`, `subtitle`, `byline`, `hero`, `takeaway`, `cite`, `number`, `body`, `items.<agenda id>`, `asides.<k>`); figures and extras name an `id`; `figure: path` is shorthand for one figure with id `figure`. An op address is `slide/element`. Nothing renames an id; unknown keys survive the round trip.
- *Boxes.* `boxes:` maps element id to `[x, y, w, h]` pt; deleting the key resets to auto. Extras always carry a box. Figures keep aspect; `crop: [x0, y0, x1, y1]` is fractions.
- *Steps.* `step: n` shows an element from step n (default 1); `until: m` hides it from m; the step count is derived; export emits one page per step, `--final` the last.
- *Styles.* `style:` is a theme token (`label`, `muted`, `quote`) or inline `{size, weight, italic, color, align, family}`; `size` below the floor is a lint error, never a shrink. Templates: `title`, `figure` (1-3 figures), `agenda`, `text` (<= 6 lines), `appendix` (floor 14, printed after a divider), `free` (everything pinned). `extends: <slide id>` copies that slide, then applies this mapping; `null` deletes a key.
- *Notes.* Markdown, the only unbounded field; never projected; printed in the handout. `source`, `recipe`, `sha` are speaker-layer fields.

## Theme defaults (pt on 960x540)

Margins 48, content width 864. Bands: title 20-108; content 116-428 (116-500 without takeaway); takeaway bar 440-512; footer 512-540.

| element | size | rule |
| --- | --- | --- |
| display (title slide) | 48 serif bold; subtitle 28; byline 20 | |
| title | 36 serif bold, centred, 42 leading | 1-2 lines; 3 = error |
| agenda item | 32 serif, 48 leading | unfocused 55% ink; <= 5 |
| aside | 24 serif italic | |
| body (`text`) | 26 sans, 36 leading | <= 6 lines |
| takeaway | 24 sans medium, white on bar 864x72 | <= 2 lines; italic when `kind: question` |
| figure label, extras | 22 sans | |
| cite | 16 serif italic, bottom right | floor-exempt |
| page number | 12 sans, bottom centre | floor-exempt |
| appendix body | 18 sans, 24 leading | floor 14 |
| floor | 18 | GUI stepper stops here |

Colour tokens: ink, paper, muted, accent, bar. The `figure` template gives the figure 52% of the page with a takeaway, 64% without.

## Lint rules

Lines are `{slide, el, rule, value, fix}`; badges, never blockers; `livedeck lint` exits 1 on errors; measured rules read `layout.json`.

| rule | threshold | one-click fix |
| --- | --- | --- |
| words | audience words > 30 warn, > 50 error; cite, number excluded; `text`, `appendix` exempt | demote (N), spill (A) |
| overflow | measured scrollHeight > box | demote, spill, split steps |
| min_pt | audience text < 18 (`appendix` < 14) | reset style (0) |
| title_lines | 3 lines warn; > 14 words warn | demote the remainder |
| label_not_claim | title < 4 words and no takeaway | open takeaway placeholder |
| topic_not_claim | no verb from a small lexicon; grey hint | none |
| missing_takeaway | `figure` slide without `takeaway` or `takeaway: none` | insert "So what..." |
| figure_text | printed_pt < 14 (PNG formula; SVG smallest text; recipe `min_font`) | crop panel, split into n slides, set `min_font` |
| figure_area | figure boxes < 50% of page | reset boxes |
| too_many | > 3 figures or > 5 agenda items | split into n slides |
| stale_figure | recipe or inputs newer than `sha` | redraw |
| missing_source | neither `source` nor `recipe` | open inspector |

Calibration test: `tests/fixtures/talk_calibration` (the talk's sizes and word counts) passes with zero errors; every imported v0 slide fails.

## Editor interactions (v1, ranked)

1. Present: `P` opens `/present` in a second window; the editor is the presenter view (notes, timer, next step). Arrows and Space step both; the projector shows committed ops only; `B` black, `F` fullscreen, `G` + number goto.
2. Click a text, type, Enter starts a new line (a new bullet in a list), Esc, Cmd+Enter or a click outside commits, Ctrl-Z backs the edit out, Tab cycles elements; DOM in the same frame, YAML within 300 ms, badge live.
3. `N` demotes the selection or element to notes; `T` promotes to the takeaway; `A` spills to an appendix slide. The slide visibly empties.
4. Steps: select an element, press `1-9`; scrubber under the stage; `Shift+S` splits a text element into one line per step.
5. Keyboard geometry: arrows nudge 1 pt, Shift 10; Cmd+arrows resize; `[` `]` font -/+ 2 pt within [18, theme max]; `0` resets box and style.
6. Agenda: click an item to set focus; "insert section slide" duplicates with the next focus. `Alt+1-6` switches template and the figure grows when text leaves (Cmd+digits belong to Chrome).
7. Tab toggles work view (notes, lint) and talk view (stage only); `Z` toggles the back-row preview at 25%.
8. Undo/redo (Cmd+Z, Shift+Cmd+Z) as ops with `expect`; Cmd+S = Save = commit with the journal as message; Cmd+K palette over every op.
9. Lint panel with click-to-jump and one fix per line; outline view (title + takeaway + badges per row, drag to reorder, inline edit, add slide).
10. Drag move and resize snapping to margins, centres and sibling edges; inspector (x y w h, style, step); Cmd+D duplicates; filmstrip drag reorders.
11. Figures: drop PNG/SVG/PDF from Finder onto a slide (copied to `figures/` by hash) or the filmstrip (new slide titled "Claim..."); library with stale marks and redraw; drag-crop; panel split at detected gutters.

## Claude Code integration

**The agent reads** `CLAUDE.md` (schema, ops, budgets, keys; generated by `new`), `deck.yaml`, `theme.yaml`, `.livedeck/state.json` (`{slide, step, selection, rev}`, resolving "this slide"), `.livedeck/lint.json`, `.livedeck/layout.json`, `.livedeck/journal.jsonl`, `build/export.log`, `shot` PNGs, `git log`. It edits `deck.yaml`, `theme.yaml`, `recipes/*.py`, `figures/` directly or through `op`.

**CLI.**
- `livedeck serve [DIR] [--port 8781] [--open] [--present]`
- `livedeck export OUT.pdf [--final] [--no-appendix] [--handout] [--dir DIR]`
- `livedeck shot SLIDE [--step N] [--scale 2] OUT.png`
- `livedeck show SLIDE --json` (resolved elements, boxes, steps, lint)
- `livedeck outline [--json]`
- `livedeck lint [--json] [--measure] [--slide ID]` (exit 1 on errors; `--measure` runs headless when `layout.json` is stale)
- `livedeck check [--json]` (schema, ids, files; line numbers)
- `livedeck fmt [--check]` (idempotent)
- `livedeck op [--dry-run] [--expect-rev N] JSON|-` (JSON lines on stdin; the GUI's code path; `--dry-run` prints the YAML diff)
- `livedeck new [DIR] --from FIGURES_DIR [--title T]` (one `figure` slide per file, title "Claim...", takeaway "So what...")
- `livedeck import slides.py [--out deck.yaml]` (bullets and headings to notes, source to `source`)
- `livedeck figures [--stale]`; `livedeck figures redraw [--stale|--all]` (updates `sha`)
- `livedeck save [-m MSG]` (commit; default message is the journal since the last commit)
- `livedeck verify [--rev REV]` (export twice, compare bytes; with `--rev`: worktree export, `layout.json` to 0.01 pt, 72 dpi pixels to 0.1%)

**Ops** `{op, at: "slide/element", expect, ...}`: `set_text`, `set_box`, `reset_box`, `set_style`, `set_step`, `set_notes`, `set_figure`, `add_element`, `remove_element`, `set_template`, `set_focus`, `set_agenda`, `add_slide`, `duplicate_slide`, `extend_slide`, `remove_slide`, `move_slide`, `insert_section_slide`, `demote_to_notes`, `promote_to_takeaway`, `spill_to_appendix`, `split_steps`, `set_meta`. Direct YAML edits are legal: the watcher checks, re-renders changed slides, or shows the error line.

## Build phases

**Phase 1, present and export (3 days).** Schema, `check`, `fmt`; theme; `render.js` with six templates, steps, focus, pins, extras, `extends`; `/present` over SSE; watcher; one-shot Chrome export with date rewrite; `/snapshot` to `layout.json`; lint v1; importer; `new --from`; vendored fonts. Accept: v0 imports and presents from the browser; export < 3 s, two exports byte-identical; the calibration fixture passes and every v0 slide fails; an external YAML edit shows in editor and projector < 1 s; Chrome exits on `/print` with no open connection.

**Phase 2, editing loop (3 days).** Ops with `expect`, optimistic apply, verified writer, journal, Save = commit; in-place text; N/T/A; steps and `Shift+S`; agenda focus and section insert; template switch; font stepper; undo/redo; badges with fixes; notes pane; Tab and `Z`; palette. Accept: edit-to-screen p95 < 100 ms over 50 scripted edits; 200 random ops leave `fmt --check` clean and comments intact; a stale `expect` is refused with a banner; v0 rewritten to conference style in the GUI in 30 min without touching code.

**Phase 3, geometry and deck work (3 days).** Drag, resize, snap, inspector, extras, reset; filmstrip reorder and duplicate; outline view; figure library, drop, crop, split, stale redraw; appendix spill; handout; `shot`, `show`; `CLAUDE.md`. Accept: the talk's six-step timeline and five agenda revisits rebuilt in 20 min; a weekly deck from 8 PNGs lint-green in 20 min; pinned boxes round-trip YAML to editor to YAML within 0.01 pt; Claude Code fixes a `figure_text` failure end to end (`lint --json`, `op`, clean) in a scripted test.

## Cut

Python layout engine and page model; `layout_trace`; matplotlib PDF renderer (matplotlib stays for recipes); FreeType wrapping; shrink-to-fit and `fit:` modes; "(cont.)" pages; side/below reading-guide templates; folder overlays (archived as a tarball); byte-identical PDFs across Chrome versions; figure-text editing by source mapping; PPTX import and three-way merge; Google Slides API; Keynote scripting; Moveable/Selecto; Playwright; long-poll; PyMuPDF, pypdf; `figures.yaml`; declared step counts; theme editor GUI; the 60-word amber band. Deferred to phase 4, not cut: PPTX export from `layout.json`, multi-select align and distribute, find and replace, visual diff of two commits, recipe parameter inspector.

## Open risks

1. One-shot Chrome print hangs or mis-sizes. Test day 1: print `/print` with fifteen large PNGs; exit < 3 s, pages exactly 960x540 pt, fonts subset-embedded, SVG vector; on failure switch to the CDP fallback.
2. Screen and print line breaks differ (scaled stage vs unscaled print), or fit detection lies with late fonts. Test: 20 long titles, editor vs snapshot `layout.json` within 0.5 pt; inject a 3 s font delay, no false overflow after `document.fonts.ready`.
3. ruamel round trip under churn. Test: 200 random ops over comments and block scalars; `fmt` idempotent, comments retained; GUI and watcher writes in the same second.
4. Projector robustness. Test: fullscreen on a second display, sleep and wake, kill and restart the server; state kept, resync clean.
5. contenteditable inside a scaled stage (caret, IME). Test: CJK and emoji input at scale 0.4 and 1.6.
6. Image weight. Test: fifteen 3 MB PNGs, 30 slides, 60 pages; export < 5 s, PDF < 20 MB through the 2x cache.
7. Lint miscalibration or fatigue. Test: the calibration fixture, plus a 50-word `text` slide that must stay green.
8. The font change from the talk is visible. Test: show the user the title slide in Source Serif 4 before phase 2.