"""End-to-end Playwright tests for copy/cut/paste fidelity across and within slides."""
from __future__ import annotations

import re
import time
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect  # noqa: E402

from liv import yamlio  # noqa: E402
from liv.model import Deck  # noqa: E402
from liv.server import Background  # noqa: E402


STAGE_WATCH = """
window.__lastRender = 0;
document.addEventListener('DOMContentLoaded', () => {
  const stage = document.getElementById('stage');
  if (stage) new MutationObserver(() => { window.__lastRender = performance.now(); }).observe(stage, {childList: true});
});
"""


def poll(fn, timeout: float = 6.0, what: str = "condition", interval: float = 0.05):
    """Call ``fn`` until it returns something truthy; fail with ``what`` and the last value on timeout."""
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
    """A deck folder with its running server."""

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

    def resolved_slide(self, sid: str) -> dict:
        return next(s for s in Deck.load(self.dir).resolved()["slides"] if s["id"] == sid)


def make_fixture(tmp_path: Path, deck_yaml: str) -> Fixture:
    deck_dir = tmp_path / "deck"
    deck_dir.mkdir(parents=True)
    (deck_dir / "deck.yaml").write_text(deck_yaml, encoding="utf-8")
    return Fixture(deck_dir)


def open_page(chromium, fx: Fixture):
    context = chromium.new_context(viewport={"width": 1600, "height": 1000})
    context.set_default_timeout(5000)
    problems: list[str] = []
    context.on("weberror", lambda web_error: problems.append(f"uncaught JS error: {web_error.error}"))
    context.on("response", lambda r: problems.append(f"HTTP {r.status} for {r.url}") if r.status >= 400 and not r.url.endswith("/favicon.ico") else None)
    context.add_init_script(STAGE_WATCH)
    pg = context.new_page()
    pg.goto(fx.base + "/")
    pg.wait_for_selector("#stage .slide")
    settle(pg, fx)
    return context, pg, problems


def settle(pg, fx: Fixture) -> None:
    poll(lambda: (fx.dir / ".liv" / "layout.json").exists(), what="the editor to post its measured layout")
    time.sleep(0.2)
    pg.wait_for_function("performance.now() - window.__lastRender > 250")


def goto_slide(pg, sid: str) -> None:
    pg.locator(f'.thumb[data-id="{sid}"]').click()
    pg.wait_for_selector(f'#stage .slide[data-slide="{sid}"]')


def el(pg, eid: str):
    return pg.locator(f'#stage .el[data-el="{eid}"]')


def stage_scale(pg) -> float:
    return pg.evaluate("document.getElementById('stage').getBoundingClientRect().width / 1280")


def screen_pt(pg, x_pt: float, y_pt: float) -> tuple[float, float]:
    box = pg.locator("#stage-box").bounding_box()
    k = stage_scale(pg)
    return box["x"] + x_pt / 0.75 * k, box["y"] + y_pt / 0.75 * k


def test_copy_paste_styled_text_box_across_slides(chromium, tmp_path: Path):
    deck_yaml = """liv: 1
meta: {title: Copy styled text}
slides:
  - id: s1
    template: free
    extras:
      - id: styled
        type: text
        text: Callout box
        box: [123, 234, 310, 64]
        style:
          family: Inter
          size: 28
          weight: bold
          italic: true
          color: "#0b7285"
          align: center
        fill: "#eef6f8"
        stroke: "#0b7285"
        radius: 10
        rotate: 5
  - id: s2
    template: free
"""
    fx = make_fixture(tmp_path, deck_yaml)
    context, pg, problems = open_page(chromium, fx)
    try:
        src_css = el(pg, "styled").evaluate("""node => {
            const cs = getComputedStyle(node);
            const tcs = getComputedStyle(node.querySelector('.txt'));
            return {
                bg: cs.backgroundColor,
                borderColor: cs.borderTopColor,
                radius: cs.borderTopLeftRadius,
                transform: cs.transform,
                fontFamily: tcs.fontFamily,
                fontSize: tcs.fontSize,
                fontWeight: tcs.fontWeight,
                fontStyle: tcs.fontStyle,
                color: tcs.color,
                textAlign: tcs.textAlign,
            };
        }""")

        el(pg, "styled").click()
        expect(pg.locator("#sel-id")).to_have_text("styled")
        pg.keyboard.press("ControlOrMeta+c")

        goto_slide(pg, "s2")
        settle(pg, fx)
        pg.keyboard.press("ControlOrMeta+v")

        pasted = poll(
            lambda: next((e for e in fx.slide("s2").get("extras") or [] if e["id"] == "styled-copy"), None),
            what="styled-copy on slide s2",
        )
        assert pasted["box"] == [123, 234, 310, 64]
        assert pasted["fill"] == "#eef6f8"
        assert pasted["stroke"] == "#0b7285"
        assert pasted["radius"] == 10
        assert pasted["rotate"] == 5
        assert pasted["style"]["family"] == "Inter"
        assert pasted["style"]["size"] == 28
        assert pasted["style"]["weight"] == "bold"
        assert pasted["style"]["italic"] is True
        assert pasted["style"]["color"] == "#0b7285"
        assert pasted["style"]["align"] == "center"

        pg.wait_for_selector('#stage .slide[data-slide="s2"] .el[data-el="styled-copy"]')
        dst_css = el(pg, "styled-copy").evaluate("""node => {
            const cs = getComputedStyle(node);
            const tcs = getComputedStyle(node.querySelector('.txt'));
            return {
                bg: cs.backgroundColor,
                borderColor: cs.borderTopColor,
                radius: cs.borderTopLeftRadius,
                transform: cs.transform,
                fontFamily: tcs.fontFamily,
                fontSize: tcs.fontSize,
                fontWeight: tcs.fontWeight,
                fontStyle: tcs.fontStyle,
                color: tcs.color,
                textAlign: tcs.textAlign,
            };
        }""")
        assert dst_css == src_css
    finally:
        pg.wait_for_timeout(100)
        context.close()
        fx.close()
    assert not problems, "\n".join(problems)


def test_copy_paste_slide_level_styled_text_across_slides(chromium, tmp_path: Path):
    deck_yaml = """liv: 1
meta: {title: Slide-level styles}
slides:
  - id: s1
    template: free
    title: Slide styled heading
    styles:
      title:
        font: Georgia
        size: 30
        weight: bold
        color: "#1d4ed8"
        align: center
        valign: middle
  - id: s2
    template: free
"""
    fx = make_fixture(tmp_path, deck_yaml)
    context, pg, problems = open_page(chromium, fx)
    try:
        src_title = next(e for e in fx.resolved_slide("s1")["elements"] if e["id"] == "title")

        el(pg, "title").click()
        expect(pg.locator("#sel-id")).to_have_text("title")
        pg.keyboard.press("ControlOrMeta+c")

        goto_slide(pg, "s2")
        settle(pg, fx)
        pg.keyboard.press("ControlOrMeta+v")

        pasted = poll(
            lambda: next((e for e in fx.slide("s2").get("extras") or [] if e["id"] == "title-copy"), None),
            what="title-copy on slide s2",
        )
        assert pasted["box"] == src_title["box"]
        st = pasted["style"]
        assert st["font"] == "Georgia"
        assert st["size"] == 30
        assert st["weight"] == "bold"
        assert st["color"] == "#1d4ed8"
        assert st["align"] == "center"
        assert st["valign"] == "middle"

        pg.wait_for_selector('#stage .slide[data-slide="s2"] .el[data-el="title-copy"]')
        expect(el(pg, "title-copy")).to_have_class(re.compile(r"\bv-middle\b"))
        txt_css = el(pg, "title-copy").locator(".txt").evaluate("""t => {
            const cs = getComputedStyle(t);
            return { fontFamily: cs.fontFamily, fontSize: cs.fontSize, fontWeight: cs.fontWeight, color: cs.color, textAlign: cs.textAlign };
        }""")
        assert "Georgia" in txt_css["fontFamily"]
        assert abs(float(txt_css["fontSize"].removesuffix("px")) - 30 / 0.75) < 0.2
        assert txt_css["fontWeight"] in ("700", "bold")
        assert txt_css["color"] == "rgb(29, 78, 216)"
        assert txt_css["textAlign"] == "center"
    finally:
        pg.wait_for_timeout(100)
        context.close()
        fx.close()
    assert not problems, "\n".join(problems)


def test_copy_cut_paste_shape_and_arrow_cross_and_same_slide(chromium, tmp_path: Path):
    deck_yaml = """liv: 1
meta: {title: Shape and arrow copy paste}
slides:
  - id: s1
    template: free
    extras:
      - id: box1
        type: rect
        box: [120, 180, 180, 90]
        fill: "#dbeafe"
        stroke: "#1d4ed8"
        width: 2
        radius: 8
        dash: dashed
      - id: arr1
        type: arrow
        from: [320, 225]
        to: [480, 275]
        stroke: "#b42318"
        width: 3
  - id: s2
    template: free
"""
    fx = make_fixture(tmp_path, deck_yaml)
    context, pg, problems = open_page(chromium, fx)
    try:
        x0, y0 = screen_pt(pg, 100, 160)
        x1, y1 = screen_pt(pg, 500, 300)
        pg.mouse.move(x0, y0)
        pg.mouse.down()
        pg.mouse.move(x1, y1, steps=6)
        pg.mouse.up()
        expect(pg.locator("#sel-id")).to_have_text("2 elements")

        pg.keyboard.press("ControlOrMeta+c")
        goto_slide(pg, "s2")
        settle(pg, fx)
        pg.keyboard.press("ControlOrMeta+v")

        s2_extras = poll(
            lambda: {e["id"]: e for e in fx.slide("s2").get("extras") or []} if len(fx.slide("s2").get("extras") or []) == 2 else None,
            what="box1-copy and arr1-copy on s2",
        )
        assert s2_extras["box1-copy"]["box"] == [120, 180, 180, 90]
        assert s2_extras["box1-copy"]["fill"] == "#dbeafe"
        assert s2_extras["box1-copy"]["stroke"] == "#1d4ed8"
        assert s2_extras["box1-copy"]["width"] == 2
        assert s2_extras["box1-copy"]["radius"] == 8
        assert s2_extras["box1-copy"]["dash"] == "dashed"
        assert s2_extras["arr1-copy"]["from"] == [320, 225]
        assert s2_extras["arr1-copy"]["to"] == [480, 275]
        assert s2_extras["arr1-copy"]["stroke"] == "#b42318"
        assert s2_extras["arr1-copy"]["width"] == 3

        # Same-slide copy + paste offsets by (16, 16)
        expect(pg.locator("#sel-id")).to_have_text("2 elements")
        pg.keyboard.press("ControlOrMeta+c")
        pg.keyboard.press("ControlOrMeta+v")
        s2_after_dup = poll(
            lambda: {e["id"]: e for e in fx.slide("s2").get("extras") or []} if len(fx.slide("s2").get("extras") or []) == 4 else None,
            what="same-slide pasted copies on s2",
        )
        assert s2_after_dup["box1-copy-copy"]["box"] == [136, 196, 180, 90]
        assert s2_after_dup["arr1-copy-copy"]["from"] == [336, 241]
        assert s2_after_dup["arr1-copy-copy"]["to"] == [496, 291]

        # Same-slide cut + paste restores exact (0, 0) coordinates
        expect(pg.locator("#sel-id")).to_have_text("2 elements")
        pg.keyboard.press("ControlOrMeta+x")
        poll(
            lambda: len(fx.slide("s2").get("extras") or []) == 2,
            what="cut elements removed from s2",
        )
        settle(pg, fx)
        pg.keyboard.press("ControlOrMeta+v")
        s2_after_cut = poll(
            lambda: {e["id"]: e for e in fx.slide("s2").get("extras") or []} if len(fx.slide("s2").get("extras") or []) == 4 else None,
            what="cut elements pasted back on s2",
        )
        cut_rect = next(e for k, e in s2_after_cut.items() if k.startswith("box1-copy-copy"))
        cut_arr = next(e for k, e in s2_after_cut.items() if k.startswith("arr1-copy-copy"))
        assert cut_rect["box"] == [136, 196, 180, 90]
        assert cut_arr["from"] == [336, 241]
        assert cut_arr["to"] == [496, 291]
    finally:
        pg.wait_for_timeout(100)
        context.close()
        fx.close()
    assert not problems, "\n".join(problems)


def test_copy_stepped_element_pastes_to_target_step_one(chromium, tmp_path: Path):
    deck_yaml = """liv: 1
meta: {title: Stepped copy paste}
slides:
  - id: s1
    template: free
    extras:
      - id: stepped
        type: text
        text: Step two note
        box: [180, 220, 240, 50]
        step: 2
        until: 3
        style: {size: 22}
  - id: s2
    template: free
"""
    fx = make_fixture(tmp_path, deck_yaml)
    context, pg, problems = open_page(chromium, fx)
    try:
        pg.keyboard.press(".")
        expect(pg.locator('#stage .slide[data-slide="s1"]')).to_have_attribute("data-step", "2")
        expect(el(pg, "stepped")).not_to_have_class(re.compile(r"\boff\b"))

        el(pg, "stepped").click()
        expect(pg.locator("#sel-id")).to_have_text("stepped")
        pg.keyboard.press("ControlOrMeta+c")

        goto_slide(pg, "s2")
        settle(pg, fx)
        expect(pg.locator('#stage .slide[data-slide="s2"]')).to_have_attribute("data-step", "1")
        pg.keyboard.press("ControlOrMeta+v")

        pasted = poll(
            lambda: next((e for e in fx.slide("s2").get("extras") or [] if e["id"] == "stepped-copy"), None),
            what="stepped-copy on s2",
        )
        assert pasted["box"] == [180, 220, 240, 50]
        assert pasted.get("step", 1) == 1
        assert "until" not in pasted

        pg.wait_for_selector('#stage .slide[data-slide="s2"] .el[data-el="stepped-copy"]')
        expect(el(pg, "stepped-copy")).not_to_have_class(re.compile(r"\boff\b"))
        expect(el(pg, "stepped-copy")).to_be_visible()
    finally:
        pg.wait_for_timeout(100)
        context.close()
        fx.close()
    assert not problems, "\n".join(problems)
