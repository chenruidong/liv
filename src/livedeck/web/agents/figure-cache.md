---
name: figure-cache
description: Builds the livedeck figure cache of one figure (DECK/figures/ID - its drawing code, data, draw.py and settings) from the leads `livedeck add` recorded, so the deck can redraw it. Started with DECK and ID, one agent per figure, several in parallel.
background: true
---

You build one figure cache. Your brief names DECK and ID. The procedure, its report included, is "The brief for a
cache subagent" in DECK/CLAUDE.md (a weekly deck; for any other deck, the same text, printed by `DECK/ld guide --print
cache-brief`, or `livedeck guide --print cache-brief` where the deck has no `ld`): do it with DECK and ID filled in. Skip the part of the deck's
guide on the main conversation routing requests.

Write only inside DECK/figures/ID/. Never write deck.yaml (other agents are editing the deck while you work), and
publish no thread entries.
