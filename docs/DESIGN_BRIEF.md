# Design brief: a standalone slide-deck editor for researchers (working name: livedeck)

Date: 2026-10-06. Repo will live at /Users/rc/code/presentation (empty now). Author/user: Ruidong Chen (MIT McGovern, systems neuroscience; edits code with Claude Code).

## What the user asked for (verbatim essentials)
- "we'll make it here using that presentation as a example starter" (the initial-neural-analysis deck in
  /Volumes/Drive1T/MIT Dropbox/Ruidong Chen/projects/analysis_imitation/data/output/presentation/initial_neural_analysis/live/ ; its plan for a standalone repo is live/editor/PLAN_standalone_repo.md — READ IT).
- "take a fresh look on what i need and think about how to make this better for the purpose of researchers making weekly meeting
  presentations and also academic conference presentations that focus on clarity, ownership"
- "make sure it's easy to correct these specific feedback i got for the version 0 of the presentation: too much text, font too small,
  more suitable for self iterating ideas than communicating idea to another."
- "take a look at what i have made for the style i like. but we are not building any specific styled presentation, we are making an
  editor, the purpose of these examples is the type of edits i will like to use."
- "the editor should be very fast for both live demo and actual work, while still allowing bring in claude code for editing code."

## The two style examples the user showed
1. Conference/interview talk (40-page PDF, Keynote-made, 16:9). Observed pattern on nearly every slide:
   - ONE title, serif bold (Times-like), ~44 pt, centered at top. Often a full-sentence claim ("Switching behavior shows biased integration of self and other evidence").
   - ONE big figure/photo/diagram centered, filling most of the slide; sometimes 2-4 figures in a row with a short label above each (~28 pt).
   - A single TAKEAWAY/QUESTION BAR near the bottom: dark grey box, white ~26 pt sans text, 1-2 lines, often italic for questions ("Is RL used for motor learning?", "Conjecture: monkey makes and tests hypothesis").
   - An italic CITATION bottom-right (~18 pt): "Gadagkar et al., 2016", "Murdoch, Chen, Goldberg, 2017".
   - Page number bottom center (~14 pt).
   - AGENDA slide ("Key missing pieces of AGI": 3 big lines ~34 pt) revisited 5 times: the current item black, others grey (dimmed); sometimes with 2-3 italic sub-questions beside the active item.
   - PROGRESSIVE BUILDS: the same slide repeated with more elements each time (a timeline that grows left to right: Start, Choose, Collect, Outcome; speech bubbles appearing; "Reward!"). 6 consecutive pages are builds of one slide.
   - Very little body text. When there is text it is 3-6 short italic lines ~26 pt. One acknowledgements slide with 3 columns of names.
   - Title slide: big serif title, subtitle, a hero image, name + affiliation.
2. Weekly one-on-one meeting deck (Keynote, 8 slides, 2026-02-24). Slide thumbnails show: raw matplotlib PNG figures pasted 1-3 per slide, often an 8-panel grid, with tiny matplotlib titles as the only text. No slide titles, no takeaways. This is the "self-iterating" style: the figures are for the author, not an audience.

## Version 0 that got the negative feedback
The initial-neural-analysis deck (12-15 pages): Calibri-like sans, 27 pt title (often 2 lines), one figure + a "HOW TO READ IT" reading guide of 3-4 dense paragraphs at 12-14 pt beside or under it, a 9 pt source footer, dark title slide. Feedback: too much text, font too small, suits self-iteration more than communicating to another person.

## What exists (built in the last days; ~4,500 lines, Python + one HTML file), fully read by the lead
- build_pdf.py: matplotlib PDF engine with FreeType-measured wrapping, shrink-to-fit, "(cont.)" overflow pages, templates side/below/full/text/title; 4-5 s per build.
- editor/: Python stdlib HTTP server + single-page vanilla JS editor. The browser shows SVG pages traced from the engine (layout_trace.py patches matplotlib to record positions). Click a text to edit; Enter writes it back into slides.py by AST-aware source rewriting (slides_source.py) that is verified by re-executing the file. Delete slide, drag to reorder, undo/redo, long-poll live reload, file watcher (0.4 s fingerprint poll) so code edits (e.g. by Claude Code) appear in the browser within a second. Texts inside matplotlib figures are editable by mapping them to the drawing code line (figure_texts.py / figure_source.py). Versions = folder overlays v01..v05 with byte-identical rebuild verification. Save = make next version + rebuild PDF.
- Strengths worth keeping: two-way sync between browser and plain-text source; everything is plain text that Claude Code can edit; verified rewrites; undo; figure provenance (source footers); figure recipes with stamps so only stale figures redraw.
- Weaknesses: two renderers (matplotlib PDF + SVG trace) that must agree; slow build (4-5 s); the slide format is Python code (hard for a GUI to add free elements); no free positioning/resizing; no builds/steps; no speaker notes; no present mode; style is text-heavy by construction; PPTX only as a spike.

## Lead's current architectural leaning (challenge it)
- Browser is the single layout authority: slides are HTML/CSS on a 960x540 pt stage (absolute positioning, CSS transforms for scale). PDF export = headless Chrome print-to-PDF of the same page (@page 960pt 540pt, margin 0) — identical to what the editor shows, ~1 s. Google Chrome is installed on the Mac; Playwright optional.
- Spec = deck.yaml (ruamel.yaml round-trip preserving comments/order) + theme.yaml; figures are files (png/jpg/svg/pdf) or optional Python recipes.
- Slide = template (title | figure | agenda | text | free) producing named elements with stable ids; any element can be pinned (explicit box) or stay auto; free extra elements (text, image, rect, arrow).
- Builds: elements carry step numbers; export expands to one page per step; agenda has a focus index.
- Communication guardrails built into the editor: lint badges (words per slide, smallest font, title lines), big defaults (title 36-40, body 24-28, min 18), speaker notes with one-click "demote to notes", figure-first templates, takeaway bar as a first-class element.
- Server: Python stdlib (as now), long-poll, file watcher, writes YAML atomically; CLI: livedeck serve|export|lint|new|import (pptx later).
- Versions: git commits (Save = commit), timeline panel; PPTX export via python-pptx from the measured page model later.

## Hard constraints
- Must be fast: edit-to-screen < 100 ms, PDF export a few seconds, zero build step for the web page (vanilla ES modules; vendoring small MIT libs ok).
- Must stay editable by Claude Code: plain text spec, documented ops, watcher picks up external edits instantly, a CLI that prints machine-readable lint/export results.
- Runs locally on macOS (Python 3.12 available with ruamel.yaml + Pillow; a conda env with matplotlib for recipes; Chrome, Keynote, PowerPoint, LibreOffice installed). No cloud.
- Private data: example figures are unpublished; repo is private; no public URLs.
