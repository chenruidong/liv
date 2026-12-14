"""End-to-end Playwright tests for editor step view: off-step elements stay hidden instead of ghosted.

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

IMAGES = ("img1.png", "img2.png")

DECK_YAML = """liv: 1
meta: {title: Step view test, author: Test Author}
slides:
  - id: overlap
    template: free
    title: Overlapping steps
    extras:
      - {id: v1, type: text, text: Version 1, box: [100, 140, 400, 120], step: 1, until: 2, style: {size: 24}}
      - {id: v2, type: text, text: Version 2, box: [100, 140, 400, 120], step: 2, until: 3, style: {size: 24}}
      - {id: v3, type: text, text: Version 3, box: [100, 140, 400, 120], step: 3, style: {size: 24}}
      - {id: img1, type: image, src: figures/img1.png, box: [540, 140, 320, 200], step: 1, until: 2}
      - {id: img2, type: image, src: figures/img2.png, box: [540, 140, 320, 200], step: 2}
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


@pytest.fixture
def fx(tmp_path: Path):
    from PIL import Image, ImageDraw

    deck_dir = tmp_path / "deck"
    (deck_dir / "figures").mkdir(parents=True)
    for name, color in zip(IMAGES, ("#1b4965", "#b42318")):
        im = Image.new("RGB", (640, 400), "white")
        ImageDraw.Draw(im).rectangle([40, 40, 600, 360], outline=color, width=8)
        im.save(deck_dir / "figures" / name, dpi=(150, 150))
    (deck_dir / "deck.yaml").write_text(DECK_YAML, encoding="utf-8")
    fixture = Fixture(deck_dir)
    yield fixture
    fixture.close()


@pytest.fixture
def page(chromium, fx):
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


def settle(pg, fx) -> None:
    poll(lambda: (fx.dir / ".liv" / "layout.json").exists(), what="the editor to post its measured layout")
    time.sleep(0.2)
    pg.wait_for_function("performance.now() - window.__lastRender > 250")


def open_editor(pg, fx):
    pg.goto(fx.base + "/")
    pg.wait_for_selector("#stage .slide")
    settle(pg, fx)
    return pg


def el(pg, eid: str):
    return pg.locator(f'#stage .el[data-el="{eid}"]')


def stage_scale(pg) -> float:
    k = pg.evaluate("document.getElementById('stage').getBoundingClientRect().width / 1280")
    transform = pg.evaluate("document.getElementById('stage').style.transform")
    assert transform == f"scale({k})" or abs(float(re.search(r"scale\(([\d.]+)\)", transform).group(1)) - k) < 1e-3, transform
    return k


def _screen(pg, x_pt: float, y_pt: float) -> tuple[float, float]:
    box = pg.locator("#stage-box").bounding_box()
    k = stage_scale(pg)
    return box["x"] + x_pt / 0.75 * k, box["y"] + y_pt / 0.75 * k


def _vis(pg, eid: str) -> str:
    return el(pg, eid).evaluate("n => getComputedStyle(n).visibility")


def test_overlapping_elements_step_visibility_and_click(page, fx):
    open_editor(page, fx)
    expect(page.locator("#step-label")).to_have_text("step 3 of 3")

    # Step 3 (default last step): ONLY v3, img2, and persistent title are visible; no step badge on img1
    assert _vis(page, "title") == "visible"
    assert _vis(page, "v3") == "visible"
    assert _vis(page, "img2") == "visible"
    assert _vis(page, "v1") == "hidden"
    assert _vis(page, "v2") == "hidden"
    assert _vis(page, "img1") == "hidden"
    assert el(page, "img1").evaluate('n => getComputedStyle(n, "::after").content') == "none"

    cx, cy = _screen(page, 300, 200)
    page.mouse.click(cx, cy)
    expect(page.locator("#sel-id")).to_have_text("v3")

    # Step 2: ONLY v2, img2, and title are visible; clicking the overlapping center selects v2
    page.evaluate("document.activeElement && document.activeElement.blur()")
    page.keyboard.press(",")
    expect(page.locator("#step-label")).to_have_text("step 2 of 3")
    assert _vis(page, "title") == "visible"
    assert _vis(page, "v2") == "visible"
    assert _vis(page, "img2") == "visible"
    assert _vis(page, "v1") == "hidden"
    assert _vis(page, "v3") == "hidden"
    assert _vis(page, "img1") == "hidden"
    page.mouse.click(cx, cy)
    expect(page.locator("#sel-id")).to_have_text("v2")

    # Step 1: ONLY v1, img1, and title are visible; clicking the overlapping center selects v1
    page.evaluate("document.activeElement && document.activeElement.blur()")
    page.keyboard.press(",")
    expect(page.locator("#step-label")).to_have_text("step 1 of 3")
    assert _vis(page, "title") == "visible"
    assert _vis(page, "v1") == "visible"
    assert _vis(page, "img1") == "visible"
    assert _vis(page, "v2") == "hidden"
    assert _vis(page, "v3") == "hidden"
    assert _vis(page, "img2") == "hidden"
    assert el(page, "img2").evaluate('n => getComputedStyle(n, "::after").content') == "none"
    page.mouse.click(cx, cy)
    expect(page.locator("#sel-id")).to_have_text("v1")


def test_marquee_and_select_all_ignore_hidden_steps(page, fx):
    open_editor(page, fx)
    page.evaluate("document.activeElement && document.activeElement.blur()")
    page.keyboard.press(",")
    expect(page.locator("#step-label")).to_have_text("step 2 of 3")

    # Marquee drag across [80, 120, 440, 160] wraps [100, 140, 400, 120] without touching title or images
    x0, y0 = _screen(page, 80, 120)
    x1, y1 = _screen(page, 520, 280)
    page.mouse.move(x0, y0)
    page.mouse.down()
    page.mouse.move(x1, y1, steps=6)
    page.mouse.up()
    expect(page.locator("#sel-id")).to_have_text("v2")
    assert page.locator("#stage .el.selected").evaluate_all("els => els.map(e => e.dataset.el)") == ["v2"]

    # Deselect, then ControlOrMeta+a selects only elements visible on Step 2 (title, v2, img2, number)
    ex, ey = _screen(page, 40, 500)
    page.mouse.click(ex, ey)
    expect(page.locator("#sel-id")).to_have_text("")
    page.evaluate("document.activeElement && document.activeElement.blur()")
    page.keyboard.press("ControlOrMeta+a")
    expect(page.locator("#sel-id")).to_have_text("4 elements")
    selected_ids = set(page.locator("#overlay .sel.many").evaluate_all("els => els.map(e => e.dataset.el)"))
    assert selected_ids == {"title", "v2", "img2", "number"}
    assert not (selected_ids & {"v1", "v3", "img1"})


def test_off_step_handles_lint_dots_and_layers_jump(page, fx):
    # Give v2 (step 2, until 3) a min_pt lint finding (size: 12)
    fx.yaml.write_text(
        DECK_YAML.replace(
            "{id: v2, type: text, text: Version 2, box: [100, 140, 400, 120], step: 2, until: 3, style: {size: 24}}",
            "{id: v2, type: text, text: Version 2, box: [100, 140, 400, 120], step: 2, until: 3, style: {size: 12}}",
        ),
        encoding="utf-8",
    )
    open_editor(page, fx)
    expect(page.locator("#step-label")).to_have_text("step 3 of 3")

    # On Step 3, v2 is off-step so its lint dot and selection handles do not render
    expect(page.locator('#overlay .lint-dot[data-el="v2"]')).to_have_count(0)
    expect(page.locator("#overlay .handle")).to_have_count(0)

    # Clicking v2 in the Layers pane jumps to Step 2, shows v2, and selects it with handles & lint dot
    panel = page.locator("#object-panel")
    if panel.get_attribute("open") is None:
        panel.locator("summary").click()
    layer_v2 = page.locator('#layers-list .layer-item[data-el="v2"] .layer-name')
    expect(layer_v2).to_be_visible()
    layer_v2.click()

    expect(page.locator("#step-label")).to_have_text("step 2 of 3")
    assert _vis(page, "v2") == "visible"
    expect(page.locator("#sel-id")).to_have_text("v2")
    expect(page.locator("#overlay .handle:not(.rot-handle)")).to_have_count(8)
    expect(page.locator("#overlay .rot-handle")).to_have_count(1)
    expect(page.locator('#overlay .lint-dot[data-el="v2"]')).to_have_count(1)

    # Stepping to Step 3 hides v2 again; neither its selection handles nor its lint dot render
    page.evaluate("document.activeElement && document.activeElement.blur()")
    page.keyboard.press(".")
    expect(page.locator("#step-label")).to_have_text("step 3 of 3")
    assert _vis(page, "v2") == "hidden"
    expect(page.locator("#overlay .handle")).to_have_count(0)
    expect(page.locator('#overlay .lint-dot[data-el="v2"]')).to_have_count(0)


def test_word_count_badge_and_lint_pane_follow_views(page, fx):
    """The slide word badge counts only visible elements on the active step, and clicking a per-view words finding in
    the lint pane jumps straight to the offending step."""
    w18 = " ".join(f"one{i}" for i in range(18))
    w30 = " ".join(f"two{i}" for i in range(30))
    w16 = " ".join(f"three{i}" for i in range(16))
    fx.yaml.write_text(
        f"""liv: 1
meta: {{title: Per-view words test, author: Test Author}}
slides:
  - id: views
    template: free
    title: Six words in the slide title
    extras:
      - {{id: v1, type: text, text: "{w18}", box: [80, 140, 760, 120], step: 1, until: 2, style: {{size: 22}}}}
      - {{id: v2, type: text, text: "{w30}", box: [80, 140, 760, 160], step: 2, until: 3, style: {{size: 22}}}}
      - {{id: v3, type: text, text: "{w16}", box: [80, 140, 760, 120], step: 3, style: {{size: 22}}}}
""",
        encoding="utf-8",
    )
    open_editor(page, fx)
    word_badge = page.locator("#slide-badges .badge").first

    # Total across all views is 70 words (would be an error as one unit), but only step 2 (36 words) exceeds warn (30)
    expect(page.locator("#step-label")).to_have_text("step 3 of 3")
    expect(word_badge).to_have_text("22 words")
    expect(word_badge).not_to_have_class(re.compile(r"\b(warning|error)\b"))
    expect(page.locator("#lint-sum")).to_have_text("1 warning")

    # Step 2: badge updates to 36 words with warning class
    page.evaluate("document.activeElement && document.activeElement.blur()")
    page.keyboard.press(",")
    expect(page.locator("#step-label")).to_have_text("step 2 of 3")
    expect(word_badge).to_have_text("36 words")
    expect(word_badge).to_have_class(re.compile(r"\bwarning\b"))

    # Step 1: badge updates to 24 words and clears warning class
    page.evaluate("document.activeElement && document.activeElement.blur()")
    page.keyboard.press(",")
    expect(page.locator("#step-label")).to_have_text("step 1 of 3")
    expect(word_badge).to_have_text("24 words")
    expect(word_badge).not_to_have_class(re.compile(r"\b(warning|error)\b"))

    # Open lint pane from step 1: lists only step 2's warning, and clicking it jumps straight to step 2
    page.locator("#lint-sum").click()
    item = page.locator("#lint-pane .lpn-item")
    expect(item).to_have_count(1)
    expect(item.locator(".lp-rule")).to_have_text("words")
    expect(item.locator(".lp-on")).to_have_text("step 2")
    expect(item.locator(".lp-msg")).to_contain_text("step 2 of 3: 36 words on the audience layer")
    item.locator(".lp-msg").click()
    expect(page.locator("#step-label")).to_have_text("step 2 of 3")
    expect(word_badge).to_have_text("36 words")
    mark = page.locator("#overlay .lint-mark.whole")
    expect(mark).to_have_count(1)
    expect(mark.locator(".lint-mark-tag")).to_have_text("warning · words · step 2")

    # Stepping to step 3 hides the step-2 lint mark
    page.evaluate("document.activeElement && document.activeElement.blur()")
    page.keyboard.press(".")
    expect(page.locator("#step-label")).to_have_text("step 3 of 3")
    expect(page.locator("#overlay .lint-mark")).to_have_count(0)
