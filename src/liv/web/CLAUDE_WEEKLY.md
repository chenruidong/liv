# This folder is a weekly-meeting deck (liv, `kind: weekly`)

The user builds this week's meeting deck in one conversation: they give **paths to figures**; you find each figure's
code and data, cache both here, and put the figure on the right slide with the text the template asks for. The deck
follows the lab's weekly template (`projects/presentation/reference/weekly_template.pdf` in Dropbox): Last week, This
week, then per section an Overview, its points (each a slide that builds), and a Summary.

- `deck.yaml` is the deck; a running editor shows every change within a second. `figures/<id>/` is one figure's
  cache (below). Never write into `.liv/` or `build/`.
- Run liv as `./ld …` (a wrapper beside this file; `liv …` when it is installed). Every command works
  without a running editor.
- **Never write into an analysis repository, its output folders or any data folder outside this deck.** Read
  anything; write only here.
- In Claude Code the main conversation sends every request to a background subagent (`.claude/agents/`: `deck-edit`,
  `figure-cache`, `liv-dev`) and stays free for the next one; "you" below is the agent doing the request, and
  a batch of figure paths is one `deck-edit` agent that runs "When the user gives figure paths" whole.
  `./ld guide .` brings these files up to date in a deck made before them.

@.claude/orchestrator.md

## Start

1. Serve the deck in the browser pane: `preview_start` with the `weekly-…` entry of `.claude/launch.json` (or
   `./ld serve . --no-open` in the background). The user watches it there and corrects as you go.
2. If the user names last week's decisions or this week's sections up front, add the sections first
   (`add_section`, below). Otherwise sections come from the figures.

## When the user gives figure paths

Do these in order, without asking, then report in 3 to 6 lines:

1. **Add them:** `./ld add . PATH1 PATH2 …` (one call). Each lands in `figures/<id>/` with leads: the repo and commit
   whose `output/` link holds it, code lines that name it, modules named like its stage folder, READMEs above it,
   tables beside it, the threads (`projects/<p>/threads/`) that mention it, and the repo's python.
2. **Build every cache in parallel:** one subagent per figure the add reported as `added` or `refreshed` (Agent tool,
   `subagent_type: figure-cache`, or general-purpose with the brief at the end of this file filled in; all in one
   message). Last week's figures (`reused`) are already built. While they run, read the leads and threads yourself
   and draft the outline.
3. **Place them** when the subagents report: decide each figure's section and point, then write the slides (ops or
   a direct edit of deck.yaml):
   - a new section: `{"op": "add_section", "title": "Neural analysis"}` (adds its overview and summary slides);
     a new point: `{"op": "add_point", "section": "neural-analysis", "label": "World decoding", "text": "<one
     sentence: the result, attempt or question>", "slide": {"body": [...], "figures": [...]}}`.
   - When the first real section exists, remove the template's example: `{"op": "remove_section", "section": "example"}`.
4. **Fit each figure to its slot:** after its cache check passes, `./ld fig . ID --set fit_slot=true` (ID: its
   cache id, as in `cache check`) redraws it at the slot's size in the presentation style (figure-style's poster
   profile: 20 pt text, thick lines, no top or right spines, a transparent background). Read the report and the
   diff it names.
5. **Look:** `./ld shot . PAGE -o /tmp/pN.png --step S` for the slides you wrote, and `./ld lint . --measure`.
   Fix what the lint says without shrinking text.

## How the template wants the slides

- **Point slides build, one new thing per build** (`step:` on bullets, figures and callouts; the PDF gets one page
  per step):
  1. text only: what did you do, what would you expect? (one or two bullets)
  2. + the figure, and a bullet summarizing the result and interpreting the figure
  3. + the next figure, or a callout (a highlight box and/or a short text) with its bullet.
  What is there stays put: later steps add, they do not change earlier text. At most two figures per slide; a
  third result is the next point slide. Split multi-panel visuals (e.g. left/right image sets) into separate panel
  image files and separate figure/extra elements rather than one composite PNG: `./ld add . PATH --id <id>-<panel>`
  copies the cache under the new id; then set its `panel`. When a slide has 2 or 3 panels (or sequential cards), reveal
  them across build steps (`step: 1`, `step: 2`, `[step: 3]`) by default. On any multi-step slide that has a
  `takeaway`, place `takeaway` on the final build step (`max_content_step + 1`). If a deck uses an `agenda:` / agenda
  slide, repeat it before each section with that section highlighted (`focus: <item-id>`, `insert_section_slide` /
  `ensure_section_slides`).
- **Editable text & decluttered visuals:** Whenever creating or replacing any visual (figure, diagram, plot,
  screenshot, illustration), keep titles, subtitles, callouts, card text, and (for custom plots where feasible) axis
  labels as native editable Liv text/shape elements (`extras` / `label`) rather than baking text into raster PNGs;
  prefer native Liv shapes + editable text over static PNG cards/diagrams. Render figures/art with transparent
  backgrounds (`transparent=True`), tight margins, and no unnecessary outer box border or status chrome. Avoid
  unnecessary card boxes, status pills, URL badges, and microtext subtitles unless requested, and match existing
  header/divider geometry when adding slides.
- **Bullets are sentences** of about 20 words: beside a figure the column holds three of them (one per build); omit
  secondary method clutter rather than cramming it onto the slide. Write ranges as "0.23 to 0.33" or with a
  hyphen (liv keeps hyphenated numbers on one line). Every number in a bullet comes from `numbers` in figure.yaml
  (computed from the cached data) or is read off the figure; never round off or invent one. The expectation comes
  from figure.yaml `context.expect` (the thread's plan or the README); when nobody wrote one down, ask the user in
  your report instead of guessing.
- **Overview:** one sentence per point, the point's `text` in `sections` (a specific result, attempt or question).
- **This week** is drawn from `sections` (section titles, point labels as sub-bullets): keep labels to a few words.
- **Last week** starts with last week's This week (carried over by `new --weekly`, its summaries in the notes):
  condense it to what was decided, and add one or two of last week's figures as refreshers with
  `./ld add . ../<last week>/figures/<id>/figure.png` (the cache comes along).
- **Summary:** what you found and the proposed next steps, two to four bullets.
- **Figures:** axes labelled, a legend, units; the subagent records gaps in `checklist` and the lint shows them.
  Call out what matters: `./ld callout . ID --frac X0 Y0 X1 Y1 --text "…" --step S` (ID: the figure's cache id, or
  `SLIDE/ELEMENT`) draws a highlight over that part of the image (fractions of its width and height) and a 15.5 pt
  annotation beside it.
- **Speaker notes are optional (default off):** Do not populate `notes` when creating new slides or making agentic
  edits unless the user explicitly asks for speaker notes (or asks to demote text to notes). Leave `notes` empty by
  default.

## The slide format

```yaml
liv: 1
kind: weekly
meta: {title: Weekly meeting 2026-10-15, date: '2026-10-15', previous: ../2026-10-08}
sections:
  - id: neural
    title: Neural analysis
    points:
      - {id: decoding, label: World decoding, text: ACC tells PP from PM in the second before the outcome.}
slides:
  - {id: last-week, template: last-week, body: [Neural analysis, {text: World decoding, level: 2}]}
  - {id: this-week, template: this-week}                       # drawn from sections
  - {id: neural-overview, template: overview, section: neural}  # one sentence per point
  - id: neural-decoding
    template: point
    section: neural
    point: decoding                                            # title = section title, subtitle = point label
    body:
      - Decoded the world (PP, PM, MM) from 236 ACC units, 10-fold, before each outcome; expected PM in between.
      - {text: 'AUC 0.71 for PP vs PM (null 0.50 ± 0.03): the world is in the population before the outcome.', step: 2}
      - {text: The difference starts 1 s before the outcome., step: 3}
    figures:
      - {id: decoding-auc, src: figures/decoding-auc/figure.png, step: 2}     # id: the cache id, so it has one name
      - {id: decoding-time, src: figures/decoding-time/figure.png, step: 3}
    extras:                                                    # callouts: highlight + annotation
      - {id: hl, type: rect, box: [760, 360, 70, 60], stroke: callout, width: 2, step: 3}
      - {id: hl-note, type: text, text: the epoch that matters, box: [830, 360, 120, 50], style: annotation, step: 3}
    # optional: omit `notes` unless the user asks for speaker notes
  - {id: neural-summary, template: summary, section: neural, body: [What we found, 'Next: …']}
```

Element ids: `title` and `subtitle` (from the section and point unless the slide sets its own: editing a title
renames the section; editing a point slide's subtitle changes that slide only: a new point, or the point beside it
when the label is the same; rename a point for all its slides at `this-week/items.<section>.<point>`), `body.<k>` (the slide's bullets), `items.<section>` / `items.<section>.<point>` (This week),
`points.<point>` (Overview), figure ids, extra ids. Weekly slides have no takeaway bar and no page numbers.
Ops (CONTRACT.md §2 in the liv repo) with `expect` for any text you change: `set_text`, `add_line {slide, text,
step?, level?}`, `set_body {slide, lines, expect}` (all of a slide's bullets at once), `set_step`, `add_figure`, `add_element`, `set_box`, `set_notes`, `add_section`, `add_point`,
`remove_section`, `set_sections`, `set_level {at, level}` (a bullet in or out; on This week a point becomes a section
and back), `move_point {point, section?, after?}` and `move_section {section, after?}` (a This week line to another
place, its slides with it), `add_slide`, `move_slide` (a point slide moved into another section, or past another point,
takes its point there), `remove_slide`, `split_steps`, `demote_to_notes`.

## "This figure", "this slide"

The user means what they have selected in the editor (recorded in `/api/state` and shown in the Agent panel's `Sees:` chip). `./ld sel .` prints
it: page, slide, step and element, and for a figure its cache folder, `draw.py` line, data, settings and the redraw
command, with the record's age. Exit 0 only when an element is selected and the record is current; otherwise it
lists candidates: ask the user with them, never guess. In Claude Code a hook adds the same to each prompt as a
`liv selection:` line (the SELECTION of an agent's brief). `sel` names the element as `slide/element`, which
`show`, `fig` and `callout` take as it is (several selected at once, "3 elements: ...", are each named so, and "these"
means all of them); a figure the user names instead goes by any of its names ("A figure can
have two names", below).

## The figure cache: `figures/<id>/`

```
original.png   the figure as found (never changed)      figure.png    what the slide shows (redraws replace it)
figure.yaml    source (path, sha256), repo + commit, python, leads; code, data, context, numbers, checklist, check
settings.json  the knobs: {name: {value, default, min, max, step, choices, label}}; the editor shows them as controls
draw.py        PYTHON draw.py OUT [--set JSON] [--box W_IN H_IN]: draws from code/ and data/ only
code/  data/  analysis/
```

- `./ld cache list .` (every cached figure: its check, and the page and `slide/element` that show it),
  `./ld cache check . ID` (redraw with the defaults == original?), `./ld cache show . ID` (the card and settings),
  `./ld show . PAGE` (the slide, its figures and their cache).
- **A figure can have two names:** its cache id (the folder `figures/<id>/`; `add` and `cache list` print it) and its
  id on the slide (`id:` under `figures:`; write the cache id there for a new figure, never rename an existing one).
  Where a command takes a figure or a slide (`fig`, `callout`, `show`, `shot`, `cache`, `py`), any of these works: the
  cache id, the id on the slide, a page (`6`), a slide id, or `slide/element` (as in an op's `at`). `--figure NAME`
  picks one figure of a slide that has two. A name that fits several figures is refused with the `slide/element` of
  each to choose from; a similar name is never guessed.
- **Tweaks** ("thicker lines on page 6"): `./ld fig . 6 --set linewidth=3` when the knob exists (the value is
  written into settings.json, the old drawing kept for `--undo`); when it does not, add it: a keyword in
  `draw.py`/`code/` with a default that keeps the old drawing, an entry in settings.json, then `fig --set`.
- **Quick analyses in the chat** ("what is the median AUC in ACC?"): `./ld py . ID -c "import pandas as pd;
  print(pd.read_csv('data/auc.csv').query('area == \"ACC\"').auc.median())"`; add `--save NAME` to keep it in
  `analysis/` with its output (every run is logged in `analysis/RUNS.jsonl`). A new plot made that way becomes a
  figure like any other: have the script save it as `analysis/NAME.png`, then `./ld add . figures/ID/analysis/NAME.png`
  (its card records `derived_from`: that figure, its scripts and python).
- The original changed upstream (lint `stale_figure`): `./ld add . <its path>` refreshes it; rebuild its data.

## The brief for a cache subagent (fill in DECK, ID; one per figure, all in one message)

> Build the liv figure cache for one figure. FOLDER = DECK/figures/ID/. Write only inside FOLDER; read anything
> (never write into the analysis repository, its output folders or other data folders, and never run its pipeline
> commands: import and call its plotting functions on copied tables only). Run liv as DECK/ld.
>
> Read FOLDER/figure.yaml: `source` (the image as found), `repo` (clone and commit), `python`, `leads` (code lines
> naming the file, modules, READMEs, tables beside it, threads mentioning it).
> 1. Find the code that drew it: from the savefig in `leads.code` to the plotting function and the data it reads;
>    confirm by reading the code (file name pattern, arguments). Find the command that made it (README, threads).
>    `leads.missing_code` lists files a README names that are in no commit of the clone: look for them in the
>    clone's worktrees and branches; if they are nowhere on this machine but the plotted table is beside the figure,
>    write draw.py from that table yourself (`code: {entry: null, reimplemented: true}`), reproducing the original as
>    closely as you can, and say so in `context.caveats`.
> 2. Copy the drawing code into FOLDER/code/: the plotting function and the helpers it needs, unchanged but for
>    imports, not the whole package. Record `code: {entry: {file, function, line} (relative to the repo, or ~/... for
>    a script outside it), files: [{path, from, lines}], command}` in figure.yaml.
> 3. Copy the tables it reads into FOLDER/data/, plus the per-unit or per-trial tables behind them when they are
>    under ~200 MB (for analyses in the chat). If it reads a big source (an NWB, a large cache), extract only what
>    the plot uses with the repo's own loading code and FOLDER's python. Record `data: [{file, from, sha256, rule}]`.
> 4. Fill `draw()` in FOLDER/draw.py: call the copied code on FOLDER/data with the settings, and save as the
>    original was saved (size, dpi, bbox, colours) so that the defaults redraw it exactly. Add the three to six knobs a
>    slide is likely to need (line widths, colours, limits, the panel; with value, default, and min/max/step or
>    choices and a label), not every parameter. Keep `fit_slot` and `font_pt`: under `fit_slot`, draw at `figsize(s, box, …)` inside
>    `slide_style(s, box)` (the presentation style) and save at 200 dpi with a transparent background (`transparent=True`),
>    tight margins, and no unnecessary outer box border or status chrome; keep slide-level titles, subtitles, callouts,
>    and card text (and custom axis labels where feasible) out of the PNG so they stay native editable Liv text.
> 5. Run `DECK/ld cache check DECK ID` until it reports ok. When it notes that the original was drawn with another
>    matplotlib (the PNG records it), an exact match is impossible here: stop as soon as its diff image (old | new)
>    shows only text differing, and say so in `context.caveats`; do not fit layouts pixel by pixel.
> 6. A slide shows one or two panels, not a grid of six: split multi-panel figures into separate panel PNGs/elements
>    rather than one composite PNG so 2–3 panels can step onto the slide (`step: 1`, `step: 2`, `[step: 3]`). When the
>    figure has several panels, add a `panel` setting (choices: the panel names, default `all` = the original) that draws
>    one panel alone; under `fit_slot` draw the panel that carries the result. Then `DECK/ld fig DECK ID --set fit_slot=true --dry` (once the figure is on a
>    slide; until then run draw.py yourself with `--set '{"fit_slot": true}' --box 6.17 3.4`) and look at the
>    drawn file: readable at slide size?
> 7. Fill `context: {what, expect, found, caveats}` (what was done in one or two sentences; what was expected, from
>    the thread's plan or decisions or the README, else "not recorded"; what the figure shows; caveats),
>    `numbers` (the 4 to 8 numbers a bullet would quote, each computed from FOLDER/data by
>    analysis/slide_numbers.py run with `DECK/ld py DECK ID --script …`, as {value, from}), `checklist: {axis_labels,
>    legend, units}` (true/false by looking at the image; "n/a" for an axis that has no unit, like PC scores) and `threads` (the thread ids you used).
> 8. Reply in at most 12 lines: ID; code entry; data (files, MB); check result; what / expect / found, one line each;
>    the three most useful numbers; what you could not do. Aim for under 10 minutes: if the code cannot be found or
>    reproducing it would take much longer, stop, keep the leads, and say what is missing (the figure still works on
>    the slide as an image). `leads.scripts` (scripts kept beside the outputs) and `leads.code` are where to start.
