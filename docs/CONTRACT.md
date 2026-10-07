# Integration contract (v1)

Everything that two modules share. Python modules live in `src/livedeck/`, the web page in `web/`.

## 1. Resolved deck JSON (`Deck.resolved()` in `model.py`; served at `GET /api/deck` as `deck`)

```json
{"livedeck": 1, "meta": {"title": "...", "author": "...", "date": "..."}, "agenda": [{"id": "acc", "text": "..."}],
 "theme": {... theme.DEFAULTS merged with theme.yaml; "page": [960, 540] ...}, "dir": "/abs/deck/dir", "sha1": "...",
 "slides": [ {
   "id": "switching", "index": 3, "number": 4, "template": "figure", "hidden": false, "section": "acc", "focus": null,
   "title": "...", "notes": "markdown", "steps": 3, "extends": null,
   "sources": [{"id": "monkey", "source": "...", "recipe": null}],
   "elements": [
     {"id": "title", "role": "title", "kind": "text", "text": "...", "box": [48, 20, 864, 88], "pinned": false,
      "step": 1, "until": null, "parent": null, "path": ["title"],
      "style": {"size": 36, "leading": 1.17, "family": "serif", "font": "Liberation Serif", "weight": "bold",
                "italic": false, "align": "center", "color": "#111111"}},
     {"id": "monkey", "role": "figure", "kind": "image", "src": "figures/x.png", "natural": [1200, 800, 150.0],
      "crop": null, "box": [...], "source": "...", "recipe": null, "sha": null, "path": ["figures", 0], ...},
     {"id": "label.monkey", "role": "label", "kind": "text", "text": "Monkey R", "path": ["figures", 0, "label"], ...},
     {"id": "takeaway", "role": "takeaway", "kind": "text", "tag": "question", "path": ["takeaway"], ...},
     {"id": "cite", "role": "cite", ...}, {"id": "number", "role": "number", "computed": true, "path": null, ...},
     {"id": "items.acc", "role": "agenda", "dim": false, "deck_level": true, "path": ["agenda", 1, "text"], ...},
     {"id": "asides.0", "role": "aside", "path": ["asides", 0], ...},
     {"id": "body", "role": "body", "kind": "group", "box": [...]}, {"id": "body.0", "role": "body", "parent": "body", "box": null, ...},
     {"id": "asides", "role": "aside", "kind": "group", "box": [...], "anchor": [y_centre_of_focused_item]}, {"id": "asides.0", "parent": "asides", ...},
     {"id": "note", "role": "extra", "kind": "text", "extra": true, "path": ["extras", 0], ...},
     {"id": "arr", "kind": "arrow", "start": [x, y], "end": [x, y], "stroke": null, "width": 3, ...},
     {"id": "box1", "kind": "rect", "fill": "#...", "stroke": null, ...}
   ]} ] }
```

- `kind` is `text | image | group | rect | line | arrow`. `box` is `[x, y, w, h]` in pt (page 960 x 540), `null` for
  a line/arrow (use `start`/`end`) and for a body line (flows inside its `parent` group).
- `natural` is `[width_px, height_px, dpi_or_null]` of the image file (SVG: viewBox units, dpi 72).
- `role` chooses the theme style; `style` is already resolved (size in pt, `font` a CSS family name, `color` CSS).
- `steps` is the slide's step count; an element shows at step `s` when `step <= s` and (`until` is null or `s < until`).
- Element ids per template: title `title subtitle hero byline`; figure/free `title <figure ids> label.<id> takeaway cite
  number <extra ids>`; agenda `title items.<agenda id> asides.<k> number`; text/appendix `title body body.<k> number`.

## 2. Ops (`ops.py`; `POST /api/op` with one op, or a list applied atomically)

Every op is `{"op": NAME, ...}`; `at` is `"<slide id>/<element id>"`, `slide` a slide id. `expect` is the value the
caller saw (text, box or notes); a mismatch is refused with HTTP 409 `{"ok": false, "error": "..."}` and nothing is
written. The server answers `{"ok": true, "rev": n, "summary": "p4 switching: title -> '...'"}`.

| op | fields | effect in deck.yaml |
| --- | --- | --- |
| set_text | at, text, expect? | the text at the element's `path` (title, subtitle, byline, cite, takeaway.text or scalar, label, body line, aside, extra text, agenda item text) |
| set_box | at, box, expect? | `boxes.<el>` (template elements) or the extra's `box` |
| reset_box | at | removes `boxes.<el>` |
| set_style | at, style | merges into `styles.<el>` (template elements) or the extra's `style`; `null` values delete keys |
| set_step | at, step, until? | `step`/`until` on a figure, extra, body line, aside or takeaway (scalars become mappings) |
| set_notes | slide, text, expect? | `notes` |
| set_takeaway | slide, text, kind?, step?, expect? | creates or rewrites `takeaway` |
| set_cite | slide, text | `cite` (empty removes) |
| set_figure | at, src, label?, source? | the figure's `src` (and label/source when given) |
| add_figure | slide, src, id?, label?, source? | appends to `figures` (converting `figure:` shorthand) |
| add_element | slide, element | appends to `extras` (`element` = `{id, type, text|src, box|from,to, style?, step?}`; id made unique) |
| remove_element | at | removes an extra, a figure (and its label), a body line, an aside; clears takeaway/cite/subtitle/byline/hero/label; sets title to '' |
| set_template | slide, template | `template` |
| set_focus | slide, focus | `focus` |
| set_agenda | agenda | replaces the deck-level `agenda` list |
| set_meta | meta | merges into `meta` |
| set_hidden | slide, hidden | `hidden` |
| add_slide | after?, slide? | inserts a slide mapping after `after` (end when null); default `{template: figure, title: "Claim…", takeaway: "So what…"}`; id made unique |
| duplicate_slide | slide, id? | copy after the original |
| remove_slide | slide | removes it (refused for the last slide) |
| move_slide | slide, to | reorders (`to` = target index) |
| insert_section_slide | after?, focus | adds `{template: agenda, focus}` |
| demote_to_notes | at, expect? | appends the text to `notes` (as "- text"), then `remove_element` |
| promote_to_takeaway | at, expect? | sets `takeaway` to the text, then `remove_element` |
| spill_to_appendix | slide, at? | creates an appendix slide (after the last slide) with the element's text or the notes as body lines, removing the element |
| split_steps | at | gives body lines / asides steps 1..n (at = slide/body or slide/asides) |

Undo/redo (`POST /api/undo`, `/api/redo`) restore the previous file text; they refuse if the file changed since.

## 3. Server (`server.py`)

- `GET /` editor, `GET /present` projector, `GET /print?steps=all|final&appendix=1|0&slides=a,b` print view,
  `GET /snapshot` all pages at scale 1 with `<pre id="layout">` holding the measured model, `GET /handout`.
- `GET /api/deck` → `{"rev": n, "deck": <resolved>, "lint": [...], "findings": [...], "error": null|"...", "state": {...},
  "dirty": bool, "git": {"branch": "...", "head": "...", "changed": bool} | null, "messages": [...]}`. On a YAML error
  `deck` is the last good deck and `error` the message with its line.
- `GET /events` server-sent events: `event: deck` with the same payload as `/api/deck` whenever `rev` moves;
  `event: ping` every 15 s.
- `POST /api/op`, `/api/undo`, `/api/redo`, `/api/state {slide, step, selection}` (→ `.livedeck/state.json`),
  `/api/layout {measured}` (→ `.livedeck/layout.json`), `/api/save {message}` (git commit), `/api/export {final, out?}`.
- `GET /files/<rel>` files under the deck folder (figures); `GET /web/<rel>` the web folder; fonts at `/web/fonts/`.
- `GET /api/health` → `{ok, rev, dir}` (the CLI finds a running editor for a deck through it); `GET /api/files` lists
  image files under the deck folder; `POST /api/upload {name, data: base64}` saves a dropped image under `figures/`.
- A group with `anchor` (the agenda asides) is placed by `render.js settle()`: after fonts and images load, the block
  is padded so that it centres on the anchor and stays inside its box.
- Requests must come from localhost; POSTs carry the header `X-Livedeck: 1`.

## 4. Measured layout (`.livedeck/layout.json`, posted by the browser after each render and by `/snapshot`)

```json
{"rev": n, "ua": "...", "scale": 1, "slides": {"switching": {"steps": 3, "elements": {
   "title": {"box": [48, 20, 864, 88], "content_h": 84.2, "lines": 2, "overflow": false, "font_pt": 36},
   "monkey": {"box": [...], "drawn": [x, y, w, h]} }}}}
```
`content_h` is the text's scrollHeight in pt, `lines` = round(content_h / (size x leading)), `overflow` = content taller
than the box; `drawn` is the image rectangle after `object-fit: contain`.

## 5. Lint (`lint.py`)

`lint(resolved_deck, measured=None) -> list[dict]`, each `{"slide": id, "el": id|null, "rule": name, "level":
"error"|"warning"|"info", "value": any, "message": str, "fix": {"op": ..., ...}|null}`. Rules and thresholds:
docs/DESIGN.md. Measured rules (`overflow`, `title_lines`) need `measured`; the rest work from the resolved deck.

## 6. CLI (`cli.py`, entry point `livedeck`)

`serve [DIR] [--port 8765] [--no-open]`, `export [DIR] -o OUT.pdf [--final] [--no-appendix] [--handout]`,
`shot [DIR] SLIDE -o OUT.png [--step N] [--scale 2]`, `show [DIR] SLIDE [--json]`, `outline [DIR] [--json]`,
`lint [DIR] [--json] [--measure]` (exit 1 on errors), `check [DIR] [--json]`, `fmt [DIR] [--check]`,
`op [DIR] JSON|-` (one op or a JSON list; `-` = JSON lines on stdin; `--dry-run` prints the YAML diff),
`new DIR --from FIGURES_DIR [--title T]`, `import SLIDES_PY -o DIR`, `save [DIR] [-m MSG]`, `verify [DIR]`.
`DIR` defaults to the current folder; every command works without a running server.

## 7. Rendered DOM (`web/js/render.js`, used by editor, present, print and snapshot)

```html
<section class="slide tpl-figure" data-slide="switching" data-step="1" data-steps="3">
  <div class="el el-text role-title" data-el="title" data-step="1" style="left:48pt;top:20pt;width:864pt;height:88pt;...">
    <div class="txt">text</div></div>
  <div class="el el-image role-figure" data-el="monkey" ...><img src="/files/figures/x.png"></div>
  <div class="el el-text role-takeaway tag-question" data-el="takeaway"><div class="bar"><div class="txt">…</div></div></div>
  <div class="el el-group role-body" data-el="body"><div class="el el-text role-body" data-el="body.0"><div class="txt">…</div></div></div>
  <svg class="el el-arrow" data-el="arr">…</svg>
</section>
```
Classes: `off` = not shown at the current step, `dim` = unfocused agenda item, `pinned`, `overflow` (set by the
measurer), `selected`, `editing`. The stage is 960 x 540 pt scaled by `transform: scale(k)` on `.stage`.
