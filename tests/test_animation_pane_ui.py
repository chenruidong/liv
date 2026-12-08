"""End-to-end Playwright tests for the slide Animation pane.

Follows the fixture and helper conventions of ``tests/test_ui.py``.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect  # noqa: E402

from liv import yamlio  # noqa: E402
from liv.server import Background  # noqa: E402

DECK_THREE_STEP = """liv: 1
meta: {title: Animation pane test, author: Test Author}
slides:
  - id: multi
    template: free
    title: Build steps
    extras:
      - {id: a, type: text, text: Alpha, box: [100, 140, 260, 60], step: 1, until: 2, style: {size: 24}}
      - {id: b1, type: text, text: Bravo One, box: [100, 220, 260, 60], step: 2, until: 3, style: {size: 24}}
      - {id: b2, type: text, text: Bravo Two, box: [400, 220, 260, 60], step: 2, until: 3, style: {size: 24}}
      - {id: c, type: text, text: Charlie, box: [100, 300, 260, 60], step: 3, style: {size: 24}}
"""

DECK_TWO_STEP = """liv: 1
meta: {title: Two step merge test, author: Test Author}
slides:
  - id: two
    template: free
    title: Two steps
    extras:
      - {id: a, type: text, text: Alpha, box: [100, 140, 260, 60], step: 1, until: 2, style: {size: 24}}
      - {id: b, type: text, text: Bravo, box: [100, 220, 260, 60], step: 2, style: {size: 24}}
"""

STAGE_WATCH = """
window.__lastRender = 0;
document.addEventListener('DOMContentLoaded', () => {
  const stage = document.getElementById('stage');
  if (stage) new MutationObserver(() => { window.__lastRender = performance.now(); }).observe(stage, {childList: true});
});
"""


def poll(fn, timeout: float = 6.0, what: str = "condition", interval: float = 0.05):
    deadline = time.monotonic() + timeout
    last = None
    while True:
        try:
            last = fn()
        except (OSError, ValueError, KeyError, IndexError, TypeError) as error:
            last = f"{type(error).__name__}: {error}"
        else:
            if last:
                return last
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out after {timeout:g} s waiting for {what}; last value: {last!r}")
        time.sleep(interval)


class Fixture:
    def __init__(self, directory: Path):
        self.dir = directory
        self.yaml = directory / "deck.yaml"
        self.bg = Background(directory)
        self.base = self.bg.base

    def close(self) -> None:
        self.bg.close()

    def doc(self) -> dict:
        return yamlio.plain(yamlio.loads(self.yaml.read_text(encoding="utf-8")))

    def extras_by_id(self, sid: str) -> dict[str, dict]:
        slide = next(s for s in self.doc()["slides"] if s["id"] == sid)
        return {e["id"]: e for e in slide.get("extras", [])}


def make_fixture(tmp_path: Path, deck_yaml: str) -> Fixture:
    deck_dir = tmp_path / "deck"
    deck_dir.mkdir(parents=True)
    (deck_dir / "deck.yaml").write_text(deck_yaml, encoding="utf-8")
    return Fixture(deck_dir)


@pytest.fixture
def fx3(tmp_path: Path):
    fixture = make_fixture(tmp_path, DECK_THREE_STEP)
    yield fixture
    fixture.close()


@pytest.fixture
def fx2(tmp_path: Path):
    fixture = make_fixture(tmp_path, DECK_TWO_STEP)
    yield fixture
    fixture.close()


def open_page(chromium, fixture: Fixture):
    context = chromium.new_context(viewport={"width": 1600, "height": 1000})
    context.set_default_timeout(5000)
    problems: list[str] = []
    context.on("weberror", lambda web_error: problems.append(f"uncaught JS error: {web_error.error}"))
    context.on(
        "response",
        lambda r: problems.append(f"HTTP {r.status} for {r.url}")
        if r.status >= 400 and not r.url.endswith("/favicon.ico")
        else None,
    )
    context.add_init_script(STAGE_WATCH)
    pg = context.new_page()
    pg.goto(fixture.base + "/")
    pg.wait_for_selector("#stage .slide")
    poll(lambda: (fixture.dir / ".liv" / "layout.json").exists(), what="the editor to post its measured layout")
    time.sleep(0.2)
    pg.wait_for_function("performance.now() - window.__lastRender > 250")
    return context, pg, problems


def open_animation_pane(pg) -> None:
    pg.locator("#animation-btn").click()
    expect(pg.locator("#animation-panel")).to_have_attribute("open", "")


def test_animation_pane_renders_steps_exits_and_switches_step(chromium, fx3: Fixture):
    context, pg, problems = open_page(chromium, fx3)
    try:
        open_animation_pane(pg)
        expect(pg.locator("#animation-count")).to_have_text("3 steps")
        steps = pg.locator("#animation-list .anim-step")
        expect(steps).to_have_count(3)

        step1 = pg.locator('.anim-step[data-step="1"]')
        step2 = pg.locator('.anim-step[data-step="2"]')
        step3 = pg.locator('.anim-step[data-step="3"]')

        expect(step1.locator(".anim-item")).to_have_count(1)
        expect(step1.locator('.anim-item[data-el="a"]')).to_be_visible()
        expect(step1.locator('.anim-item[data-el="a"] .anim-until')).to_have_text("until 2 ×")

        expect(step2.locator(".anim-item")).to_have_count(2)
        expect(step2.locator('.anim-item[data-el="b1"]')).to_be_visible()
        expect(step2.locator('.anim-item[data-el="b2"]')).to_be_visible()
        expect(step2.locator(".anim-exits")).to_contain_text("Hides:")
        expect(step2.locator(".anim-exits .anim-exit-chip")).to_have_text(["Alpha"])

        expect(step3.locator(".anim-item")).to_have_count(1)
        expect(step3.locator('.anim-item[data-el="c"]')).to_be_visible()
        expect(step3.locator(".anim-exits")).to_contain_text("Hides:")
        expect(step3.locator(".anim-exits .anim-exit-chip")).to_have_text(["Bravo One", "Bravo Two"])

        step2.locator(".anim-step-go").click()
        expect(pg.locator("#step-label")).to_have_text("step 2 of 3")
        expect(step2).to_have_class(re.compile(r"\bis-active\b"))
        expect(pg.locator('#stage .el[data-el="b1"]')).to_be_visible()
        expect(pg.locator('#stage .el[data-el="a"]')).to_be_hidden()
    finally:
        pg.wait_for_timeout(100)
        context.close()
        assert not problems, "\n".join(problems)


def test_animation_pane_select_step_and_multi_inspector_step(chromium, fx3: Fixture):
    context, pg, problems = open_page(chromium, fx3)
    try:
        open_animation_pane(pg)
        pg.locator('.anim-step[data-step="2"] .anim-sel-step').click()

        expect(pg.locator("#sel-id")).to_have_text("2 elements")
        expect(pg.locator("#step-label")).to_have_text("step 2 of 3")
        expect(pg.locator("#ins-step")).to_be_visible()

        pg.locator("#ins-step").fill("1")
        pg.locator("#ins-step").dispatch_event("change")

        def both_moved():
            ex = fx3.extras_by_id("multi")
            return ex["b1"].get("step", 1) == 1 and ex["b2"].get("step", 1) == 1

        poll(both_moved, what="b1 and b2 to update to step 1 atomically")
    finally:
        pg.wait_for_timeout(100)
        context.close()
        assert not problems, "\n".join(problems)


def test_animation_pane_remove_middle_step_merges_and_undoes(chromium, fx3: Fixture):
    context, pg, problems = open_page(chromium, fx3)
    try:
        open_animation_pane(pg)
        pg.locator('.anim-step[data-step="2"] .anim-step-rm').click()

        def merged():
            ex = fx3.extras_by_id("multi")
            return (
                ex["a"].get("step", 1) == 1
                and ex["a"].get("until") == 2
                and ex["b1"].get("step", 1) == 1
                and ex["b1"].get("until") == 2
                and ex["b2"].get("step", 1) == 1
                and ex["b2"].get("until") == 2
                and ex["c"].get("step", 1) == 2
                and ex["c"].get("until") is None
            )

        poll(merged, what="step 2 removal to merge into step 1 and shift step 3")
        expect(pg.locator("#animation-count")).to_have_text("2 steps")
        expect(pg.locator("#animation-list .anim-step")).to_have_count(2)

        pg.keyboard.press("ControlOrMeta+z")

        def restored():
            ex = fx3.extras_by_id("multi")
            return (
                ex["a"].get("step", 1) == 1
                and ex["a"].get("until") == 2
                and ex["b1"].get("step") == 2
                and ex["b1"].get("until") == 3
                and ex["b2"].get("step") == 2
                and ex["b2"].get("until") == 3
                and ex["c"].get("step") == 3
            )

        poll(restored, what="single undo to restore all 3 steps")
        expect(pg.locator("#animation-count")).to_have_text("3 steps")
        expect(pg.locator("#animation-list .anim-step")).to_have_count(3)
    finally:
        pg.wait_for_timeout(100)
        context.close()
        assert not problems, "\n".join(problems)


def test_animation_pane_remove_step_2_on_two_step_slide_clears_until(chromium, fx2: Fixture):
    context, pg, problems = open_page(chromium, fx2)
    try:
        open_animation_pane(pg)
        expect(pg.locator("#animation-count")).to_have_text("2 steps")
        pg.locator('.anim-step[data-step="2"] .anim-step-rm').click()

        def collapsed():
            ex = fx2.extras_by_id("two")
            return (
                ex["a"].get("step", 1) == 1
                and ex["a"].get("until") is None
                and ex["b"].get("step", 1) == 1
            )

        poll(collapsed, what="2-step slide to collapse to 1 step with until cleared")
        expect(pg.locator("#animation-count")).to_have_text("1 step")
        expect(pg.locator("#animation-list .anim-step")).to_have_count(1)
        expect(pg.locator('#stage .el[data-el="a"]')).to_be_visible()
        expect(pg.locator('#stage .el[data-el="b"]')).to_be_visible()
    finally:
        pg.wait_for_timeout(100)
        context.close()
        assert not problems, "\n".join(problems)


def test_animation_pane_move_element_swap_steps_clear_until_and_new_step(chromium, fx3: Fixture):
    context, pg, problems = open_page(chromium, fx3)
    try:
        open_animation_pane(pg)

        # Clear until pill on a
        pg.locator('.anim-item[data-el="a"] .anim-until').click()
        poll(lambda: fx3.extras_by_id("multi")["a"].get("until") is None, what="until cleared on a")
        expect(pg.locator('.anim-item[data-el="a"] .anim-until')).to_have_count(0)

        # Move b1 down from step 2 to step 3 (also clears until: 3)
        pg.locator('.anim-item[data-el="b1"] .anim-el-down').click()
        poll(
            lambda: fx3.extras_by_id("multi")["b1"].get("step") == 3
            and fx3.extras_by_id("multi")["b1"].get("until") is None,
            what="b1 moved down to step 3",
        )
        expect(pg.locator('.anim-step[data-step="3"] .anim-item[data-el="b1"]')).to_be_visible()

        # Move b1 back up to step 2
        pg.locator('.anim-item[data-el="b1"] .anim-el-up').click()
        poll(lambda: fx3.extras_by_id("multi")["b1"].get("step") == 2, what="b1 moved back up to step 2")
        expect(pg.locator('.anim-step[data-step="2"] .anim-item[data-el="b1"]')).to_be_visible()

        # Swap step 2 and step 3
        pg.locator('.anim-step[data-step="2"] .anim-step-down').click()
        poll(
            lambda: fx3.extras_by_id("multi")["c"].get("step") == 2
            and fx3.extras_by_id("multi")["b1"].get("step") == 3
            and fx3.extras_by_id("multi")["b2"].get("step") == 3
            and fx3.extras_by_id("multi")["b2"].get("until") is None,
            what="step 2 and step 3 swapped",
        )

        # Select c and create + New step (4) from selection
        pg.locator('.anim-item[data-el="c"] .anim-name').click()
        expect(pg.locator(".anim-new-step")).to_have_text("+ New step (4) from selection")
        pg.locator(".anim-new-step").click()
        poll(lambda: fx3.extras_by_id("multi")["c"].get("step") == 4, what="c moved to new step 4")
        expect(pg.locator("#animation-count")).to_have_text("4 steps")
        expect(pg.locator('.anim-step[data-step="4"] .anim-item[data-el="c"]')).to_be_visible()
    finally:
        pg.wait_for_timeout(100)
        context.close()
        assert not problems, "\n".join(problems)
