# Integration contract (v2)

Everything that two modules share. Python modules live in `src/liv/`, the web page in `web/`.

## 1. Resolved deck JSON (`Deck.resolved()` in `model.py`; served at `GET /api/deck` as `deck`)

```json
{"liv": 2, "kind": "talk", "meta": {"title": "...", "author": "...", "date": "..."}, "agenda": [{"id": "acc", "text": "..."}],
 "sections": [{"id": "neural", "title": "...", "example": false, "points": [{"id": "decoding", "label": "...", "text": "...", "index": 0}]}],
 "theme": {... theme.DEFAULTS (+ theme.WEEKLY for kind weekly) merged with theme.yaml; "page": [960, 540] ...},
 "dir": "/abs/deck/dir", "sha1": "...",
 "slides": [ {
   "id": "switching", "index": 3, "number": 4, "template": "figure", "hidden": false, "section": "acc", "point": null, "focus": null,
   "title": "...", "notes": "markdown", "steps": 3, "extends": null, "lint_dismissed": [],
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
     {"id": "box1", "kind": "rect", "fill": "#...", "stroke": null, ...},
     {"id": "w1", "kind": "html", "role": "widget", "box": [48, 110, 864, 370], "html": "...", "css": "...", "js": "...", "poster": "sha256:...", "controls": {...}}
   ]} ] }
```

- `kind` is `text | image | group | rect | path | line | arrow | html`. `box` is `[x, y, w, h]` in pt (page 960 x 540), `null` for
  a line/arrow (use `start`/`end`) and for a body line (flows inside its `parent` group). A full-slide `html` widget uses `"box": [0, 0, 960, 540]`.
- **Extras carry a look** (optional keys of an extra, copied to its element; `fill` and `stroke` may name a theme colour,
  `fill` may be a CSS gradient): `fill`, `stroke` + `width` (pt) + `dash` (`dashed | dotted`), `radius` (pt, or four:
  top-left, top-right, bottom-right, bottom-left), `rotate` (degrees, about the box's centre), `opacity` (0..1),
  `shadow` `[dx, dy, blur, colour]` (pt), `z` (layering order; `-1` under figures, positive integers set explicit stacking),
  `group` (string group id), `locked` (boolean). Figures also support `radius`, `shadow`, `opacity`, `rotate`, `z`, `group`, `locked`. A `text` extra with a
  `fill`, `stroke` or `d` is a shape with text: **one element** (selected, moved and resized as one), its text
  `inset` `[l, t, r, b]` pt inside the box (measured from the box's edge, the outline included). A `rect` is such a
  shape without text; a `path` has `d` (SVG path data) in a `view` `[w, h]` that the box scales (`preserveAspectRatio`
  none), `line`/`arrow` take `dash`, `opacity` and `shadow` too. A `text` extra may carry `lines`, one mapping per line of its text
  (`bullet`, `margin`, `indent` (negative: hanging), `before`, `after` (pt), and `size`, `weight`, `italic`, `color`,
  `family`, `leading`, `align` where the line differs from the text's `style`); a line that is missing has none of them.
  The text stays one string with `\n` between lines: what an editor reads back is the deck's own text. A text `style`
  may also carry `valign` (`middle | bottom`), `nowrap`, `tracking`, `underline`, and `strike`.
- A slide's `background` (resolved: `{color, image, fit}` or null) is a colour or CSS gradient, or `{color?, image,
  fit: cover|contain}` with an image file of the deck; render.js paints it on the slide, under everything.
- `theme.boxes` pins `title` and `number` to a box in pt (an imported deck's own title band and page number; the
  theme's bands and margin otherwise), `theme.font_faces` lists `{family, src, weight, style}` of typefaces the deck
  carries (`src` relative to the deck folder): the server writes them as `@font-face` into every page (§3); Inter and Space Grotesk
  need none (vendored in `web/fonts/`, declared in `stage.css`). `theme.floor` is the deck's smallest audience text size.
- `natural` is `[width_px, height_px, dpi_or_null]` of the image file (SVG: viewBox units, dpi 72), computed from disk or in-memory `#liv-assets` bytes. `asset_id` (`"sha256:<64-hex>"`) is attached when an image, slide `background.image`, widget `poster` (`poster_asset_id`), or `theme.font_faces` entry resides in `#liv-assets`. `version` (figures)
  changes whenever the file does (`<mtime_ns hex>-<size hex>`, null when missing); `render.js` asks for `?v=` it, so a
  redrawn figure is never shown from the browser's cache.
- `role` chooses the theme style; `style` is already resolved (size in pt, `font` a CSS family name, `color` CSS:
  `ink` unless a style sets one; for the takeaway, `colors.bar_ink`, which follows `ink` when `colors.bar` is `transparent`
  — the default — so takeaways render without a grey background unless styled). A takeaway `style` may also carry `fill`,
  `stroke`, `width`, `dash`, `radius`, `shadow`, and `bar` (`hug | full`), edited per slide via `set_style` or applied
  deck-wide via `set_theme` (`roles.takeaway`, `takeaway_bar`, `colors.bar`/`bar_ink`) + `set_style` on `*/takeaway`.
- `steps` is the slide's step count; an element shows at step `s` when `step <= s` and (`until` is null or `s < until`).
- Element ids per template: title `title subtitle hero byline`; figure/free `title <figure ids> label.<id> takeaway cite
  number <extra ids>`; agenda `title items.<agenda id> asides.<k> number`; text/appendix `title body body.<k> number`.
- `cache` (figures): what the figure cache records when the file sits in a cache folder (§8): `{id, dir, source,
  stale (true when the original changed since; null when unreachable), built, check, checklist, min_font, error}`;
  null for a figure that is not cached.
- **Weekly decks** (`kind: weekly`, theme `theme.WEEKLY`): templates `last-week this-week overview point summary`, each
  with `title subtitle body body.<k> <figure ids> label.<id> <extra ids>` and no page number. `title` comes from the
  slide's `section` (path `["sections", i, "title"]`, `deck_level: true`) unless the slide sets `title`; a point
  slide's `subtitle` is its point's `label` (`["sections", i, "points", j, "label"]`); Overview and Summary say so.
  `this-week` draws `items.<section>` (level 1) and `items.<section>.<point>` (level 2) from the sections, `overview`
  draws `points.<point>` (the point's `text`, else its label); either draws the slide's own `body` instead when it
  has one. Body lines carry `bullet: true`, `level` 1|2, `indent` and `margin` (pt); the body group carries `gap`.
  With figures (at any step) the bullets take the left column and the figures stack in the right one
  (`layout.weekly_*`). A weekly slide without bullets gets `{"id": "hint", "role": "hint", "hint": true, "text":
  the template's guidance or the slide's `hint`}`, which render.js shows in the editor only and the measurer and
  lint skip; `hint: false` turns it off (`remove_element` on `hint` writes that, as the editor's Delete does). An extra text with `style: annotation` (or `role: annotation`) has role `annotation`; `stroke` and
  `fill` of rects, lines and arrows may name a theme colour (`callout`).

## 2. Ops (`ops.py`; `POST /api/op` with one op, or a list applied atomically)

Every op is `{"op": NAME, ...}`; `at` is `"<slide id>/<element id>"`, `slide` a slide id. An element without an `id` of its own is
named by its place: `extra<k>`, `body.<k>`, `asides.<k>`, and `figure` for a slide's only figure or `figure<k>` among several
(`figure1` still names the first when it is left alone, as when one op list removes several figures, last first:
the editor's Delete with several elements selected). `expect` is the value the
caller saw (text, box or notes); a mismatch is refused with HTTP 409 `{"ok": false, "error": "..."}` and nothing is
written. The server answers `{"ok": true, "rev": n, "summary": "p4 switching: title -> '...'"}`.
A list is applied in order, all or none (one undo). An op in it with `"optional": true` that is refused (a stale
`expect` included) is left out instead and writes nothing; its part of the summary is `kept <at>: <why>`, and a list
in which every op was left out is refused. The editor's Delete with several elements selected sends its removals so,
last first: what cannot be removed from that slide stays.

| op | fields | effect in deck.yaml |
| --- | --- | --- |
| set_text | at, text, expect? | the text at the element's `path` (title, subtitle, byline, cite, takeaway.text or scalar, label, body line, aside, extra text, agenda item text); a newline is a line break and stays (a body line with one is still one bullet); on a text with `lines` each entry stays with its line: a line added (Enter) or split off takes a copy of the entry of the line it came from (between two kept lines, the one above), joined lines keep the first one's, the same count changes nothing |
| set_box | at, box, expect? | `boxes.<el>` (template elements, including `number` for per-slide placement) or the extra's `box` |
| reset_box | at | removes `boxes.<el>` |
| set_style | at, style, role? | merges into `styles.<el>` (template elements) or the extra's `style`; `at` may be `"<slide>/<el>"`, a list of addresses, `"<slide>/*"` (all non-computed text on one slide), or `"*/*"` (across all slides, optionally filtered by `role`); `null` values delete keys (`size`, `weight`, `italic`, `underline`, `strike`, `color`, `align`, `valign`, `family`, `font`, `leading`, `tracking`) |
| set_deco | at, deco, expect? | sets or clears (`null`) appearance/object properties on an extra (`fill`, `stroke`, `width`, `dash`, `radius`, `shadow`, `rotate`, `opacity`, `inset`, `crop`, `type` line↔arrow, `z`, `group`, `locked`; `html` widgets support `SHAPE_KEYS + OBJECT_KEYS + ("width",)` and `null` clears) or figure (`radius`, `shadow`, `opacity`, `rotate`, `crop`, `z`, `group`, `locked`) |
| set_html | at, html?, css?, js?, poster?, controls?, expect? | updates a `type: html` widget extra's `html`, scoped `css`, `js` (`mount(root, ctx)`), `poster`, and/or `controls`; `expect` is a string matching `html` or a mapping `{field: old_val}`; `null` clears optional keys (`html` becomes `""`) |
| set_background | slide, background, expect? | sets or clears (`null`) the slide's `background` (colour/gradient string or `{color?, image?, fit?}`) |
| reorder_element | at, to | moves a figure or extra in stacking order (`front`, `forward`, `backward`, `back`, or 0-based index) and updates `z` and `extras` order |
| set_step | at, step, until? | `step`/`until` on a figure, extra, body line, aside or takeaway (scalars become mappings) |
| set_notes | slide, text, expect? | `notes` |
| set_takeaway | slide, text, kind?, step?, expect? | creates or rewrites `takeaway` |
| set_cite | slide, text | `cite` (empty removes) |
| set_figure | at, src, label?, source? | the figure's `src` (and label/source when given) |
| set_recipe | at, recipe, expect? | the figure's `recipe` (a mapping, written on one line, or a free-text string kept as is; null or {} removes it); `expect` is the recipe the caller saw, null or {} for none |
| add_figure | slide, src, id?, label?, source? | appends to `figures` (converting `figure:` shorthand) |
| add_element | slide, element | appends to `extras` (`element` = `{id, type, text|src|html, box|from,to, style?, css?, js?, poster?, controls?, step?}`; `type: html` defaults `box` to `[48, 110, 864, 370]`; id made unique) |
| remove_element | at | removes an extra, a figure (and its label), a body line, an aside; hides `number` on this slide (`page_number: false`); clears takeaway/cite/subtitle/byline/hero/label; sets title to '' |
| set_template | slide, template | `template` |
| set_focus | slide, focus | `focus` |
| set_agenda | agenda | replaces the deck-level `agenda` list |
| set_meta | meta | merges into `meta` |
| set_theme | theme, expect? | deep-merges into `theme` (`page_numbers`, `page_number_format` supporting `{i}`/`{n}`/`{pct}`, `page_number_style` = `text` \| `progress` \| `dots` \| `html`, `page_number_color`/`track`/`radius`/`deco`/`html`/`css`/`on_title`, `boxes.number`, `colors`, `fonts`, `roles`, `floor`, …; `null` deletes a key) and refreshes the resolved theme (atomic undo/redo in both YAML and HTML storage) |
| set_hidden | slide, hidden | `hidden` |
| add_slide | after?, slide? | inserts a slide mapping after `after` (end when null); default `{template: figure, title: "Claim…", takeaway: "So what…"}`; id made unique |
| duplicate_slide | slide, id? | copy after the original |
| remove_slide | slide | removes it (refused for the last slide); on a weekly deck, a point whose last slide it was leaves its section too, and the points before and after it merge when they now stand together with the same label |
| move_slide | slide, to | reorders (`to` = target index); on a weekly deck a point slide takes its point to where it now is: into the section of the slides around it (the slide before it, unless that is a summary; else the slide after it, unless that is an overview; between two sections nothing changes) and after the point whose slides come before it there; when the point moves, its other slides gather around this one in their order, and the summary adds `; point <p> -> section <s>, after <q> \| first` |
| insert_section_slide | after?, focus | adds `{template: agenda, focus}` |
| demote_to_notes | at, expect? | appends the text to `notes` (as "- text"), then `remove_element` |
| promote_to_takeaway | at, expect? | sets `takeaway` to the text, then `remove_element` |
| spill_to_appendix | slide, at? | creates an appendix slide (after the last slide) with the element's text or the notes as body lines, removing the element |
| split_steps | at | gives body lines / asides steps 1..n (at = slide/body or slide/asides) |
| add_line | slide, text, step?, level?, after? | inserts a body line (a bullet) after index `after` (end when absent); the summary names `body.<k>` |
| set_body | slide, lines, expect? | a slide's own bullets at once (the editor's text-box edit): `lines` = `[{text, level?, step?, until?, from?}]`, `from` the index of the line it was (it keeps that line's other keys; keys not sent stay), lines without text go and so does `body` when none is left; `expect` = the texts seen; refused on This week / Overview drawn from the sections |
| set_sections | sections, expect? | replaces the deck-level `sections` (weekly): `[{id, title, example?, points: [{id, label, text?}]}]`; point ids unique in the deck |
| add_section | title, id?, after?, slides? | appends a section (after section `after`) and, unless `slides: false`, its overview and summary slides after the slides of the sections before it |
| remove_section | section, slides? | removes the section and (unless `slides: false`) every slide with that `section` |
| add_point | section, label, text?, id?, after?, slide? | adds a point to a section and a point slide (`slide`: more keys for it; `false`: none) after the slides of the point `after` (or of the nearest point before it that has slides), else the section's last point slide, its overview, or before its summary |
| set_level | at, level, expect? | weekly decks, Tab / Shift-Tab in the editor: a body line to `level` 2 (a sub-bullet) or 1; on This week (`items.*`) a point to level 1 becomes a section after its own (the points below it go with it) and a section to level 2 becomes the last point of the section before it (its points follow); their empty point, overview and summary slides go and come with them, slides with content (or a point's Overview sentence) refuse; the summary ends `=> <new element id>` |
| move_point | point, section?, after? | weekly decks, Option-Up / Option-Down or a drag on This week and Overview: the point into `section` (default its own) after its point `after` (none: first); its slides move with it, in their order, to where add_point would put them, and take the section; the summary ends `=> items.<section>.<point>` |
| move_section | section, after? | weekly decks: the section after section `after` (none: first); its slides move as a block after the slides of the sections now before it (else before those after it, else after This week); the summary ends `=> items.<section>` |
| dismiss_lint | slide, rule, el?, step?, level?, value?, src?, built?, count?, measured? | records or updates a dismissal entry in the slide's `lint_dismissed` list with the current rule baseline so routine edits stay dismissed while severity escalation, figure replacement, or worsening values re-surface |
| restore_lint | slide, rule, el?, step? | removes the matching dismissal entry from the slide's `lint_dismissed` list (and removes the key when empty) |

On a weekly slide `set_text` on a derived text (`title`, `items.*`, `points.*`) writes the deck's `sections`
(model.weekly_text_path), so every slide showing it changes; a This week point renamed to the label of the point before
or after it merges with it (the later into the earlier; its slides follow, its Overview sentence is appended). A point
slide's `subtitle` changes that slide only: empty (or `remove_element`) sets `subtitle: ""` on the slide (it stays in
its point); other text drops that key and the slide joins the point beside it in the slide order when that has the
same label (a point left without slides merges into it), else becomes a new point before or after its old point's
other slides (in the middle, the slides after it become a further point with the old label); a point's only slide
renames the point. `remove_element` refuses the other derived texts, except on
This week: an `items.<section>.<point>` goes with its slides when they hold nothing (no body, figures, extras, notes), and an
`items.<section>` without points likewise. The editor's + bullet on This week (and on an Overview drawn from its points) is
`add_point` after the selected line, with label `…`.
`set_takeaway` and `promote_to_takeaway` refuse weekly slides (no takeaway bar). `add_slide` without a slide in a
weekly deck adds `{template: point}`; `add_figure` keeps a weekly template.

Undo/redo (`POST /api/undo`, `/api/redo`) restore the previous file text; they refuse if the file changed since.

Every write (`Deck.save()`, used by the server, `op`, `callout`, `fig`, `fmt`) dispatches by `Deck.storage` (`"yaml"` or `"html"`): in folder mode it writes `deck.yaml`; in HTML mode it bundles via `htmldoc.save_html()`, verifies round-trip `#liv-doc` and `#liv-assets`, checks the on-disk SHA-256 against `disk_sha256`, and writes atomically. Both refuse with `DeckChanged` when the file changed since it was read; the check and the write hold the deck lock (`model.deck_lock`: threads, and an `flock` on `<deck>/.liv/lock` for folders or `<cache_dir>/locks/<sha256>.lock` for `.html` files so no `.liv/` folder is ever created beside standalone `.html` decks). `ops.commit(deck, ops)` reads the file again and applies the ops to it (up to 20 tries), so parallel writers keep each other's edits and only `expect` refuses. Temporary files are per writer.

## 3. Server (`server.py`)

- `GET /` editor, `GET /present` projector (loads `/web/remote/remote.js` and `SlideRemote.init`), `GET /print?steps=all|final&appendix=1|0&slides=a,b` print view,
  `GET /snapshot` all pages at scale 1 with `<pre id="layout">` holding the measured model, `GET /handout`.
- `GET /api/deck` → `{"rev": n, "deck": <resolved>, "lint": [...], "lint_dismissed": [...], "findings": [...], "error": null|"...", "state": {...},
  "state_open": bool, "dirty": bool, "git": {"branch": "...", "head": "...", "changed": bool} | null, "messages": [...],
  "storage": "html"|"yaml", "file": str, "filename": str, "external_conflict": bool, "recovery": {"at": str, "ops": int} | null,
  "untrusted": bool, "remote_configured": bool, "sidecar": str | null}`.
  On a YAML/HTML error `deck` is the last good deck and `error` the message. `state` is the selection
  record (below) and `state_open` whether the editor page that made it is open.
- `GET /events` server-sent events: `event: deck` with the same payload as `/api/deck` whenever `rev` moves;
  `event: state` with `{"state": {...}, "open": bool}` when the selection record changes or the page that made it
  opens or closes; `event: ping` after 15 s without either. An editor page connects as `/events?tab=<its id>`, which
  is how the server knows that page is open (a closed one is noticed within about 2 s); the projector names no tab.
- Before each op on a folder deck, the server reads `deck.yaml` and reloads when it is not the deck in memory (`Session.catch_up`). On an HTML deck (`storage == "html"`), edits stay in memory + crash-recovery journal until explicit `⌘S` (`POST /api/save`) or `⇧⌘S` (`POST /api/save-as`); see §10.
- `POST /api/op` (and `/api/ops`), `/api/undo`, `/api/redo`, `/api/layout {measured}` (→ `state_dir/layout.json`),
  `/api/clipboard/copy {id, kind: "slides"|"elements", ...}`, `/api/clipboard/paste {clip_id?, after?}`, `/api/clipboard/import-assets {clip_id}` (user-local staging under `cache_dir()/clipboard/` so `⌘C`/`⌘X`/`⌘V` copies slides or elements across separately opened decks on different ports, importing referenced assets into `figures/` or `#liv-assets` and applying pasted slides as one undo step),
  `/api/page-close {tab?, ops?}` (sent with `keepalive: true` on `pagehide`: flushes pending inline text/notes ops, saves dirty HTML decks to disk when the last editor tab closes, and arms server shutdown),
  `/api/save {message? | force?}`, `/api/save-as {path, public?, no_remote?, strip_notes?, compact?}`,
  `/api/recover {action: "apply"|"discard"}`, `/api/new {path, title?, discard?}`, `/api/open {path, discard?}`,
  `/api/dialog/open`, `/api/dialog/save`, `/api/export {final?, handout?, out?}`, `/api/export-html {out?, public?, no_remote?, strip_notes?, compact?, system_fonts?}`,
  `GET /api/exported-pdf` (`?download=1`), `GET /api/exported-html` (`?synced=1&download=1`), `POST /api/trust`, `GET /api/remote-info`, `POST /api/fig-refresh`.
- **The selection record** (`.liv/state.json`, `Session.set_state`): `{"slide": id, "step": n, "selection":
  element id | null, "selections": [element ids] | null, "tab": the editor page that made it, "at": ISO time, "n":
  serial, "rev": n}`: what the user has selected in the editor, which is what "this" means in a request (`liv
  sel`, §6; the editor's chip "Claude sees: p6 · auc" shows it in every open page, marked when it is another window's).
  Several elements selected at once (a drag across the stage, Shift-click) are `selections`, two or more ids in slide
  order, with `selection` null (the chip: "p6 · 3 elements"); one element is `selection` with `selections` null; a
  record written before `selections` existed has no such key and reads as null. Only the page the user is using writes it:
  `POST /api/state {slide, step, selection, selections?, tab, ago?, adopt?}` → `{state, open, kept?}` (a `selections`
  list of fewer than two is null; with two or more, `selection` is written null).
  - `ago` (ms before the post): the user's pointer or key action in page `tab` that selected this (a click on an
    element, Esc, another slide or step), or their first action in a page that did not hold the record. It becomes the
    record, timed at that action, unless another page holds a newer one.
  - `adopt: true`: the page that made the record is closed, and this page shows the same selection (a reload: `at` is
    kept) or the record names a slide or element the deck no longer has. Refused while the page that made it is open.
  - neither: the page that holds the record corrects it without a user action (the selected element or the slide was
    removed, an op selected the element it made); `at` is then the time of the correction.
  A post that is none of these (a re-render after a deck change, a page in the background, a late post) answers
  `kept: true` and changes nothing. A page that opens shows the record's slide, step and selection (when the element
  is still there). `GET /api/state` → `{state, open, pages, rev, dir}`: `open` is whether the page that made the
  record is open now, `pages` how many editor pages are.
- `GET /files/<rel>` files under the deck folder (or sidecar folder) OR in-memory `#liv-assets` entries (resolving both `sha256:...` and `asset_index[rel]`, with `ETag` = `"<sha256>"`); `GET /web/<rel>` the web folder; fonts at `/web/fonts/` (`.woff2` + `.ttf`).
  Every page (`/`, `/present`, `/print`, `/snapshot`, `/handout`) carries one `<style>` with an `@font-face` per entry of the
  deck's `theme.font_faces` (a typeface imported from a .pptx), pointing at `/files/<src>`.
- `GET /favicon.ico` → 204 with no body: there is no icon, and a browser's request for it (headless Chrome in
  `lint --measure`, `export` and `shot` too) is not a 404 line on stderr. Another path under that name is 404.
- `GET /api/health` → `{ok, web_ok, version, rev, dir, file, storage, dirty, pid}` (the CLI finds a running editor for a deck through it; `ok` is `false` when `web/index.html` disappeared on disk after an upgrade, and `server.health` probes `HEAD /web/index.html` for older servers that omit `web_ok`); `GET /api/files` lists
  image files under the deck folder; `POST /api/upload {name, data: base64}` saves a dropped image under `figures/`
  in folder/sidecar mode (409 when that lands in a `protect`ed folder, §8; so does `/api/export` with such a target), or stores SHA-256 bytes in `#liv-assets` + `recovery_dir/assets/` in standalone HTML mode (never creating `figures/` beside `talk.html`).
- Figures (§8): `GET /api/figure?slide=&figure=` → `{slide, page, figure, src, file, history, kept_in, provider}`
  (`provider` is the provider's `info`, `provider_error` instead when it fails); `POST /api/figure/set {slide, figure?,
  set: {...}}` redraws through `figs.redraw` without the control draw or the diff sheet and returns `{report}`;
  `POST /api/figure/undo {slide, figure?}`; `GET /api/figure/before?slide=&figure=` the file the last redraw replaced
  (404 when there is none). One redraw at a time (409 while one runs); each pushes the deck with a message.
- A group with `anchor` (the agenda asides) is placed by `render.js settle()`: after fonts and images load, the block
  is padded so that it centres on the anchor and stays inside its box.
- The watcher watches each figure's folder; for a figure cache folder (§8) only its image, `figure.yaml` and
  `settings.json`, never its `data/`.
- The server listens on 127.0.0.1. A request is local (`Host` a loopback name, no `Tailscale-User-Login` header) or
  comes through `tailscale serve` (`tailscale serve --bg --https=8781 http://127.0.0.1:8781`): `Host` this node's
  MagicDNS name and `Tailscale-User-Login` its owner, both read from `tailscale status --json` (`httpbase.Tailnet`).
  Anything else gets 403. POSTs carry the header `X-Liv: 1`.
- What the server prints (stderr): `GET /path: 404` for each answer of 400 or more, and the traceback of an
  exception in a request (a route's error also answers 500). A browser that drops a connection (a `ConnectionError`:
  reset, broken pipe, aborted; before its request, while it is answered, or as an event stream starts) prints
  nothing, neither a traceback nor a `: 500` line for an answer nobody gets (`httpbase.Server`, `_send`).
- Ports: `serve` binds 127.0.0.1:8781 (`httpbase.DEFAULT_PORT`, the port published on the tailnet) or the port asked
  for (`server.bind_editor`). When an editor of the same deck answers there (`GET /api/health` → `{ok, rev, dir}`),
  it prints that URL and starts none; when the port is busy otherwise it binds the next free one of the next 19 and
  prints first `port P is busy (the editor of DIR runs there | another program listens there); serving this deck on Q
  instead` (for 8781 adding that the tailnet address still reaches the other one), and `this deck is also served at
  URL` when an editor of the same deck answers on another port. `server.find_running` (the CLI using
  a running editor instead of a background one) asks `/api/health` on `editor_ports(deck)`: the ports the deck's
  `.claude/launch.json` names, 8781..8800, then 8765..8780 (the earlier defaults).
- Access log: an editor `serve` bound on 8781 (`server.log_access`) appends one JSON line per request to
  `~/Library/Logs/tailnet-access/liv/` (`accesslog.py`, a verbatim copy of apps-dashboard's): the route class
  from `server.ROUTES`, never the path, query or body, with the Tailscale login and device address; only when that
  folder exists (apps-dashboard makes it). An editor on another port and `Background` log nothing.

## 4. Measured layout (`.liv/layout.json`, posted by the browser after each render and by `/snapshot`)

```json
{"rev": n, "ua": "...", "scale": 1, "slides": {"switching": {"steps": 3, "elements": {
   "title": {"box": [48, 20, 864, 88], "content_h": 84.2, "lines": 2, "overflow": false, "font_pt": 36},
   "monkey": {"box": [...], "drawn": [x, y, w, h]} }}}}
```
`content_h` is the text's own height in pt (its line boxes, plus the `inset` of a shape with text; a glyph box that sticks
out below a tight line height does not count), `lines` = round(content_h / (size x leading)), `overflow` = content taller
than the box; `drawn` is the image rectangle after `object-fit: contain`.

## 5. Lint (`lint.py`)

`lint(resolved_deck, measured=None, *, include_dismissed=False) -> list[dict]`, each `{"slide": id, "el": id|null, "rule": name, "level":
"error"|"warning"|"info", "value": any, "message": str, "fix": {"op": ..., ...}|null}` (plus `"step": int` when a
finding scopes to one view of a multi-step slide, such as `words`). `lint.partition(resolved_deck, measured=None)`
returns `(active, dismissed)`: findings matching a slide's `lint_dismissed` entry (same `rule`, `el`, `step`, not
escalated in severity, same figure `src`/`built`, and not worsened beyond the rule's tolerance) move to `dismissed` and
are excluded from `lint()` and `exit_code()`. Raster figures without DPI metadata (neither in the image nor `recipe.dpi`)
stay silent on `figure_text` even when `recipe.min_font` is present, since physical width is unknown. Rules and thresholds:
docs/DESIGN.md. Measured rules (`overflow`, `title_lines`) need `measured`; the rest work from the resolved deck. `words`
counts visible audience text per view (build step `1..steps`, respecting `step` and `until`) and flags only views that
exceed the budget. `min_pt` compares audience
text with the deck's `theme.floor` (18 unless the theme sets it; `appendix_floor` 14 and `annotation_floor`, neither above
`floor`; `floor_exempt` roles aside), the value the editor's stepper (`floorFor`) stops at. `title_lines` is a warning at
three measured lines and above `title_words_warn` words.
A weekly deck (`kind: weekly`) runs `lint.WEEKLY_RULES` instead: overflow, min_pt (annotations: `annotation_floor`),
title_lines, figure_text (a figure redrawn for its slot prints at its `cache.min_font`), too_many (2 figures),
missing_source (a cached figure has one), stale_figure (the cached original changed), bullet_words, one_new_thing,
first_build_text, figure_fit (a figure drawn for its slot whose box changed since: `lint.fit_scale`, its physical size
from pixels over dpi, off by more than 8%), figure_checklist (`false` entries; `"n/a"` passes), plus widget rules.
Both talks and weekly decks run `widget_bounds` (warning if a `type: html` widget box extends outside `[0, 0, 960, 540]`),
`widget_empty` (warning if a `type: html` widget has empty `html`, empty `js`, and no `poster`), and `widget_syntax`
(error if `js` fails syntax sanity or `measured[el.id].widget_error` was reported). The `words` rule skips `kind == "html"`
so widget HTML does not inflate prose word counts.

## 6. CLI (`cli.py`, entry point `liv`)

`serve [TARGET] [--port 8781] [--no-open] [--present] [--keep-alive]`, `open [TARGET] [--port 8781] [--no-open] [--present] [--keep-alive]`,
`export [TARGET] -o OUT.pdf [--final] [--no-appendix] [--handout]`,
`export [TARGET] --html [-o OUT.html] [--public] [--no-remote] [--strip-notes] [--compact] [--system-fonts]`,
`shot [TARGET] SLIDE -o OUT.png [--step N] [--scale 2]`, `show [TARGET] SLIDE [--json] [--no-provider]`, `outline [TARGET] [--json]`,
`lint [TARGET] [--json] [--measure] [--slide SLIDE] [--all]` (exit 1 on errors), `check [TARGET] [--json]`, `fmt [TARGET] [--check]`,
`op [TARGET] JSON|-` (one op or a JSON list; `-` = JSON lines on stdin; `--dry-run` prints the diff),
`fig [TARGET] SLIDE [--figure NAME] [--set K=V ...] [--unset K ...] [--reset] [--dry] [--no-control] [--edit [FILE]] [--undo [--force]] [--json]`,
`new TARGET [--from FIGURES_DIR] [--title T] [--port P]` (when `TARGET` ends in `.html`/`.htm`, creates a starter `<html data-liv="2">` file directly with zero `.liv/` folder; otherwise creates a folder deck and writes `ld` and `.claude/launch.json`), `new DIR --weekly [--date D] [--previous DIR|none] [--title T] [--port P]` (P: the port in `.claude/launch.json`, default 8781),
`add [TARGET] PATH... [--id ID] [--no-leads] [--json]`, `cache list|check|show [TARGET] [FIGURE] [--figure NAME] [--json]`
(`check` exits 1 unless the cache redraws its original exactly), `py [TARGET] FIGURE (-c CODE [--save NAME] | --script
FILE) [--arg A ...]` (exits with the code's status), `callout [TARGET] SLIDE [--figure NAME] (--frac | --px) X0 Y0 X1 Y1
[--text T] [--step N] [--pad PT] [--id ID]`, `import FILE -o DIR_OR_HTML [--figures DIR]`, `install-app [--out DIR] [--python PY] [--name Liv] [--no-compile]`, `guide [DIR] [--print NAME]` (writes this liv's
`CLAUDE.md`, `.claude/orchestrator.md` and `.claude/agents/*.md` into the deck; a file it replaces is kept under
`.liv/guide-<time>/`; `new` writes them too, `import` only the missing ones; it also writes `ld`, the wrapper
that runs this liv from inside the deck, into a deck that has none, and leaves one that is there; `--print NAME`
writes nothing and needs no deck: it prints a guide, so that a session can read one before any deck folder exists:
`making` (`web/CLAUDE_MAKING.md`: a deck folder made from an analysis repository, or from a .pptx and the files that
came with it), `cache-brief` (how one figure's cache is built: the section "The brief for a cache subagent" of the
weekly guide, its one source, which holds for a deck of any kind), `ops` and `figures` (§2 and §8 of this file,
read from `docs/` beside the source: every op with its fields, the figure folder and its card), `deck`, `weekly`,
`orchestrator`), `save [DIR] [-m MSG]`, `verify [DIR]`,
`build [DIR] [--pull] [--keep-edits | --discard-edits] [--python PY] [-o OUT.pdf] [--html OUT.html] [--compact] [--public] [--no-remote] [--strip-notes] [--system-fonts] [--no-export] [--no-measure] [--json]`, `build [DIR] --init`, `fill DIR HANDOFF [--python PY]`, `allow TARGET [FIGURE ...] [--all]` (approves widget scripts on a `.html` deck or handed-over figure code in a folder deck).
`TARGET` (`DIR` or `FILE.html`) defaults to `.`; every command works without a running server, and when an editor server
is running for `TARGET` (`server.find_running(target)`), `op`, `callout`, `fig`, `show`, `sel`, `lint`, `export`, `shot`,
and `outline` route through the running server so agent commands and unsaved editor state never collide (§10). Give `TARGET` and `SLIDE` before the
options (`fig . 8 --set k=v`): `--set` takes every word after it.

**References.** `SLIDE` (show, shot, `lint --slide`, fig, callout) and `FIGURE` (cache, py) go through one lookup,
`figs.resolve(resolved, key, figure=None, *, want="slide" | "figure" | "cache", deck_dir=None) -> Ref(slide, el,
folder)`. A reference is one of:

- a page number (`8` or `p8`; hidden slides have none) or a slide id;
- `slide/element`, the `at` of an op. Before the slash: a slide id, or a page number when no slide has that id. After
  it: an element id, or, when the slide has no such element, another name of one of its figures (`4/learning-curve`).
  An address names only that element;
- a figure's name: its id on the slide, its cache id or cache folder (`figures/<id>`, §8), its `src`, file name or stem;
- a path inside a cache folder (absolute, or from the deck folder); for cache and py also the id of a cache that no
  slide shows.

Names are compared exactly, never by similarity. Every match counts and none wins over another: a slide id does not
win over a page number or over a cache of the same name. show, shot and lint take the one slide the reference names
or leads to; fig and callout the one figure (a slide named by id or page stands for its figures, unless the reference
also names one of them); cache and py the one cache folder (a cache shown on two slides is one cache and two figures).
`--figure NAME` picks one figure of the slide the reference leads to: by its id on the slide, else by another of its
names. A reference that names none or several is refused (exit 1); for several, with one line per candidate that
starts with a reference naming only it: `slide/element` for a figure, `pN` for a slide (its id when it has no page),
`figures/<id>` for a cache folder. `figs.find_slide` and `figs.pick_figure` are for a caller that holds a slide id
and an element id (the server's `/api/figure*`, a redraw the CLI has resolved): there the slide id is the slide.

**`import FILE -o DIR_OR_HTML [--map] [--stage SELECTOR] [--key KEY]`** (`importer.import_file`) goes by the file's suffix (and supports `-o talk.html` to bundle directly to `<html data-liv="2">` in a temp staging folder and auto-trust it, §13). `.pptx` (also `.pptm`, `.ppsx`) is read
by `pptx.py` and, by default, written by `pptx_faithful.py` (DESIGN 25: every slide as it is); `--map` maps slides onto the
templates instead (DESIGN 24, the bullets under "Templates" below), and a `.py` that assigns `SLIDES` at its top level is a v0 slides.py (parsed first, then run;
`--figures` is its figures folder), and `.html` or `.htm` is an HTML deck (the bullet "HTML import" below; `--stage` and
`--key` are for it alone). Anything else is refused (exit 1) with what to do instead: a `.pdf`, a `.key` or a
`.ppt` names the export to make first, and a file that is neither a zip with `ppt/presentation.xml` nor such a `.py` is
refused before anything in it runs. Nothing in a .pptx is ever executed (an HTML deck is a program and is run, but only in
the sandbox described below), no relationship with `TargetMode="External"`
and no `r:link` picture is followed, and a part that declares a DTD or entities is refused (expat sees the
declaration, in any encoding, before anything is expanded). A damaged or encrypted member is refused too. An import
makes a new deck and never replaces one: a `DIR` that holds a deck.yaml already is refused (exit 1, `<DIR> holds a deck
already; import into a new folder`) for a .pptx and for a slides.py alike, before the slides.py runs and before any
figure is copied, so a deck edited since an earlier import, and the figures redrawn in it, stay as they are. A failed
.pptx import takes back what it wrote. A slides.py import whose deck has error findings (a figure file it could not
find) fails too but leaves that deck.yaml for inspection; importing again then needs it removed, or a new folder.
- **What it writes:** `deck.yaml` (`meta: {title, imported_from, imported}`; `agenda` from the sections, each slide
  `section` and `hidden`), the figure cache folders and plain files under `figures/`, and the guides as `new` does.
  The faithful import also writes `theme.yaml` (`theme: theme.yaml`) and the typefaces the file embeds under `fonts/`.
- **Faithful import (the default):** every slide is `free`. Elements come in the file's z-order as extras at their boxes
  (pt on the page scaled by `min(960 / w, 540 / h)` and centred): the slide's title placeholder as `title` (its box and
  look pinned in `boxes.title` and `styles.title` only where they differ from the theme's); every other text as a `text`
  extra with `style` (size of the largest paragraph, weight, italic, align, `leading`, typeface `family`, `color`, `tracking`,
  `valign`, `nowrap`) and `lines` (bullets, margins, hanging indents, paragraph spacing, per-line differences);
  a shape that has text as that one text extra with `fill`, `stroke`, `width`, `dash`, `radius`, `shadow`, `rotate`, `inset`;
  a shape without text as a `rect` (rectangles, rounded and ellipse-circle corners), a `path` (custom geometry; ellipses,
  triangles, diamonds, parallelograms, trapezoids, hexagons, pentagon arrows, chevrons, block arrows, plus, five-point
  stars; other presets are drawn as rectangles and the report names them) or a `line`/`arrow` (an arrow head at either
  end; elbow and curved connectors are straight); pictures as figures in the figure cache (not thin, small, repeated,
  decorative, rotated or drawn by the layout) or image extras (`rotate`, `radius`, `shadow`); table cells as text
  extras (a cell's fill and outline too; a table style by id is not applied). Shapes under a picture that comes
  later in the file carry `z: -1`. What the layout and the master draw (their shapes that are not placeholders) is
  copied to every slide that shows them, first and with `z: -1`.
  Text properties come from the run, the paragraph, the shape's list style, the layout's and the master's
  placeholder, the master's `txStyles` and the presentation's default text style, in that order; the colour map of the
  master (`p:clrMap`) and the layout's or slide's override map `bg1`/`tx1`/`bg2`/`tx2`. Colours may be scheme colours with
  `lumMod`, `lumOff`, `satMod`, `tint`, `shade` and `alpha`; fills may be solid, gradient (linear and radial) or
  pattern (its foreground); a shape without a fill or outline of its own takes the one its `p:style` names
  (`fillRef`, `lnRef`, `effectRef`, `fontRef`). A paragraph without line spacing gets its typeface's single line height.
  `a:ln` dashes, arrow heads and widths, outer shadows and rotation come in. A slide's `background` is the slide's own,
  else the layout's, else the master's; a solid background common to most slides is the theme's `paper`.
  Typefaces: one the file embeds (an EOT in `ppt/fonts`, uncompressed) is written under `fonts/` and listed in
  `theme.font_faces`, except Inter and Space Grotesk, which are vendored in full like Liberation Serif and Sans and Carlito; any other typeface is drawn in a vendored one
  (Calibri as Carlito, Arial and Helvetica as Liberation Sans, Times as Liberation Serif, a name that looks like a
  serif as Liberation Serif, the rest as Liberation Sans) and the report names it. `theme.yaml`: `fonts` (heading as
  `serif`, body as `sans`), `colors` (`ink` = the text colour `tx1`, `paper`, and the palette `dk2 lt2 accent1..6`, which
  elements use by name), `roles.title`, `boxes.title`, `margin`, `roles.number`, `boxes.number`, `page_numbers` (true
  when slides carry a slide number), `floor` (the smallest text size written, when under 18). `normAutofit` is ignored; text is
  never shrunk.
  Report: `{faithful: true, fonts: [embedded families], substituted: {typeface: stand-in}, preset_as_rect: [...], counts,
  dropped, figures, messages}`; charts, SmartArt, embedded objects, ink, animations and a run's own style inside a line
  (mixed bold, colour or size: counted in `counts.mixed`) are not imported.
- **Templates (`--map`):** `title` (the first slide with a title, no table, no other text of more than two paragraphs and no
  picture but at most one small one, which stays an image extra at its box; or a `ctrTitle` with a `subTitle` and at
  most one picture, a picture that is not small as `hero`; a title of three or more lines gets `boxes.title` taller
  and `boxes.subtitle` under it). `figure` (a title, one to three
  pictures that share at least half their height and do not overlap, at most one other text of at most two
  paragraphs as the `takeaway`). `text` (a title and one other text: one body line per paragraph, `{text, level: n +
  1}` for `lvl` n > 0). `free` for the rest: figures with `boxes`, texts as text extras with `style: {size, weight?,
  italic?, align?, leading?}`, a table as one text extra per cell (`table<k>-r<i>c<j>`), and a picture that is under
  12 pt across (a rule, a connector), under 100 pt on both sides (an icon), marked decorative, or an image the slide
  shows more than once (the same bytes under any part name) as an image extra (a plain file `figures/<name>`). A title
  of 40 pt or more whose box runs below the title band (a statement) keeps its box and type as `boxes.title` and
  `styles.title: {size, leading?, weight, align}`.
- **Every slide:** a one-paragraph text starting `Source:` (also `Sources:`, `Credit:`, `Image credit:`) becomes `cite`.
  The layout's slide number, date and footer placeholders, and a text that is only the slide's number near the
  bottom, are dropped.
- **Geometry and text:** boxes and sizes are in pt on the 960 x 540 page, scaled by `min(960 / w, 540 / h)` and
  centred. A text's box starts inside its shape's left, top and right insets and keeps the shape's height (liv
  sets lines a little taller than PowerPoint and Google Slides). A size comes from the largest run, else the
  placeholder chain (slide, layout, master, `txStyles`, `defaultTextStyle`); a text of mixed sizes takes the largest.
  `normAutofit` is ignored. A paragraph's `a:lnSpc` becomes `leading` in the text's style (the largest paragraph's):
  `spcPts` divided by the paragraph's size, `spcPct` as a percentage of 1.2 sizes, kept between 1 and 3.
- **Pictures:** one cache folder per media part (§8), whatever the number of slides that show it. The cache id is the
  part's file stem (`image3`), and the figure's id on each slide is that id. `srcRect` becomes `crop`. TIFF and BMP
  become PNG; EMF, WMF and damaged images are not imported, and the report names them.
- **Report:** `import_file` returns `{path, kind: "pptx" | "html" | "slides.py", slides, hidden, sections, page, scale, counts:
  {<template>: n, figures, tables, decorations, statements, levels, notes, mixed_sizes}, dropped: {what: n}, figures: [cache
  records], messages: [[slide id, text]], generator}`, which the CLI prints.
- **HTML import (DESIGN 31):** an HTML deck draws its slides by script, so it is run to be read, and only in
  `htmlrender.Sandbox`: headless Chrome on a fresh profile, driven over a pipe (`--remote-debugging-pipe`, no port), the
  page served from the made-up origin `https://deck.liv.invalid/` by the browser's own request interception (the
  file's bytes never go through a socket), with a Content-Security-Policy that allows `data:` and `blob:` only (a fetch, a
  WebSocket, an EventSource, a beacon, a picture, a script, a stylesheet, a font or a frame to any address is refused
  before it is sent), every request that still reaches the network layer failed, a proxy that is not there for all the
  rest (loopback included), no name resolution, no new window, no download, no permission, no WebRTC, `alert` and
  `confirm` answered no. The page's clock is the importer's: `performance.now`, `Date`, timers, intervals, idle callbacks
  and animation frames run on one clock that only the importer moves, `Math.random` is seeded, CSS animations and
  transitions are off, so the same file gives the same deck every time (the run's time apart, which `figure.yaml`
  `added:` records). An address the page reached for is kept as scheme and host only; the report counts them
  (`html.refused`). The file is read as bytes (at most 256 MB) and no path to it is given to the page.
  `html_read.read` finds the **stage** (`--stage SELECTOR`, else the largest visible box with a slide's proportions
  16:9, 16:10, 4:3, 3:2 or 1:1, not the window-sized shell of the page when a smaller box is shaped like a slide), reads it
  (`web/import/extract.js`), then presses `--key` (default `ArrowRight`; also `ArrowLeft`, `PageDown`, `PageUp`, `Space`,
  `Enter`, `Home`) until three presses in a row show no new slide or step (a live change counts as none; at most 3000 presses). After every press it says what the press
  was: **slide** (the address, `location.pathname + search + hash`, changed and the stage shows something else, or fewer
  than half of its texts, pictures and elements are still where and what they were), **step** (the same things and more, or
  the same things and fewer), **live** (a text that is still there says something else: a demo that started, a counter),
  or **none**. A slide keeps at most 60 steps.
  What is written: every slide `free`, as the faithful .pptx import writes it (DESIGN 25) with the same extras: one `text`
  extra per run of inline content with its box and `style` (the browser wraps it again: a text whose lines were all its own
  and fill its box gets `nowrap`, and a balanced multi-line one a box as wide as its widest line), a box with a fill,
  an outline, corners or a shadow as `rect` or as that text's own `fill`/`stroke`/`radius`/`shadow` (gradients, several
  layers, pseudo-elements and CSS triangle arrow heads included), inline SVG as an image extra (`figures/<name>.svg`, with
  the computed look written into it), a picture as a figure in the figure cache (code part empty) unless it is thin, small
  or repeated on the slide (then an image extra); a canvas, a video and form controls as a picture of the element alone on
  a transparent page at 2 pixels per CSS pixel. The first heading is `title`; the slide number the theme's page number; a
  box that covers the page and sits under everything the slide's `background`. Each step is an element's `step` and
  `until`; a press that changed an element is two entries. `theme.yaml` holds `colors.ink` (the colour that sets most
  characters), `paper`, `roles.title`, `boxes.title`, `roles.number`, `boxes.number`, `margin`, `page_numbers` and `floor`
  (the smallest text size when under 18). Typefaces are the vendored ones: a sans stack as Liberation Sans, a serif as
  Liberation Serif, a monospace stack as Liberation Mono (a style's `family` is `sans`, `serif` or `mono`, which `theme.fonts` maps
  to the vendored faces; `substituted` names each stand-in).
  **What a live part becomes:** the slide as it opens (a press that changed text in place is not a step), with a speaker
  note naming the press and what the slide said after it, and a message; a canvas or control as its picture, counted in
  `dropped` and named in the note. Not kept (counted in `dropped` or `counts.mixed`): a run's own weight, colour or size
  inside a line (set in the largest part's), rounded corners or a shadow on a picture drawn as a figure, a translucent
  picture (drawn opaque), generated text (`content: counter()`), a background image, an SVG that uses other parts of the
  page, behaviour of any kind. Report: the .pptx report's shape with `kind: "html"`, `generator: "an HTML deck (stage
  div#frame)"`, `faithful: true`, `substituted`, `counts: {free, steps, texts, shapes, art, images, mixed, notes}` and
  `html: {presses, dead_presses, refused: [origins], page_messages: [errors the page logged], stage}`, which the CLI
  prints. Refused (exit 1, nothing written, a folder it made removed): no stage (`name the box ... with --stage SELECTOR`),
  a page that navigates away from itself, no Chrome, a deck that is still advancing after 3000 presses, a folder that holds
  a deck already. Needs macOS or Linux (Chrome over a pipe).

**`build [DIR]`** (`build.py`) makes again, with no agent, what a deck folder derives from its sources. The sources
are `deck.py` (when the deck has one), `theme.yaml` and each figure folder's `draw.py`, `code/`, `settings.json`,
`figure.yaml` and `data/` (§8); derived are `deck.yaml` (only in a deck with a `deck.py`), each `figures/<id>/figure.<ext>`
and the PDF. A deck without a `deck.py` (a weekly deck, an imported one, any deck made before) keeps `deck.yaml` as its
source: the build never writes it there.
- **`deck.py`** is the deck's own script and prints the deck. liv never imports it: it runs `PYTHON deck.py` in the
  deck folder (`LIV_DECK` set, `MPLBACKEND=Agg`, at most 600 s) and reads the **last non-empty line of stdout: one
  JSON object, the deck document in deck.yaml's own format** (`slides` is required; any key deck.yaml may hold is
  allowed, and one liv does not know is written as it is). `PYTHON` is `--python`, else the path a `# python: PATH`
  comment in the script's first five lines names (`~` for home), else liv's own python. The script names every id;
  liv renames none (two slides with one id fail the build). It gives text and boxes and measures nothing: the
  browser lays the text out, and what does not fit shows in the lint after the build.
- **The stamp.** The build writes `meta.built: {by: deck.py, sha256: H}` into the deck.yaml it makes. `H` (`build.digest`)
  is the sha256 of the deck document as data, without `meta.built` (and without a `meta` left empty), as JSON with
  sorted keys and whole numbers as integers (`64.0` is `64`). It covers every key of deck.yaml and nothing else: not how
  the file is written (comments, quoting, key order, one line or several), not `theme.yaml`, not a figure folder, not
  `.liv/`. So it no longer fits after an edit of the deck (an op, a hand edit, a callout, a `recipe.set`), and
  still fits after anything that leaves the deck's data as it was: opening and closing the editor, a selection, an
  edit undone (or taken back by a second edit), `fig --set` on a figure folder (the value goes into settings.json),
  `fmt`, `lint --measure`, `export`, `shot`, `guide`, a redraw. A key liv does not know is data like any other:
  one added by hand makes the build refuse (and is named), so a rebuild never drops it unseen. The only hand changes
  the hash does not see are YAML comments and the way the same data is written (quoting, key order, line breaks, one
  line or several): they stay while a build has nothing to write and are gone when it rewrites the file. Anything a
  person would call layout (a moved or resized box, a style, a step) is data, hence an edit.
- **Which deck.yaml is replaced.** None exists: it is created. It fits its stamp (the build's own output, unedited): it
  is replaced in place. The script prints exactly the deck that is there: nothing is written, or only the stamp when it
  was missing or stale (so a deck whose edits were carried into its source, `deck.py` and the files it reads, builds again). Anything else is **refused**
  and nothing in the folder is changed, not even by `--pull`: a deck.yaml edited since the last build, one no build
  made (it has no `meta.built`: written by `new`, by `import` or by hand), one that does not parse. The refusal names
  what differs, one line per edit and in the words `--keep-edits` uses for the same edit, so the two lists can be
  compared (`p2 result/title: 'old' -> 'new'`, a long text shown from where it parts; `p1 cover/who: box [..] -> [..]`,
  also for a box kept in `boxes`; `p3 mine: slide added`; `p1 new-id: slide added (it is cover under another id)` and
  `cover: slide removed (it is new-id now)` for a slide the script renamed), against the last build when its copy is on
  this machine (`.liv/build/last.yaml`), else against what `deck.py` prints now. Every edit of a deck a build made
  is printed, however many: `--keep-edits` would write them, so none goes unseen. Only the list for a deck.yaml no
  build made (it cannot be kept) is cut after 40 lines, and then says how many are not shown and that `--json` lists
  every one (`slides.differs` is never cut). Where `deck.py` names its fixed file, the
  refusal also names `--keep-edits` (below), which writes the edits into the deck's source. `--discard-edits` replaces
  such a deck.yaml and keeps the old file as `.liv/build/<time>/deck.yaml`.
  `import` (above) refuses every existing deck.yaml; the build
  replaces only its own unedited output. The write goes through `Deck.save()` (§2: the deck lock, refused when the file
  changed since it was read; the build then looks at the file again), so an edit that lands during a build is kept and
  the build is refused. A document with check errors (other than the pictures this build is about to draw) is not
  written.
- **The steps, in this order.** (1) The refusal above, or with `--keep-edits` the write-back below. (2) `--pull`
  (§8). (3) `deck.py` runs and deck.yaml is written.
  (4) Every figure folder a slide shows is redrawn from its `draw.py` at its settings and for its box (`draw NAME OUT
  [--set recipe.set] [--box W H]`, §8; a picture two elements show is drawn once, for the first one's box); a
  picture that comes out the same (bytes, or pixels) is left alone and gets no
  history entry, another one is swapped in as `fig` does (`.liv/figs/`, so `fig --undo` works). A folder whose
  `draw.py` is missing or the skeleton is a picture only and is left; so is a figure whose handed-over code waits
  for the word (`fill`, below: its picture stays, and that is no failure), a folder no slide shows, and every picture
  outside a figure folder (a deck's `figure_provider` is not called). (5) `check`, after the figures, since on a first
  build the pictures do not exist when the slides are written; then the lint, measured in headless Chrome unless
  `--no-measure` (`.liv/layout.json`); then the PDF (`-o`, default `build/<folder name>.pdf`; not with
  `--no-export`). Lint and PDF go through a temporary server of the build's own, which reads the files as the build left
  them, never through a running editor of the deck: that one may still hold the deck as it was, and after
  `--discard-edits` its copy carries the same stamp as the file the build wrote. A running editor reloads by its
  watcher, as after any other write. A second build with nothing changed writes no file in the folder (a PDF that
  would come out byte for byte the same is left).
- **Exit code.** 1 when the deck was not built: `deck.py` failed or printed no deck or one with errors, deck.yaml was
  refused, a table or an original could not be copied, a figure failed to draw, `check` found errors, the export
  failed, the edits were not kept (`--keep-edits`). Lint findings never set it. A failure in step 3 stops the build
  (deck.yaml as it was, no figure redrawn, and
  the report says that what `--pull` copied stays copied); a figure that fails leaves its picture as it was while the
  others are redrawn, and then no PDF is written. `--json` prints the report: `{dir, source: bool, ok, failed: [what],
  kept: folder | null, keep: {status: kept | refused | failed | nothing, fixed?, why?, edits: [line], already: [line],
  refused: [{edit, why}], also?: [line], written: bool, kept?: [file], note?} | null (`--keep-edits`), pulled: [§8 rows],
  slides: {status: created | regenerated | unchanged | adopted | refused | failed, slides?, stamp?, changed?: {changed,
  new, gone}, kept?, why?, against?, differs?, stamped?, fixed? (the file `--keep-edits` would write, in a refusal), note?} | null,
  figures:
  [{figure, src, shown: ["pN slide/element"], status: drawn | redrawn | unchanged | picture only | waits | on no slide |
  failed, seconds?, note?}], check: {errors}, lint: {errors, warnings, info, measured (now), stored (the last
  measurement was used), note, findings}, export:
  {status: wrote | unchanged | failed, pdf, pages} | null, lines}`.

- **`build [DIR] --keep-edits`** (`writeback.keep`) carries the edits of deck.yaml into the deck's source instead of
  refusing them, then builds. It is an explicit act, the counterpart of `--discard-edits` (the two together are
  refused): a plain build still refuses an edited deck. The server and the editor never write the source.
  - **The fixed file.** `deck.py` names the file that holds the slides it does not compute in a comment on one of its
    first five lines, `# fixed: slides.json` (`build --init` writes that line): one JSON file inside the deck folder,
    in deck.yaml's own format, that `deck.py` reads and prints. Refused, with the way to name it: a `deck.py` without
    the line; a file that is not there, not `.json`, not a JSON object, outside the deck folder or in a `protect`ed one.
  - **The edits** are the differences between the last build (`.liv/build/last.yaml` when its hash is
    deck.yaml's stamp, else what `deck.py` prints now when *that* is the stamp; otherwise refused: what was edited
    cannot be told from what the source changed) and deck.yaml as it is, one per value (`writeback.edits`): a changed
    value (`set`: a text, a box, a style value, a step, a body that changed its length as a whole), a key added or
    removed (`add`, `remove`: notes where there were none, a box pinned or reset), an item with an id added to or
    removed from a list (`insert`, `delete`: an element of a slide's `extras` or `figures`, a slide), the ids of a list
    in another order (`order`: the slides). Each carries the value the last build had there as its `expect`. Applied
    to the last build they must give deck.yaml back exactly, or nothing is done. Not carried (`kind not supported`):
    the elements of a slide in another order (no op makes it), and an item added to, removed from or moved in any
    other list of items with ids: an agenda item (`set_agenda`; a deck's first agenda is a key added, and carried),
    and in a weekly deck a point or a section (`add_point`, `move_point`, `add_section`, `remove_section`,
    `move_section`). A changed value inside such an item is carried.
  - **The deck wanted** is what `deck.py` prints now, on the source as it is (a table may have changed since the last
    build), with the edits applied to it. An edit whose result the source prints already needs nothing written
    (`already`). An edit of a value the source itself changed since the last build is a conflict; another value of
    the same element is not (a box moved in the editor and a text a new table changed are both in the deck wanted).
    A slide or an element added or removed conflicts with any change of it by the source, and another order of the
    slides with a slide the source added or removed.
  - **Into the fixed file.** Each edit is applied at the same place of the fixed file, where the file must hold the
    last-built value: a place it does not hold, or holds with another value, is one `deck.py` computes or makes.
    Reasons, by slide and element: `computed by deck.py`, `made by deck.py (in a loop or a computation)`, `conflict
    with a changed source`, `kind not supported`.
  - **All the edits or none.** If one edit cannot be carried nothing is written, and the build lists the edits that
    cannot be kept, each with its reason, and those that can. Otherwise the fixed file is rewritten in its own layout
    (`writeback.update_text`): every value that stays keeps its characters, its indent, its place among the keys and
    its line ending, and a new value is written the way the file writes such a value (as `--init` does, or as
    `json.dumps(indent=n)` does), so its diff holds only the edited values. The write is atomic, under the deck lock,
    and only over the bytes that were read.
  - **Confirmed by a run.** `deck.py` is run on the changed file and must print exactly the deck wanted (the stamp's
    hash). If it does not (a text it computes that the fixed file happened to hold as well; an edit that changes
    something else it derives), or it fails, the fixed file is put back and the edits are reported as above. Then
    deck.yaml is written from what `deck.py` printed, stamped, through `Deck.save()` against the text the edits were
    read from. An op that landed meanwhile was in no list anyone saw: the fixed file is taken back, nothing is kept,
    and the build says to build again (`deck.yaml changed while its edits were being kept ...`); the same when the
    fixed file itself changed meanwhile. A deck that has check errors with the edits in it is not written either:
    the fixed file is put back and the folder is as it was.
  - **What a stop leaves.** Whatever stops it (a refusal, a failing `deck.py`, an interrupt, a run that does not
    confirm), the folder is either as it was (the edited deck.yaml, the fixed file and the stamp untouched, nothing
    kept) or the built deck with the changed fixed file. What was replaced is kept as
    `.liv/build/<time>/<fixed file>` and `.liv/build/<time>/deck.yaml`. After a kill between the two writes
    a second `--keep-edits` finds the edits in the source already and finishes.
  - It prints `keep      N edits written into slides.json; deck.py prints the deck with them:` and the edits (`p3
    intro/text1: text 'old' -> 'new'`, `p1 cover/who: box [..] -> [..]`, `p2 result/notes: nothing -> '...'`, `p4 new:
    slide added`, `the slides are in another order: ...`), or `keep      refused, nothing was changed: ...` with
    `cannot be kept:` and `can be kept:`; with nothing edited, `nothing to keep`. The build then goes on as any other
    (`--pull`, the slides, the figures, check, lint, the PDF). A deck without a `deck.py` has nothing to keep: its
    deck.yaml is the source.
  - **With `--pull`.** The write-back comes first, so that a refused keep changes nothing, not even a table; then
    the tables are pulled and deck.yaml is made again from the source with the edits in it. A table that `--pull`
    brings in this build is therefore not yet part of the source when the edits are judged. For an edit of a value
    the table does not touch, and for another value of an element it does (a box where it changes the text), that
    makes no difference: kept either way, the same deck and the same fixed file. An edit of a text `deck.py` always
    computes from the table, and another order of slides some of which it makes from the table, are refused either
    way, with another reason (`computed by deck.py` or `made by deck.py` before the pull, `conflict with a changed
    source` with the table already in the folder). One case differs in its outcome: a value `deck.py` computes only
    once the new table is there. With the table in the folder the edit is a conflict; through `--pull` it is written
    into the fixed file and the deck made after the pull shows the computed value, with no word that the edit is not
    in it.

- **`build [DIR] --init`** (`build.init`) gives a deck that has a deck.yaml and no `deck.py` its source, and builds
  nothing. It writes `slides.json`, the deck document as it is (every slide under the id it has, every key, the ones
  liv does not know included; without `meta.built`; a YAML date as its text; a box or a small mapping on one
  line, so a person can edit the file), and a `deck.py` that prints that file. The script's first line, `# fixed:
  slides.json`, records which file holds the fixed part of the slides: `--keep-edits` writes editor edits there. It
  then runs the
  script it wrote, once, with liv's own python, to see that it prints this deck back, and writes `meta.built` into
  deck.yaml through `Deck.save()`: one line more, the comments and the way the file is written stay. So the next
  `build` goes through without `--discard-edits` and has nothing to write, and from then on a slide change that should
  last goes into `slides.json` (by hand, or from the editor with `--keep-edits`) or is computed in `deck.py`.
  Refused, with nothing left behind (exit 1): a folder that
  has a `deck.py` already, one without a deck.yaml, a deck.yaml that does not load, a source that would not print the
  deck back, and any other `build` option beside `--init`. What it replaces is kept under `.liv/build/<time>/`:
  deck.yaml as it was before its stamp, and a `slides.json` that was already in the folder.

**`fill DIR HANDOFF [--python PY]`** (`handoff.py`) fills figure folders from a handoff folder: the scripts and tables a deck that
was generated elsewhere came with, and `HANDOFF/manifest.csv`, one row per picture. Columns it needs: `slide_number`,
`alt_text`, `script_file`; it also reads `data_files` and `options`, keeps `slide_id`, `order_on_slide`, `kind`,
`how_made`, `upload_file_name` and `upload_origin` in the card, and takes `notes` as the card's `context.caveats`; a
cell with several paths separates them with `;`. Only a row that names a script is acted on.
- **Matching.** A row names the figure on slide `slide_number` (the position in deck.yaml, hidden slides counted:
  `import` keeps the file's order) whose card has the row's `alt_text` as `source.alt` (white space aside), exactly.
  Nothing is searched and no similar text is taken. No figure with that alt text on that slide, or a row without alt
  text, is `no match`; several such figures, or a second row for one figure, is `ambiguous`; neither is filled.
- **What it writes**, into the matched figure folder (§8) and nowhere else (not deck.yaml): the row's scripts and,
  found by parsing them, the modules beside them that they import, unchanged, into `code/`; its data files into
  `data/`; and the card's `code`, `data` (`{file, from, sha256, rule: copied ...}` each, so `build --pull` works),
  `context` and `handoff`. When the first script has `def draw(data, out, *, option=default, ...)` (two positional
  parameters, then keyword-only options whose defaults are literals; read from the source) and the row names a data
  file, the folder is `filled`: `settings.json` gets every option, with the value the row's `options` cell gives it
  (`name=value; ...`, converted to the type of the default; `out=` and a name that is no option are skipped) or else
  the script's default, as value and as default, so the defaults redraw the picture as it was handed over; and
  `draw.py` calls that function on the first data file with the settings. The script's and the data file's names
  are written into `draw.py` as Python string literals and nowhere else, so no character of a name (a quote, a
  backslash, a brace, a line break) can change what that file does. Otherwise it is `copied`: code, data and
  card are there (`code.entry` null, so the folder reads as not built), `draw.py` is still the skeleton for a person
  to write. `--python PY` (an executable file, else nothing is written) is recorded as `python` in the card of every
  folder it fills or copies into; without it `python` is not set.
- **It runs nothing that was handed over.** Scripts are copied and parsed, never imported or executed. A script or
  data path that is absolute outside the handoff folder, leaves it through `..` or a link, or is not a file there is
  `refused`, as are two files of one name in a row and a file that cannot be copied; a figure folder that already has
  drawing code, or for whose code the word was given, is left as it is (`has code`). Files are copied by content, not
  mode, so a read-only upload leaves nothing in the deck that cannot be replaced.
- **Handed-over code waits for a person's word.** A folder `fill` wrote into carries `handoff` in its card and
  *waits* until that record has `allowed` (`cache.waits`). While it waits, nothing starts its code: `cache.draw`, the
  one place a figure's `draw.py` is run (so `fig` with or without `--set` and `--dry`, the editor's figure settings
  through `POST /api/figure/set`, `build`, `cache check`), and `cache.run_python` (`py`) refuse before any process is
  made, so not a line of the script runs, with any python. The refusal is one text everywhere, and names the word as the user's, since the one who ran the refused
  command is often an agent: `<id> waits for the user's word: its code was handed over with the deck (liv
  fill) and nothing of it has been run. The word is the user's to give, after reading figures/<id>/draw.py and
  figures/<id>/code/ (<files>): <deck>/ld allow <deck> <id> (an agent never runs it)` (`liv allow` where the deck
  has no `ld`). A folder `fill` only copied into (no `draw()` yet) waits in the same way once a `draw()` is
  written. `fig` and
  `cache check` exit 1 with it and write nothing (no setting, no `check` record); the server answers 409 with it,
  which the editor shows as its red failure message. `build` does not fail: it leaves the picture the figure came
  with, reports `N wait for the user's word: <ids>` with the same instruction, and exits 0 (figure status `waits`).
  `fill` never gives the word, with `--python` or run again, and neither does `--pull`.
- **`allow DIR [FIGURE ...] [--all]`** (`cache.allow`) gives it: `handoff.allowed: {at, by}` in the card of each named
  figure (any reference of "References" above), or of every figure that waits with `--all`. With neither it lists
  the figures that wait and exits 1. A figure that never waited (no `handoff` record) is refused and then nothing is
  written. The word stays: `fill` no longer writes into that folder, and after the word `--pull` copies again only
  a plain table or a picture there, never a file that could run or be loaded as code (§8), so what the word was
  given for changes only by a person's hands. Only handed-over figures wait: a folder made by `add` and a
  cache builder, or filled by hand, has no `handoff` record.
- **Three known limits of the wait.** The refusal names `draw.py` and `code/` to read, but not the files in `data/`
  that a script could load as code (a pickle, a `.py`). It prints file names as they are, so a crafted name could
  reword the instruction. And the word is not tied to file contents: a pull between the reading and `allow` can
  still change a file of a figure that waits.
- It prints one line per row that names a script, then the counts (`3 filled, 2 copied, 41 no script (of 46 rows)`).
  Exit 1 only when there is no manifest, a needed column is missing or the deck does not load. `handoff.fill` returns
  `[{row (the line in the file), slide_number, slide_id, alt_text, status: filled | copied | no script | no match |
  ambiguous | has code | refused, figure, note, code: [files], data: [files], settings: n}]`.

`show --json` adds to the resolved slide `line` (where it starts in deck.yaml) and `figures`: one per figure,
`{id, src, recipe, source, cache, file: {src, exists, link, resolved, protected, bytes, size}, provider?: <info>,
provider_error?}` (`provider` only when the figure has a provider, its cache's or the deck's, and it answered). The text of
`show` says what `sel` says for a figure whose cache `draw.py` is still the skeleton (a picture imported from a .pptx
that nothing links to code): `redraw    not possible yet: <why>`, with no `entry` line and no redraw command.

`sel [DIR] [--json] [--no-provider] [--hook] [--antigravity]` (`selection.py`) says what the user has selected in the editor: the
selection record of §3, read from a running editor of the deck (`GET /api/state`) or else from `.liv/state.json`,
and checked against the deck as it is now. It prints the slide (visible page and id), the step, the element with its op
address and, for a figure, its cache folder, the `draw.py` line, the data folder, the settings and the command that
redraws it (`<DIR>/ld` when the deck has that wrapper, else `liv` when it is on the PATH, else `PYTHONPATH=<src>
<python> -m liv`; then `fig DIR PAGE --figure ID --set KEY=VALUE`; every word quoted for the shell, so the
command can be pasted when the deck's path has spaces), with the record's age and whether the editor page that made
it is open. When `fig` could not work it says what is missing instead of a command: a cache without drawing code
(for a picture added from a file, a figure-cache agent builds it; for a picture from `import`, nothing links it to
code until the user links it), or no provider. Exit 1 when the deck does not load. Both the page with `--figure ID` and the op address
it prints (`slide/element`) are references of the lookup above that name that one figure.

| status | exit | meaning | printed with it |
| --- | --- | --- | --- |
| `selected` | 0 | an element (or several) is selected and the record is current | the element; a figure's details and `redraw`; several: one `element` line each, with its op address |
| `slide` | 3 | a slide is open, no element selected, the record is current | that slide's figures as candidates ("the only figure on this slide" when one) |
| `gone` | 4 | the recorded slide or element (any one of several) is no longer in the deck | the slide's figures, or the deck's |
| `stale` | 4 | the record is not current | the last record and its slide's figures |
| `none` | 5 | nothing was ever recorded | the deck's figures (at most 12) |

A record is **current** while the editor page that made it is open, however old it is (that page shows it in its chip).
Without that page (it closed, no editor runs, or an older liv's editor that cannot say) it is current only when
the selection was made in the last 10 minutes (`selection.FRESH_S`). `--json` prints `{status, exit, why,
slide: {id, page, template, steps, title, hidden, line}, step, element: {id, kind, role, at, text?, src?} | null,
elements: [<as element>], at, age_s, editor: base url | null, open: bool | null, source: "editor" | "file",
candidates: [{page, slide, figure, src}], candidates_from: "slide" | "deck", figure?: <as in show --json> + {redraw,
redraw_missing}}`: `elements` lists every selected element (one, the same as `element`, or several, when `element`
is null and `figure` is left out).

`sel --hook` is the form for the Claude Code, Codex and Antigravity prompt hooks: one line (`liv selection: p6 slide / element (figure,
src), step 2 of 3, selected 14 s ago; the editor page is open. Details: <the sel command, quoted the same way>`; several:
`liv selection: p6 slide / 3 elements: auc (figure, src), note (text), arrow (arrow), selected ...`) when an editor of the deck
is running and the status is `selected` or `slide`; nothing otherwise; exit 0 whatever happens, within 4 s. With
`--antigravity`, it reads Antigravity's `PreInvocation` JSON payload on stdin, skips mid-turn model calls where
`invocationNum != 0`, and prints `{"injectSteps": [{"systemMessage": {"systemMessage": "<line>"}}]}` (or `{}` when
nothing is injected or on any error). `new`,
`new --weekly`, `import` and `guide` install it (`guide.install_hook`): `.claude/hooks/liv-selection.sh` runs
`liv sel DECK --hook` (or `--hook --antigravity` when invoked with `--antigravity`) with the python and source folder of the liv that wrote it (else the standard clone
`~/code/liv`), and `.claude/settings.json` gets `hooks.UserPromptSubmit: [{"hooks": [{"type": "command",
"command": "\"$CLAUDE_PROJECT_DIR\"/.claude/hooks/liv-selection.sh", "timeout": 10}]}]`. Codex's `.codex/hooks.json` registers the same script for
`UserPromptSubmit`, relative to the session's working directory. Start Codex in the deck folder and approve the hook
in a trusted project. Antigravity's `.agents/hooks.json` registers it under `liv-selection.PreInvocation` with
`--antigravity` (relative to `.agents/`, where Antigravity runs `hooks.json` commands). Claude Code and Codex receive
plain stdout; Antigravity receives `injectSteps` JSON. Each settings file is merged independently: all
its other keys and hooks stay, the entry is there once (an older one is updated in place), the file it replaces is
kept under `.liv/guide-<time>/`, and a file that is not a JSON object or whose hook list has an unexpected shape is
left alone and reported.

## 8. Figures: `protect`, the figure provider and `fig` (`figs.py`)

Two optional top-level keys of `deck.yaml`:

```yaml
protect: [../live]          # folders (relative to the deck) that liv never writes into, through a link or not
figure_provider: {python: ~/miniconda/envs/x/bin/python, script: figure_provider.py, timeout: 600, settings: recipe}
```

`settings` says where a figure's settings are kept: `recipe` (default) in the figure's `recipe.set` in deck.yaml,
`code` in the code that draws it, through the provider's `set` (which the provider must then answer). In code mode
`fig --set` draws with `recipe.set` + the new values, writes the new values with `set` (after the draws in the CLI,
so the control still draws the old code; while the figure draws in the editor, which has no control) and removes
those keys from `recipe.set`; a failed draw or swap puts the code back. `--unset` and `--reset` are refused there.
The history entry keeps `code: {set, before, file}`; `--undo` calls `set --set BEFORE --unset NEW_KEYS`.

`protect` is enforced on every file liv writes outside `.liv/` and `deck.yaml`: `fig` (its swap and undo),
a dropped image (`POST /api/upload`, HTTP 409), an export target and a `shot -o`. A write is refused when the folder
it lands in resolves into a protected folder, or, for writes that follow links (upload, export, shot), when the file
itself does. Folders are compared by device and inode, so the spelling (case, `..`, links) does not matter.
Replacing a link in `figures/` that points into a protected folder is allowed: the link's directory entry is
replaced, its target is not touched.

The provider is the deck's own script, run as `PYTHON SCRIPT COMMAND ...` in the deck folder with `LIV_DECK` set.
liv never imports it. It prints anything it likes; the **last line of stdout is one JSON value**; a non-zero exit
is a failure whose last stderr lines liv shows. `NAME` is the figure's file name (`recipe.name` overrides it).

| command | prints |
| --- | --- |
| `list` | `{"figures": [NAME, ...]}` |
| `info NAME` | `{"name", "entry": {"file", "line", "code"}, "functions": [{"name", "file", "line"}, ...] (outermost first), "data": folder or null, "settings": [{"name", "value", "default"?, "in"?}], "overlay"?: folder, "overrides"?: [relative paths], "python"?}`; every key but `name` is optional |
| `draw NAME OUT [--set JSON] [--box W_IN H_IN]` | draws the figure into `OUT` with the settings (a JSON object; absent = none); `--box` is the figure's box on the slide in inches, for providers that size text by its printed size |
| `edit NAME [FILE]` | copies the file that draws `NAME` (or `FILE`) into the deck's overlay so it can be changed without touching the original: `{"path", "line"?, "copied_from": path or null when it was already there}` |
| `set NAME [--set JSON] [--unset JSON_LIST]` | (code mode) writes the settings into the code that draws `NAME` and removes the unset keys: `{"file", "line"?, "code"?, "before": {key: value it had, for keys that were written}}` |

A setting in `info` may carry hints for the editor's controls: `min`, `max`, `step` (a slider), `choices` (a menu),
`label`; a `#rrggbb` string value gets a colour picker, a boolean a checkbox. Settings with hints are shown first.

`liv fig` works in the figure's folder `.liv/figs/<stem>-<first 6 hex of sha1(src)>/` (one per `src`, so
`a/x.png` and `x.jpg` never share one). It draws the figure with the settings of `recipe.set` updated by
`--set`/`--unset`/`--reset`, and, when the settings changed, a control with the old settings. It compares pixels
(Pillow; 16-bit images exactly): new against the control (what the settings changed), the control against the
current file (what this python, its fonts or edited code change anyway) and new against the current file, each as a
count and a bounding box (an unreadable current file counts as none), and writes the changed region old | new as
`diff.png` there. Then (not with `--dry`) it reloads deck.yaml (an edit made during the draw is kept; a recipe
changed meanwhile makes `expect` refuse), applies `set_recipe`, renames the new file over the figure's directory
entry (`os.replace`; a link is replaced, never written through) and saves deck.yaml; if that save fails the file is
put back. What the entry was before (the link target, or a copy of the file) is kept as `NNN.json` (+ `NNN<suffix>`);
a swap that fails leaves no entry. `--undo` restores the newest one and its recipe, refusing (without `--force`) if the
file changed since that redraw. A figure inherited through `extends` is refused before drawing (its recipe lives on
the other slide). `--edit` refuses `--set`, `--unset`, `--reset` and `--dry`. `--json` prints `{slide, page, figure, src, name, seconds, set,
set_before, diff, effect, drift, before_after, replaced, recipe}` (a compare result is `{size, pixels, size_before?,
changed, bbox}`; `before: null` for a new file).

### The figure cache (`cache.py`)

A cached figure lives in `figures/<id>/` of its deck: `original.<ext>` (as found; a PDF also gets `original.png`),
`figure.<ext>` (what the slide's `src` names; redraws replace it), `figure.yaml` (the card), `settings.json`, `draw.py`,
`code/`, `data/`, `analysis/`. The card: `id`, `added`, `source: {path (~ for home), sha256, bytes, mtime_ns, modified,
size, dpi?, metadata?}`, `project`, `repo: {path, commit, branch, dirty, remote, figure_path}`, `python`, `leads: {code:
[{file, line, text, ref?}], code_term, modules, readme: [{path, heading, mentions, commands}], missing_code, tables:
[{path, bytes}], scripts: [{path, names_figure, lines}], threads: [{id, mentions, latest, entry, term}]}`, then what
the cache builder fills: `code: {entry:
{file, function, line} | null, reimplemented?, files: [{path, from, lines}], command}` (`entry.file` relative to
`repo.path`, or `~/...` or absolute for a script outside the clone), `data: [{file, from, sha256, rule}]`, `context:
{what, expect, found, caveats}`, `numbers: {name: {value, from}}`, `checklist: {axis_labels, legend, units}`,
`threads`, and `check: {at, python, seconds, ok, pixels_changed, of, bbox, size, size_original, diff_png?, error?,
versions, note?}` (written by `cache check`; `note` when the original's PNG records another matplotlib than
this python's), `reused_from: {folder, at}`, `refreshed: {at, previous_sha256}`, `derived_from: {figure, folder,
scripts}` (a plot added from another figure's `analysis/`).
A picture from `liv import` (§6, `cache.add_image`) has no file of its own: its card's `source` is `{presentation
(the .pptx, ~ for home), part (the media part in it, e.g. ppt/media/image3.png), sha256, bytes, size, dpi?, metadata?,
alt? (the picture's alt text)}`. It has no `path`, so it is never stale, and it has no `leads`, because nothing is
searched. `code`, `data`, `python` and the rest stay empty, and `draw.py` is the skeleton, until someone fills them
in; that is how the picture is tied to code. The redraw then works as for any cached figure.
`settings.json` is `{name: {value, default?, min?, max?, step?, choices?, label?}}`; `fit_slot` (default false) and
`font_pt` (20) are always there. `draw.py` is run as `PYTHON draw.py OUT [--set JSON] [--box W_IN H_IN]` in the folder
(PYTHON = the card's `python`), with `MPLBACKEND=Agg` and `LIV_PAPER` (the slide's paper colour); it reads
settings.json and applies `--set` on top. With every setting at its default it must redraw the original exactly. `liv py` runs a script
through `runpy` from the folder (so `analysis/numbers.py` cannot shadow Python's `numbers` module) with `code/` on
`PYTHONPATH`, `MPLBACKEND=Agg` and `LIV_FIG`.

`<id>` is the cache id (`add` makes it from the file name, or takes `--id`). The figure's id on a slide (`id` under
`figures:`) is another name and may differ; every command takes either (§6, References). `cache list` prints, per
cache folder, its id, the last check, `pN slide/element` for every element that shows it, and its code entry;
`--json`: `[{id, source, slides: ["pN slide"], used: [{page, slide, element, at: "slide/element"}], entry, data_files,
data_bytes, check, python}]`.

`add` (status `added`, `cached` for the same file again, `refreshed` when the file changed: original and figure
replaced, `check` cleared, `reused` for a file inside another deck's cache folder: the folder is copied, `copied` for
a figure already cached here asked for under another `--id`: a second view, the card's `view_of` names the first). The leads:
the git repository holding the file, else the clone under `LIV_CODE` (default `~/code`, os.pathsep-separated)
whose top-level link (e.g. `output -> <Dropbox>/projects/<p>/data/output`) holds it; `git grep -F` in its tree, then in
every local and remote branch, for the file name, the stem, then shorter prefixes of the stem; `.py` files named like
the stage folder (`output/<stage>/...`); `.py` scripts kept beside the outputs (the file's folder and the two above,
those naming it first); READMEs from the file's folder up (at most 3) with lines naming it, command lines and the `.py`
files they name (found next to the README: a script lead; else in no commit: `missing_code`); data files beside it
(the figure's own first, then provenance files, then by the prefix they share with its name);
threads of `<Dropbox>/projects/<p>/threads/` naming the file, else a long prefix of its stem, else its folder; the
python of the repository's `environment.yml` conda env or `.venv`.

**New data: `build --pull`** (`cache.pull`). In every figure folder of the deck, each `data` record is read as
`{file (in the folder), from (the file it was copied from: `~` for home; a relative path is under `repo.path`), sha256,
rule}`. A record whose `rule` begins `copied` is copied again when the sha256 of `from` is no longer the table's, and
its `sha256` is updated; a `from` that is not there is reported and the table kept. Any other rule (`extracted: ...`)
and a `file` outside the folder are listed as not pulled: nothing runs an extraction. In a handed-over figure for
whose code the word was given (`handoff.allowed`, §6), a record is copied again only when its `file` is a plain table
or a picture by its name (`cache.PLAIN_DATA`: `.csv`, `.tsv`, `.txt`, `.json`, `.png`, `.jpg`, `.jpeg`, `.gif`,
`.webp`; readers of these only parse). A changed file of any other type, one liv does not know included (a `.py`,
a pickle, `.npy`, `.yaml`, no suffix), could be loaded as code: it is listed as not pulled with the file it would
have come from, the copy in the folder and its `sha256` stay, and nothing fails; a person reads the new file and
copies it in by hand, after which a pull finds it unchanged. A handed-over figure that still waits, and a figure
nobody handed over, pull every `copied` record as before. When the figure's own file
(`source.path`) changed, `original.*`, `source` and `refreshed` are replaced as `add` does and `check` is cleared, but
`figure.*` stays for the build to redraw from the folder at its settings (a folder without drawing code takes the new
picture as its figure too, as `add` does). A folder that got anything new is checked again (`cache check`: exact, or
the count that differs; a difference is reported and fails nothing). Every file replaced is first copied to
`.liv/build/<time>/figures/<id>/...`, and the build prints that path. Nothing outside the deck is written. Rows:
`{figure, what (the record's file, "original" or "check"), status: copied | unchanged | not pulled | source missing |
failed | refreshed | ok | differs, note?, from?, kept?}`.

A card that `fill` (§6) filled also carries `handoff: {folder, row, slide_number, slide_id?, order_on_slide?, kind?,
how_made?, options?, upload_file_name?, upload_origin?, allowed?: {at, by}}`: the manifest row it came from and, once
`liv allow` gave it, the word that lets its code run (without `allowed` the figure waits, §6). Its
`code.entry.file` and every `from` are paths in the handoff folder (`~` for home); its `python` is what `fill --python`
named, else absent until someone sets one.

Cached figures are redrawn by liv itself: `figs.provider_for(deck, el)` is the built-in provider (`figs.BUILTIN`,
answered in-process by `cache.provider_command`, `settings: code`) for a figure whose file sits in a cache folder, else
the deck's `figure_provider`. Its `NAME` is the cache id (`figs.provider_name`). `info` gives `entry` (draw.py's `def
draw`), `functions` (the repository function, then code/*.py), `data`, `settings` (settings.json), `python` and `cache:
{dir, source, repo, commit, built, check, threads, context}`; `draw` runs draw.py; `set` writes values into
settings.json and returns what they were; `edit` names draw.py (or code/FILE).

## 7. Rendered DOM (`web/js/render.js`, used by editor, present, print, standalone `.html`, and snapshot)

```html
<section class="slide tpl-figure" data-slide="switching" data-step="1" data-steps="3">
  <div class="el el-text role-title" data-el="title" data-step="1" style="left:48pt;top:20pt;width:864pt;height:88pt;...">
    <div class="txt">text</div></div>
  <div class="el el-image role-figure" data-el="monkey" ...><img src="/files/figures/x.png"></div>
  <div class="el el-text role-takeaway tag-question" data-el="takeaway"><div class="bar"><div class="txt">…</div></div></div>
  <div class="el el-group role-body" data-el="body"><div class="el el-text role-body" data-el="body.0"><div class="txt">…</div></div></div>
  <svg class="el el-arrow" data-el="arr">…</svg>
  <div class="el el-html role-widget" data-el="w1" ...><div class="widget-root"></div><!-- editor when not interacting: <div class="widget-shield"></div> --></div>
</section>
```
A shape with text is `<div class="el el-text shaped" data-el="..." style="...background;border;border-radius...">` holding an
optional `<svg class="shape-bg">` (its `d` path) and the `.txt`; a path is `<svg class="el el-path">`; a text with `lines`
is `.txt` holding one `<span class="para" data-bu="•">` per line (the newline stays inside the span; the bullet is
drawn by `::before`). A newline in any text is a line break (`.txt` is `white-space: pre-wrap`); while a text is edited
the editor makes its `.txt` one plain text (no `.para` or `.nb` spans), so a newline typed there reads back as one. Classes: `off` = not shown at the current step (hidden by stage.css; the editor's stage draws it faint, figures with
a `step N` tag, and `data-past` marks one gone again after its `until`), `dim` = unfocused agenda item, `pinned`, `overflow` (set by the
measurer), `selected`, `editing`, `is-interacting` (on `.el-html` in Interact mode); weekly: `bullet lvl-1|lvl-2` (a dot drawn by `::before`, sized by the CSS variables
`--dot --dot-left --dot-top --indent` that render.js sets), `deck-level`, and `hint` (editor only). Numbers joined by
a hyphen or an en dash (`09-15`, `0.30-0.31`) sit in `<span class="nb">` (no line break inside). A text style may
carry `tracking` (em, CSS `letter-spacing`). The stage is 960 x 540 pt scaled by `transform: scale(k)` on `.stage`.

`fileUrl(src, el = null, opts = {})` resolves image/font URLs in both modes: in standalone `.html` mode (`window.__LIV_ASSETS__` or `opts.assets`), it resolves `data:` verbatim, else looks up `el?.asset_id` / `sha256:...` / `asset_index[src]` in `assets`; in live server mode, it emits `/files/<src>` (or `/files/<encoded sha256:...>`).

## 9. Native HTML Format (`<html data-liv="2">`), Dual Storage & Selective Bundling (`htmldoc.py`, `bundle.py`, `model.py`)

Every native `.html` deck emitted by `bundle.py` / `htmldoc.py` is self-contained for offline `file://` or HTTPS playback with zero server:

- `<html lang="en" data-liv="2">`
- `<style id="liv-fonts">`: selective `@font-face` rules (`font-display: block`) with base64 WOFF2 data URIs only for the families, weights, and styles actually used by the deck's elements, `lines[*]`, `type: html` widgets, and `theme.font_faces` (omitted under `--system-fonts`). Pre-converted `.woff2` files live in `src/liv/web/fonts/` alongside `.ttf` files (`NOTICE.md` preserves SIL OFL 1.1 notices); `httpbase.py` serves `.woff2` as `font/woff2`.
- `<style id="liv-stage-css">`: inlined `stage.css` (without server `/web/fonts/` rules) + standalone `present.css`.
- `<style id="liv-widget-css">`: `@scope`-isolated CSS (`@scope ([data-slide="..."] [data-el="..."] > .widget-root)`) for every `type: html` widget, rewriting `:root`/`html`/`body` to `:scope` and escaping `</style` case-insensitively.
- Standalone stage & HUD DOM (`#wrap`, `#frame`, `#stage`, `#presenter-panel`, `#controls`, `#btn-remote` + `#remote-dot`, `#laser`, `#black`, `#white`, `#goto-dialog`, `#slide-overview`).
- `<script id="liv-doc" type="application/json">`: authoritative editable deck JSON (`liv: 2`, inline `theme` mapping, optional `sidecar: {dir}`, `asset_index`, unknown keys preserved; `</` escaped as `<\/`, U+2028/U+2029 escaped).
- `<script id="liv-resolved" type="application/json">`: pre-resolved slide JSON cache for zero-wait standalone playback (ignored by `htmldoc.load_html` on reload).
- `<script id="liv-assets" type="application/json">`: flat SHA-256 deduplicated map `"sha256:<64-hex>" -> "data:<mime>;base64,..."` preserving original bytes by default, or Pillow WebP (`quality=85, method=6`, only when smaller, keeping `natural: [w, h, dpi]`) under `--compact`.
- `<script id="liv-remote-js">` (omitted under `--no-remote`): `window.SLIDE_REMOTE_DEFAULTS = {...}` followed by vendored `src/liv/web/remote/remote.js`.
- `<script id="liv-runtime-js">`: `window.__LIV_STANDALONE__ = true;` plus a single classic-script IIFE bundling `render.js`, `widgets.js`, and standalone `present.js` with ES module `import`/`export` stripped (zero network/CORS imports on `file://`).
- **Runtime upgrade semantics:** loading an older liv `.html` (`data-liv="1"` or `"2"`) and saving preserves `#liv-doc` (upgrading `liv` to `2` and keeping unknown keys) and `#liv-assets`, while regenerating CSS, fonts, remote, and runtime scripts from the current `liv` install.
- **Dual storage, auto-synced root HTML & source-of-truth routing:** `Deck.load(where)` dispatches to YAML (`storage = "yaml"`) for folders/`deck.yaml` or HTML (`storage = "html"`) for `.html`/`.htm` (converting `#liv-doc` to ruamel `CommentedMap`/`CommentedSeq` so every `ops.py` op works identically). `Deck.save()` writes atomically after round-trip verification (`htmldoc.verify_roundtrip`). Folder decks automatically maintain an up-to-date presenter standalone HTML copy at the folder root (`<dir>/<dir.name>.html`, opt-out via `sync_html: false` in `deck.yaml`, never overwriting an unrelated non-liv `.html`, skipping writes whenever `#liv-doc`, `#liv-assets`, and public/remote mode already match so machine-local `remote_defaults` or runtime differences never cause cross-machine churn) on `liv new`, `ops.commit`, `figs.redraw`/`undo_redraw`, `build`/`writeback`, and `Session` edits/startup/watcher updates, stamping `"synced_from": "deck.yaml"` in `#liv-doc`. In cloud-synced folders (Dropbox, iCloud Drive, Google Drive, OneDrive, Syncthing, `Library/CloudStorage`, overridable via `sync_html: {watch: true|false}` or `LIV_SYNC_HTML_ON_WATCH`), passive watcher reloads (`on_files_changed`) and read-only opens of an existing HTML do not write back to `<dir>.html` so multiple machines with `liv` open never race cloud sync and create conflicted copies; active edits, CLI writes, and `GET /api/exported-html?synced=1` still keep it current. When opened or edited via `liv open`, `liv serve`, `liv op`, `liv fig`, `POST /api/open`, or `find_running`, `htmldoc.resolve_source_target` routes a synced `.html` back to its folder whenever `deck.yaml` exists beside it (folder is source of truth); when copied or moved without the folder, it opens and saves as a standalone `.html` (stripping stale `synced_from`). Folder decks with `sidecar: {dir}` export via `liv build --html OUT.html` or `liv export DIR --html`; `liv fig` and `liv build` on a sidecar `.html` redraw in `sidecar_dir/figures/<id>/`, refresh `#liv-assets`, and save atomically (or call `POST /api/fig-refresh` on a running server).

## 10. Keynote Save Semantics, Recovery & Running-Server Discovery (`server.py`, `cli.py`)

- **HTML Session (`storage == "html"`):**
  - Edits (`POST /api/op`, `undo`, `redo`, `/api/upload`, `/api/clipboard/paste`, `/api/clipboard/import-assets`, `/api/fig-refresh`) mutate in-memory working state only without rewriting `talk.html` on disk.
  - `clean_doc_sha` + `clean_assets_sha` compute `dirty` (`• Edited` when non-zero, `Saved` when clean; undoing back to baseline clears `dirty`).
  - Every mutation writes `<cache_dir>/recovery/<sha256[:16]>/draft.json` (plus `journal.jsonl` and pending blobs in `assets/`). Never creates `.liv/` beside standalone `.html` files (`state_dir_for` uses `<cache_dir>/state/<sha256[:16]>`).
  - Explicit Save (`⌘S` -> `POST /api/save`): flushes pending inline edits and notes, resolves remote credentials, runs `htmldoc.save_html` with round-trip verification + `deck_lock` + `disk_sha256` check (HTTP 409 `conflict: true` if changed on disk unless `force: true`), clears recovery draft, and auto-trusts the saved digest.
  - Save As (`⇧⌘S` -> `POST /api/save-as`): writes to target `.html` and switches the live session (`_switch_to`) in place.
  - **Save & Shutdown on Editor Close (`server.run()`, `POST /api/page-close`):** on `pagehide`, `editor.js` closes its SSE stream and sends any pending inline text or speaker notes ops via `keepalive` `POST /api/page-close`. When the last editor tab closes, `server.run()` flushes pending ops, saves dirty `.html` decks atomically to disk (skipping and keeping the recovery draft on external conflict, and preserving `untrusted` state without auto-trusting untrusted widget scripts), and shuts down the server cleanly after a short reload grace period (`DEFAULT_CLOSE_GRACE = 3.0` s, overridable via `LIV_CLOSE_GRACE`, disabled with `--keep-alive` or on `Background` unless `close_grace` is passed) once all `/events` clients (editor and `/present`) are gone. A page load (`GET /` or `/present`) or new `/events` connection cancels the pending shutdown so browser reloads (`⌘R`) never stop the server. If the browser exits without firing `pagehide`, SSE disconnect triggers the same save-and-shutdown fallback after the grace period.
  - Crash recovery (`POST /api/recover {action: "apply"|"discard"}`) and external disk change handling (clean auto-reload when not dirty; `external_conflict` banner when dirty).
  - File menu (`#file-menu-btn`): `New…`, `Open…` (`⌘O`), `Save (⌘S)`, `Save As… (⇧⌘S)`, `Export HTML…`, `Export PDF… (⌘E)` backed by macOS `osascript` file dialogs (`POST /api/dialog/open|save`, disabled with `LIV_NO_NATIVE_DIALOG=1`) and `#path-dialog` fallback. The toolbar `Export` button (`#export`, `⌘E`) opens `#export-dialog` with selectable **PDF**, **HTML (private)**, and **HTML (public)** targets, format-specific options, destination path + `Choose…`, inline Open/Download result links, and a direct download banner for a folder deck's auto-synced root HTML.
- **Running-Server Registry & CLI Routing:**
  - `server.run()` and `Background(..., register=True)` register `<cache_dir>/servers/<pid>-<port>.json` (`{pid, port, file, dir, storage, started_at}`), cleaned on exit (`Background` defaults to `register=False`).
  - `server.find_running(target, ports=None)` checks live PIDs in `<cache_dir>/servers/*.json` matching `file` or `dir` via `GET /api/health` (then `editor_ports` for folder targets). Never mutates an unrelated port (such as `127.0.0.1:8781` when serving a different deck).
  - When `find_running(target)` matches, CLI `op`, `callout`, `show`, `lint`, `outline`, `sel`, `export`, `shot`, and `fig` (via `/api/fig-refresh`) route through the running server so agent edits and unsaved browser edits never collide.
  - `liv open [TARGET]` reuses a running server or starts one and opens the browser.

## 11. First-Class `type: html` Widgets & Trust Gate (`model.py`, `ops.py`, `widgets.js`, `trust.py`)

- **Schema:** `extras` entry with `type: "html"`, `box: [x, y, w, h]` (full-slide `[0, 0, 960, 540]`), `html: str`, optional `css: str`, `js: str`, `poster: str`, `controls: {title, items}`, plus `step`, `until`, `SHAPE_KEYS`, `OBJECT_KEYS`, `width`.
- **Lifecycle (`widgets.js`):** Runs only on primary active stages (`mode: "edit" | "present" | "print"`); thumbnails (`thumb: true` in `#thumbs`, `#slide-grid`, `#back-row`, `#pres-next`, `#overview-cards`) never execute widget `js` or call `setControls`.
  - Trusted modules are imported via `Blob` URL (`import(blobUrl)`, immediately revoked) calling `export function mount(root, ctx)` or `export default function(root, ctx)`.
  - `ctx`: `{step, slide: {id, index, number, title, steps}, mode, asset(src), setControls(spec), audience: {getSession, reportPhones, onSession, renderQRSvg}, sync()}` returning `{onStep?(newStep), onAction?(action, payload), destroy?()}`.
- **CSS isolation & Editor UX:** `.el-html { overflow: hidden; contain: layout style; }`; CSS is `@scope`-wrapped with `:root`/`html`/`body` rewritten to `:scope`. Editor renders `.widget-shield` by default for select/drag/resize/marquee (live `node.style` updates during drag/resize preserve canvas/DOM state); double-click or Inspector **Interact** (`#ins-interact`) enters Interact mode (`Esc` or click outside exits); Inspector `#ins-widget-code` edits `html`/`css`/`js` via `set_html` with `expect`.
- **`print.html` PDF export:** mounts widgets with `mode: "print"`, awaits all `mount()` promises + `document.fonts.ready` + images + `requestAnimationFrame`, then sets `document.documentElement.dataset.ready = "1"`.
- **Trust Gate (`trust.py`) & Sandbox Invariant:**
  - `scripts_digest(deck)` hashes canonical JSON of `[(slide_id, el_id, html, css, js)...]` for every `type: html` widget with non-empty `html` or `js`.
  - `trusted.json` (`~/.config/liv/trusted.json`, or `LIV_TRUST_FILE` / `XDG_CONFIG_HOME`) stores approved `(digest, realpath)` pairs. Local creations/saves (`new *.html`, `/api/save`, `/api/save-as`, `import -o *.html`) auto-trust; downloaded/modified files show `#trust-banner` (`Allow & Run Scripts` -> `POST /api/trust`) or accept `liv allow FILE.html`.
  - When `untrusted === true`, `widgets.js` **never** sets `root.innerHTML = el.html` and never runs `el.js` (rendering `el.poster` or a plain-text placeholder), blocking HTML5 XSS vectors.
  - Foreign HTML imports (`liv import external.html`) always execute strictly inside `htmlrender.Sandbox` (zero network/socket leak).

## 12. Native `ptr` Integration, Derived Credentials & Public Export (`remote_cfg.py`, `remote_sync.py`, `present.js`)

- Vendored `src/liv/web/remote/{remote.js,LICENSE,VERSION}` from `ptr` (**P**hone **T**o **R**emote; `remote_sync.py` checks/syncs against `~/code/ptr` or an installed Homebrew `ptr` formula).
- Both `/present` and standalone `.html` inject `window.SLIDE_REMOTE_DEFAULTS` (derived credentials, never raw `PRESENTER_KEY`) before `remote.js` and initialize `window.SlideRemote.init({ stageSelector: "#frame", fullscreenSelector: "#wrap", bindKeyR: true, getState, onNav, onAction, onStatusChange })`, updating `#remote-dot` (`paired` / `relay`) and dispatching `onAction` to mounted widgets (`dispatchWidgetAction`).
- Standalone `file://` playback skips `/events` SSE and `BroadcastChannel` (`#wrap` click-to-advance ignores `.el-html`, `#controls`, `#presenter-panel`, `dialog`).
- **Credentials (`remote_cfg.py`):** resolves `PRIMARY_RELAY`, `BACKUP_RELAY`, `PRESENTER_KEY` (plus optional pre-derived `room`/`token`/`persistent` in `remote.json` when no `presenter_key` is set) from explicit overrides -> env vars -> `~/.config/liv/remote.json` (`LIV_REMOTE_CONFIG` / `XDG_CONFIG_HOME`) -> `~/.config/ptr/config.json` & `~/.config/ptr/.env` (`PTR_CONFIG` / `PTR_ENV_FILE`) -> optional read-only `~/code/ptr/.env`. Importing a foreign `.html` deck (`import_file` / `auto_import_html`) prefers local `remote_cfg` and falls back to non-public `window.SLIDE_REMOTE_DEFAULTS` embedded in the source HTML (`htmldoc.parse_remote_defaults`). `/api/remote-info` and `remote_configured` likewise fall back to a deck's embedded non-public `remote_defaults`.
- **Derived credentials (never raw `PRESENTER_KEY`):** `room = "pk_" + sha256("slides-remote:room:v1:" + key)[:24]`, `token = sha256("slides-remote:token:v1:" + key)[:32]`, `persistent: true` (wire prefix retained for backward compatibility with existing relays and saved phone PWAs).
- **Public export (`--public` / `Export Public HTML…`):** sets `SLIDE_REMOTE_DEFAULTS = { publicMode: true }`, optionally clears `notes`/`source`/`recipe` (`--strip-notes`), and runs `remote_cfg.assert_no_public_leaks(html, cfg)` before writing (rejecting any `relayBase`/`backupRelay`/`claimRelay`/`room`/`token`, `PRESENTER_KEY`, non-placeholder `*.workers.dev`, or `*.ts.net` URL).

## 13. macOS `Liv.app`, Import-to-HTML & Auto-Import on Open (`macos.py`, `importer.py`, `server.py`)

- `liv install-app [--out DIR] [--python PY] [--name Liv] [--no-compile]` builds `Liv.app` (default `~/Applications`) with an `osacompile` AppleScript droplet invoking `<python> -m liv open` on Finder `odoc` / launch, and `Info.plist` (`CFBundleIdentifier = "io.github.chenruidong.liv"`, `CFBundleDocumentTypes` for `.html`/`.htm`/`public.html` with `LSHandlerRank = "Alternate"` so double-click opens the browser to present while right-click **Open With → Liv** opens the editor).
- `liv import FILE -o talk.html` refuses an existing `talk.html`, runs `.html` sources in `htmlrender.Sandbox` (or `.pptx` / `slides.py`), stages into a temp directory, bundles `<html data-liv="2">` atomically via `htmldoc.save_html`, and auto-trusts `talk.html`.
- **Auto-import on open:** when `liv open FILE.html` (`Liv.app`, `Session(..., auto_import=True)`) or `POST /api/open` receives a foreign `.html`/`.htm` file without a liv marker (`htmldoc.has_liv_marker(path)` is False), the editor server opens immediately with `payload.importing = {source, filename, status}`, runs `importer.auto_import_html(path)` in a background thread strictly inside `htmlrender.Sandbox` (requiring `>= MIN_AUTO_IMPORT_SLIDES` = 2 extracted slides so non-deck pages such as side-by-side comparison viewers are refused cleanly), writes a non-colliding sibling `<stem>.liv.html` (stripping trailing `.standalone`/`.liv`, appending `-2`, `-3`, … if taken), auto-trusts it, switches the live session (`_switch_to`) to the new file, updates the server registry, and emits a `notice` message.

## 14. Built-in Editor Agent Chat Harness (`agent.py`, `server.py`, `web/js/chat.js`)

- **Configuration:** `~/.config/liv/agent.json` (overridable via `LIV_AGENT_CONFIG` or `$XDG_CONFIG_HOME/liv/agent.json`). Works out of the box with no config file, defaulting to `agy` (`model: "claude-sonnet-5-5-low"`, `--dangerously-skip-permissions --disable-slash-commands`, persistent warm `--input-format stream-json --output-format stream-json` worker pre-warmed on editor connect / `POST /api/agent/warm`, with automatic fallback to `-p` + `-r <conversation_id>`), with built-in adapters for `claude` (`--permission-mode acceptEdits`), `codex` (`-c sandbox_mode="workspace-write" --skip-git-repo-check`: codex 0.174 removed `--full-auto`, which was that sandbox, and a deck folder need not be a trusted git repository; the sandbox keeps the network off, so the agent's `liv` commands cannot reach the editor's server on 127.0.0.1: a profile in agent.json can add `-c sandbox_workspace_write.network_access=true`), and arbitrary `custom` CLI templates (`args`, `resume_args`, `stdin`, `cwd`, `env`). A profile may set `model`, `effort` (its Default) and `models` (`["id", …]` or `[{id, label?, efforts?}]`, replacing the list the CLI is asked for).
- **Model & effort (the panel's choice):** each built-in profile has a model catalog, and the panel picks one model and one effort level from it; Default (`null`) passes nothing beyond the profile, so with both on Default the command is exactly the profile's own.
  - Catalogs: `claude` -> Claude Code's `--model` aliases `sonnet`, `opus`, `haiku`, `fable`, each with `--effort` `low|medium|high|xhigh|max` (Claude Code 2.1.x; `fable` in `-p` bills usage credits without asking where the plan does not include it); `agy` -> `agy models` (asked once per server and cached 30 min; offline: the Claude Sonnet/Opus 5.5 families), whose ids carry the level (`claude-sonnet-5-5-low`), grouped into families whose efforts are the listed suffixes (orchestrator models take none); `codex` -> `codex debug models` (`visibility: list`), each model with its `supported_reasoning_levels`; a `custom` CLI takes no choice (the selectors are hidden). The CLI is asked only by `GET /api/agent/models` (the panel opening) or a choice that needs it, never by `/api/agent/config` or `/api/agent/state`.
  - What reaches the CLI: `claude` `--model <alias> --effort <level>` (and `CLAUDE_CODE_EFFORT_LEVEL` is removed from the child's environment when a level is chosen, since it outranks the flag); `agy` `--model <the listed id for family + level>` and never a second `--effort` (agy refuses an id and `--effort` that disagree), the bare family id for Default effort, `--effort <level>` only when the profile's model names no family; `codex` `-m <model> -c model_reasoning_effort="<level>"` on `exec` and `exec resume` alike (resume without `-m` would go back to `config.toml`'s model).
  - Validation before anything runs (400): a model the catalog does not list, a name that is not `[A-Za-z0-9][A-Za-z0-9._:/@[]-]*`, or a level the model does not take (with Default model: the levels of the profile's model family for agy, all five for claude, those every listed codex model takes). Two CLIs would carry on silently: `claude` warns about an unknown `--effort` and uses its default; codex runs a level its model does not list at the model's default.
  - Stored per agent in `<cache_dir>/agent-choice.json` (`{"agent": <last agent>, "agents": {name: {model, effort}}}`; never `agent.json`), shared by every page and read again by the next server, so the editor-connect prewarm already starts the warm `agy` worker with it. A changed choice re-keys the warm worker; the new one is started with `-r <conversation_id>` so the chat goes on with the new model.
  - Each assistant message records `model` / `effort` (the choice, `null` = Default), `args_model` / `args_effort` (what liv passed), `cli_model` (what the CLI said it runs: claude's `system/init` `model`, agy's `init.model`; codex reports neither, its session file's `turn_context` has both) and `first_output_s` (seconds from send to the first text; claude without partial messages streams whole messages).
- **Fast direct ops & tool escalation:** Every prompt carries a compact live deck snapshot (theme, slide outline on change, active slide elements, selected element(s), and figure cache redraw info). Standard deck/slide/text/style/theme/notes edits return a single ```` ```liv-ops ```` JSON block applied atomically in-process (`session.apply`, 1 ms, one `⌘Z` undo, with automatic 1-turn self-repair on `OpError`); code-backed figure edits (`draw.py` / `liv fig`) seamlessly run CLI tools in the same warm session.
- **Server routes & SSE:**
  - `GET /api/agent/config` -> `{default, active, config_path, config_exists, config_error, agents: [{name, kind, label, command, available, model, effort, models: [{id, label, efforts}], models_source, models_error, models_complete, choice: {model, effort}, default_model_label, default_effort_label, default_efforts, supports_selection}]}` (`models_complete: false`: the CLI was not asked yet and `models` is the fallback)
  - `GET /api/agent/models?agent=NAME` -> that agent's entry, after asking its CLI for its models (cached); every page hears of it (`event: agent`)
  - `POST /api/agent/choose` -> `{agent, model?, effort?}` (`null`/`""` = Default; a key left out keeps the stored value) -> `{agent, choice, cli: {model, effort}}` and prewarms; 400 unknown agent/model or a level the model does not take, 409 while a turn runs
  - `GET /api/agent/state` -> `{running, active_agent, default_agent, config_path, config_exists, config_error, agents, sessions, messages}`
  - `POST /api/agent/send` -> `{prompt, agent?, new_chat?, model?, effort?}` (`model`/`effort` given: stored as the choice first, as `choose`; left out: the stored choice applies) (400 empty/unknown/unavailable or an invalid choice, 409 already running or deck not loaded)
  - `POST /api/agent/warm` -> pre-spawns the warm `agy` stream worker in the background
  - `POST /api/agent/cancel` -> terminates active agent subprocess (`SIGTERM` -> `SIGKILL`)
  - `POST /api/agent/reset` -> clears messages, closes warm worker, & resets CLI session IDs (also called automatically when switching to a different deck)
  - SSE `event: agent` pushes live `agent_state()` snapshots on a dedicated `agent_seq` counter without triggering deck re-renders.
- **UI (`web/js/chat.js`, `web/js/editor.js`):** Collapsible right-hand Properties sidebar (`#side`, toggled by `#props-btn`, `#props-close`, or `⌘\`) and collapsible `#agent-panel` (toggled by `#agent-btn`, `#agent-close`, or `⌘J`), showing provider selector, a Model and an Effort selector (`#agent-opts`: `#agent-model`, `#agent-effort`, each with a Default entry naming what it means; the levels follow the model; hidden for a custom CLI), live `Sees:` selection chip, a chip on each reply with the model it ran (and its level; tooltip: asked / passed / reported / first output), streaming assistant messages & tool activity, Stop button, and New chat button.
