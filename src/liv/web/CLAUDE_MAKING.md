# Making a liv deck: the whole artifact in one folder

This guide is for a Claude Code session that is asked for a presentation and is **not** yet inside a deck folder:
it starts in the user's analysis repository (part A), or it has a deck somebody made elsewhere, a .pptx (part B).
What it makes is one folder that holds the slides, their source, and for every plot its code, its data and its
settings, so that `liv build` makes the deck again with no agent, and the user edits it in liv's editor.

    DECK/
      deck.py        the slides' source: prints the deck; its first line names the fixed file (# fixed: slides.json)
      slides.json    the fixed part of the slides, in deck.yaml's own format
      deck.yaml      what the build writes from deck.py (the editor edits this; --keep-edits carries edits back)
      figures/ID/    one plot: figure.png, draw.py, code/, data/, settings.json, figure.yaml (its card)
      build/         the PDF
      CLAUDE.md, .claude/, ld    the deck's own guide, agents and liv wrapper

`liv guide --print making` prints this guide; `--print cache-brief` prints how one figure folder is built,
`--print ops` every op with its fields, `--print figures` the figure folder and its card in full.

## Running liv

- Before the deck folder exists: the command that printed this guide (the `liv` skill's launcher,
  `sh ~/.agents/skills/liv/scripts/liv`, or `liv` where it is installed). It is written `LD` below.
- As soon as `DECK/ld` exists (step A1 or B2): `DECK/ld ...`. It is the liv that made the deck. Give the deck
  folder to every command (`DECK/ld build DECK`), so that the folder you are in does not matter.
- Every command works without a running editor. To show the deck: `DECK/ld serve DECK` (in the background).
- `DECK/ld` and `DECK/.claude/launch.json` record, as absolute paths of this machine, the python and the liv
  source that made the deck. Where either is gone (another machine, a removed checkout) `ld` falls back, without a
  word, to the standard clone `~/code/liv`; to bind a deck to another liv, delete `DECK/ld` and run
  that liv's `guide DECK` (it writes a new `ld`; `launch.json` is written by `new` alone and keeps its paths).
- `DECK/CLAUDE.md` opens with routing (every request goes to a background subagent; `.claude/orchestrator.md`).
  That part is for a session opened in the deck folder. From another repository you do the work yourself, and use
  that file for the slide format, the lint rules and the commands.
- **Scratch files** (a slide's picture from `shot`, a file of ops) go into one scratch folder of your session,
  outside DECK and outside the repository (`SCRATCH` below; `$TMPDIR` in a shell will do).

## Rules that hold throughout (they are liv's and the deck guide's, not new ones)

- **Read anything, write only inside DECK** (and your scratch folder). Never write into the analysis repository,
  its output folders or any data folder, and never run its pipeline: copy the plotting function and the tables it
  reads, and call the copy.
- **Slides are changed through ops** (`DECK/ld op DECK '{...}'`, with `expect` for a text, box or notes you
  change). Once the deck has a `deck.py`, a change lasts only when it is in the source:
  ops, then `DECK/ld build DECK` (it refuses and lists every edit), then `DECK/ld build DECK --keep-edits` when every
  edit in that list is one the user asked for in this request; otherwise report the list and ask. After a keep, read
  its own list and report any edit the plain list did not show. Never `--discard-edits` on your own.
- **Handed-over code waits for the user's word** (part B). `liv allow` is the user's; you never run it, on any
  folder. You read the scripts and say what they do.
- **The browser lays the text out and nothing shrinks to fit.** A slide that does not fit is a lint finding: fewer
  words, detail into `notes`, a second slide. Lint is a badge and never stops a build. Ids are never renamed.
- A number on a slide comes from the data: computed in `deck.py` (step A6), so that it follows the table. A
  figure's card (`numbers`) is where a first draft reads one; it is not computed again when the data changes.
  Never typed from memory, never rounded off by hand.
- **Editable text, split panels, clean figures:** Keep titles, subtitles, callouts, card text, and (for custom plots
  where feasible) axis labels as native editable Liv text/shape elements (`extras` / `label`) rather than baking text
  into raster PNGs; prefer native Liv shapes + editable text over static PNG cards or diagrams. Render figures/art with
  transparent backgrounds (`transparent=True`), tight margins, and no unnecessary outer box border or status chrome.
  Split multi-panel visuals into separate panel image files + separate figure/extra elements rather than one composite
  PNG, and reveal 2–3 panels (or sequential cards) across build steps (`step: 1`, `step: 2`, `[step: 3]`) by default.
- **Takeaway last, repeated agenda, notes off, declutter:** On any multi-step slide with a `takeaway`, place `takeaway`
  on the final build step (`max_content_step + 1`). Whenever a deck includes an `agenda:` / agenda slide, repeat the
  agenda slide before each section with that section highlighted (`template: agenda`, `focus: <item-id>`, or
  `insert_section_slide` / `ensure_section_slides`). Leave `notes` empty by default—do not populate speaker notes
  unless the user explicitly asks for them (or asks to demote text to notes). Avoid unnecessary card boxes, status
  pills, URL badges, and microtext subtitles unless requested, and match existing header/divider geometry when adding
  slides.

## A. A deck from an analysis repository

Know before you start, and ask the user for what you do not: which results go on slides (the image files the
repository's own code saved, with their paths), where the deck folder goes (a folder the user names, outside the
repository and its outputs), and who the talk is for. When the user names only a parent folder, choose a short
folder name in it (it becomes `build/<name>.pdf`) and say which you chose. The title is the talk's subject in the
user's words. Invent no byline, date or occasion: leave what you were not told empty.

1. **The folder.** `LD new DECK --title "..."`. It writes deck.yaml with two placeholder slides (`title`, `first`),
   the deck's guide (`DECK/CLAUDE.md`: the slide format, the lint rules, the commands) and `DECK/ld`. `--weekly`
   makes the lab's weekly-meeting template instead: only when the user asks for that template by name.
2. **The plots.** `DECK/ld add DECK PATH [PATH ...]` (one call). Each image lands in `figures/ID/` with what `add`
   found: the repository and commit, the code lines that name the file, the tables beside it, and the python
   (the repository's `environment.yml` conda env or `.venv`). If it prints no `python`, ask the user which python
   runs the plotting code and write it as `python:` in `figures/ID/figure.yaml`; liv's own python has no
   matplotlib. (`add` ends with "build the cache": that is step 3.)
3. **Each plot's code and data** (its cache). The procedure is the brief that `DECK/ld guide --print cache-brief`
   prints, with DECK and ID filled in: do it yourself, or give it to one general-purpose subagent per figure, all
   started in one message (a session in the analysis repository has no deck agents; one started in the deck folder
   has `figure-cache`). In short: copy the plotting function into `figures/ID/code/` and the tables it reads into
   `figures/ID/data/`; fill `draw()` in `figures/ID/draw.py` so that it calls the copy on the copied tables; add the
   few settings a slide will want to `settings.json`; fill the `code:` and `data:` keys that are already in
   `figure.yaml` (do not add second ones). Three points the brief leaves open (pass them along to a subagent you
   give the brief to):
   - Its step 2 copies the function "unchanged but for imports". When the function fixes the figure's size or dpi
     inside, one more edit is allowed: make them keyword arguments whose defaults are the old values, so that
     `draw()` can pass the slot's size; say so in the copy's first comment.
   - Give every copied table a `rule:` that begins with the word `copied` (`rule: copied (the plotted values)`) and
     a `from:` with the path of the file it was copied from: absolute, `~/...`, or relative to the repository (the
     card's `repo.path`). `build --pull` reads exactly those two.
   - Its step 7 writes `analysis/slide_numbers.py`: that is `figures/ID/analysis/` in the deck, never a folder of the
     repository. Write the script in `SCRATCH` and run `DECK/ld py DECK ID --script SCRATCH/slide_numbers.py`:
     liv keeps the script and its output in `figures/ID/analysis/`.

   Then `DECK/ld cache check DECK ID` until it says the original is redrawn exactly, or differs in text only
   (another matplotlib).
4. **The slides, with ops.** One op per line on stdin is applied as one change:

   ```
   DECK/ld op DECK - <<'EOF'
   {"op": "set_text", "at": "title/byline", "text": "Lab meeting, 12 May", "expect": ""}
   {"op": "add_slide", "after": "title", "slide": {"id": "learning", "template": "figure", "title": "A full-sentence claim", "figures": [{"id": "ID", "src": "figures/ID/figure.png"}], "takeaway": "So what"}}
   {"op": "remove_slide", "slide": "first"}
   EOF
   ```

   The format of a slide is in `DECK/CLAUDE.md`; every op with its fields is printed by `DECK/ld guide --print ops`
   (an element is named `slide/element`: `learning/title`, `learning/takeaway`, `learning/ID`). A title is the
   claim, in a full sentence; a figure slide has a takeaway (on multi-step slides, always on the final build step,
   `max_content_step + 1`); at most 30 words on the audience layer; leave `notes` empty unless the user explicitly asks
   for speaker notes (or asks to demote overflow detail to `notes`). Split multi-panel visuals into separate panel
   figures stepped across `step: 1`, `step: 2`, `[step: 3]`, and keep titles/callouts/labels as editable slide text. In
   the slide's `figures` list, give the entry the figure's cache id as its `id`. The slide's own
   `id` is a short name of your choosing; the same word as a figure's is not refused, but then one name means both.
   A text that step 6 will compute (a title that quotes the data) may be a placeholder here: the build replaces it,
   and `slides.json` keeps the placeholder underneath.
5. **Fit each plot to its slot:** `DECK/ld fig DECK ID --set fit_slot=true` redraws it at the size it has on the
   slide, in the presentation style. Read the report and look at the `diff.png` it names.
6. **The source.** `DECK/ld build DECK --init` writes `slides.json` (the slides as they are) and a `deck.py` that
   prints it. Then make every text that quotes the data a computed one, in `deck.py`, between the line that
   builds `slides` and the `print`:

   ```python
   import csv
   rows = list(csv.DictReader(open(HERE / "figures" / "ID" / "data" / "TABLE.csv", newline="")))
   slides["learning"]["title"] = f"Accuracy reaches {float(rows[-1]['accuracy']):.2f} by session {rows[-1]['session']}"
   ```

   It reads the table in the figure folder, so the text follows the data. Only the standard library, unless
   `deck.py` names another python (`# python: PATH` in its first five lines; a path the user gives).
7. **Build.** `DECK/ld build DECK` runs `deck.py`, draws every figure from its folder, checks, lints with the text
   measured in headless Chrome and writes `DECK/build/<folder name>.pdf`. It ends with `built`, or says what was
   not built. Run it a second time: the `slides` line must read `unchanged`, every `figure` line `left as it is`,
   the `export` line `unchanged`, and no file in DECK changes.
8. **Look.** `DECK/ld shot DECK PAGE -o SCRATCH/pPAGE.png` for each slide you wrote, and read the lint lines of the
   build. Fix what you caused through ops and `--keep-edits` (rule above), never by shrinking text. After a keep
   the build says `deck.yaml unchanged: deck.py generates it as it is`: the deck's data is what the keep just
   wrote; the file itself was written again by the keep, and its layout may differ (quotes, one line or several).
9. **Report:** the deck folder, the pages, the lint that is left, every plot whose cache check is not exact and
   why, what you could not do, and how to open it: `DECK/ld serve DECK`.

## B. An existing deck into this form (a .pptx, and the files that came with it)

A .pptx carries the slides but not the code and data of its plots. When the deck was made in a chat, ask that
chat for a handoff folder beside it (the request is below). A handoff folder the user gives you is the request to
link the pictures it names (the deck guide links a picture "only when the user asks": this is that). Then:

1. `LD import FILE.pptx -o DECK` (a new folder: `import` never writes into one that holds a deck.yaml). Every
   slide stays as it was; every plot is a picture in `figures/ID/`, with no code.
2. `LD guide DECK` gives the folder its `ld` and brings its guides up to this liv's.
3. `DECK/ld build DECK --init` gives it its source (`slides.json`, `deck.py`), as in A6.
4. `DECK/ld fill DECK HANDOFF --python PY` copies, for every row of `HANDOFF/manifest.csv` that names a script, the
   script and its tables into the figure the row names (matched by slide number and alt text, exactly; nothing is
   guessed). `PY` is the python that has the scripts' packages: ask the user, do not guess. It runs nothing, and
   prints one line per row: `filled` (the figure can be drawn from its folder), `copied` (code and data are there,
   its `draw()` is still to write: step 2 of "Linking a picture to its code" in `DECK/CLAUDE.md`), or why a row was
   not placed. `fill` reads `manifest.csv` and the scripts and data files its rows name, nothing else: the handoff's
   numbers script and table, `slides.csv`, `theme.txt` and the slide files are not used. The slides, their texts and
   the theme come from the .pptx; slide ids are made from the titles, not taken from the handoff; a number in a
   slide text stays typed until you compute it in `deck.py` (A6).
5. **Stop for the user's word.** Every figure `fill` wrote into waits, `filled` and `copied` alike: nothing runs
   its code until the user has run `DECK/ld allow DECK ID [ID ...]`. In this order:
   - For a `copied` figure, write its `draw()` first (it is short: it calls the copied script on the copied files).
     It is written for the user to read, not to be run: until the word `fig` refuses it, and `build` goes through
     without drawing it, like the rest.
   - Read, for every waiting figure, `figures/ID/draw.py`, `figures/ID/code/`, and the files in `figures/ID/data/` that
     a script could load as code: a `.py`, a pickle (`.pkl`, `.pickle`, `.joblib`), `.npy` or `.npz`, a `.yaml`, a
     notebook, anything a script passes to `import`, `exec`, `eval` or `pickle.load`. A csv, tsv, txt or json table
     and a picture are data.
   - Tell the user what each script reads, writes and does besides drawing, and give them the one command, with the
     deck's own `ld` and every waiting figure's id (the `copied` ones you wrote a `draw()` for included).
   - Never run `allow` yourself, in any form, also not without a figure to list what waits. Which figures wait is
     in the `figure` line of `DECK/ld build DECK` (`N wait for the user's word: ...`); a `copied` figure is listed
     there once it has a `draw()`, and before that under "left as they are (no drawing code in the folder)".
     `cache list` and `show` do not say that a figure waits.
6. `DECK/ld build DECK` goes through at any point: a figure that waits keeps the picture it came with. Without the
   word the deck is whole: every slide and every picture as they came, editable in the editor and rebuilt by
   `build`; only the handed-over plots cannot be drawn again or restyled. The word is the user's choice, now, later
   or never; say once what it would add, and do not press for it.
7. **Look and report**, as in A7 to A9: build twice (the second changes no file), `shot` a few slides, and report
   the pages, which figures are `filled`, `copied` or unplaced and why, which wait, and the lint. Lint that came
   with the original deck (text sizes, word counts, figure text) is reported, not fixed, unless the user asks.

**The request to paste into the chat that makes the deck** (with the deck request, or afterwards for the files):

```
Along with the deck, I need the files that let me rebuild its pictures and numbers on my own computer without you.
Please make the deck this way, and hand the files over when it is done.

HOW TO MAKE THE DECK
1. Slide ids. Give every slide a short id and keep one file per slide (slides/SLIDE_ID.html). A slide carried
   over from an earlier version keeps the id it had there. Do not reuse an id for a different slide.
2. Alt text. Every picture and every drawing gets alt text, including drawings made in the slide's own code.
   It must be unique within its slide and say what the picture shows.
3. Data plots. Draw every plot of data by running a Python (matplotlib) script, and put the PNG it saved on the
   slide. Do not draw a data plot in the slide's own code.
   - One script per plot: plots/NAME.py reads data/NAME.csv and saves figures/NAME.png. No network. No data
     values typed into the script.
   - The script has one function, draw(data, out, *, option=default, ...): the table's path, the PNG's path,
     then every option by name (line width, colours, axis limits, anything a later tweak would touch) with a
     plain default (a number, a text, true or false, a list of these) that gives the picture on the slide.
   - If the same plot appears in more than one state (before and after, say), use one script and list the option
     values of each picture in the manifest.
   - If the data is made up for illustration, write it with data/make_NAME.py using a fixed random seed, and
     label the plot "synthetic data".
   - Size the plot for its place on the slide. No text in it may be smaller than 14 pt at that size. Let
     matplotlib place the margins (layout="constrained"; no fixed axes positions), so that the plot can be
     redrawn at another size without clipping its labels. Save with a transparent background (`transparent=True`),
     tight margins, and no unnecessary outer box border or status chrome; split multi-panel figures into separate
     panel PNGs and leave slide titles, subtitles, callouts, and card text as editable slide text rather than baking
     them into PNGs.
4. Composites. A picture made from other pictures (a screenshot with a drawing over it) is made by a script of
   the same form, composites/NAME.py, with the same function draw(data, out, *, option=default, ...). data is the
   first file it reads. Every other file it reads is an option that holds a file name, and the script looks for
   that file in the folder of data. Keep the files one composite reads together in data/. No path is fixed
   inside the script.
5. Decoration. A drawing that looks like a chart but shows no data (bars, gauges, sparklines) is fine as slide
   code. Mark it as decoration in the manifest.
6. Uploads. You cannot read images I upload, so I will tell you each file's name and where it was made.
   Record both. If I did not say, leave it blank; do not guess.
7. Picture paths. In the slides' code, the src of every picture is the path of the file as you hand it over
   (figures/NAME.png, uploads/NAME.png), not an embedded copy and not another name.
8. Numbers. Any number in slide text or notes that comes from data is computed by slide_numbers.py from the CSVs
   in data/, never typed by hand. It writes slide_numbers.csv, and the slide text uses exactly those values.
   (Do not call the script numbers.py: that name hides a module of Python's own from every script beside it.)

FILES TO HAND OVER
Put them in one zip, DECKNAME-handoff.zip, with this layout. If you cannot make a zip, give them one by one and
list every path in FILES.txt.
- slides.csv: slide number, slide id, title, and kept / changed / new compared with the version before, if any.
- manifest.csv, one row per picture or drawing, in slide order, with these columns:
  slide_number, slide_id, order_on_slide, alt_text, kind (plot, diagram, decoration, screenshot, photo),
  how_made (script you ran, the slide's own code, uploaded by me), script_file, data_files, options,
  upload_file_name, upload_origin, source (where it sits in the slide's code), notes.
  Several paths in one cell are separated by ";", the file given as data first. options lists name=value for
  every option not at its default.
- plots/, composites/, data/, figures/: the scripts, the tables and the PNGs of items 3 and 4, unchanged from
  what you ran.
- slide_numbers.py and slide_numbers.csv (slide_id, the text as shown, value, table, how computed).
- slides/SLIDE_ID.html: the slides' own code, one file per slide.
- theme.txt: page size in px; the typefaces for headings and body; the sizes of title, body and caption text;
  every colour as a hex value with what it is used for; the margins.
- versions.txt: Python and package versions, and which scripts you ran.
I export the deck itself as .pptx and take all slide text and speaker notes from it, so do not restate them.
```

## Afterwards: the deck is the user's

- **The user edits in the editor** (`DECK/ld serve DECK`). The next `build` refuses, changes nothing and lists the
  edits; `DECK/ld build DECK --keep-edits` writes them into `slides.json` and builds (the rule above says when you
  may run it). It keeps all the edits or none, and names each it cannot keep: a text `deck.py` computes is changed
  in `deck.py` or in its table, not on the slide.
- **New data.** `DECK/ld build DECK --pull` copies again every table whose `from` file changed (the `data` records
  with `rule: copied`), draws the figures again and computes the texts again. A changed table never needs an agent.
  The build then says that the redraw `differs ... from the original`: the original picture shows the old data.
  A text that was typed, not computed, does not follow the data: that is what step A6 is for. Nor does `--pull`
  compute a figure card's `numbers` and `context` again: they describe the figure as its cache was built, and stay
  so until someone runs its numbers script again (`DECK/ld py DECK ID --script ...`) and rewrites them.
- **One more plot later:** steps A2, A3 and A5, then its slide by ops and `--keep-edits`.
- **A plot's look** (a line width, a colour, a panel): `DECK/ld fig DECK ID --set NAME=VALUE`, or the controls in the
  editor. The value lives in the figure's `settings.json` and survives every build.
