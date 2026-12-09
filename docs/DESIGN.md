# liv: design (v2, 2026-12-06)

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
   split into steps. A dot on the stage marks each element with findings and a badge above the stage counts the
   slide's; clicking either opens a note beside it (level, rule, message, and the finding's fix as a button), because a
   hover tooltip is slow to appear and easy to miss. The note never blocks anything. *(2026-12-08, the user's call: the
   deck's error / warning count in the top bar is a button that opens a lint pane, a column of its own between the
   stage and Properties (closed by default, so the right column stays Properties and notes): every error and warning
   by slide in deck order, errors first, each with its fix. A click on one goes to its slide, at a step that shows the
   element, selects it and rings it (the whole slide for a finding of the slide, such as the word budget). A click on
   the canvas, Esc, another slide or the finding going away clears the ring and leaves the pane open, so one finding
   after another can be shown and fixed; its × or the count again closes it. It blocks nothing either.)*
4. **Floor 18 pt.** The font stepper stops at 18; a smaller size in the spec is a lint error, never a shrink.
   Cite (16) and page number (12) are exempt; appendix slides have a 14 pt floor. *(2026-11-17: the floor is per deck, the
   user's call while importing a talk with 12-16 pt text: the theme's `floor`, 18 unless it says; an import sets it to the
   original's smallest text size; appendix and annotation floors never exceed it; lint and the stepper read the same value.)*
5. **The server is off the hot path.** Typing is local; a commit (Esc, Cmd-Enter, blur, drop) posts one op; the server applies
   it to the ruamel model, writes `deck.yaml` atomically, journals it and pushes the resolved deck over SSE (~10 ms on
   localhost). Drags move the DOM directly and post `set_box` on drop. *(2026-11-18: Enter in a text box starts a new
   line, the user's call; it used to commit. A line break is a newline in the text (`.txt` is `pre-wrap`); in a slide's
   own bullets Enter is a new bullet with the caret in it, typed at once ("enter should create new bullet and edit
   text": no box outline, the bullet typed in is the selection afterwards; the box's editor runs underneath, so the
   bullets are one `set_body`), on This week and Overview a new point, and Shift-Enter a line break inside the bullet.
   Esc, Cmd-Enter and a click outside end every edit and keep the text, as in slide editors and the box's editor. The
   cancel is Ctrl-Z ("cancel: use ctrl-z"), Cmd-Z alike: during an edit it backs the whole edit out, not the last
   word, so the key means the same as right after the edit, when it undoes it (an undo waits for the edit's op).)*
6. **Every op carries `expect`** (the old text or box) and is refused when stale, so the GUI and Claude Code never
   clobber each other silently. Undo/redo restore the exact previous file text and refuse if the file moved meanwhile.
   *(2026-11-18: the editor shows no status messages, the user's call; a failure is the only toast. An edit, an undo,
   a change written by someone else, a save, an export or a key that did nothing shows none: the slide, the status
   pill and the "Open PDF" button show what happened, and Cmd-Z takes an edit back. A refused edit keeps its toast,
   with the typed text and "Apply anyway", since nothing else says it was not saved. The server still logs each
   change in the payload's `messages`; the editor shows only those of kind `error`.)*
7. **Export = one-shot headless Chrome printing the static `/print` page** (no SSE on that page), `@page 960pt 540pt`,
   one page per (slide, step). Measured 0.8 s warm. `CreationDate`/`ModDate` are rewritten so same-host exports are
   byte-identical; cross-version reproducibility is the page model (`layout.json`) plus a pixel diff.
8. **Type scale** (pt on a 960 x 540 page): display 48 · title 36 · agenda 32 · body 26 · takeaway 24 · label 22 ·
   aside 24 · cite 16 · number 12 · appendix 18 · floor 18. About 1.3x the talk the user liked.
9. **Word budgets** on the audience layer, counted per view (build step): warn above 30 words, error above 50; `text` and `appendix` templates are
   exempt from the count but not from the line limit. Calibration test: the talk passes, every v0 slide fails.
10. **Figure text lint.** Printed text size of a raster figure = assumed 10 pt (or the PNG's dpi metadata) scaled by
    box width / figure width; below 14 pt printed is an error with fixes "crop one panel" or "split into n slides".
11. **Provenance inline on the figure** (`source`, `recipe`, `sha`); `cite` auto-fills from `source` when absent.
12. **Deck-level `agenda`;** agenda slides pick `focus` by id; `extends` copies a slide for variants.
13. **Fonts** *(lead)*: Liberation Serif (Times metrics) for titles, Liberation Sans (Helvetica metrics) for the
    rest, and Liberation Mono for monospace stacks, vendored under `web/fonts/` (OFL). They reproduce the talk's look
    exactly, so nothing changes visibly, and Chrome embeds them in the PDF. Carlito is bundled for the v0 (Calibri)
    theme. Inter and Space Grotesk (SIL OFL, variable, from github.com/google/fonts) are bundled for imported Claude
    Slides decks (decision 25). Every vendored TTF also ships a pre-converted `.woff2` beside it (`NOTICE.md`), so
    standalone `.html` decks embed only the exact families, weights, and styles the deck uses without requiring
    `fonttools` or `brotli` at runtime.
14. **Dependencies.** Runtime: Python 3.11+, ruamel.yaml, Pillow, a Chromium-family browser. Zero extra runtime
    dependencies for WOFF2 bundling or widgets. Dev only *(lead)*: pytest, pypdf (page-size assertions), Playwright
    (UI tests). Nothing to build for the web page: vanilla ES modules (bundled into a single IIFE for `file://`
    standalone `.html` export).
15. **Layout by computed boxes** *(lead)*: every template computes a box in pt for each of its elements; a pinned box
    replaces the computed one without reflowing siblings; everything is absolutely positioned on a 960 x 540 pt stage
    scaled with `transform: scale(k)`. The measured page model is therefore the boxes plus measured text overflow.
16. **A figure tweak is one command** *(2026-10-07)*. A one-parameter change to a figure ("page 8: ticks 2x") used
    to cost about 30 tool calls, all of them for finding and setting up the change, not for making it. Now `show`
    takes a page number and prints the figure's file, its link and the code that draws it. `protect` makes liv
    refuse writes into the analysis folders, so nobody has to check afterwards. `fig` redraws through the deck's
    **figure provider** and reports what changed in pixels. liv does not
    know how figures are drawn and keeps no second manifest: the provider is the deck's own script, run with its own
    python, and it reads the project's existing figure registry and overlay (for the imported decks, `live/
    figure_specs.py` and a `layers.py` layer). Settings live in `recipe.set`; a redraw is compared against a control
    with the old settings, because a figure drawn on another machine already differs in its antialiasing.
17. **Weekly decks follow the lab's template** *(2026-10-08)*. `kind: weekly` is a second kind of deck beside the
    talk (the user: "add weekly beside talk"; the talk style and existing decks keep working). It reproduces
    `projects/presentation/reference/weekly_template.pdf` (Keynote): Helvetica Neue, grey paper, a left-aligned
    section title with the point as subtitle, italic sentence bullets, figures in the right column, builds of one
    new thing each. Its geometry was measured from the PDF's text positions and checked by overlaying renders on
    the template's pages (within a pixel at 2 px/pt). Where the template and the talk rules disagree, the template
    wins (the user's call): no claim titles, no takeaway bar, no slide word budget; the 18 pt floor stays (14 for
    callouts beside a figure). Sections and points are deck-level data (`sections:`), so This week, the overviews
    and every point slide's title and subtitle are drawn from one list; renaming a point on its slide renames it
    everywhere. An empty slide shows the template's guidance in the editor only. `liv new --weekly` starts
    from the template alone and carries last week's This week over into Last week.
18. **Every figure gets a code + data cache** *(2026-10-08)*. A weekly deck is built in one conversation from figure
    paths, so the slow part, finding how a figure was made, happens once per figure and is kept: `liv add`
    copies the figure into `figures/<id>/` and collects mechanical leads in about half a second (the clone whose
    `output/` link holds it, its commit, code that names the file on any branch, READMEs and the code files they
    name that no commit holds, tables beside it, the threads that mention it, the python), and one subagent per
    figure, in parallel, copies the drawing code and the data it reads into the folder, fills `draw.py`, and proves
    the cache by redrawing the original pixel for pixel (`liv cache check`). The cache serves the five uses
    the user named: tweaks (liv's built-in provider: settings in `settings.json`, the figure's code, never in
    deck.yaml), redraws for the slide (`fit_slot`: the slot's size in the presentation style of
    aidapiccato/figure-style, one panel), exact numbers in bullets (`numbers`, computed from `data/`), quick analyses
    in the chat (`liv py`, logged in `analysis/`), and the weekly archive (each deck is self-contained;
    next week's `liv add` of a cached figure copies its folder). The analysis repository and its outputs are
    only read.
19. **This week and the slide order move together** *(2026-10-13)*. The user: a slide moved into another section
    should take its bullet along, and moving a bullet should move its slides. A point and its slides are one group
    that keeps its identity: a point slide moved into another section's slides, or past another point, moves its
    point there (into the section of the slides around it, after the point whose slides come before it), and its
    other slides gather around it in their order; moved back, the file is what it was. A slide dropped between two
    sections (after a summary, before an overview) changes nothing, because either section could be meant. A slide
    never joins the point it lands among (its subtitle would change, and a drop after a point's last slide could
    mean either). Overview and summary slides move alone. The other way, `move_point` and `move_section`
    (Option-arrows or a drag on This week and Overview) put the slides where `add_point` would.
20. **A subtitle edited on a slide changes that slide** *(2026-10-13)*. Replaces 17's "renaming a point on its
    slide renames it everywhere" for subtitles. The user could not change or delete one slide's subtitle without
    changing the point's other slides, and asked for a new subheading in the outline instead, merged when the
    text is the same. So This week lists runs of slides with the same subtitle: a changed subtitle makes the slide
    a new point (splitting its old point when it sat in the middle), joins the point beside it when the label
    matches, and renames the point only when it was the point's one slide; Delete leaves `subtitle: ""` on that
    slide. Renaming for every slide happens on This week, where a label made equal to its neighbour's merges the
    two. Titles still rename their section: a section is the heading of many slides by design. Removing a
    point's last slide removes the point (the user's call), and its neighbours merge when their labels match.
21. **The main conversation routes, subagents work, and the deck takes parallel writers** *(2026-10-13)*. The user:
    in one conversation changes happen one at a time. So the main conversation of a Claude Code session (a deck or
    this repo) does no work itself; every request, even a one-word edit, goes to a background subagent in the same
    response (the user chose that over quick edits done inline). It keeps a ledger, relays reports and questions,
    and keeps the thread record. The subagents (`deck-edit`, `figure-cache`, `liv-dev`) ship in `web/agents/`
    with `web/CLAUDE_ORCHESTRATOR.md` and are copied into each deck (`liv new`, `liv guide`). One agent at a
    time per slide, per figure and for the outline; liv changes run each on its own task branch and worktree.
    The deck was not ready for this: eight `liv op`s at once kept one or two of their eight edits, and an editor
    op within one watcher poll of an agent's write undid it. Now deck.yaml is written by compare-and-swap under a
    lock, and a writer that finds a newer file applies its ops again to that one (`expect` still refuses an edit of
    the same text). The alternatives were worse: a lock held from load to save blocks every writer for a redraw's
    seconds, and merging YAML texts would mean a second editing model.
22. **"This" is the editor's selection, and it reaches the conversation** *(2026-11-17)*. The user clicked a plot and
    typed "add a dashed line at chance to this figure". The click was in `.liv/state.json` within two seconds;
    nothing read it, the agent was told the figure was not identified and picked a plausible one (right only because
    the deck had one figure). Four changes. The record is made by the user's action in the page they are using, with
    the time of that action: before, every open tab posted its own slide after every render, so the last tab to render
    won and the time was a render's. `liv sel` reads it (a running editor first, else the file), checks it
    against the deck and says how far it can be trusted: current while the page that made it is open, and without that
    page only when made in the last 10 minutes, else stale; a removed element is reported as gone; anything but a
    current selected element exits non-zero with the candidates. A `UserPromptSubmit` hook, which `new` and `guide`
    merge into the deck's `.claude/settings.json`, prints the one-line form with every prompt, so "this" is fixed when
    the request is sent and the main conversation, which looks nothing up, copies the line into the brief (SELECTION).
    The editor shows the same record in a chip, "Claude sees: p6 · auc", so the user sees what "this" will mean before
    sending. And an agent that still cannot tell asks with the candidates instead of guessing. Not chosen: telling the
    guides to read state.json (no check for a stale record or a removed element, and the main conversation reads
    nothing); a request box in the editor (a second place to type).
23. **One lookup for slides and figures, and no first match** *(2026-11-17)*. A figure had two names, `curve` on
    its slide and `learning-curve` in the cache, and each command knew one of them: an agent found a figure with
    `cache list`, which printed only the cache id, and `fig . 4 --figure learning-curve` refused it. The lookups
    also guessed. A slide id won over a cache of the same name (`new --from` and `add` both name things after the
    file), and a name on several slides (`figure`, `figure.png`) took the first. Now every command that takes a
    slide or a figure calls `figs.resolve` (CONTRACT §6): a page, a slide id, `slide/element`, or any name of a
    figure (its id on the slide, its cache id, its file). Names are compared exactly, every match counts, and a
    reference that fits several is refused with one line per candidate that starts with what to type instead.
    `cache list` prints `pN slide/element` beside each cache id. Ids are never renamed, so existing figures keep
    both names; the weekly guide gives a new figure its cache id as its id on the slide. Rejected: matching
    similar names (in a real deck the element `selectivity` is drawn from the cache `ordinal-tuning-summary`, and
    `selectivity-windows` is the other figure of that slide), and an order of precedence between kinds of names,
    which is still a guess. The editor sends a slide id and an element id, and those stay exact (`find_slide`,
    `pick_figure`).
24. **PowerPoint files come in; tying a picture to its code stays outside liv** *(2026-11-17)*. (Decision 25 made
    the faithful import the default; what follows is the template mapping, now `liv import --map`, and the
    picture and figure-cache rules, which both imports share.) The user: "we
    should be able to import pptx. and link from picture to code should be done outside of liv with agents or
    manually, but not a function of liv repo." So `liv import FILE.pptx -o DECK` makes a normal deck from
    any app that exports a .pptx (PowerPoint, Google Slides, Keynote, Claude Slides). It reads the file with the
    standard library (`zipfile`, `xml.etree`: no python-pptx), never executes anything in it, follows no link out of
    it and refuses a part with a DTD. Each slide gets a template, by what it holds:
    - a cover (the first slide: a title, short texts and at most one small picture), or a centred title with a
      subtitle: `title`; a small picture stays small, as an image extra at its box (never the hero), and a title of
      three or more lines gets a taller box with the subtitle under it;
    - a title, one to three pictures side by side and at most a caption: `figure`, with the caption as the takeaway
      and a `Source:` line as the cite;
    - a title and one block of text: `text`, with sub-bullets as `level`;
    - anything else: `free`, with every element at its box in pt, tables as one text extra per cell, and rules,
      connectors, icons (a picture under 100 pt on both sides), decorative pictures and an image shown more than once
      on the slide (by its bytes, not its name) as image extras. A statement, a title of 40 pt or more whose box runs
      below the title band, keeps its box and type (`boxes.title`, `styles.title`) instead of moving to the top of an
      empty page.
    The page scales to 960 x 540, centred when it is not 16:9, and font sizes scale with it. Text is never shrunk (a
    recorded autofit is ignored) and never moved into the notes, so overflow and word counts show up as ordinary lint
    findings in liv's own renderer. A text's line spacing comes in as its `leading` (exact points divided by the
    size, a percentage as a share of a single line, 1.2 sizes), because its box was drawn for that spacing: a Claude
    Slides export lost seven 1-2 pt overflows to this. The notes hold the speaker notes word for word, hidden slides stay hidden, and
    sections become the agenda (slides carry `section`). Shapes without text, charts, SmartArt, animations, colours and
    the space before and after paragraphs are not imported, and the import says so.
    Every picture that is not decoration (not thin, small, marked decorative or repeated) becomes a figure cache folder (decision 18) with its code part empty: `figure.yaml`
    records where it was found (`source: {presentation, part, sha256, ...}`, with no `path`, so it is never stale) and
    leaves `code`, `data` and `python` empty, and `draw.py` is the skeleton. That folder is the manifest the user
    meant. A person, or an agent the user asks (the deck guide's "Linking a picture to its code"), fills it in, and
    the existing redraw (`liv fig`) then draws the figure from code. Until then the figure is a plain image and
    every other function works.
    liv never looks for a picture's code. The design study before this proposed a `relink` command matching
    pictures to analysis outputs by sha256, dHash and pixels; the user rejected it, and with it any search or
    "suggest a script". The import does not collect the leads `liv add` collects. Also not chosen:
    - plain files with a new manifest beside them: a second file to read, while the cache already ties a figure to
      its code;
    - a deck-level `figure_provider`: a script every imported deck would have to carry.
    Re-importing an edited .pptx into the same deck (a three-way merge) stays cut.
25. **An imported deck looks like the original, and stays editable** *(2026-11-17)*. The user, on the import of a Claude
    Slides talk: "the appearance of imported deck differ too much from the original ... evaluate whether we can make
    the import look pixel identical to original in a general way, or as close to it as possible with font change ok
    and shapes matched to as close as possible, while still keeping it generative (rather than trivially screengrab
    which defeats the purpose)"; then "faithful replaces the current import as the default", with the old mapping
    kept as `--map`, and "only the intention I have said matters, not prior implementation details". The measurement
    (a 22-slide export, rasterized with the original at 1920 x 1080, mean absolute luminance difference): a blank page
    scored 5.9 %, the mapping 5.5 %, source geometry alone 4.1 %, with typefaces 2.8 %, with shapes and colours 0.7 %.
    Shapes (1.9 points) and typefaces (1.4) carried most of it; what is left is anti-aliasing and a systematic
    0.75-2.5 pt baseline difference between two layout engines. Pixel identity is not reachable (two rasterizers on one
    PDF already differ by 0.5 %), and no claim is made about which engine is closer to a browser original. So:
    - **Every slide is `free` and keeps its elements** where, as large and in the colours and typefaces they have
      (CONTRACT §6 lists what is read). Text is text (the browser lays it out: its wraps matched the source's in 97 of
      106 text boxes, and the nine others are boxes taller than their text), shapes are `rect`, `path`, `line`
      extras, pictures are figures in the cache or image extras. Nothing is a picture of a slide.
    - **A shape with text is one element**, a `text` extra with `fill`, `stroke`, `radius`, `inset`..., so it is clicked
      and moved as one (a text box over a card made the card unreachable).
    - **The theme carries what the deck shares**: typefaces (`fonts`, `font_faces` for embedded ones, Liberation or Carlito
      stand-ins otherwise: a family is never written without a face), palette tokens, the title role and band
      (`roles.title`, `boxes.title`), the page number's box. A slide pins only what differs.
    - **Fonts**: the .pptx embeds the typefaces it uses (an uncompressed EOT, here as 230-glyph subsets), so the
      import reads its own typefaces. Inter and Space Grotesk, the faces Claude Slides uses, are vendored in full (SIL
      OFL, variable, from google/fonts: `web/fonts/`), so a character typed later stays in the same face and the import
      writes no subset for them; any other embedded face is written under `fonts/` and a character outside its subset
      falls back to the next face of the stack.
    - **Rules that stood in the way**: "the browser is the only text-layout engine" stays (it is why text stays
      text and wraps like the original); template bands no longer decide an imported deck's geometry (the theme's
      `boxes` and each element's box do); a text's measured height is its line boxes, not its scroll height (a
      title at 1.05 leading read 4 pt too tall and flagged a false overflow); the 18 pt floor is now per deck (theme `floor`, set by the import to the
      original's smallest text size; the stepper and `min_pt` read it) and a three-line title is a lint warning, not an error.
    - Not done: table styles applied by id, charts and SmartArt (kept as dropped), bullets and run styles inside a line
      beyond the first run, preset shapes beyond those listed, elbow and curved connectors, text rotation, `normAutofit`.
26. **Several elements at once** *(2026-11-18)*. The user: "in main editor when mouse drag create selection of
    multiple objects so i can delete or move many objects together." A drag that starts on empty stage, or on the grey
    around the slide, draws a rectangle and selects every element **with a part in it**. The user chose that ("select
    anything that has a part in the box") over wholly inside (PowerPoint, Google Slides), knowing that an imported
    deck copies its master's and layout's decorations (a full-width bar, a logo) onto every slide as elements, so a
    rectangle near them takes them too. Shift keeps what is selected and adds; Shift-click adds
    or drops one element. Only top-level elements join (a body line stands for its box),
    never the page number or the template's guidance. Several selected move together (a drag of any of them snaps
    their common box; the arrow keys): the move is rounded once and added to each box as it is, so sizes and the
    places to each other stay (a 3 pt bar stays 3 pt). They go together (Delete). Each is one op list, so one undo,
    and every op carries `expect` as a single one would. A move is all or none; the removals are `optional` (CONTRACT
    §2), because a whole-slide rectangle takes what one slide cannot remove (a weekly title is its section's, an
    agenda slide's title is inherited, the asides are a group of the agenda): those are kept and stay selected (no
    message: the user wants none after an edit, only for a failure), and a text someone else changed since is kept
    too, never removed. The removals go last first, so an id that counts
    places (`extra<k>`, `figure<k>`) still names what the page saw (`figure1` names the first figure without an id
    when it is left alone). The selection record names them (`selections`, with `selection` null) so "these" in a
    request is the group: `sel` prints each with its op address and the hook's line lists them. Not chosen: one
    member as `selection` (an agent would act on one of them); `selection` as a string or a list (every reader of the
    record would have to tell them apart); the editor deciding what is removable (the server's rules, `extends` and
    the weekly sections, would have a second copy); resizing several at once, and an inspector that edits their style.

27. **A deck builds without Claude** *(2026-11-18)*. The user had Claude make a talk from code and data, exported it to a .pptx and imported that, for three things:
    slides made by a procedure, local code and data that redraw without an agent, and a mapping from each plot to its
    code. The .pptx loses the last two. Asked what must survive, the user said: "same deck should be built outside of
    claude, using local assets and code", "no need to adhere to template", and, on whether a rebuild regenerates the
    pictures only or the slides too, "Slides too". So `liv build DECK` makes again everything a deck folder
    derives from its sources, with no agent (CONTRACT §6, §8):
    - **The folder is the build input; there is no second format.** A figure folder (decision 18) is the source of its
      picture. The slides' source is `deck.py`, a script in the folder that prints the deck in deck.yaml's own format,
      run with the analysis python, so a title can quote a number computed from a table and a loop can make a slide
      per session. Considered and not taken: the v0 `slides.py` format (three kinds of slide, no free slide, it runs
      inside liv's python, and two cached figures both became `figures/figure.png`); an ops file (static, no op
      sets `theme`, it edits a deck instead of making one); a text template with placeholders (a new small language
      that cannot loop).
    - **In place, and only over its own output.** Figure folders hold sources (code, data, settings), so a build into
      a new folder each time would copy them and leave several decks. The build stamps the deck.yaml it writes with a
      hash of its data (`meta.built`) and replaces a deck.yaml only while it still fits that stamp. The stamp is in
      the file, so it travels with the deck to another machine; nothing under `.liv/` is needed. `import` refuses
      every existing deck.yaml; the build refuses every deck.yaml that is not its own unedited output.
    - **Edits made in the editor.** A rebuild writes what `deck.py` prints, so a slide edit made in the editor is not
      in it. The build therefore refuses to run over one, lists it by slide and element, and changes nothing; the
      user (or Claude, asked to) puts the edit into the deck's source (`deck.py` and the files it reads: in the first
      real deck the fixed part of the slides was a `slides.json`), and the build goes through once the script prints the
      deck as edited. `--discard-edits` drops them and keeps the file. Figure tweaks made in the editor live in the
      figure folder and survive. The working rule: which slides there are, their order, text, numbers, steps, notes
      and boxes go in the deck's source; the editor is for presenting, lint, figure settings and trying a wording or
      a layout.
      Not built: replaying the editor's ops over the regenerated slides (allowed by decision 21, it is what
      `ops.commit` does; but the journal has `undo` entries, hand edits are not in it and ops without `expect` would
      apply blind, so it needs its own record of edits). Ruled out: merging two deck.yaml texts or their data
      (decision 21: a second editing model; the three-way merge is in the Cut list).
    - **Free slides.** The script gives each element its box, the theme carries what the deck shares, the browser
      lays the text out and the lint, run after the build, says what does not fit. The build measures nothing and
      shrinks nothing; lint findings never fail it.
    - **A deck without a `deck.py`** keeps deck.yaml as its source: the build redraws its figures and never writes it.
    - Not in this step: `build --init` (a `deck.py` for an existing deck: decision 28), a figure folder made without a
      picture (`add --new`), `new --theme`, running an extraction for `--pull`, the guide for a session that makes
      such a deck.
28. **A handed-over deck gets its source and its figure code by command** *(2026-11-18)*. The first real deck through
    `liv build` came from a chat as a .pptx and a handoff folder (scripts, tables, a manifest row per picture).
    Two things were done by hand, in two scripts of 220 lines: the slides' source was written from the imported
    deck, and five figure folders were filled from the manifest. The user asked for both as commands.
    - **`liv build --init`** writes the source of a deck that has none. The fixed part of the slides is a JSON
      file, `slides.json`, in deck.yaml's own format, written so that a person can edit it (a box on one line), and
      `deck.py` prints it: JSON because the script reads it with the standard library of any python; a YAML file would
      need a YAML reader in the analysis python, or a new protocol in which liv feeds the script. `--init` also
      writes the stamp, so the first build writes nothing and nobody needs `--discard-edits` to start.
    - **Where the fixed part lives** is recorded on the first line of `deck.py` (`# fixed: slides.json`), beside the
      `# python:` line, not in deck.yaml: the deck's data stays what it was, and the stamp is the only thing `--init`
      adds to it. Nothing reads the line yet; a write-back of editor edits would (not built).
    - **Ids are kept.** In the trial the 27 slide ids of the import were replaced by the chat's own; `--init` never
      renames. A deck could only be born with ids from a manifest, at import; that is the user's call and not built.
    - **`liv fill DECK HANDOFF`** amends decision 24, which kept the tying of a picture to its code out of
      liv. What stays of 24: nothing is searched, hashed or matched by likeness. The manifest was written by the
      generator and says which picture each script drew; a row is matched to one figure by slide number and alt text,
      exactly as the import kept them (34 of 34 figure folders had exactly one row), and a row that fits none or
      several is reported, not guessed. It copies scripts and tables and writes the card; it runs nothing that was
      handed over, refuses a path that leaves the handoff folder and leaves a folder that already has drawing code.
    - **Handed-over code waits for the user's word.** Filling a folder made it drawable, so the next `fig`, `build`
      or settings control would have run a script nobody had read. Asked whether such code should wait before its
      first draw, the user said: "Yes, wait". A folder `fill` wrote into therefore waits until `liv allow` has
      recorded the word in its card. The check sits where a figure's code is started (`cache.draw` and
      `cache.run_python`), so no path can miss it, and nothing of the script runs before, not even an import. A build
      with waiting figures goes through and keeps their pictures: waiting is a state, not a failure. Naming the python
      (`fill --python`) is not the word: it is part of the same command that copied the code, and the word has to be
      an act of its own, after the reading. The word stays, because the code it was given for can no longer change
      without a person's hands (`fill` leaves such a folder alone; after the word `--pull` takes only what a reader
      parses, a plain table or a picture by its name, and lists a changed `.py`, pickle or file of a type it does
      not know as not pulled: a file a script loads can be code as much as the script is). An agent reads the
      scripts and says what they do; it does not give the word (the guides say so, as for `--discard-edits`; nothing
      in the command can tell a person from an agent).
    - **Filled or copied.** A script with `draw(data, out, *, options)`, the form the chat was asked for, becomes a
      working `draw.py` with every option as a setting (the file names it is given go in as string literals: a name
      from a manifest is data, never a piece of the file). Any other script (the two composites of that deck, built
      around constants and a `main()`) is copied and its `draw.py` left to a person: generating a call into code of
      unknown shape would be a guess.
    - Not built: ids from a manifest, slider hints for the settings, the origin of an uploaded picture written into
      its card (the write-back of editor edits into the fixed file came next: decision 29). Nor are three known
      limits of the wait
      closed: its refusal names `draw.py` and `code/` to read, but not the files in `data/` that a script could load
      as code; it prints file names as they are, so a crafted name could reword the instruction; and the word is not
      tied to file contents, so a pull between the reading and `allow` can still change a file of a waiting figure.
29. **Editor edits go into the deck's source on a word** *(2026-11-19)*. A generated deck (decision 27) refuses a
    build over an edited deck.yaml, so every edit made in the editor had to be typed again into the source. Asked
    "Start the write-back of editor edits?", the user said: "Yes, start it". `liv build DECK --keep-edits`
    (`writeback.py`, CONTRACT §6) writes the edits into the deck's source and builds:
    - **Named edits with `expect`, not a merge.** The edits are the differences, value by value, between the last
      build and deck.yaml as it is. Not the journal: it holds ops that were undone, lacks the ops of another machine,
      and what counts is the deck that is there. Each edit names one place and the value the last build had there,
      and is written to that place of the fixed file only where the file holds that value. A merge of two decks or of
      their data (considered earlier and rejected) decides silently; here whatever is not one named place holding
      what the build last saw is refused by slide and element.
    - **`deck.py` says where.** A comment in its first five lines, `# fixed: slides.json` (`--init` has written it
      since decision 28): liv never guesses which file a script reads. One file per deck, JSON in deck.yaml's
      own format; a `deck.py` without the line is refused with the way to name it.
    - **The deck wanted is the source as it is now, plus the edits.** The first wording was "`deck.py` must print
      exactly the edited deck". That fails in the common case: a table changed since the last build (a computed "29
      minutes" is now "16 minutes") and the deck was edited as well. So the target is what `deck.py` prints now with
      the edits applied to it, and an edit of a value the source itself changed is a conflict, refused by name.
      An edit the source already prints (carried by hand, or by a run that was killed between its two writes) is no
      conflict and needs nothing written. Conflicts are judged per value: the first build judged them per element
      (its text, box and style together) and so refused the case this was built for, a box moved on the very element
      whose text the new table changed. Each op's `expect` is per value, and so is a conflict.
    - **Confirmed by a run, never by reading `deck.py`.** liv does not parse the script to learn what it
      computes. It writes the fixed file, runs `deck.py`, compares what it prints with the deck wanted, and puts the
      file back when they differ. A computed text the fixed file happens to hold as well is caught only this way.
    - **All or none, and one of two states.** A deck with half its edits carried would be a third deck nobody made.
      Whatever stops the write-back, the folder is as it was or the built deck with the changed source; what was
      replaced is kept like everything else a build replaces.
    - **The file keeps its layout.** The fixed file is a person's source, read in diffs: only the edited values
      change in it, a new value is written as the file writes such a value, and the result must read back as the data
      wanted or nothing is written.
    - **An explicit act.** `--keep-edits` is the counterpart of `--discard-edits`, and a plain build keeps refusing an
      edited deck (its refusal names both). The alternative, a plain build that writes back whenever every edit can be
      carried, would make every trial in the editor permanent at the next build, also one an agent starts for another
      reason; it was left to the user. An agent keeps edits on its own only when every edit the build lists was asked
      for in that request (the guides say so, as for `--discard-edits`). A keep therefore follows a list someone has
      seen: the plain refusal and the keep print each edit in the same words and the plain list is never cut for a
      deck a build made; an op that lands while the keep runs is refused, not carried unseen; and since one can still
      land between the two commands, the agent reads the keep's own list afterwards. The server and the editor never
      write a source: no write on every op.
    - Not built: a sign in the editor of edits that are not in the source yet; the replay of editor edits onto a
      regenerated deck; several fixed files, or one that is not JSON in deck.yaml's format; the elements of a slide in
      another order, and items added to, removed from or moved in other lists (an agenda's items, a weekly deck's
      points and sections), which are refused as a kind not supported.
30. **A session in the analysis repository makes the deck folder** *(2026-11-19)*. The request all of 27 to 29
    answers was: "it would be much better if claude generates the whole artifact that includes code/data/slide, which
    I can then edit with liv". The build (27), the source and the filler (28) and the write-back (29) made the
    folder rebuildable and editable; what was missing was a way for a Claude Code session that starts in the
    analysis repository to make one. Asked whether to finish with the guide and the skill, the user said: "bring it
    to the finish".
    - **One making guide, shipped with liv** (`web/CLAUDE_MAKING.md`): part A makes a deck from an analysis
      repository with the commands that exist (`new`, `add`, the cache brief, the slides by ops, `build --init`, the
      computed texts in `deck.py`, `build`); part B brings in a .pptx and its handoff folder (`import`, `build --init`,
      `fill`, the user's `allow`, `build`) and holds the request to paste into the chat that makes such a deck;
      "Afterwards" is `--keep-edits` and `--pull`. It adds no rule: the rules of the deck guide are restated, and the
      open question of direct edits of deck.yaml is left alone by speaking of ops only. No new command makes a deck
      in one step: the session knows the repository, liv does not.
    - **The guide is printed, not found.** `liv guide --print making` works before any deck exists and in any
      folder, so no guide names a clone's path. The cache brief has one source, the weekly guide; `--print
      cache-brief` prints that section for a deck of any kind (the figure-cache agent used to point at a file in the
      clone). A plain deck gets `ld` and a launch entry from `new`, and an `ld` from `guide`, as a weekly deck always
      had: inside a deck `./ld` is the liv that made it.
    - **The way in is a thin skill in the user's kit**, outside this repository: a launcher that finds liv
      without a path of one machine (`LIV_HOME`, `liv` on the PATH, the standard clone) and the two lines
      that print the guide. The procedure stays here, where it is tested against the commands
      (`tests/test_making.py` runs part A with the guide's own op lines and computed-text snippet).
    - Not built: a deck made in one command; a plot that does not exist yet as an image (`add --new`); a deck's look
      from a theme of the user's (`new --theme`); ids from a manifest at import; the replay of editor edits.

31. **An HTML deck comes in by being run, in a sandbox that reaches nothing** *(2026-12-05)*. The user, handing over a
    30-slide talk made as one HTML file: "open ... using liv". liv read .pptx and slides.py
    only; asked whether to build an importer, the user said yes. Its intentions on record (24, 25) are the brief: the
    import looks like the original as closely as it can and stays editable, a selected plot leads to its code, lint is
    an aid and a rebuild is deterministic. Everything below is implementation.
    - **The page has to be run.** The text an audience sees is not in the file: script draws it, on a key press, into a
      stage. So the reader is `htmlrender.Sandbox` (headless Chrome driven over `--remote-debugging-pipe` with the
      standard library: no port, no WebSocket, no dependency), `html_read.read` and the page-side `web/import/extract.js`,
      and the builder `html_build.py` needs no browser. It knows no deck's names: a stage found by proportions (or
      `--stage`), a key (`--key`), and what is visible after each press. A press is a new slide, a step (more or less of
      the same things in the same places), a live change (text still in place says something else) or nothing; steps are
      numbered by the distinct states a slide shows. On the talk that prompted it the reader found its 30 slides and the
      49 reveals its own engine counts (82 presses), and the page reached for two addresses (a relay), both refused.
    - **Changed rule: "nothing in a foreign file is executed" now holds for .pptx only.** An HTML deck is a program. It
      is run with every way out closed: a made-up origin served by request interception (the file never goes through a
      socket), a CSP that allows `data:` and `blob:` only, every other request failed, a proxy that is not there and no
      name resolution for what is left, no window, download, permission or WebRTC, a fresh profile removed afterwards.
      `tests/test_html_import.py` proves it with a listener on 127.0.0.1 that a page aims fetch, XHR, WebSocket,
      EventSource, a beacon, a picture, a script, a stylesheet, a frame, a window, a download, a form and a navigation
      at: zero connections. Addresses the page reached for are kept as scheme and host only (a token in a path is never
      written anywhere). What this does not defend: a bug in Chrome. The file is data until the user asks to import it.
    - **Time is the importer's.** `performance.now`, `Date`, timers, intervals, idle callbacks and animation frames run on
      one clock only the importer moves, `Math.random` is seeded, animations and transitions are off. Without it two
      imports of one file differed (a slide whose check marks a timer draws had them in one read and not in the other); with it the
      deck.yaml, theme.yaml and picture bytes are identical (the one difference is `added:` in each `figure.yaml`).
    - **Faithful, as 25.** Every slide is `free` with the page's boxes, colours, gradients, corners, shadows, rotations
      and typefaces' stand-ins; steps are `step` and `until`; SVG is an image extra with its computed look written into
      it; pictures are figures in the cache with no code linked. On that talk, 79 states against headless shots of the
      HTML: mean absolute luminance difference 0.45 % (1/8 downscale), a blank page 7.82 %; `check` clean, and `lint
      --measure` raises only word-count, title and figure-count findings, never an overflow.
    - **A live part becomes its opening state and a note.** A press that changes text in place is not a step: the slide
      shows how it opens, its notes name the press and what the slide said after it, and the report has a message. A
      canvas or form control becomes a picture of it as first drawn (2 pixels per CSS pixel, transparent page). Nothing
      of the behaviour is imported; the importer says so rather than guess.
    - **Rules relaxed, as 25 did.** The 18 pt floor becomes the deck's own (`theme.yaml` `floor`: the smallest text the
      page set); text is not shrunk or moved. A monospace stack is set in Liberation Mono (`family: mono`), vendored for
      this on the user's word (2026-12-06: first the importer set it in Liberation Sans, and the user said to add the
      face); the report names every stand-in.
    - Not built: clicks or other input to advance a deck (a key only), a stage that changes its own proportions, CSS
      filters, blend modes, `backdrop-filter`, masks and `clip-path` shapes (the element is drawn without them), a run's
      own weight or colour inside a line (the largest part's is used, and counted), `content: counter()`, background
      images, several stages on one page, and a platform without Chrome and a pipe (Windows).
32. **Self-contained `<html data-liv="2">` as a first-class artifact alongside folder mode** *(2026-12-06)*.
    Standalone talks should double-click to present offline in any browser with zero server, yet stay lossless and
    editable in liv without splitting into two formats. `bundle.py` + `htmldoc.py` emit `<html data-liv="2">`
    holding the editable source (`#liv-doc`), SHA-256 deduplicated base64 assets (`#liv-assets`, preserving
    original bytes by default or optional `--compact` WebP when smaller while keeping DPI metadata), selective WOFF2
    `@font-face` rules (`#liv-fonts`, omitted under `--system-fonts`), `@scope`-isolated widget CSS
    (`#liv-widget-css`), optional vendored `ptr` (`#liv-remote-js`), and an ES-module-free IIFE
    runtime (`#liv-runtime-js`) so `file://` playback runs with zero CORS or network errors. `render.js` remains
    the single layout/render engine everywhere via `fileUrl(src, el, opts)`. Opening and saving an older liv
    `.html` preserves `#liv-doc` and `#liv-assets` while upgrading CSS/runtime in place. Folder mode
    (`deck.yaml`, `kind: weekly`, `figures/<id>/draw.py`, `liv build`, `liv fig`) keeps its exact workflow
    and can export standalone `.html` with an optional `sidecar: {dir}` link (`liv build --html`).
33. **Keynote-style explicit save, recovery journal, and CLI-to-server routing** *(2026-12-06)*. Re-bundling a whole
    multi-megabyte `.html` file on every click or keystroke would cause stalls and risk partial-file loss. Therefore
    `.html` sessions edit in memory with a `• Edited` dirty indicator (`clean_doc_sha` + `clean_assets_sha`) and write
    a crash-recovery snapshot (`draft.json` + `journal.jsonl` + pending blobs) under `~/.cache/liv/recovery/`,
    never creating `.liv/` beside a user's `.html` file (e.g. in `~/Downloads`). Explicit `⌘S` / `⇧⌘S` flushes
    pending edits and notes, checks `disk_sha256` under `deck_lock`, re-parses the generated HTML to verify round-trip
    equivalence (`verify_roundtrip`), and writes atomically via `os.replace()`. When an editor server is running for a
    deck (`<cache_dir>/servers/<pid>-<port>.json` -> `server.find_running`), CLI commands (`op`, `callout`, `show`,
    `lint`, `outline`, `sel`, `export`, `shot`, `fig` via `/api/fig-refresh`) route through the live server so agent
    ops and unsaved browser edits never collide.
34. **First-class `type: html` interactive widgets with `@scope` isolation and trust gate** *(2026-12-06)*. Interactive
    demos (sliders, live `<canvas>`, psychophysics fits, phone-controlled widgets) live natively as `extras` with
    `type: "html"`, `box`, `html`, scoped `css`, optional `js` (`mount(root, ctx)` returning `{onStep, onAction,
    destroy}`), `poster`, and `controls`. Widget CSS is wrapped in `@scope ([data-slide="..."] [data-el="..."] >
    .widget-root)` with `:root`/`html`/`body` rewritten to `:scope`; thumbnails never execute widget scripts. In the
    editor, `.widget-shield` enables normal select/drag/resize/marquee (preserving live `<canvas>` DOM during
    drag/resize), while double-click or **Interact** unlocks live controls (`Esc` exits), and `#ins-widget-code` edits
    code via `set_html` with `expect`. Because a downloaded `.html` could carry widget XSS (`<img onerror=...>` or
    `js`), untrusted files gate raw `el.html` and `el.js` behind `trust.py` (`~/.config/liv/trusted.json`,
    auto-trusted on local save/create/import, approved via editor banner or `liv allow FILE.html`), while foreign
    HTML imports (`liv import`) continue running strictly inside `htmlrender.Sandbox`.
35. **Native `ptr` integration, derived credentials, and `--public` leak verification** *(2026-12-06)*.
    `remote.js` is vendored from `ptr` (Phone To Remote) and wired into `/present` and standalone `.html` via
    `SlideRemote.init(...)`, connecting `controls` and `onAction` to `type: html` widgets, `#remote-dot`, laser/spotlight,
    slide picker, speaker notes, and the Phone Simulator. Local relay settings (`PRIMARY_RELAY`, `BACKUP_RELAY`,
    `PRESENTER_KEY`) come from env / `~/.config/liv/remote.json` / `~/.config/ptr/{config.json,.env}` / optional read-only `.env`, and `⌘S` embeds
    only relay URLs plus SHA-256 derived `room` (`pk_...`) and `token` (never raw `PRESENTER_KEY`). **Export Public
    HTML** (`--public`, optional `--strip-notes`) emits `{ publicMode: true }` and enforces `assert_no_public_leaks`
    before touching disk.
36. **Browser-presents, Open-With-edits UX (`Liv.app` & `liv open`)** *(2026-12-06)*. Double-clicking a
    `.html` deck in Finder opens the default browser directly to present offline; right-click **Open With → Liv**
    runs `Liv.app` (`LSHandlerRank = Alternate` for `public.html`) which launches `liv open FILE.html` (reusing
    an existing editor server or starting one). The editor top bar adds `File ▾` (`New…`, `Open… ⌘O`, `Save ⌘S`,
    `Save As… ⇧⌘S`, `Export Public HTML…`, `Export PDF ⌘E`) using native macOS `osascript` file dialogs with a
    `<dialog id="path-dialog">` fallback. `liv import FILE -o talk.html` imports directly to a self-contained v2
    `.html` deck.

## Spec: `deck.yaml`

```yaml
liv: 1
meta: {title: Learning by watching, author: Ruidong Chen, date: 2026-10-14}   # + built: {by, sha256}, in a deck `liv build` wrote from a deck.py
theme: theme.yaml                      # optional: a file, or an inline mapping of theme overrides
protect: [../live]                     # optional: folders liv never writes into (CONTRACT.md §8)
figure_provider: {python: ~/env/bin/python, script: figure_provider.py}   # optional: how `liv fig` redraws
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
         recipe: {set: {tick_w_scale: 2}}}   # recipe.set: the provider settings `liv fig` drew it with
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

## Spec: a weekly deck (`kind: weekly`)

```yaml
liv: 1
kind: weekly
meta: {title: Weekly meeting 2026-10-15, date: '2026-10-15', previous: ../2026-10-08}
sections:                              # This week, the overviews and the point slides' titles come from here
  - id: neural
    title: Neural analysis
    points:
      - {id: decoding, label: World decoding, text: ACC tells PP from PM before the outcome.}
slides:
  - {id: last-week, template: last-week, body: [Neural analysis, {text: World decoding, level: 2}]}
  - {id: this-week, template: this-week}
  - {id: neural-overview, template: overview, section: neural}
  - id: neural-decoding
    template: point                    # title: the section; subtitle: the point's label
    section: neural
    point: decoding
    body:
      - What we did, what we expected.
      - {text: The result and what it means., step: 2}
    figures:
      - {id: auc, src: figures/decoding-auc/figure.png, step: 2}      # a figure cache folder (cache.py)
    extras:
      - {id: hl, type: rect, box: [760, 360, 70, 60], stroke: callout, step: 3}
      - {id: hl-note, type: text, text: the epoch that matters, box: [830, 360, 120, 50], style: annotation, step: 3}
  - {id: neural-summary, template: summary, section: neural, body: [What we found, 'Next: ...']}
```

Templates: `last-week`, `this-week` (drawn from `sections`), `overview` (one sentence per point, drawn from
`sections`), `point` (builds; bullets left, at most two figures stacked right), `summary`; `free` and `title` work too.
A slide may set `title`, `subtitle`, `body` (lines may carry `level: 2`) and `hint` (its guidance while empty; `false` for none).
Geometry (theme `weekly`): title 42.5 pt at x 49.5 (baseline 85.5), subtitle 27.5 (baseline 122.5), bullets 24 pt from
y 170.5 on a 25.72 pt pitch with 22.5 pt between bullets, column x 41.5-484 beside figures, figures x 508-952 in
y 26-522 (one fills it, two split it with a 6 pt gap).

## Theme (`theme.yaml`, every value optional)

Margins 48, content width 864. Bands: title 20-108; content 116-428 (116-500 without a takeaway); takeaway bar
440-512; cite 494-516; page number 516-534. Colours: ink `#111`, paper `#fff`, muted `#8a8a8a`, accent `#b42318`,
bar `#5a5a5a`, bar_ink `#fff`. The takeaway's text is `bar_ink` (white on the bar) unless its role (`roles.takeaway.color`),
the slide's `styles` or the element's `style` sets a `color`; every other role defaults to `ink`, and an element
that only borrows the takeaway's look by token name (`style: takeaway`) keeps `ink`. Fonts: serif Liberation Serif,
sans Liberation Sans, mono Liberation Mono. Keys that decks made by `import` use (any deck may): `fonts: {serif, sans, mono}` (a family name), `font_faces`
(`{family, src, weight, style}`: typefaces the deck carries under its folder), `colors` (any name an element's `fill`,
`stroke` or `color` may use), `margin`, `floor` (smallest audience text, pt: 18 unless set), `roles.<name>` (size, leading, family, weight, italic, align, color),
`boxes: {title: [x, y, w, h], number: [...]}` (replaces the title band and the number box), `page_numbers`.

## Lint (badges, never blockers; `liv lint` exits 1 on errors)

| rule | threshold | fix |
| --- | --- | --- |
| words | > 30 warn, > 50 error on the audience layer, per view (build step) | demote, spill |
| overflow | measured text taller than its box | demote, spill, split steps |
| min_pt | any audience text under the deck's floor (theme `floor`: 18 unless it says; appendix 14) | reset style |
| title_lines | 3 lines warn; > 14 words warn | shorten |
| label_not_claim | title under 4 words and no takeaway | add a takeaway |
| figure_text | printed text under 14 pt | crop, split, min_font |
| figure_area | figures cover under 50% of the content band | reset boxes |
| too_many | > 3 figures or > 5 agenda items | split |
| missing_source | a figure with neither source nor recipe | fill source |
| stale_figure | recipe or inputs newer than `sha`; a cached figure's original changed (warning) | redraw; `liv add` again |

| widget_bounds | `type: html` box extends outside 960 x 540 slide (warning) | resize/move box |
| widget_empty | `type: html` has empty html, js, and no poster (warning) | add markup/js/poster |
| widget_syntax | widget JS fails syntax check or runtime `widget_error` (error) | fix JS in inspector |

Weekly decks run overflow, min_pt (annotations 14), title_lines, figure_text, too_many (2 figures), missing_source,
stale_figure, widget rules (`widget_bounds`, `widget_empty`, `widget_syntax`), and five rules of their own:

| rule | threshold | fix |
| --- | --- | --- |
| bullet_words | a bullet over 30 words (warning) | demote to notes |
| one_new_thing | a build step adding more than one figure or more than one bullet (warning) | give it its own step |
| first_build_text | a point slide's figure shown at step 1 beside bullets (info) | show it from step 2 |
| figure_fit | a figure drawn for its slot whose box changed since, scaled by more than 8% (warning) | redraw it (`liv fig`) |
| figure_checklist | figure.yaml's checklist says no axis labels, legend or units (warning) | redraw with them |

## Phases

1. Model, theme, render.js (all templates, steps, focus, pins, extras, extends), /print export, /present, watcher,
   lint v1, importer from slides.py, the two examples.
2. Editing loop: ops with expect, inline text, N/T/A, steps, agenda focus, font stepper, undo/redo, notes pane, lint
   panel, filmstrip reorder, add/duplicate/delete slides, Save = git commit.
3. Geometry: drag, resize, snap, inspector, extras, figure drop and crop; outline view; handout; shot/show for agents.
4. **v2 HTML-first (2026-12-06):** `<html data-liv="2">` single-file bundling (`bundle.py`, `htmldoc.py`, selective
   WOFF2, `--compact` WebP, runtime upgrade), `Deck` dual storage + sidecar builds, Keynote save semantics + recovery
   journal + running-server CLI routing, `type: html` widgets (`widgets.js`, `@scope`, Interact mode, code inspector,
   trust gate), native `ptr` integration + derived credentials + `--public` leak verification, `liv open`,
   `liv import ... -o talk.html`, and macOS `Liv.app` (`LSHandlerRank = Alternate`).
5. Later: PPTX export from the page model, multi-select align/distribute, visual diff between commits, recipes GUI.

## Cut

The Python layout engine and matplotlib PDF renderer, FreeType wrapping, shrink-to-fit, "(cont.)" pages, the
side/below reading-guide templates, folder-overlay versions (git replaces them), editing figure text through source
mapping, re-importing an edited .pptx with a three-way merge (the import itself is in: decision 24), the Google Slides
API and Keynote scripting (both export a .pptx), matching or searching figures against analysis code (decision 24;
`liv fill` reads the generator's own manifest and still searches nothing: decision 28),
Moveable/Selecto.
