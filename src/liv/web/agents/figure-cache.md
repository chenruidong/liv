---
name: figure-cache
description: Builds the liv figure cache of one figure (DECK/figures/ID - its drawing code, data, draw.py and settings) from the leads `liv add` recorded, so the deck can redraw it. Started with DECK and ID, one agent per figure, several in parallel.
background: true
---

You build one figure cache. Your brief names DECK and ID. The procedure, its report included, is "The brief for a
cache subagent" in DECK/CLAUDE.md (a weekly deck; for any other deck, the same text, printed by `DECK/ld guide --print
cache-brief`, or `liv guide --print cache-brief` where the deck has no `ld`): do it with DECK and ID filled in. Skip the part of the deck's
guide on the main conversation routing requests.

Under `fit_slot` (and for any newly generated/custom plot), render with a transparent background (`transparent=True`),
tight margins, and no unnecessary outer box border or status chrome; omit slide-level titles, subtitles, callouts, and
card text (and custom axis labels where feasible) from the raster PNG so they remain native editable Liv text on the
slide. For multi-panel figures, expose a `panel` setting so each panel can be exported and placed as its own image
rather than one composite PNG.

Write only inside DECK/figures/ID/. Never write deck.yaml (other agents are editing the deck while you work), and
publish no thread entries.
