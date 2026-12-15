"""End-to-end tests of the editor in headless Chromium (Playwright, sync API).

Each test gets its own copy of a small fixture deck in ``tmp_path`` and its own server (``liv.server.Background``
on a free port), so a test may edit ``deck.yaml`` freely.  The browser itself is started once per session.  What is
asserted is what lands on disk (``deck.yaml``) and what the page shows, polled with a timeout instead of slept on.

    cd ~/code/liv && .venv/bin/python -m pytest -q tests/test_ui.py
"""
from __future__ import annotations

import json
import re
import shutil
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import Error as PlaywrightError, expect  # noqa: E402

from liv import yamlio  # noqa: E402
from liv.model import Deck  # noqa: E402
from liv.server import Background  # noqa: E402

IMAGES = ("monolithic_rl.png", "songbird_setup.png", "pluralistic_rl.png")   # hero, the figure, a spare
TITLE = "Switching shows biased integration of evidence"
NEW_TITLE = "A brand new claim about the monkey"
EXTRA_TEXT = "bias toward self"
EXTRA_BOX = [600, 200, 220, 40]

DECK_YAML = f"""liv: 1
meta: {{title: Fixture deck, author: Test Author}}
agenda:
  - {{id: one, text: First question}}
  - {{id: two, text: Second question}}
  - {{id: three, text: Third question}}
slides:
  - id: title
    template: title
    title: Learning by watching
    subtitle: A fixture talk
    hero: figures/{IMAGES[0]}
    byline: Test Author
  - id: fig
    template: figure
    title: {TITLE}
    figures:
      - {{id: plot, src: figures/{IMAGES[1]}, source: fixture}}
    takeaway: {{text: Does the monkey weigh the other's evidence?, kind: question, step: 2}}
    cite: Gadagkar et al., 2016
    extras:
      - {{id: bias, type: text, text: {EXTRA_TEXT}, box: {EXTRA_BOX}, style: {{size: 22}}}}
    notes: Walk through the figure.
  - id: agenda_one
    template: agenda
    focus: one
    asides: [First aside, Second aside]
  - id: summary
    template: text
    title: What the sessions say
    body:
      - First point
      - Second point
      - Third point
"""
SLIDE_IDS = ["title", "fig", "agenda_one", "summary"]

# Records when the stage was last rebuilt, so a test can wait for the editor to go quiet before it clicks.
STAGE_WATCH = """
window.__lastRender = 0;
document.addEventListener('DOMContentLoaded', () => {
  const stage = document.getElementById('stage');
  if (stage) new MutationObserver(() => { window.__lastRender = performance.now(); }).observe(stage, {childList: true});
});
"""


# ----------------------------------------------------------------------------------------------------- helpers ---
def poll(fn, timeout: float = 6.0, what: str = "condition", interval: float = 0.05):
    """Call ``fn`` until it returns something truthy (returned); fail with ``what`` and the last value on timeout."""
    deadline = time.monotonic() + timeout
    last = None
    while True:
        try:
            last = fn()
        except (OSError, ValueError, KeyError, IndexError, TypeError) as error:   # a file caught mid-write, a key not there yet
            last = f"{type(error).__name__}: {error}"
        else:
            if last:
                return last
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out after {timeout:g} s waiting for {what}; last value: {last!r}")
        time.sleep(interval)


def http(fx, path: str, body=None, headers: dict | None = None):
    """(status, parsed JSON or text) of a GET, or of a POST when ``body`` is given (with the header the server requires)."""
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(fx.base + path, data=data, headers={"Content-Type": "application/json", "X-Liv": "1", **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            status, raw = response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        status, raw = error.code, error.read().decode("utf-8")
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, raw


class Fixture:
    """A deck folder with its running server (``Background`` also runs the file watcher)."""

    def __init__(self, directory: Path):
        self.dir = directory
        self.yaml = directory / "deck.yaml"
        self.bg = Background(directory)
        self.base = self.bg.base

    def close(self) -> None:
        self.bg.close()

    def doc(self) -> dict:
        return yamlio.plain(yamlio.loads(self.yaml.read_text(encoding="utf-8")))

    def slide(self, sid: str) -> dict:
        return next(s for s in self.doc()["slides"] if s["id"] == sid)

    def resolved(self) -> dict:
        return Deck.load(self.dir).resolved()


@pytest.fixture
def fx(tmp_path: Path):
    deck_dir = tmp_path / "deck"
    (deck_dir / "figures").mkdir(parents=True)
    for name in IMAGES:
        from PIL import Image, ImageDraw
        im = Image.new("RGB", (1200, 800), "white")
        ImageDraw.Draw(im).rectangle([100, 100, 1100, 700], outline="black", width=6)
        im.save(deck_dir / "figures" / name, dpi=(150, 150))
    (deck_dir / "deck.yaml").write_text(DECK_YAML, encoding="utf-8")
    fixture = Fixture(deck_dir)
    yield fixture
    fixture.close()


@pytest.fixture
def page(chromium, fx):
    """A fresh browser context with a big viewport; any uncaught JS error or failed request fails the test."""
    context = chromium.new_context(viewport={"width": 1600, "height": 1000})
    context.set_default_timeout(5000)
    problems: list[str] = []
    context.on("weberror", lambda web_error: problems.append(f"uncaught JS error: {web_error.error}"))
    context.on("response", lambda r: problems.append(f"HTTP {r.status} for {r.url}") if r.status >= 400 and not r.url.endswith("/favicon.ico") else None)
    context.add_init_script(STAGE_WATCH)
    pg = context.new_page()
    yield pg
    pg.wait_for_timeout(100)                            # lets Playwright deliver any event that is still queued
    context.close()
    assert not problems, "\n".join(problems)


def settle(pg, fx) -> None:
    """Wait until the editor has stopped rebuilding the stage.

    A freshly opened editor rebuilds the stage a few times: at load, when the fonts arrive and when the first server
    event comes in (and, before the fix tested in test_first_layout_post_does_not_bump_the_revision, once more about
    half a second later).  A click that lands in between is lost, so the tests wait for the editor to post its measured
    layout and for the stage to be quiet."""
    poll(lambda: (fx.dir / ".liv" / "layout.json").exists(), what="the editor to post its measured layout")
    time.sleep(0.2)                                     # the server's follow-up deck event
    pg.wait_for_function("performance.now() - window.__lastRender > 250")


def open_editor(pg, fx):
    pg.goto(fx.base + "/")
    pg.wait_for_selector("#stage .slide")
    settle(pg, fx)
    return pg


def goto_slide(pg, sid: str) -> None:
    pg.locator(f'.thumb[data-id="{sid}"]').click()
    pg.wait_for_selector(f'#stage .slide[data-slide="{sid}"]')


def el(pg, eid: str):
    return pg.locator(f'#stage .el[data-el="{eid}"]')


def stage_scale(pg) -> float:
    """The stage's zoom k (the stage is 1280 x 720 CSS px, drawn at ``scale(k)``): one screen px is 0.75 / k pt."""
    k = pg.evaluate("document.getElementById('stage').getBoundingClientRect().width / 1280")
    transform = pg.evaluate("document.getElementById('stage').style.transform")
    assert transform == f"scale({k})" or abs(float(re.search(r"scale\(([\d.]+)\)", transform).group(1)) - k) < 1e-3, transform
    return k


def start_editing(pg, eid: str) -> None:
    """Double-click a text element until it is in edit mode (a rebuild of the stage can swallow a click)."""
    def attempt():
        el(pg, eid).locator(".txt").dblclick()
        try:
            pg.wait_for_selector(f'#stage .el.editing[data-el="{eid}"]', timeout=700)
            return True
        except PlaywrightError:
            return False
    poll(attempt, timeout=5, what=f"{eid} to enter edit mode", interval=0)


def edit_title(pg, text: str) -> None:
    start_editing(pg, "title")
    pg.keyboard.press("ControlOrMeta+a")
    pg.keyboard.type(text)
    pg.keyboard.press("ControlOrMeta+Enter")


def watch_toasts(pg) -> None:
    """Record every toast the editor shows from now on, as [class, text]: a toast removes itself after a few seconds,
    so a count of 0 that waits (`expect(...).to_have_count(0)`) would pass for one that came and went."""
    pg.evaluate("""() => { window.__toasts = []; new MutationObserver(ms => { for (const m of ms) for (const n of m.addedNodes)
      window.__toasts.push([n.className, n.textContent]); }).observe(document.getElementById('toasts'), {childList: true}); }""")


def toasts(pg, after_ms: int = 400) -> list:
    """The toasts shown since ``watch_toasts``, after ``after_ms`` for the reply and the server's event to arrive."""
    pg.wait_for_timeout(after_ms)
    return pg.evaluate("window.__toasts")


# ------------------------------------------------------------------------------------------------------- tests ---
def test_editor_renders(page, fx):
    page.goto(fx.base + "/")
    page.wait_for_selector("#stage .slide")
    expect(page.locator("#thumbs .thumb")).to_have_count(4)
    assert page.locator("#thumbs .thumb").evaluate_all("els => els.map(e => e.dataset.id)") == SLIDE_IDS
    slide = page.locator("#stage .slide")
    expect(slide).to_have_attribute("data-slide", "title")
    expect(slide).to_contain_text("Learning by watching")
    expect(page.locator("#thumbs .thumb.active")).to_have_attribute("data-id", "title")
    expect(page.locator("#deck-title")).to_have_text("Fixture deck")
    # the figures are served and drawn: the hero image of the title slide has loaded
    page.wait_for_function("(() => { const i = document.querySelector('#stage .slide img'); return i && i.complete && i.naturalWidth > 0; })()")


def test_steps(page, fx):
    open_editor(page, fx)
    goto_slide(page, "fig")
    takeaway = el(page, "takeaway")
    expect(takeaway).to_have_attribute("data-step", "2")
    expect(takeaway).not_to_have_class(re.compile(r"\boff\b"))
    assert takeaway.evaluate("n => getComputedStyle(n).visibility") == "visible"
    expect(page.locator("#step-label")).to_have_text("step 2 of 2")
    expect(page.locator("#stage .slide")).to_have_attribute("data-step", "2")
    expect(page.locator("#step-dots .sd.on")).to_have_attribute("data-step", "2")
    page.evaluate("document.activeElement && document.activeElement.blur()")     # focus on the body
    page.keyboard.press(",")                                                      # step back to 1
    expect(page.locator("#step-label")).to_have_text("step 1 of 2")
    expect(el(page, "takeaway")).to_have_class(re.compile(r"\boff\b"))
    assert takeaway.evaluate("n => getComputedStyle(n).visibility") == "hidden"
    page.keyboard.press(".")                                                      # and forward again
    expect(page.locator("#step-label")).to_have_text("step 2 of 2")
    expect(el(page, "takeaway")).not_to_have_class(re.compile(r"\boff\b"))
    assert takeaway.evaluate("n => getComputedStyle(n).visibility") == "visible"
    expect(page.locator("#stage .slide")).to_have_attribute("data-step", "2")
    expect(page.locator("#step-dots .sd.on")).to_have_attribute("data-step", "2")


def test_drag_moves_extra(page, fx):
    open_editor(page, fx)
    goto_slide(page, "fig")
    k = stage_scale(page)
    rect = el(page, "bias").bounding_box()
    cx, cy = rect["x"] + rect["width"] / 2, rect["y"] + rect["height"] / 2
    page.mouse.move(cx, cy)
    page.mouse.down()
    page.mouse.move(cx + 60, cy + 40, steps=12)
    page.mouse.up()
    box = poll(lambda: (b := fx.slide("fig")["extras"][0]["box"]) != EXTRA_BOX and b, what="the extra's box in deck.yaml to change")
    assert len(box) == 4 and box[2:] == EXTRA_BOX[2:], f"size must not change: {box}"
    want_dx, want_dy = 60 * 0.75 / k, 40 * 0.75 / k              # screen px -> pt at this zoom
    slack = 5 / max(k, 0.3) + 1.0                                # the editor snaps to guides within 5 px, and rounds to 0.5 pt
    assert abs((box[0] - EXTRA_BOX[0]) - want_dx) <= slack, f"x moved by {box[0] - EXTRA_BOX[0]} pt, expected {want_dx:.1f} +- {slack:.1f} (scale {k:.3f})"
    assert abs((box[1] - EXTRA_BOX[1]) - want_dy) <= slack, f"y moved by {box[1] - EXTRA_BOX[1]} pt, expected {want_dy:.1f} +- {slack:.1f} (scale {k:.3f})"
    assert box[0] > EXTRA_BOX[0] + 20 and box[1] > EXTRA_BOX[1] + 10
    # the page redraws the extra at its new place
    poll(lambda: abs(float(el(page, "bias").evaluate("e => parseFloat(e.style.left)")) - box[0]) < 0.6, what="the extra to be redrawn at its new x")


def test_demote_to_notes(page, fx):
    open_editor(page, fx)
    goto_slide(page, "fig")
    el(page, "bias").click()
    expect(page.locator("#sel-id")).to_have_text("bias")
    page.keyboard.press("n")
    poll(lambda: not any(e.get("id") == "bias" for e in fx.slide("fig").get("extras") or []), what="the extra to leave deck.yaml")
    slide = fx.slide("fig")
    assert EXTRA_TEXT in slide["notes"], slide["notes"]
    assert slide["notes"].startswith("Walk through the figure."), "the existing notes stay"
    expect(el(page, "bias")).to_have_count(0)
    expect(page.locator("#notes")).to_have_value(re.compile(re.escape(EXTRA_TEXT)))


def test_inline_edit_writes_yaml_and_undo_redo_take_it_back(page, fx):
    open_editor(page, fx)
    goto_slide(page, "fig")
    assert fx.slide("fig")["title"] == TITLE
    watch_toasts(page)
    edit_title(page, NEW_TITLE)
    poll(lambda: fx.slide("fig")["title"] == NEW_TITLE, what=f"deck.yaml to hold the new title (now {fx.slide('fig').get('title')!r})")
    # the rest of the slide is untouched
    saved = fx.slide("fig")
    assert saved["extras"][0]["text"] == EXTRA_TEXT and saved["takeaway"]["kind"] == "question" and saved["notes"].strip() == "Walk through the figure."
    expect(page.locator('.thumb[data-id="fig"]')).to_contain_text(NEW_TITLE)
    expect(el(page, "title")).to_contain_text(NEW_TITLE)
    expect(page.locator("#undo")).to_be_enabled()
    page.keyboard.press("ControlOrMeta+z")
    poll(lambda: fx.slide("fig")["title"] == TITLE, what="Undo to restore the old title in deck.yaml")
    assert fx.yaml.read_text(encoding="utf-8") == DECK_YAML, "undo restores the exact previous file text"
    expect(el(page, "title")).to_contain_text(TITLE)
    expect(page.locator("#redo")).to_be_enabled()
    page.keyboard.press("ControlOrMeta+Shift+z")                  # and Redo
    poll(lambda: fx.slide("fig")["title"] == NEW_TITLE, what="Redo to bring the new title back")
    expect(el(page, "title")).to_contain_text(NEW_TITLE)
    assert toasts(page) == [], "an edit that worked says nothing at the bottom of the screen, nor do the undo and the redo"


def test_a_refused_edit_says_why(chromium, fx):
    """Edits that work say nothing, but one the server refuses is a red toast: here the title changed on disk while
    it was being typed, so the edit's `expect` is stale (HTTP 409) and the toast keeps the text that was not saved."""
    context = chromium.new_context(viewport={"width": 1600, "height": 1000})
    context.set_default_timeout(5000)
    errors: list[str] = []
    refused: list[tuple[int, str]] = []                            # the page fixture fails on any HTTP error; this one is the point
    context.on("weberror", lambda web_error: errors.append(f"uncaught JS error: {web_error.error}"))
    context.on("response", lambda r: refused.append((r.status, r.url.split("/", 3)[-1])) if r.status >= 400 and not r.url.endswith("/favicon.ico") else None)
    context.add_init_script(STAGE_WATCH)
    page = context.new_page()
    try:
        open_editor(page, fx)
        goto_slide(page, "fig")
        watch_toasts(page)
        start_editing(page, "title")
        outside = "Rewritten on disk while the title was being typed"
        fx.yaml.write_text(DECK_YAML.replace(TITLE, outside), encoding="utf-8")
        poll(lambda: http(fx, "/api/deck")[1]["deck"]["slides"][1]["title"] == outside, what="the server to read the outside edit")
        page.keyboard.press("ControlOrMeta+a")
        page.keyboard.type(NEW_TITLE)
        page.keyboard.press("Escape")                              # done, the text kept (Enter is a new line)
        toast = page.locator("#toasts .toast.error")
        expect(toast).to_have_count(1)
        expect(toast).to_contain_text("Not saved")
        expect(toast).to_contain_text(NEW_TITLE)
        expect(toast.locator("button")).to_have_text("Apply anyway")
        assert [kind for kind, _ in toasts(page)] == ["toast error"], "the outside edit itself is not a toast"
        assert fx.slide("fig")["title"] == outside, "a refused edit writes nothing"
        assert refused == [(409, "api/op")], refused
    finally:
        page.wait_for_timeout(100)
        context.close()
    assert not errors, "\n".join(errors)


def test_a_key_that_does_nothing_and_an_export_say_nothing(page, fx):
    """No status messages (the user's call): Cmd-Z with nothing to undo, N with no text selected and `[` at the floor
    do nothing quietly, and an export shows only on its button ("Exporting…") and as an "Open PDF" link to the file."""
    from liv import chrome
    open_editor(page, fx)
    goto_slide(page, "fig")
    watch_toasts(page)
    expect(page.locator("#undo")).to_be_disabled()
    page.keyboard.press("ControlOrMeta+z")                          # nothing to undo: no request, no "nothing to undo"
    page.keyboard.press("n")                                         # nothing selected: no "Select a text element first"
    el(page, "bias").click()
    expect(page.locator("#sel-id")).to_have_text("bias")
    for _ in range(3):                                               # 22 -> 20 -> 18, then the floor: no floor notice
        page.keyboard.press("[")
    poll(lambda: fx.slide("fig")["extras"][0]["style"]["size"] == 18, what="the extra's size to reach the floor")
    assert toasts(page) == [], "a key that did nothing, or that stopped at the floor, says nothing"
    try:
        chrome.find_browser()
    except chrome.ChromeNotFound as error:
        pytest.skip(str(error))
    expect(page.locator("#pdf")).to_be_hidden()
    page.locator("#export").click()
    expect(page.locator("#export-dialog")).to_be_visible()
    page.locator("#export-dialog-ok").click()
    expect(page.locator("#pdf")).to_be_visible(timeout=30000)
    expect(page.locator("#export")).to_have_text("Export")
    expect(page.locator("#export")).to_be_enabled()
    href = page.locator("#pdf").get_attribute("href")
    assert re.match(r"^/files/build/[^/?]+\.pdf\?v=\d+$", href), href
    with urllib.request.urlopen(fx.base + href, timeout=5) as response:
        assert response.read(5) == b"%PDF-"
    assert toasts(page, after_ms=100) == [], "an export is not a toast"
    page.locator("#export-dialog-cancel").click()


def test_present_page(page, fx):
    page.goto(fx.base + "/present")
    page.wait_for_selector("#stage .slide")
    slide = page.locator("#stage .slide")
    expect(slide).to_have_attribute("data-slide", "title")
    expect(slide).to_contain_text("Learning by watching")
    seen = []
    for expected in [("fig", "1"), ("fig", "2"), ("agenda_one", "1"), ("summary", "1")]:
        page.keyboard.press("ArrowRight")
        expect(slide).to_have_attribute("data-slide", expected[0])
        expect(slide).to_have_attribute("data-step", expected[1])
        seen.append(expected)
    assert seen[1] == ("fig", "2"), "the fig slide builds its takeaway at step 2 before the next slide"
    page.keyboard.press("ArrowLeft")
    expect(slide).to_have_attribute("data-slide", "agenda_one")


def test_print_pages(page, fx):
    page.goto(fx.base + "/print?steps=all")
    page.wait_for_selector('html[data-ready="1"]', state="attached")
    resolved = fx.resolved()
    visible = [s for s in resolved["slides"] if not s["hidden"]]
    expected = sum(s["steps"] for s in visible)
    assert expected > len(visible), "the fixture has a slide with a build, so steps and slides differ"
    assert page.locator(".page").count() == expected
    # one page per (slide, step): the slide ids come out in deck order, 'fig' twice
    order = page.locator(".page .slide").evaluate_all("els => els.map(e => e.dataset.slide + ':' + e.dataset.step)")
    assert order == ["title:1", "fig:1", "fig:2", "agenda_one:1", "summary:1"]
    # the final-step print has one page per slide
    page.goto(fx.base + "/print?steps=final")
    page.wait_for_selector('html[data-ready="1"]', state="attached")
    assert page.locator(".page").count() == len(visible)


def test_snapshot_layout(page, fx):
    page.goto(fx.base + "/snapshot")
    page.wait_for_selector('pre#layout[data-ready="1"]', state="attached")
    layout = json.loads(page.locator("pre#layout").text_content())
    assert set(SLIDE_IDS) <= set(layout["slides"]), list(layout["slides"])
    title = layout["slides"]["fig"]["elements"]["title"]
    assert title["content_h"] > 0, title
    assert title["lines"] >= 1, title
    assert title["font_pt"] == 36 and title["box"] == [48, 20, 864, 88]
    assert title["overflow"] is False
    assert layout["slides"]["fig"]["steps"] == 2
    # a figure reports the rectangle it is drawn in, inside its box
    plot = layout["slides"]["fig"]["elements"]["plot"]
    bx, by, bw, bh = plot["box"]
    dx, dy, dw, dh = plot["drawn"]
    assert dw > 0 and dh > 0 and bx - 0.01 <= dx and by - 0.01 <= dy and dx + dw <= bx + bw + 0.01 and dy + dh <= by + bh + 0.01
    # three body lines flow inside their group
    body = layout["slides"]["summary"]["elements"]
    assert all(f"body.{k}" in body for k in range(3)) and body["body.0"]["content_h"] > 0


def test_external_edit_shows_up(page, fx):
    open_editor(page, fx)
    goto_slide(page, "fig")
    expect(el(page, "title")).to_contain_text(TITLE)
    outside = "Rewritten by another editor while the page is open"
    watch_toasts(page)
    started = time.monotonic()
    fx.yaml.write_text(DECK_YAML.replace(TITLE, outside), encoding="utf-8")
    expect(el(page, "title")).to_contain_text(outside, timeout=4000)
    assert time.monotonic() - started < 3, "the watcher and the event stream should show an outside edit within about 2 s"
    expect(page.locator('.thumb[data-id="fig"]')).to_contain_text(outside)
    assert toasts(page) == [], "an outside edit shows up on the slide, with no \"deck.yaml changed on disk\" toast"
    # the editor still works on the new text: its undo history does not resurrect the old file
    assert fx.slide("fig")["title"] == outside


def test_sources_panel_shows_source_and_recipe(page, fx):
    open_editor(page, fx)
    goto_slide(page, "fig")
    expect(page.locator("#sources")).to_contain_text("plot: fixture")
    fx.yaml.write_text(DECK_YAML.replace("source: fixture}", "source: fixture, recipe: {set: {tick_w_scale: 2}}}"), encoding="utf-8")
    expect(page.locator("#sources")).to_contain_text('plot: fixture · recipe {"set":{"tick_w_scale":2}}', timeout=4000)


def test_yaml_error_becomes_a_banner_and_clears(page, fx):
    open_editor(page, fx)
    goto_slide(page, "fig")
    good = fx.yaml.read_text(encoding="utf-8")
    fx.yaml.write_text(good.replace("title: " + TITLE, "title: [" + TITLE + ": {broken"), encoding="utf-8")
    expect(page.locator("#banner")).to_be_visible(timeout=4000)
    expect(page.locator("#banner")).to_contain_text("deck.yaml does not load")
    expect(page.locator("#banner")).to_contain_text("line 17")
    expect(page.locator("#status")).to_have_text("deck.yaml has an error")
    expect(el(page, "title")).to_contain_text(TITLE)                 # the last good deck stays on screen
    fx.yaml.write_text(good, encoding="utf-8")
    expect(page.locator("#banner")).to_be_hidden(timeout=4000)
    expect(page.locator("#status")).not_to_have_text("deck.yaml has an error")


def test_present_follows_editor(page, fx):
    """The projector window follows the editor's slide and step (BroadcastChannel inside one browser)."""
    open_editor(page, fx)
    present = page.context.new_page()
    present.goto(fx.base + "/present")
    present.wait_for_selector("#stage .slide")
    slide = present.locator("#stage .slide")
    expect(slide).to_have_attribute("data-slide", "title")
    goto_slide(page, "fig")
    expect(slide).to_have_attribute("data-slide", "fig")
    expect(slide).to_have_attribute("data-step", "2")
    page.keyboard.press(",")
    expect(slide).to_have_attribute("data-step", "1")


# --- the selection record: what `liv sel` and the prompt hook give Claude Code for "this figure" ---
def _state(fx) -> dict:
    path = fx.dir / ".liv" / "state.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _record(fx, **want) -> dict:
    """Wait for state.json to hold ``want``; returns the record."""
    poll(lambda: all(_state(fx).get(k) == v for k, v in want.items()), what=f"the record to be {want}; it is {_state(fx)}")
    return _state(fx)


def test_selection_is_recorded_without_top_claude_sees_pill(page, fx):
    """A click records the selection (slide, step, element, the page and the time) in `/api/state` and updates the
    Agent panel's `Sees:` chip; the old top-bar `Claude sees:` pill is removed."""
    open_editor(page, fx)
    assert page.locator("#claude-sees").count() == 0
    assert "Claude sees:" not in page.content()
    expect(page.locator("#agent-sel")).to_have_text("Sees: p1 title")
    goto_slide(page, "fig")
    expect(page.locator("#agent-sel")).to_have_text("Sees: p2 fig")
    before = time.time()
    el(page, "plot").click()
    expect(page.locator("#agent-sel")).to_have_text("Sees: p2 fig / plot")
    rec = _record(fx, slide="fig", step=2, selection="plot")
    assert rec["tab"] and rec["n"] >= 1
    made = datetime.fromisoformat(rec["at"]).timestamp()
    assert before - 1.5 <= made <= time.time() + 0.5, "the record carries the time of the click"
    info = http(fx, "/api/state")[1]
    assert info["state"] == rec and info["open"] is True and info["pages"] == 1
    page.keyboard.press("Escape")                                    # no element: the slide alone
    expect(page.locator("#agent-sel")).to_have_text("Sees: p2 fig")
    _record(fx, slide="fig", selection=None)
    page.keyboard.press(",")                                         # the step is part of it
    assert _record(fx, slide="fig", step=1)["selection"] is None
    for path in ("/present", "/print"):
        other = page.context.new_page()
        other.goto(fx.base + path)
        other.wait_for_selector(".slide", state="attached")
        assert other.locator("#claude-sees").count() == 0 and "Claude sees" not in other.content()
        other.close()


def test_a_second_tab_and_a_rerender_do_not_overwrite_the_selection(page, fx):
    """Every open tab used to post its own slide after every deck change, so the last tab to render won, not the last
    click.  Now only the tab the user acts in records, and each tab's Agent chip reflects that record."""
    open_editor(page, fx)
    goto_slide(page, "fig")
    el(page, "plot").click()
    first = _record(fx, slide="fig", selection="plot")
    second = page.context.new_page()                                 # a second tab opens on the same slide and selection
    open_editor(second, fx)
    expect(second.locator("#stage .slide")).to_have_attribute("data-slide", "fig")
    expect(second.locator("#sel-id")).to_have_text("plot")
    expect(second.locator("#agent-sel")).to_have_text("Sees: p2 fig / plot")
    time.sleep(0.7)                                                  # longer than the post's delay
    assert _state(fx) == first, "opening a tab is not a selection"
    # an agent edits the deck: both tabs render again, neither records
    status, body = http(fx, "/api/op", {"op": "set_notes", "slide": "summary", "text": "From an agent.", "expect": ""})
    assert status == 200 and body["ok"], body
    expect(page.locator("#status")).to_be_visible()
    poll(lambda: "From an agent." in fx.yaml.read_text(encoding="utf-8"), what="the agent's edit")
    for pg in (page, second):
        pg.wait_for_function("performance.now() - window.__lastRender > 600")
    assert _state(fx) == first, "a re-render after a deck change is not a selection"
    # the user goes to the second tab and selects there: that is the record, and both tabs see it
    goto_slide(second, "summary")
    took = _record(fx, slide="summary", selection=None)
    assert took["tab"] != first["tab"] and took["n"] == first["n"] + 1
    expect(second.locator("#agent-sel")).to_have_text("Sees: p4 summary")
    expect(page.locator("#agent-sel")).to_have_text("Sees: p4 summary")
    # another deck change: the first tab, still on its figure, does not take the record back
    status, body = http(fx, "/api/op", {"op": "set_notes", "slide": "summary", "text": "Again.", "expect": "From an agent."})
    assert status == 200 and body["ok"], body
    for pg in (page, second):
        pg.wait_for_function("performance.now() - window.__lastRender > 600")
    assert _state(fx) == took
    el(page, "plot").click()                                         # until the user clicks in it again
    back = _record(fx, slide="fig", selection="plot")
    assert back["tab"] == first["tab"]
    expect(page.locator("#agent-sel")).to_have_text("Sees: p2 fig / plot")
    second.close()


def test_a_reload_keeps_the_selection_and_a_removed_element_is_cleared(page, fx):
    open_editor(page, fx)
    goto_slide(page, "fig")
    el(page, "bias").click()
    first = _record(fx, slide="fig", selection="bias")
    page.reload()
    page.wait_for_selector('#stage .slide[data-slide="fig"]')
    expect(page.locator("#sel-id")).to_have_text("bias")              # selected again: the inspector and the outline
    expect(page.locator("#overlay .sel")).to_have_count(1)
    expect(page.locator("#agent-sel")).to_have_text("Sees: p2 fig / bias")
    poll(lambda: _state(fx).get("tab") not in (None, first["tab"]), timeout=10, what="the reloaded page to take the record over")
    kept = _state(fx)
    assert (kept["slide"], kept["selection"], kept["at"]) == ("fig", "bias", first["at"]), "the same selection, made when it was made"
    # an agent removes the selected element: the page that holds the record clears it, the dead id is never passed on
    status, body = http(fx, "/api/op", {"op": "remove_element", "at": "fig/bias", "expect": EXTRA_TEXT})
    assert status == 200 and body["ok"], body
    cleared = _record(fx, slide="fig", selection=None)
    assert cleared["tab"] == kept["tab"]
    expect(page.locator("#agent-sel")).to_have_text("Sees: p2 fig")
    expect(page.locator("#overlay .sel")).to_have_count(0)


# --- regressions: each of these was a bug found while writing the tests above (all four fixed since) ---
def test_tab_while_editing_does_not_wedge_the_editor(page, fx):
    """Tab used to move the edit to the takeaway even while it is hidden at step 1; a hidden element cannot take focus,
    so the editor kept "editing" and ignored every click, Escape and slide change until the page was reloaded."""
    open_editor(page, fx)
    goto_slide(page, "fig")
    page.keyboard.press(",")                                         # step 1 so takeaway is hidden
    start_editing(page, "title")
    page.keyboard.press("Tab")
    page.keyboard.press("Escape")
    page.locator('.thumb[data-id="summary"]').click()
    expect(page.locator("#stage .slide")).to_have_attribute("data-slide", "summary", timeout=2000)


def test_shift_s_splits_body_into_steps(page, fx):
    """The shortcut compared `e.key === "s"` together with shiftKey, but a real Shift+S arrives as key "S"."""
    open_editor(page, fx)
    goto_slide(page, "summary")
    page.keyboard.press("Shift+S")
    poll(lambda: [line.get("step") if isinstance(line, dict) else 1 for line in fx.slide("summary")["body"]] == [1, 2, 3], timeout=3, what="the body lines to get steps 1, 2, 3")


def test_op_refused_while_deck_yaml_is_broken(fx):
    """An op posted while deck.yaml did not parse was applied to the last good deck and overwrote the broken file."""
    good = fx.yaml.read_text(encoding="utf-8")
    broken = good.replace("title: " + TITLE, "title: [" + TITLE + ": {broken")
    fx.yaml.write_text(broken, encoding="utf-8")
    poll(lambda: http(fx, "/api/deck")[1]["error"], what="the server to notice the YAML error")
    status, body = http(fx, "/api/op", {"op": "set_hidden", "slide": "fig", "hidden": True})
    assert fx.yaml.read_text(encoding="utf-8") == broken, "the broken file must be left alone for its author to fix"
    assert status == 409 and body["ok"] is False, (status, body)


def test_first_layout_post_does_not_bump_the_revision(page, fx):
    """The first measured layout always bumped the revision (the last pushed lint started as None), so every editor
    rebuilt its stage about 0.6 s after load and could swallow a click or the start of a drag."""
    rev = fx.bg.session.rev.rev
    page.goto(fx.base + "/")
    page.wait_for_selector("#stage .slide")
    poll(lambda: (fx.dir / ".liv" / "layout.json").exists(), what="the editor to post its measured layout")
    time.sleep(0.3)
    assert fx.bg.session.rev.rev == rev, "the lint did not change, so the page should not be told to redraw"


def _remove_takeaway(fx) -> None:
    status, body = http(fx, "/api/op", {"op": "set_takeaway", "slide": "fig", "text": "", "expect": "Does the monkey weigh the other's evidence?"})
    assert status == 200 and body["ok"], (status, body)


def test_side_holds_properties_and_notes_and_no_takeaway_placeholder(page, fx):
    """The right column holds the inspector and the notes only (the lint pane is a column of its own, closed until the
    top-bar count opens it), and a figure slide without a takeaway shows no empty "So what?" box: the takeaway is
    optional and the slide menu adds it."""
    open_editor(page, fx)
    goto_slide(page, "fig")
    _remove_takeaway(fx)
    poll(lambda: "takeaway" not in fx.slide("fig"), what="the takeaway to leave deck.yaml")
    expect(el(page, "takeaway")).to_have_count(0)
    expect(page.locator("#side h3")).to_have_count(2)
    expect(page.locator("#side h3").first).to_contain_text("Properties")
    expect(page.locator("#side h3").last).to_contain_text("Speaker notes")
    expect(page.locator("#side #lint-pane, #side .lpn-item")).to_have_count(0)
    expect(page.locator("#lint-pane")).to_be_hidden()
    expect(page.locator("#overlay .placeholder")).to_have_count(0)
    expect(page.locator("#lint-sum")).to_be_visible()         # the deck-wide count stays in the top bar


SMALL_BIAS = DECK_YAML.replace("style: {size: 22}", "style: {size: 14}")      # min_pt: 14 pt is under the 18 pt floor
LONG_BIAS = DECK_YAML.replace(f"text: {EXTRA_TEXT}, box: {EXTRA_BOX}", "text: " + " ".join(["word"] * 33) + ", box: [600, 200, 220, 40]")


def lint_pop(pg):
    return pg.locator("#lint-pop")


def test_a_click_on_a_lint_dot_says_what_the_finding_is(page, fx):
    """The dot is a button: it selects the element and opens a note beside it with the rule, the message and the fix;
    the note survives a rebuild of the stage, the dot stays clickable under the selection's handles, the note closes on
    Esc, on a second click and on a click elsewhere, and its fix button posts the finding's own op."""
    open_editor(page, fx)
    goto_slide(page, "fig")
    expect(page.locator("#overlay .lint-dot")).to_have_count(0)
    fx.yaml.write_text(SMALL_BIAS, encoding="utf-8")
    dot = page.locator('#overlay .lint-dot[data-el="bias"]')
    expect(dot).to_have_count(1, timeout=4000)
    expect(dot).to_have_class(re.compile(r"\berror\b"))
    pop = lint_pop(page)
    expect(pop).to_be_hidden()
    dot.click()
    expect(page.locator("#sel-id")).to_have_text("bias")                         # a click still selects the element
    expect(pop).to_be_visible()
    expect(pop).to_contain_text("1 finding on bias")
    expect(pop.locator(".lp-level")).to_have_text("error")
    expect(pop.locator(".lp-rule")).to_have_text("min_pt")
    expect(pop.locator(".lp-msg")).to_have_text("14 pt is below the 18 pt floor; reset the style (the type never shrinks to fit)")
    expect(pop.locator("[data-fix]")).to_have_text("Reset the size of bias")
    # next to the dot and inside the window
    box, d, size = pop.bounding_box(), dot.bounding_box(), page.viewport_size
    assert 0 <= box["x"] and box["x"] + box["width"] <= size["width"] and 0 <= box["y"] and box["y"] + box["height"] <= size["height"], box
    assert abs((box["x"] + 24) - (d["x"] + d["width"] / 2)) < 30 and 0 < box["y"] - (d["y"] + d["height"]) < 30, (box, d)
    # the selection's resize handle does not bury the dot: a click at its centre reaches the dot
    assert page.evaluate("([x, y]) => document.elementFromPoint(x, y).classList.contains('lint-dot')", [d["x"] + d["width"] / 2, d["y"] + d["height"] / 2])
    # a deck event rebuilds the stage, the filmstrip and the slide menu; the note is still there
    fx.yaml.write_text(SMALL_BIAS.replace("Walk through the figure.", "Walk through the figure, slowly."), encoding="utf-8")
    expect(page.locator("#notes")).to_have_value("Walk through the figure, slowly.", timeout=4000)
    expect(pop).to_be_visible()
    expect(pop.locator(".lp-msg")).to_have_count(1)
    page.keyboard.press("Escape")
    expect(pop).to_be_hidden()
    expect(page.locator("#sel-id")).to_have_text("bias")                          # Esc closed the note, not the selection
    dot.click()
    expect(pop).to_be_visible()
    dot.click()                                                                   # the dot toggles it
    expect(pop).to_be_hidden()
    dot.click()
    expect(pop).to_be_visible()
    page.locator("#stage-box").click(position={"x": 30, "y": 400})                # a click anywhere else closes it
    expect(pop).to_be_hidden()
    dot.click()
    pop.locator("[data-close]").click()
    expect(pop).to_be_hidden()
    # the fix is the op the finding carries; afterwards the dot, the badge and the note are gone
    dot.click()
    pop.locator("[data-fix]").click()
    poll(lambda: "size" not in (fx.slide("fig")["extras"][0].get("style") or {}), what="the fix to reach deck.yaml")
    expect(pop).to_be_hidden()
    expect(page.locator("#overlay .lint-dot")).to_have_count(0)
    expect(page.locator("#slide-badges [data-lint]")).to_have_count(0)


def test_the_slide_badge_lists_every_finding_and_a_finding_is_listed_once(page, fx):
    """The error / warning badge above the stage opens the same note for the whole slide, so a finding with no element
    (the word budget) is readable too. An overflow the editor measured and the server then repeated is one finding:
    one dot, one line in the note, one count."""
    open_editor(page, fx)
    goto_slide(page, "fig")
    fx.yaml.write_text(LONG_BIAS, encoding="utf-8")
    badge, warning = page.locator('#slide-badges [data-lint="error"]'), page.locator('#slide-badges [data-lint="warning"]')
    expect(badge).to_have_text("1 error", timeout=4000)                         # the overflow on bias
    expect(warning).to_have_text("1 warning")                                     # 33 words on a figure slide
    poll(lambda: any(l["rule"] == "overflow" for l in http(fx, "/api/deck")[1]["lint"]), what="the server to repeat the overflow")
    page.wait_for_timeout(300)
    expect(badge).to_have_text("1 error")
    expect(page.locator("#lint-sum")).to_have_text("1 error · 1 warning")
    expect(page.locator("#overlay .lint-dot")).to_have_count(1)                   # words has no element, so no dot
    badge.click()
    pop = lint_pop(page)
    expect(pop).to_be_visible()
    expect(pop).to_contain_text("2 findings on slide fig")
    expect(pop.locator(".lp-rule")).to_have_text(["overflow", "words"])           # errors first
    expect(pop.locator(".lp-level")).to_have_text(["error", "warning"])
    expect(pop.locator(".lp-on")).to_have_text(["bias"])
    expect(pop.locator(".lp-msg").nth(1)).to_contain_text("words on the audience layer")
    expect(pop.locator("[data-fix]")).to_have_text(["Move bias to the notes", "Move bias to the notes"])
    box, b = pop.bounding_box(), badge.bounding_box()
    assert 0 < box["y"] - (b["y"] + b["height"]) < 30, (box, b)                  # just under the badge
    warning.click()                                                               # the other badge moves it, it does not close it
    expect(pop).to_be_visible()
    warning.click()
    expect(pop).to_be_hidden()
    badge.click()
    expect(pop).to_be_visible()
    goto_slide(page, "title")                                                     # another slide: closed
    expect(pop).to_be_hidden()
    goto_slide(page, "fig")
    expect(pop).to_be_hidden()
    page.locator('#overlay .lint-dot[data-el="bias"]').click()                    # the dot lists its own element's findings
    expect(pop).to_contain_text("1 finding on bias")
    expect(pop.locator(".lp-rule")).to_have_text("overflow")
    pop.locator("[data-fix]").click()
    poll(lambda: not any(e.get("id") == "bias" for e in fx.slide("fig").get("extras") or []), what="the extra to leave deck.yaml")
    assert "word word" in fx.slide("fig")["notes"]
    expect(pop).to_be_hidden()


PANE_DECK = DECK_YAML.replace(                       # min_pt on fig/bias, words on fig (no element), a label title on fig2
    f"text: {EXTRA_TEXT}, box: {EXTRA_BOX}, style: {{size: 22}}",
    "text: " + " ".join(["word"] * 33) + ", box: [560, 120, 380, 330], style: {size: 14}",
).replace("  - id: agenda_one\n", f"  - id: fig2\n    template: figure\n    title: A label\n    figures:\n"
          f"      - {{id: plot2, src: figures/{IMAGES[1]}, source: fixture}}\n  - id: agenda_one\n")


def test_the_lint_count_opens_a_pane_whose_findings_show_on_their_slides(page, fx):
    """The top-bar count is a button: it opens a pane beside the stage (which refits) listing every error and warning by
    slide, errors first. A click on one goes to its slide, selects its element and rings it (the whole slide for a
    finding of the slide); the ring survives a rebuild, a click on the canvas, Esc or another slide clears it and
    leaves the pane open, and the pane's × (or the count again) closes it. A fix in the pane posts the finding's op."""
    open_editor(page, fx)
    expect(page.locator("#stage .slide")).to_have_attribute("data-slide", "title")
    fx.yaml.write_text(PANE_DECK, encoding="utf-8")
    count, pane = page.locator("#lint-sum"), page.locator("#lint-pane")
    expect(count).to_have_text("1 error · 2 warnings", timeout=4000)
    expect(pane).to_be_hidden()
    expect(count).to_have_attribute("aria-expanded", "false")
    w_closed = page.locator("#stage-box").bounding_box()["width"]
    count.click()
    expect(pane).to_be_visible()
    expect(count).to_have_attribute("aria-expanded", "true")
    expect(page.locator("#side")).to_be_visible()                                # beside Properties, not over it
    assert pane.bounding_box()["x"] + pane.bounding_box()["width"] <= page.locator("#side").bounding_box()["x"] + 1
    poll(lambda: page.locator("#stage-box").bounding_box()["width"] < w_closed, what="the stage to refit beside the pane")
    expect(page.locator("#lint-pane-count")).to_have_text("1 error · 2 warnings")
    items = pane.locator(".lpn-item")
    expect(items).to_have_count(3)
    expect(pane.locator(".lpn-slide .mono")).to_have_text(["fig", "fig2"])        # deck order
    expect(items.locator(".lp-rule")).to_have_text(["min_pt", "words", "label_not_claim"])   # errors first on a slide
    expect(items.locator(".lp-level")).to_have_text(["error", "warning", "warning"])
    expect(items.first.locator(".lp-on")).to_have_text("bias")
    expect(items.nth(1).locator(".lp-on")).to_have_count(0)                       # words: a finding of the slide
    expect(items.first.locator("[data-fix]")).to_have_text("Reset the size of bias")
    # a finding of an element: its slide, the element selected and ringed
    items.first.locator(".lp-msg").click()
    expect(page.locator("#stage .slide")).to_have_attribute("data-slide", "fig")
    expect(page.locator("#sel-id")).to_have_text("bias")
    mark = page.locator("#overlay .lint-mark")
    expect(mark).to_have_count(1)
    expect(mark).to_have_class(re.compile(r"\berror\b"))
    expect(mark.locator(".lint-mark-tag")).to_have_text("error · min_pt")
    expect(items.first).to_have_class(re.compile(r"\bis-marked\b"))
    m, b = mark.bounding_box(), el(page, "bias").bounding_box()
    assert m["x"] < b["x"] and m["y"] < b["y"] and m["x"] + m["width"] > b["x"] + b["width"] and m["y"] + m["height"] > b["y"] + b["height"], (m, b)
    assert m["width"] - b["width"] < 20 and m["height"] - b["height"] < 20, (m, b)  # round it, not round the slide
    # a deck event rebuilds the stage: the ring is still there
    rebuilt = PANE_DECK.replace("Walk through the figure.", "Walk through the figure, slowly.")
    fx.yaml.write_text(rebuilt, encoding="utf-8")
    expect(page.locator("#notes")).to_have_value("Walk through the figure, slowly.", timeout=4000)
    expect(mark).to_have_count(1)
    # a click on the canvas clears the ring; the pane stays open
    page.locator("#stage-box").click(position={"x": 30, "y": 400})
    expect(mark).to_have_count(0)
    expect(pane).to_be_visible()
    expect(pane.locator(".lpn-item.is-marked")).to_have_count(0)
    # another slide's finding: that slide, its title selected and ringed; Esc clears the ring
    items.nth(2).click()
    expect(page.locator("#stage .slide")).to_have_attribute("data-slide", "fig2")
    expect(page.locator("#sel-id")).to_have_text("title")
    expect(mark.locator(".lint-mark-tag")).to_have_text("warning · label_not_claim")
    expect(items.nth(2)).to_have_class(re.compile(r"\bis-marked\b"))
    page.keyboard.press("Escape")
    expect(mark).to_have_count(0)
    expect(page.locator("#sel-id")).to_have_text("title")                         # Esc took the ring, not the selection
    # a finding of the slide (↑ from the one after it in the list): the whole slide ringed; another slide clears it
    items.nth(2).focus()
    page.keyboard.press("ArrowUp")
    expect(page.locator("#stage .slide")).to_have_attribute("data-slide", "fig")
    expect(page.locator("#overlay .lint-mark.whole")).to_have_count(1)
    expect(items.nth(1)).to_have_class(re.compile(r"\bis-marked\b"))
    page.wait_for_timeout(300)
    assert fx.yaml.read_text(encoding="utf-8") == rebuilt                         # the arrow moved in the list, nudged nothing
    s_box, m = page.locator("#stage-box").bounding_box(), mark.bounding_box()
    assert abs(s_box["width"] - m["width"]) < 2 and abs(s_box["height"] - m["height"]) < 2, (s_box, m)
    goto_slide(page, "title")
    expect(mark).to_have_count(0)
    # × closes the pane, clears the ring, and the stage takes the room back
    items.first.click()
    expect(mark).to_have_count(1)
    page.locator("#lint-pane-close").click()
    expect(pane).to_be_hidden()
    expect(mark).to_have_count(0)
    expect(count).to_have_attribute("aria-expanded", "false")
    poll(lambda: abs(page.locator("#stage-box").bounding_box()["width"] - w_closed) < 1, what="the stage to take the room back")
    # the count opens it again; a fix in it posts the finding's op and the finding leaves the list
    count.click()
    expect(items).to_have_count(3)
    items.first.locator("[data-fix]").click()
    poll(lambda: "size" not in (fx.slide("fig")["extras"][0].get("style") or {}), what="the fix to reach deck.yaml")
    expect(items).to_have_count(2)
    expect(count).to_have_text("2 warnings")
    expect(mark).to_have_count(0)
    count.click()                                                                 # the count toggles it
    expect(pane).to_be_hidden()


def test_dismiss_and_restore_lint_from_pane_and_popover(page, fx):
    """Dismissing a lint finding from the lint pane or element popover persists in deck.yaml, survives benign edits to
    the offending element, can be restored from the Dismissed drawer, and re-surfaces if the finding worsens."""
    open_editor(page, fx)
    fx.yaml.write_text(PANE_DECK, encoding="utf-8")
    count, pane = page.locator("#lint-sum"), page.locator("#lint-pane")
    expect(count).to_have_text("1 error · 3 warnings", timeout=4000)
    count.click()
    expect(pane).to_be_visible()
    items = pane.locator(".lpn-item")
    expect(items).to_have_count(4)

    # Dismiss the min_pt error on `bias` from the lint pane
    items.first.locator("[data-dismiss]").click()
    poll(lambda: len(fx.slide("fig").get("lint_dismissed") or []) == 1, what="dismissal to reach deck.yaml")
    expect(items).to_have_count(3)
    expect(count).to_have_text("3 warnings")
    expect(pane.locator(".lpn-dismissed > summary")).to_have_text("Dismissed (1)")

    # Editing the offending element's text keeps the dismissal active
    status, body = http(fx, "/api/op", {"op": "set_text", "at": "fig/bias", "text": "edited bias wording"})
    assert status == 200 and body["ok"], body
    expect(count).to_have_text("1 warning")                       # words warning cleared by shorter text; min_pt stays dismissed
    expect(pane.locator(".lpn-dismissed > summary")).to_have_text("Dismissed (1)")

    # Lowering font size further (14 -> 10) re-surfaces the dismissed min_pt error
    status, body = http(fx, "/api/op", {"op": "set_style", "at": "fig/bias", "style": {"size": 10}})
    assert status == 200 and body["ok"], body
    expect(count).to_have_text("1 error · 1 warning")
    expect(pane.locator(".lpn-dismissed")).to_have_count(0)

    # Raising font size back to 14 returns it to dismissed, then restore from the Dismissed drawer
    status, body = http(fx, "/api/op", {"op": "set_style", "at": "fig/bias", "style": {"size": 14}})
    assert status == 200 and body["ok"], body
    expect(count).to_have_text("1 warning")
    expect(pane.locator(".lpn-dismissed > summary")).to_have_text("Dismissed (1)")
    pane.locator(".lpn-dismissed > summary").click()
    expect(pane.locator(".lpn-dismissed-item")).to_have_count(1)
    pane.locator(".lpn-dismissed-item [data-restore]").click()
    poll(lambda: not fx.slide("fig").get("lint_dismissed"), what="restore to clear lint_dismissed")
    expect(count).to_have_text("1 error · 1 warning")
    expect(pane.locator(".lpn-dismissed")).to_have_count(0)

    # Also dismiss directly from the element's lint popover on the slide
    count.click()
    goto_slide(page, "fig")
    page.locator('#overlay .lint-dot[data-el="bias"]').click()
    pop = page.locator("#lint-pop")
    expect(pop).to_be_visible()
    pop.locator("[data-dismiss]").click()
    poll(lambda: len(fx.slide("fig").get("lint_dismissed") or []) == 1, what="popover dismissal to reach deck.yaml")
    expect(pop).to_be_hidden()
    expect(page.locator('#overlay .lint-dot[data-el="bias"]')).to_have_count(0)
    expect(count).to_have_text("1 warning")


def test_add_takeaway_from_the_slide_menu(page, fx):
    open_editor(page, fx)
    order = page.locator("#slide-head [data-act]").evaluate_all("els => els.map(e => e.dataset.act)")
    assert order[:2] == ["insert-text", "insert-takeaway"], order            # next to + text
    button = page.locator('#slide-head [data-act="insert-takeaway"]')
    expect(button).to_have_text("+ takeaway")
    expect(button).to_be_disabled()                                           # the title slide has no takeaway bar
    goto_slide(page, "summary")
    expect(button).to_be_disabled()                                           # nor does a text slide
    goto_slide(page, "fig")
    expect(button).to_be_disabled()                                           # this one already has its takeaway
    assert "already has" in button.get_attribute("title")
    _remove_takeaway(fx)
    expect(button).to_be_enabled()
    button.click()
    poll(lambda: fx.slide("fig").get("takeaway") == "So what…", what="the takeaway to be added to deck.yaml")
    page.wait_for_selector('#stage .el.editing[data-el="takeaway"]')          # opened for typing, like + text
    page.keyboard.press("ControlOrMeta+a")
    page.keyboard.type("Evidence is weighed, not counted")
    page.keyboard.press("Escape")
    poll(lambda: fx.slide("fig").get("takeaway") == "Evidence is weighed, not counted", what="the typed takeaway on disk")
    expect(button).to_be_disabled()


def _several(fx) -> None:
    """A free slide `many` (the fifth) with three texts, an arrow and a thin bar off the half-point grid (as an imported
    deck has them), written before the editor opens."""
    status, body = http(fx, "/api/op", {"op": "add_slide", "after": "summary", "slide": {"id": "many", "template": "free", "title": "Several at once"}})
    assert status == 200 and body["ok"], body
    for element in ({"id": "a", "type": "text", "text": "Alpha", "box": [100, 150, 200, 40], "style": {"size": 22}},
                    {"id": "b", "type": "text", "text": "Beta", "box": [400, 150, 200, 40], "style": {"size": 22}},
                    {"id": "go", "type": "arrow", "from": [100, 300], "to": [300, 350]},
                    {"id": "bar", "type": "rect", "box": BAR, "style": {"fill": "#333333"}},
                    {"id": "c", "type": "text", "text": "Gamma", "box": [600, 400, 200, 40], "style": {"size": 22}}):
        status, body = http(fx, "/api/op", {"op": "add_element", "slide": "many", "element": element})
        assert status == 200 and body["ok"], body


BAR = [100.37, 230.12, 200, 3]


def _extras(fx) -> dict:
    return {e["id"]: e for e in fx.slide("many").get("extras") or []}


def _screen(pg, x_pt: float, y_pt: float) -> tuple[float, float]:
    """Where a point of the slide (pt) is on the screen (px)."""
    box = pg.locator("#stage-box").bounding_box()
    k = stage_scale(pg)
    return box["x"] + x_pt / 0.75 * k, box["y"] + y_pt / 0.75 * k


def test_a_drag_across_the_stage_selects_several_and_they_move_and_go_together(page, fx):
    """A drag that starts on empty stage draws a rectangle; what has a part in it is selected (Claude sees the
    ids). Arrows and a drag of any of them move them all, Delete removes them all: each is one op list, so one Cmd-Z
    puts all of it back. Shift-click adds or drops one; a click on empty stage selects none."""
    _several(fx)
    open_editor(page, fx)
    goto_slide(page, "many")
    settle(page, fx)
    x0, y0 = _screen(page, 80, 130)
    x1, y1 = _screen(page, 620, 370)
    assert page.evaluate(f"!document.elementFromPoint({x0}, {y0}).closest('.el')"), "the drag starts off every element"
    page.mouse.move(x0, y0)
    page.mouse.down()
    page.mouse.move((x0 + x1) / 2, (y0 + y1) / 2, steps=5)
    expect(page.locator("#overlay .marquee")).to_have_count(1)
    page.mouse.move(x1, y1, steps=5)
    page.mouse.up()
    expect(page.locator("#overlay .marquee")).to_have_count(0)
    expect(page.locator("#sel-id")).to_have_text("4 elements")             # c is outside the rectangle
    expect(page.locator("#overlay .sel.many")).to_have_count(4)
    expect(page.locator("#overlay .handle")).to_have_count(0)
    expect(page.locator("#agent-sel")).to_have_text("Sees: p5 many / 4 elements")
    rec = _record(fx, slide="many", selection=None, selections=["a", "b", "go", "bar"])
    assert rec["tab"]

    page.keyboard.press("Shift+ArrowRight")                                # all four, 10 pt
    poll(lambda: _extras(fx)["a"]["box"][0] == 110 and _extras(fx)["b"]["box"][0] == 410 and _extras(fx)["go"]["from"] == [110, 300],
         what="the four to move 10 pt right together")
    assert _extras(fx)["bar"]["box"] == [110.37, 230.12, 200, 3], "moved as it is: not rounded, not made 8 pt tall"
    assert _extras(fx)["c"]["box"] == [600, 400, 200, 40]
    nudged = _extras(fx)

    bx, by = _screen(page, 500, 170)                                       # drag b: the others come along
    page.mouse.move(bx, by)
    page.mouse.down()
    page.mouse.move(bx + 60, by + 40, steps=10)
    page.mouse.up()
    poll(lambda: _extras(fx)["b"]["box"] != nudged["b"]["box"], what="the drag to be written")
    moved = _extras(fx)
    dx, dy = moved["b"]["box"][0] - nudged["b"]["box"][0], moved["b"]["box"][1] - nudged["b"]["box"][1]
    assert dx > 20 and dy > 10, (dx, dy)
    assert [moved["a"]["box"][0] - nudged["a"]["box"][0], moved["a"]["box"][1] - nudged["a"]["box"][1]] == [dx, dy]
    assert moved["a"]["box"][2:] == [200, 40] and moved["b"]["box"][2:] == [200, 40] and moved["bar"]["box"][2:] == [200, 3]
    assert [round(moved["bar"]["box"][0] - nudged["bar"]["box"][0], 2), round(moved["bar"]["box"][1] - nudged["bar"]["box"][1], 2)] == [dx, dy]
    for end in ("from", "to"):
        assert [moved["go"][end][0] - nudged["go"][end][0], moved["go"][end][1] - nudged["go"][end][1]] == [dx, dy]
    assert moved["c"] == nudged["c"]
    expect(page.locator("#sel-id")).to_have_text("4 elements")             # still all four
    page.keyboard.press("ControlOrMeta+z")                                 # one undo: the whole drag
    poll(lambda: _extras(fx) == nudged, what="one undo to put all four back where the arrow keys left them")

    page.keyboard.press("Shift+ArrowLeft")                                 # back to where they were made, for clicking
    poll(lambda: _extras(fx)["a"]["box"][0] == 100, what="the nudge back")
    settle(page, fx)
    cx, cy = _screen(page, 700, 420)
    page.keyboard.down("Shift")
    page.mouse.click(cx, cy)                                               # Shift-click: c joins
    page.keyboard.up("Shift")
    expect(page.locator("#sel-id")).to_have_text("5 elements")
    ax, ay = _screen(page, 200, 170)
    page.keyboard.down("Shift")
    page.mouse.click(ax, ay)                                               # and a leaves
    page.keyboard.up("Shift")
    expect(page.locator("#sel-id")).to_have_text("4 elements")
    _record(fx, slide="many", selection=None, selections=["b", "go", "bar", "c"])

    before = fx.yaml.read_text(encoding="utf-8")
    page.keyboard.press("Backspace")                                       # all four go, a stays
    poll(lambda: set(_extras(fx)) == {"a"}, what="b, the arrow, the bar and c to leave deck.yaml")
    expect(page.locator("#sel-id")).to_have_text("")
    page.keyboard.press("ControlOrMeta+z")
    poll(lambda: fx.yaml.read_text(encoding="utf-8") == before, what="one undo to bring all four back")

    settle(page, fx)
    page.keyboard.down("Shift")
    page.mouse.click(ax, ay)
    page.mouse.click(bx, by)
    page.keyboard.up("Shift")
    expect(page.locator("#sel-id")).to_have_text("2 elements")
    _record(fx, slide="many", selection=None, selections=["a", "b"])
    page.reload()                                                          # a reload keeps both
    page.wait_for_selector('#stage .slide[data-slide="many"]')
    expect(page.locator("#sel-id")).to_have_text("2 elements")
    expect(page.locator("#overlay .sel.many")).to_have_count(2)
    settle(page, fx)
    if page.locator("#panel-notes").get_attribute("open") is None:
        page.locator("#panel-notes summary").click()
    page.locator("#notes").click()
    page.mouse.click(*_screen(page, 480, 260))                             # empty stage: nothing selected
    expect(page.locator("#sel-id")).to_have_text("")
    assert page.evaluate("document.activeElement === document.body"), "a click on the stage takes the focus from the notes"
    _record(fx, slide="many", selection=None, selections=None)
    page.mouse.move(*_screen(page, 480, 260))                              # a corner of c in the rectangle is enough
    page.mouse.down()
    page.mouse.move(*_screen(page, 650, 420), steps=6)
    page.mouse.up()
    expect(page.locator("#sel-id")).to_have_text("c")
    page.mouse.move(*_screen(page, 350, 210))                              # the right ends of the bar and the arrow
    page.mouse.down()
    page.mouse.move(*_screen(page, 250, 320), steps=6)
    page.mouse.up()
    expect(page.locator("#sel-id")).to_have_text("2 elements")
    _record(fx, slide="many", selection=None, selections=["go", "bar"])
    page.keyboard.down("Shift")                                            # Shift: and the corner of b, added
    page.mouse.move(*_screen(page, 350, 210))
    page.mouse.down()
    page.mouse.move(*_screen(page, 420, 180), steps=6)
    page.mouse.up()
    page.keyboard.up("Shift")
    expect(page.locator("#sel-id")).to_have_text("3 elements")
    _record(fx, slide="many", selection=None, selections=["b", "go", "bar"])


def test_enter_starts_a_new_line_in_a_text_box(page, fx):
    """Enter in a text box is a new line, and the edit goes on; Esc, Cmd/Ctrl-Enter or a click outside ends it and
    keeps the text (Esc used to throw it away, and Enter used to end the edit). Ctrl-Z, or Cmd-Z, backs the whole edit
    out while it is going on, and undoes it right after it ended (the user: "cancel: use ctrl-z")."""
    open_editor(page, fx)
    goto_slide(page, "fig")
    settle(page, fx)
    start_editing(page, "title")
    page.keyboard.press("End")
    page.keyboard.press("Enter")
    page.keyboard.type("in two lines")
    expect(page.locator('#stage .el.editing[data-el="title"]')).to_have_count(1)      # still editing
    assert fx.slide("fig")["title"] == TITLE
    page.keyboard.press("Escape")
    poll(lambda: fx.slide("fig")["title"] == TITLE + "\nin two lines", what="the title with its line break on disk")
    assert f'title: "{TITLE}\\nin two lines"' in fx.yaml.read_text(encoding="utf-8")
    expect(page.locator('#stage .el.editing')).to_have_count(0)
    expect(el(page, "title").locator(".txt")).to_have_text(TITLE + "\nin two lines")
    lines = page.evaluate("""() => { const t = document.querySelector('#stage .el[data-el="title"] .txt');
        return Math.round(t.offsetHeight / parseFloat(getComputedStyle(t).lineHeight)); }""")
    assert lines >= 2, lines                                                        # drawn as a line break
    before = fx.yaml.read_text(encoding="utf-8")
    start_editing(page, "title")                                                    # opened and closed: nothing written
    page.keyboard.press("Escape")
    page.wait_for_timeout(400)
    assert fx.yaml.read_text(encoding="utf-8") == before
    for key in ("Control+z", "Meta+z"):                                             # Ctrl-Z on the Mac too, and Cmd-Z
        start_editing(page, "title")
        page.keyboard.press("End")
        page.keyboard.press("Enter")
        page.keyboard.type("not this")
        page.keyboard.press(key)                                                    # the whole edit, not the last word
        expect(page.locator('#stage .el.editing')).to_have_count(0)
        expect(el(page, "title").locator(".txt")).to_have_text(TITLE + "\nin two lines")
        page.wait_for_timeout(300)
        assert fx.yaml.read_text(encoding="utf-8") == before, key
    start_editing(page, "title")                                                    # Esc, then Ctrl-Z at once: undone
    page.keyboard.press("End")
    page.keyboard.type(" again")
    page.keyboard.press("Escape")
    page.keyboard.press("Control+z")
    page.wait_for_timeout(500)
    assert fx.slide("fig")["title"] == TITLE + "\nin two lines"                     # that edit, not the one before
    page.wait_for_function("performance.now() - window.__lastRender > 250")
    start_editing(page, "bias")                                                     # a text box of the slide's own
    page.keyboard.press("End")
    page.keyboard.press("Shift+Enter")                                              # Shift-Enter is a new line too
    page.keyboard.type("and others")
    page.keyboard.press("Enter")
    page.keyboard.type("too")
    page.keyboard.press("ControlOrMeta+Enter")
    poll(lambda: fx.slide("fig")["extras"][0]["text"] == f"{EXTRA_TEXT}\nand others\ntoo", what="the box's three lines")
    start_editing(page, "cite")
    page.keyboard.press("End")
    page.keyboard.press("Enter")
    page.keyboard.type("and 2017")
    page.mouse.click(5, 5)                                                          # a click outside: done, kept
    poll(lambda: fx.slide("fig")["cite"] == "Gadagkar et al., 2016\nand 2017", what="the cite with its line break")


def test_enter_in_a_bullet_starts_a_new_bullet(page, fx):
    """Enter in a bullet edited alone makes a new bullet below it with the caret in it, and its text is typed at once
    (the user: "enter should create new bullet and edit text"): no outline around the box, the line being typed tinted,
    and when done that bullet is the selection, so a click on a bullet edits that bullet as before. The bullets are
    written once (set_body), Ctrl-Z backs them all out; in the middle of a bullet Enter splits it. Shift-Enter is a
    line break inside the bullet, and opening and closing the box's editor keeps it."""
    open_editor(page, fx)
    goto_slide(page, "summary")
    settle(page, fx)
    before = fx.yaml.read_text(encoding="utf-8")
    start_editing(page, "body.1")                                                   # Ctrl-Z: all of it backed out
    page.keyboard.press("End")
    page.keyboard.press("Enter")
    page.keyboard.type("Not this one")
    page.keyboard.press("Control+z")
    expect(page.locator("#stage .el-group.body-edit")).to_have_count(0)
    page.wait_for_timeout(300)
    assert fx.yaml.read_text(encoding="utf-8") == before
    expect(page.locator('#stage .el-group[data-el="body"] .el-text')).to_have_text(["First point", "Second point", "Third point"])
    expect(page.locator("#sel-id")).to_have_text("body.1")
    start_editing(page, "body.1")
    page.keyboard.press("End")
    page.keyboard.press("Enter")
    page.wait_for_selector("#stage .el-group.body-edit.lines")
    assert page.evaluate("getComputedStyle(document.querySelector('#stage .el-group.body-edit')).outlineStyle") == "none"
    page.keyboard.type("Between")
    expect(page.locator("#stage .bline")).to_have_count(4)
    expect(page.locator("#stage .bline.cur")).to_have_text("Between")              # the line being typed, tinted
    page.keyboard.press("Escape")
    poll(lambda: fx.slide("summary")["body"] == ["First point", "Second point", "Between", "Third point"], what="the new bullet")
    expect(page.locator("#stage .el-group.body-edit")).to_have_count(0)
    expect(page.locator("#sel-id")).to_have_text("body.2")                         # the new bullet, not the box
    page.wait_for_function("performance.now() - window.__lastRender > 250")
    el(page, "body.0").click()                                                      # a click on a bullet: selects it
    expect(page.locator("#sel-id")).to_have_text("body.0")
    expect(page.locator("#stage .el.editing")).to_have_count(0)
    el(page, "body.0").click()                                                      # again: edits that bullet, alone
    page.wait_for_selector('#stage .el.editing[data-el="body.0"]')
    expect(page.locator("#stage .el-group.body-edit")).to_have_count(0)
    page.keyboard.press("Home")                                                     # Enter in the middle: two bullets
    for _ in range(len("First")):
        page.keyboard.press("ArrowRight")
    page.keyboard.press("Enter")
    page.wait_for_selector("#stage .el-group.body-edit.lines")
    page.keyboard.press("End")                                                      # the caret was at the start of " point"
    page.keyboard.press("Enter")                                                    # and Enter goes on making bullets
    page.keyboard.type("Inserted")
    page.keyboard.press("ControlOrMeta+Enter")
    poll(lambda: fx.slide("summary")["body"] == ["First", "point", "Inserted", "Second point", "Between", "Third point"],
         what="the bullet split at the caret")
    expect(page.locator("#sel-id")).to_have_text("body.2")
    start_editing(page, "body.5")                                                   # Shift-Enter: a line break in it
    page.keyboard.press("End")
    page.keyboard.press("Shift+Enter")
    page.keyboard.type("and a fourth")
    expect(page.locator("#stage .el-group.body-edit")).to_have_count(0)
    page.keyboard.press("Enter")                                                    # then Enter: the break goes along
    page.wait_for_selector("#stage .el-group.body-edit")
    page.keyboard.type("Last")
    page.keyboard.press("Escape")
    poll(lambda: fx.slide("summary")["body"][5:] == ["Third point\nand a fourth", "Last"], what="a bullet with a line break")
    expect(page.locator("#sel-id")).to_have_text("body.6")
    page.keyboard.press("Escape")                                                   # nothing selected
    page.wait_for_function("performance.now() - window.__lastRender > 250")      # the stage rebuilt after the commit
    before = fx.yaml.read_text(encoding="utf-8")
    box = el(page, "body").bounding_box()
    page.mouse.click(box["x"] + 30, box["y"] + box["height"] - 12)                 # the box, below its bullets
    expect(page.locator("#sel-id")).to_have_text("body")
    first = el(page, "body.0").bounding_box()
    page.mouse.click(first["x"] + 20, first["y"] + first["height"] / 2)             # its editor, then Esc: nothing changed
    page.wait_for_selector("#stage .el-group.body-edit")
    assert page.locator("#stage .el-group.body-edit.lines").count() == 0          # the box's own editor has its outline
    page.keyboard.press("Escape")
    expect(page.locator("#stage .el-group.body-edit")).to_have_count(0)
    page.wait_for_timeout(400)
    assert fx.yaml.read_text(encoding="utf-8") == before                           # the line break is not flattened
    expect(page.locator("#sel-id")).to_have_text("body")                           # still selected: one click edits again
    page.wait_for_function("performance.now() - window.__lastRender > 250")      # the stage rebuilt after the commit
    last = el(page, "body.5").bounding_box()
    page.mouse.click(last["x"] + 20, last["y"] + 10)
    page.wait_for_selector("#stage .el-group.body-edit")
    page.keyboard.press("ArrowDown")                                                # the bullet's second line, its end
    page.keyboard.press("End")
    page.keyboard.press("Shift+Enter")                                              # in the box's editor too
    page.keyboard.type("and a fifth")
    page.keyboard.press("Escape")
    poll(lambda: fx.slide("summary")["body"][5:] == ["Third point\nand a fourth\nand a fifth", "Last"], what="a second line break, no new bullet")


# ------------------------------------------------------------------------------------------------- weekly deck ---
WEEKLY_YAML = """liv: 1
kind: weekly
meta: {title: Weekly fixture}
sections:
  - id: neural
    title: Neural analysis
    points:
      - {id: decoding, label: World decoding, text: The population tells the worlds apart.}
slides:
  - {id: last-week, template: last-week}
  - {id: this-week, template: this-week}
  - id: neural-decoding
    template: point
    section: neural
    point: decoding
    body:
      - What we did.
      - {text: 'What it shows: 0.30-0.31 on 09-15.', step: 2}
    figures:
      - {id: plot, src: figures/plot.png, step: 2}
"""


@pytest.fixture
def wfx(tmp_path: Path):
    from PIL import Image, ImageDraw
    deck_dir = tmp_path / "weekly"
    (deck_dir / "figures").mkdir(parents=True)
    im = Image.new("RGB", (900, 500), "white")
    ImageDraw.Draw(im).line([60, 440, 840, 80], fill="black", width=8)
    im.save(deck_dir / "figures" / "plot.png", dpi=(200, 200))
    (deck_dir / "deck.yaml").write_text(WEEKLY_YAML, encoding="utf-8")
    fixture = Fixture(deck_dir)
    yield fixture
    fixture.close()


@pytest.fixture
def wpage(chromium, wfx):
    context = chromium.new_context(viewport={"width": 1600, "height": 1000})
    context.set_default_timeout(5000)
    problems: list[str] = []
    context.on("weberror", lambda web_error: problems.append(f"uncaught JS error: {web_error.error}"))
    context.on("response", lambda r: problems.append(f"HTTP {r.status} for {r.url}") if r.status >= 400 and not r.url.endswith("/favicon.ico") else None)
    context.add_init_script(STAGE_WATCH)
    pg = context.new_page()
    yield pg
    pg.wait_for_timeout(100)
    context.close()
    assert not problems, "\n".join(problems)


def test_weekly_deck_in_the_editor(wpage, wfx):
    open_editor(wpage, wfx)
    assert wpage.evaluate("getComputedStyle(document.querySelector('#stage .slide')).backgroundColor") == "rgb(213, 213, 213)"
    expect(el(wpage, "hint")).to_be_visible()                       # the template's guidance, in the editor only
    assert "point" in wpage.locator("#template option").all_inner_texts()
    assert wpage.locator('#slide-head [data-act="insert-takeaway"]').is_hidden()
    wpage.locator('#slide-head [data-act="insert-bullet"]').click()
    wpage.wait_for_selector('#stage .el.editing[data-el="body.0"]')
    wpage.keyboard.press("ControlOrMeta+a")
    wpage.keyboard.type("Discussed the decoder")
    wpage.keyboard.press("Escape")
    poll(lambda: wfx.slide("last-week").get("body") == ["Discussed the decoder"], what="the bullet in deck.yaml")
    wpage.wait_for_selector('#stage .el.bullet[data-el="body.0"]')
    expect(el(wpage, "hint")).to_have_count(0)
    goto_slide(wpage, "this-week")
    expect(el(wpage, "items.neural.decoding")).to_have_text("World decoding")
    goto_slide(wpage, "neural-decoding")
    settle(wpage, wfx)
    start_editing(wpage, "subtitle")
    wpage.keyboard.press("ControlOrMeta+a")
    wpage.keyboard.type("Decoding the world")
    wpage.keyboard.press("Escape")
    poll(lambda: wfx.doc()["sections"][0]["points"][0]["label"] == "Decoding the world", what="the point renamed in sections")
    wpage.locator("#add-slide").click()                              # a weekly deck grows by points of this section
    poll(lambda: [p["id"] for p in wfx.doc()["sections"][0]["points"]] == ["decoding", "new-point"], what="a new point")
    assert [s["id"] for s in wfx.doc()["slides"]][-1] == "neural-new-point"
    goto_slide(wpage, "neural-new-point")                            # the hint is selectable and Delete removes it
    el(wpage, "hint").click()
    expect(wpage.locator("#sel-id")).to_have_text("hint")
    wpage.keyboard.press("Delete")
    poll(lambda: wfx.slide("neural-new-point").get("hint") is False, what="hint: false in deck.yaml")
    expect(el(wpage, "hint")).to_have_count(0)


def test_this_week_bullets_and_tab(wpage, wfx):
    open_editor(wpage, wfx)
    goto_slide(wpage, "this-week")
    button = wpage.locator('#slide-head [data-act="insert-bullet"]')
    expect(button).to_be_enabled()                                  # This week is drawn from the sections: + bullet adds a point
    el(wpage, "items.neural.decoding").click()
    button.click()
    wpage.wait_for_selector('#stage .el.editing[data-el="items.neural.item"]')
    wpage.keyboard.press("ControlOrMeta+a")
    wpage.keyboard.type("Next sessions")
    wpage.keyboard.press("Shift+Tab")                               # out: the point becomes a section
    poll(lambda: [s["id"] for s in wfx.doc()["sections"]] == ["neural", "item"], what="a new section")
    assert wfx.doc()["sections"][1]["title"] == "Next sessions"
    wpage.wait_for_selector('#stage .el.editing[data-el="items.item"]')
    wpage.keyboard.press("Tab")                                     # in again: a point of Neural analysis
    poll(lambda: [p["id"] for p in wfx.doc()["sections"][0]["points"]] == ["decoding", "item"], what="the point back")
    wpage.wait_for_selector('#stage .el.editing[data-el="items.neural.item"]')
    wpage.keyboard.press("Escape")
    assert [s["id"] for s in wfx.doc()["slides"]] == ["last-week", "this-week", "neural-decoding", "neural-item"]
    goto_slide(wpage, "neural-decoding")                            # a slide's own bullet: Tab makes it a sub-bullet
    settle(wpage, wfx)
    el(wpage, "body.0").click()
    wpage.keyboard.press("Tab")
    poll(lambda: wfx.slide("neural-decoding")["body"][0] == {"text": "What we did.", "level": 2}, what="a sub-bullet")
    wpage.wait_for_selector('#stage .el.bullet.lvl-2[data-el="body.0"]')
    wpage.keyboard.press("Shift+Tab")
    poll(lambda: wfx.slide("neural-decoding")["body"][0] == "What we did.", what="back to a bullet")

def test_this_week_lines_move_with_their_slides(wpage, wfx):
    http(wfx, "/api/op", {"op": "add_point", "section": "neural", "label": "Geometry", "id": "geometry"})
    http(wfx, "/api/op", {"op": "add_section", "title": "Psychophysics", "id": "psy"})
    order = lambda: [s["id"] for s in wfx.doc()["slides"]]       # noqa: E731
    points = lambda: [(s["id"], [p["id"] for p in s.get("points") or []]) for s in wfx.doc()["sections"]]   # noqa: E731
    assert order() == ["last-week", "this-week", "neural-decoding", "neural-geometry", "psy-overview", "psy-summary"]
    open_editor(wpage, wfx)
    goto_slide(wpage, "this-week")
    el(wpage, "items.neural.geometry").click()
    wpage.keyboard.press("Alt+ArrowDown")                           # the last point of its section: into the next one
    poll(lambda: points() == [("neural", ["decoding"]), ("psy", ["geometry"])], what="Geometry in Psychophysics")
    assert order()[3:6] == ["psy-overview", "neural-geometry", "psy-summary"] and wfx.slide("neural-geometry")["section"] == "psy"
    expect(wpage.locator("#sel-id")).to_have_text("items.psy.geometry")
    wpage.keyboard.press("Alt+ArrowUp")                             # and back, its slide with it
    poll(lambda: points() == [("neural", ["decoding", "geometry"]), ("psy", [])], what="Geometry back")
    assert order()[2:4] == ["neural-decoding", "neural-geometry"]

    def drag(source: str, target: str, below: bool) -> None:
        a, b = el(wpage, source).bounding_box(), el(wpage, target).bounding_box()
        wpage.mouse.move(a["x"] + 20, a["y"] + a["height"] / 2)
        wpage.mouse.down()
        wpage.mouse.move(a["x"] + 20, (b["y"] + b["height"] + 2) if below else (b["y"] - 2), steps=6)
        expect(wpage.locator("#overlay .item-drop")).to_have_count(1)
        wpage.mouse.up()

    expect(el(wpage, "items.neural.geometry")).to_be_visible()
    drag("items.neural.geometry", "items.psy", below=True)          # dropped under Psychophysics: its first point
    poll(lambda: points() == [("neural", ["decoding"]), ("psy", ["geometry"])], what="Geometry dragged into Psychophysics")
    expect(wpage.locator("#overlay .item-drop")).to_have_count(0)
    expect(el(wpage, "items.psy")).to_be_visible()
    drag("items.psy", "items.neural", below=False)                  # a section above the first one, its slides with it
    poll(lambda: [s for s, _ in points()] == ["psy", "neural"], what="Psychophysics first")
    assert order() == ["last-week", "this-week", "psy-overview", "neural-geometry", "psy-summary", "neural-decoding"]
    http(wfx, "/api/op", {"op": "move_slide", "slide": "neural-geometry", "to": 5})   # the filmstrip: a slide takes its point
    poll(lambda: points() == [("psy", []), ("neural", ["decoding", "geometry"])], what="Geometry back in Neural analysis")
    expect(el(wpage, "items.neural.geometry")).to_be_visible()


def test_a_point_slide_subtitle_changes_that_slide_only(wpage, wfx):
    http(wfx, "/api/op", {"op": "duplicate_slide", "slide": "neural-decoding", "id": "neural-decoding-b"})
    open_editor(wpage, wfx)
    goto_slide(wpage, "neural-decoding-b")
    settle(wpage, wfx)
    start_editing(wpage, "subtitle")
    wpage.keyboard.press("ControlOrMeta+a")
    wpage.keyboard.type("Decoding over time")
    wpage.keyboard.press("ControlOrMeta+Enter")
    poll(lambda: [p["label"] for p in wfx.doc()["sections"][0]["points"]] == ["World decoding", "Decoding over time"], what="a new point")
    assert wfx.slide("neural-decoding")["point"] == "decoding" and wfx.slide("neural-decoding-b")["point"] == "decoding-over-time"
    goto_slide(wpage, "this-week")
    expect(el(wpage, "items.neural.decoding-over-time")).to_have_text("Decoding over time")
    goto_slide(wpage, "neural-decoding")                             # Delete: this slide shows no subtitle, the point stays
    settle(wpage, wfx)
    el(wpage, "subtitle").click()
    expect(wpage.locator("#sel-id")).to_have_text("subtitle")
    wpage.keyboard.press("Delete")
    poll(lambda: wfx.slide("neural-decoding").get("subtitle") == "", what='subtitle: "" on the slide')
    assert wfx.doc()["sections"][0]["points"][0]["label"] == "World decoding"
    expect(wpage.locator("#overlay .placeholder")).to_have_count(1)


def test_a_selected_text_box_edits_as_one_text(wpage, wfx):
    open_editor(wpage, wfx)
    goto_slide(wpage, "neural-decoding")
    settle(wpage, wfx)
    box = el(wpage, "body").bounding_box()
    wpage.mouse.click(box["x"] + 30, box["y"] + box["height"] - 12)   # the box, below its bullets: selects it
    expect(wpage.locator("#sel-id")).to_have_text("body")
    first = el(wpage, "body.0").bounding_box()
    wpage.mouse.click(first["x"] + 60, first["y"] + first["height"] / 2)   # a click inside the selected box: edit it all
    wpage.wait_for_selector("#stage .el-group.body-edit")
    assert wpage.locator("#stage .bline").count() == 2                 # every line, the step-2 one too
    assert wfx.slide("neural-decoding").get("boxes") is None           # the click did not move the box
    wpage.keyboard.press("End")
    wpage.keyboard.press("Enter")
    wpage.keyboard.type("A new bullet.")
    wpage.keyboard.press("Tab")
    wpage.keyboard.press("Escape")
    poll(lambda: wfx.slide("neural-decoding")["body"] == ["What we did.", {"text": "A new bullet.", "level": 2},
                                                         {"text": "What it shows: 0.30-0.31 on 09-15.", "step": 2}], what="the new sub-bullet")
    expect(wpage.locator("#stage .el-group.body-edit")).to_have_count(0)
    wpage.wait_for_selector('#stage .el.bullet.lvl-2[data-el="body.1"]')
    expect(wpage.locator("#sel-id")).to_have_text("body")
    line = el(wpage, "body.1").bounding_box()
    wpage.mouse.click(line["x"] + 60, line["y"] + line["height"] / 2)    # still selected: one click edits again
    wpage.wait_for_selector("#stage .el-group.body-edit")
    wpage.keyboard.press("End")
    for _ in range(len("A new bullet.") + 1):                          # its text, then the empty line joins the one above
        wpage.keyboard.press("Backspace")
    wpage.mouse.click(5, 5)                                             # a click outside: done
    poll(lambda: wfx.slide("neural-decoding")["body"] == ["What we did.", {"text": "What it shows: 0.30-0.31 on 09-15.", "step": 2}],
         what="the bullet removed")


def test_enter_on_this_week_adds_a_point_and_a_line_break_survives_a_number(wpage, wfx):
    """This week's lines are the sections' points: Enter in one is a new point after it (what + bullet adds), opened
    for typing with its placeholder selected, and what is typed before it opens goes into it, not to the editor's
    keys. A line break typed right after a number (kept on one line in a nowrap span) is still a line break."""
    open_editor(wpage, wfx)
    goto_slide(wpage, "this-week")
    settle(wpage, wfx)
    start_editing(wpage, "items.neural.decoding")
    wpage.keyboard.press("End")
    wpage.keyboard.press("Enter")
    wpage.keyboard.type("Next steps", delay=0)                      # at once: before the new point has opened
    wpage.wait_for_selector('#stage .el.editing[data-el="items.neural.next-steps"], #stage .el.editing[data-el="items.neural.item"]')
    wpage.keyboard.press("Escape")
    poll(lambda: [p["label"] for p in wfx.doc()["sections"][0]["points"]] == ["World decoding", "Next steps"], what="the new point")
    assert [s["id"] for s in wfx.doc()["slides"]][-1].startswith("neural-")              # with its slide
    assert wfx.slide("neural-decoding")["body"][0] == "What we did."                     # no key went to the editor
    labels = lambda: [p["label"] for p in wfx.doc()["sections"][0]["points"]]           # noqa: E731
    start_editing(wpage, "items.neural.decoding")                    # Enter at a line's start: the line stays as it is
    wpage.keyboard.press("Home")
    wpage.keyboard.press("Enter")
    poll(lambda: len(labels()) == 3, what="a third point")
    wpage.wait_for_selector('#stage .el.editing[data-el^="items.neural."]')
    wpage.keyboard.press("Enter")                                    # and Enter on its "…" at once: one more, nothing emptied
    poll(lambda: len(labels()) == 4, what="a fourth point")
    wpage.wait_for_selector('#stage .el.editing[data-el^="items.neural."]')
    wpage.keyboard.press("Escape")
    assert labels() == ["World decoding", "…", "…", "Next steps"], labels()
    start_editing(wpage, "items.neural")                             # a section's line, split in the middle
    wpage.keyboard.press("Home")
    for _ in range(len("Neural")):
        wpage.keyboard.press("ArrowRight")
    wpage.keyboard.press("Enter")
    poll(lambda: [p["label"] for p in wfx.doc()["sections"][0]["points"]][-1:] == ["analysis"], what="the rest as a point")
    assert wfx.doc()["sections"][0]["title"] == "Neural"
    wpage.wait_for_selector('#stage .el.editing[data-el^="items.neural."]')
    wpage.keyboard.press("Escape")
    goto_slide(wpage, "neural-decoding")
    settle(wpage, wfx)
    wpage.locator('#step-dots .sd[data-step="2"]').click()          # the step-2 bullet, with 0.30-0.31 in a nowrap span
    start_editing(wpage, "body.1")
    wpage.keyboard.press("Home")
    for _ in range(len("What it shows: 0.30-0.31")):
        wpage.keyboard.press("ArrowRight")
    wpage.keyboard.press("Shift+Enter")
    wpage.keyboard.press("Escape")
    poll(lambda: wfx.slide("neural-decoding")["body"][1] == {"text": "What it shows: 0.30-0.31\n on 09-15.", "step": 2},
         what="the line break after the number")


def test_enter_on_an_overview_line_adds_a_point_with_the_rest_of_the_sentence(wpage, wfx):
    """An Overview line is a point's sentence: Enter in the middle keeps the first half there and gives the rest to a
    new point after it as its sentence (its label is the "…" + bullet gives one)."""
    status, body = http(wfx, "/api/op", {"op": "add_slide", "after": "this-week", "slide": {"id": "neural-overview", "template": "overview", "section": "neural"}})
    assert status == 200 and body["ok"], body
    open_editor(wpage, wfx)
    goto_slide(wpage, "neural-overview")
    settle(wpage, wfx)
    start_editing(wpage, "points.decoding")
    wpage.keyboard.press("Home")
    for _ in range(len("The population tells")):
        wpage.keyboard.press("ArrowRight")
    wpage.keyboard.press("Enter")
    points = lambda: [(p["label"], p.get("text")) for p in wfx.doc()["sections"][0]["points"]]   # noqa: E731
    poll(lambda: points() == [("World decoding", "The population tells"), ("…", "the worlds apart.")], what="the sentence split")
    wpage.wait_for_selector('#stage .el.editing[data-el^="points."]')
    wpage.keyboard.press("Escape")
    expect(wpage.locator("#stage .el.bullet[data-el^='points.']")).to_have_count(2)


def test_weekly_print_has_no_guidance(wpage, wfx):
    wpage.goto(wfx.base + "/print?steps=all")
    wpage.wait_for_function("document.documentElement.dataset.ready === '1'")
    assert wpage.locator(".page").count() == 4                      # last week, this week, the point's two steps
    assert wpage.locator(".el.hint").count() == 0
    assert wpage.locator('.el.bullet').count() >= 3
    assert wpage.locator('.el .txt .nb').all_text_contents()[:2] == ["0.30-0.31", "09-15"]   # never broken across lines


def test_delete_with_several_keeps_what_one_slide_cannot_remove(wpage, wfx):
    """A rectangle round a whole point slide takes its title too, which is the section's (every slide of it shows
    it): Delete removes the rest in one step and keeps the title, which stays selected."""
    open_editor(wpage, wfx)
    goto_slide(wpage, "neural-decoding")
    settle(wpage, wfx)
    wpage.locator('#step-dots .sd[data-step="2"]').click()
    box = wpage.locator("#stage-box").bounding_box()
    wpage.mouse.move(box["x"] - 6, box["y"] + 2)                           # from the grey left of the slide
    wpage.mouse.down()
    wpage.mouse.move(box["x"] + box["width"] + 40, box["y"] + box["height"] + 6, steps=8)   # past its far corner
    wpage.mouse.up()
    expect(wpage.locator("#sel-id")).to_have_text("4 elements")
    _record(wfx, slide="neural-decoding", selection=None, selections=["title", "subtitle", "body", "plot"])
    before = wfx.yaml.read_text(encoding="utf-8")
    wpage.keyboard.press("Backspace")
    poll(lambda: "body" not in wfx.slide("neural-decoding") and "figures" not in wfx.slide("neural-decoding"), what="the body and the figure to go")
    assert wfx.slide("neural-decoding")["subtitle"] == ""                  # this slide's point label, cleared here only
    assert wfx.doc()["sections"][0]["title"] == "Neural analysis"           # the section's title stays
    expect(wpage.locator("#sel-id")).to_have_text("title")
    wpage.keyboard.press("ControlOrMeta+z")
    poll(lambda: wfx.yaml.read_text(encoding="utf-8") == before, what="one undo to bring all of it back")


def test_properties_panel_show_hide_and_stage_refit(page, fx):
    """The right-hand Properties sidebar can be hidden and shown via the toolbar Properties button, its × close button,
    and ⌘\\, refitting the slide stage just like the Agent panel."""
    open_editor(page, fx)
    side = page.locator("#side")
    btn = page.locator("#props-btn")
    expect(side).to_be_visible()
    expect(btn).to_have_text("Properties")
    expect(btn).to_have_attribute("aria-pressed", "true")
    expect(btn).to_have_class(re.compile(r"\bis-active\b"))
    w_open = page.locator("#stage-box").bounding_box()["width"]

    page.locator("#props-close").click()
    expect(side).to_be_hidden()
    expect(btn).to_have_attribute("aria-pressed", "false")
    expect(btn).not_to_have_class(re.compile(r"\bis-active\b"))
    poll(lambda: page.locator("#stage-box").bounding_box()["width"] > w_open, what="stage to expand when Properties hides")

    btn.click()
    expect(side).to_be_visible()
    expect(btn).to_have_attribute("aria-pressed", "true")

    page.keyboard.press("ControlOrMeta+\\")
    expect(side).to_be_hidden()
    page.keyboard.press("ControlOrMeta+\\")
    expect(side).to_be_visible()


def test_takeaway_default_transparent_edit_style_and_apply_to_all(page, fx):
    """Default takeaways have no grey background (transparent with dark ink), can be styled in Properties (fill,
    stroke, radius, bar width, typography), and 'Apply to all takeaways' updates every takeaway and theme defaults
    in one undoable step."""
    # Add a second figure slide with its own takeaway and a per-slide override
    status, body = http(fx, "/api/op", {
        "op": "add_slide", "after": "fig",
        "slide": {"id": "fig2", "template": "figure", "title": "Second claim slide", "figure": f"figures/{IMAGES[1]}",
                  "takeaway": "Second takeaway", "styles": {"takeaway": {"color": "#cc0000"}}},
    })
    assert status == 200 and body["ok"], body
    open_editor(page, fx)
    goto_slide(page, "fig")
    bar = page.locator('#stage [data-el="takeaway"] .bar')
    txt = page.locator('#stage [data-el="takeaway"] .txt')
    expect(bar).to_be_visible()
    bg_default = bar.evaluate("n => getComputedStyle(n).backgroundColor")
    color_default = txt.evaluate("n => getComputedStyle(n).color")
    assert bg_default == "rgba(0, 0, 0, 0)", f"expected transparent takeaway background, got {bg_default}"
    assert color_default == "rgb(17, 17, 17)", f"expected dark ink takeaway text, got {color_default}"

    # Select takeaway and edit its style (fill, stroke, radius, bar width, text color, bold)
    el(page, "takeaway").click()
    expect(page.locator("#sel-id")).to_have_text("takeaway")
    expect(page.locator("#ins-fill")).to_be_visible()
    expect(page.locator("#ins-stroke")).to_be_visible()
    expect(page.locator("#ins-takeaway-bar")).to_be_visible()
    expect(page.locator("#ins-takeaway-all")).to_be_visible()

    page.locator("#ins-fill").fill("#e0f2fe")
    page.locator("#ins-fill").dispatch_event("change")
    poll(lambda: bar.evaluate("n => getComputedStyle(n).backgroundColor") == "rgb(224, 242, 254)", what="takeaway fill update")

    page.locator("#ins-color").fill("#0b7285")
    page.locator("#ins-color").dispatch_event("change")
    poll(lambda: txt.evaluate("n => getComputedStyle(n).color") == "rgb(11, 114, 133)", what="takeaway color update")

    page.locator("#ins-stroke").fill("#0b7285")
    page.locator("#ins-stroke").dispatch_event("change")
    page.locator("#ins-radius").fill("8")
    page.locator("#ins-radius").dispatch_event("change")
    page.locator("#ins-takeaway-bar").select_option("full")
    page.locator("#ins-bold").click()
    poll(lambda: (fx.slide("fig").get("styles") or {}).get("takeaway", {}).get("weight") == "bold", what="takeaway bold")

    # Apply to all takeaways: updates theme defaults and clears per-slide overrides across slides
    page.locator("#ins-takeaway-all").click()
    poll(lambda: (fx.doc().get("theme") or {}).get("takeaway_bar") == "full", what="theme takeaway_bar updated")
    doc = fx.doc()
    assert doc["theme"]["colors"]["bar"] == "#e0f2fe"
    assert doc["theme"]["colors"]["bar_ink"] == "#0b7285"
    assert doc["theme"]["roles"]["takeaway"]["fill"] == "#e0f2fe"
    assert doc["theme"]["roles"]["takeaway"]["stroke"] == "#0b7285"
    assert doc["theme"]["roles"]["takeaway"]["radius"] == 8
    assert doc["theme"]["roles"]["takeaway"]["weight"] == "bold"
    assert doc["theme"]["roles"]["takeaway"]["color"] == "#0b7285"
    assert "takeaway" not in (fx.slide("fig").get("styles") or {})
    assert "takeaway" not in (fx.slide("fig2").get("styles") or {})

    # Verify the second slide's takeaway picked up the applied style (replacing its old red override)
    goto_slide(page, "fig2")
    bar2 = page.locator('#stage [data-el="takeaway"] .bar')
    txt2 = page.locator('#stage [data-el="takeaway"] .txt')
    assert bar2.evaluate("n => getComputedStyle(n).backgroundColor") == "rgb(224, 242, 254)"
    assert txt2.evaluate("n => getComputedStyle(n).color") == "rgb(11, 114, 133)"
    assert page.locator('#stage [data-el="takeaway"]').evaluate("n => n.classList.contains('bar-full')")

    # Clear fill via None and apply to all -> back to transparent everywhere
    el(page, "takeaway").click()
    page.locator("#ins-fill").locator("xpath=ancestor::div[contains(@class,'row')]//button[text()='None']").click()
    poll(lambda: bar2.evaluate("n => getComputedStyle(n).backgroundColor") == "rgba(0, 0, 0, 0)", what="takeaway fill cleared")
    page.locator("#ins-takeaway-all").click()
    poll(lambda: (fx.doc().get("theme") or {}).get("colors", {}).get("bar") == "transparent", what="all takeaways transparent")
    goto_slide(page, "fig")
    assert page.locator('#stage [data-el="takeaway"] .bar').evaluate("n => getComputedStyle(n).backgroundColor") == "rgba(0, 0, 0, 0)"


def test_delete_selected_slide_on_left_pane_without_confirm(page, fx):
    """Selecting a slide (or range) in the left filmstrip and pressing Delete/Backspace removes it immediately with no
    confirmation dialog; leaving the filmstrip clears slide selection so Delete never removes a slide by mistake."""
    dialogs = []
    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
    open_editor(page, fx)
    assert [s["id"] for s in fx.doc()["slides"]] == SLIDE_IDS

    # Before selecting a slide in the left pane, Backspace/Delete does not delete the active slide.
    expect(page.locator("#thumbs .thumb.selected")).to_have_count(0)
    page.keyboard.press("Backspace")
    page.keyboard.press("Delete")
    page.wait_for_timeout(150)
    assert [s["id"] for s in fx.doc()["slides"]] == SLIDE_IDS

    # Select a slide on the left pane and press Delete: removed immediately without any confirm dialog.
    goto_slide(page, "fig")
    expect(page.locator('.thumb[data-id="fig"]')).to_have_class(re.compile(r"\bselected\b"))
    page.keyboard.press("Delete")
    poll(lambda: [s["id"] for s in fx.doc()["slides"]] == ["title", "agenda_one", "summary"], what="fig deleted via Delete")
    assert dialogs == [], f"unexpected confirm dialog(s): {dialogs}"

    # The replacement slide stays selected in the left pane so Backspace deletes it too; Undo restores both.
    expect(page.locator('.thumb[data-id="agenda_one"]')).to_have_class(re.compile(r"\bselected\b"))
    page.keyboard.press("Backspace")
    poll(lambda: [s["id"] for s in fx.doc()["slides"]] == ["title", "summary"], what="agenda_one deleted via Backspace")
    page.keyboard.press("ControlOrMeta+z")
    poll(lambda: [s["id"] for s in fx.doc()["slides"]] == ["title", "agenda_one", "summary"], what="agenda_one restored")
    page.keyboard.press("ControlOrMeta+z")
    poll(lambda: [s["id"] for s in fx.doc()["slides"]] == SLIDE_IDS, what="fig restored")

    # Arrow navigation from a selected slide keeps left-pane selection; Shift-click range deletes all selected slides.
    goto_slide(page, "title")
    page.keyboard.press("ArrowDown")
    expect(page.locator('.thumb[data-id="fig"]')).to_have_class(re.compile(r"\bselected\b"))
    page.locator('.thumb[data-id="agenda_one"]').click(modifiers=["Shift"])
    expect(page.locator("#thumbs .thumb.selected")).to_have_count(2)
    page.keyboard.press("Backspace")
    poll(lambda: [s["id"] for s in fx.doc()["slides"]] == ["title", "summary"], what="range deleted in one step")
    page.keyboard.press("ControlOrMeta+z")
    poll(lambda: [s["id"] for s in fx.doc()["slides"]] == SLIDE_IDS, what="range restored in one undo")

    # Clicking empty stage or pressing Escape clears left-pane slide selection so Backspace won't delete the slide.
    goto_slide(page, "fig")
    expect(page.locator('.thumb[data-id="fig"]')).to_have_class(re.compile(r"\bselected\b"))
    page.keyboard.press("Escape")
    expect(page.locator("#thumbs .thumb.selected")).to_have_count(0)
    page.keyboard.press("Backspace")
    page.wait_for_timeout(150)
    assert [s["id"] for s in fx.doc()["slides"]] == SLIDE_IDS

    goto_slide(page, "fig")
    box = page.locator("#stage-box").bounding_box()
    page.mouse.click(box["x"] - 10, box["y"] + 20)
    expect(page.locator("#thumbs .thumb.selected")).to_have_count(0)
    page.keyboard.press("Delete")
    page.wait_for_timeout(150)
    assert [s["id"] for s in fx.doc()["slides"]] == SLIDE_IDS

    # Clicking the toolbar Del button also deletes without a confirm dialog.
    page.locator('#slide-head [data-act="delete-slide"]').click()
    poll(lambda: [s["id"] for s in fx.doc()["slides"]] == ["title", "agenda_one", "summary"], what="fig deleted via Del button")
    assert dialogs == [], f"unexpected confirm dialog(s): {dialogs}"
