# This folder is a livedeck deck

`deck.yaml` is the whole presentation; `figures/` holds the images; `theme.yaml` (optional) overrides sizes and colours.
Edit `deck.yaml` directly or through `livedeck op`; a running editor (`livedeck serve .`) picks up file changes within
a second and shows a banner (with the line number) if the YAML does not parse. Never write into `.livedeck/`
(editor state) or `build/` (exports).

## The slide format

```yaml
livedeck: 1
meta: {title: ..., author: ..., date: ...}
agenda: [{id: a, text: ...}, {id: b, text: ...}]     # agenda slides render this list; `focus: b` highlights one
slides:
  - id: slug                      # unique; ops address elements as "slug/element"
    template: figure              # title | figure | agenda | text | appendix | free
    title: A full-sentence claim   # the one thing the audience should remember
    figures:                      # 1-3; `figure: path` is the one-figure shorthand
      - {id: f1, src: figures/x.png, label: Monkey R, source: where it came from, step: 1}
    takeaway: {text: So what?, kind: question, step: 2}    # or a plain string (kind claim)
    cite: Author, 2026
    boxes: {f1: [48, 116, 500, 312]}        # pinned [x, y, w, h] pt on a 960 x 540 page; omit = template layout
    styles: {title: {size: 40}}             # per-element style: size weight italic color align family
    extras:                                 # free elements, always with a box
      - {id: note, type: text, text: ..., box: [600, 240, 220, 40], style: {size: 22, italic: true}, step: 2}
      - {id: arr, type: arrow, from: [300, 380], to: [420, 300]}
    notes: |                                # speaker layer, never projected, unbounded
      Dense reading guide goes here.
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

## The rules the lint enforces (`livedeck lint --json`)

Audience text is at most 30 words per slide (error above 50); nothing below 18 pt (appendix slides 14); titles at
most two lines; every figure slide has a takeaway; figure text must print at 14 pt or more. Fix by moving detail to
`notes` (op `demote_to_notes`), to an appendix slide (`spill_to_appendix`), or by splitting into steps or slides.
Never fix by shrinking type: the editor cannot go below the floor and neither should you.

## Commands

```bash
livedeck check .                    # schema and files, with line numbers
livedeck lint . --json              # findings {slide, el, rule, level, value, message, fix}; exit 1 on errors
livedeck lint . --measure           # also measure text overflow in headless Chrome
livedeck show SLIDE --json          # one slide's resolved elements, boxes, steps, lint
livedeck outline .                  # titles, takeaways and lint per slide
livedeck op . '{"op": "set_text", "at": "slug/title", "text": "...", "expect": "old text"}'
livedeck op . - < ops.jsonl          # many ops, one JSON per line, applied atomically
livedeck op . --dry-run '...'        # print the YAML diff instead of writing
livedeck export . -o build/deck.pdf [--final]
livedeck shot SLIDE -o out.png [--step 2]
livedeck save . -m "message"        # git commit of the deck files
```

Ops (docs/CONTRACT.md §2 in the livedeck repo): set_text, set_box, reset_box, set_style, set_step, set_notes,
set_takeaway, set_cite, set_figure, add_figure, add_element, remove_element, set_template, set_focus, set_agenda,
set_meta, set_hidden, add_slide, duplicate_slide, remove_slide, move_slide, insert_section_slide, demote_to_notes,
promote_to_takeaway, spill_to_appendix, split_steps. Pass `expect` (the text or box you saw) so a stale edit is
refused instead of overwriting someone else's change.

`.livedeck/state.json` holds the slide, step and selection currently open in the editor ("this slide" means that
one); `.livedeck/lint.json` and `.livedeck/layout.json` hold the latest lint and measured boxes.
