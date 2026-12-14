"""End-to-end Playwright tests for copy/cut/paste fidelity across and within slides."""
from __future__ import annotations

import base64
import hashlib
import io
import re
import time
from pathlib import Path

import pytest
from PIL import Image

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect  # noqa: E402

from liv import bundle as bundle_mod  # noqa: E402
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


def _png_bytes(color="teal", size=(240, 160)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG", dpi=(144, 144))
    return buf.getvalue()


def _open_url(chromium, base_url: str):
    context = chromium.new_context(viewport={"width": 1600, "height": 1000})
    context.set_default_timeout(6000)
    problems: list[str] = []
    context.on("weberror", lambda web_error: problems.append(f"uncaught JS error: {web_error.error}"))
    context.on("response", lambda r: problems.append(f"HTTP {r.status} for {r.url}") if r.status >= 400 and not r.url.endswith("/favicon.ico") else None)
    context.add_init_script(STAGE_WATCH)
    pg = context.new_page()
    pg.goto(base_url + "/")
    pg.wait_for_selector("#stage .slide")
    pg.wait_for_function("performance.now() - window.__lastRender > 250")
    return context, pg, problems


def test_same_deck_slide_copy_cut_paste_and_multi_slide_undo(chromium, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    deck_yaml = """liv: 1
meta: {title: Same deck slides}
slides:
  - id: s1
    template: text
    title: Slide One
    body: [Alpha]
  - id: s2
    template: text
    title: Slide Two
    body: [Beta]
  - id: s3
    template: text
    title: Slide Three
    body: [Gamma]
"""
    fx = make_fixture(tmp_path, deck_yaml)
    context, pg, problems = open_page(chromium, fx)
    try:
        # Select s1 and Shift-select s2 in filmstrip, Cmd+C, click s3, Cmd+V
        goto_slide(pg, "s1")
        pg.locator('.thumb[data-id="s2"]').click(modifiers=["Shift"])
        pg.keyboard.press("ControlOrMeta+c")

        goto_slide(pg, "s3")
        settle(pg, fx)
        pg.keyboard.press("ControlOrMeta+v")

        ids = poll(
            lambda: [s["id"] for s in fx.doc()["slides"]] if len(fx.doc()["slides"]) == 5 else None,
            what="multi-slide paste after s3",
        )
        assert ids == ["s1", "s2", "s3", "s1-copy", "s2-copy"]
        pg.wait_for_selector('#stage .slide[data-slide="s1-copy"]')

        # Single Cmd+Z undoes both pasted slides
        pg.keyboard.press("ControlOrMeta+z")
        ids_after_undo = poll(
            lambda: [s["id"] for s in fx.doc()["slides"]] if len(fx.doc()["slides"]) == 3 else None,
            what="single undo removes both pasted slides",
        )
        assert ids_after_undo == ["s1", "s2", "s3"]

        # Cut s1 and paste after s3 -> moves s1 cleanly preserving id
        goto_slide(pg, "s1")
        pg.keyboard.press("ControlOrMeta+x")
        poll(lambda: [s["id"] for s in fx.doc()["slides"]] == ["s2", "s3"], what="s1 cut from deck")
        goto_slide(pg, "s3")
        settle(pg, fx)
        pg.keyboard.press("ControlOrMeta+v")
        ids_moved = poll(
            lambda: [s["id"] for s in fx.doc()["slides"]] if len(fx.doc()["slides"]) == 3 else None,
            what="cut slide pasted after s3",
        )
        assert ids_moved == ["s2", "s3", "s1"]
    finally:
        pg.wait_for_timeout(100)
        context.close()
        fx.close()
    assert not problems, "\n".join(problems)


def test_cross_deck_slide_and_element_copy_paste_folder_to_folder(chromium, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    png = _png_bytes("darkorange", (320, 200))
    png_el = _png_bytes("seagreen", (180, 120))

    dir_a = tmp_path / "deck_a"
    dir_a.mkdir()
    (dir_a / "figures").mkdir()
    (dir_a / "figures" / "result.png").write_bytes(png)
    (dir_a / "figures" / "inset.png").write_bytes(png_el)
    (dir_a / "deck.yaml").write_text("""liv: 1
meta: {title: Deck A}
slides:
  - id: fig-a
    template: figure
    title: Key Finding From A
    figure:
      id: plot
      src: figures/result.png
    notes: Detailed note from deck A
    extras:
      - id: badge
        type: text
        text: Important callout
        box: [80, 420, 280, 48]
        fill: "#fef3c7"
        stroke: "#d97706"
        radius: 6
        style: {size: 20, weight: bold, color: "#92400e"}
      - id: inset
        type: image
        src: figures/inset.png
        box: [700, 380, 180, 120]
""", encoding="utf-8")

    dir_b = tmp_path / "deck_b"
    dir_b.mkdir()
    (dir_b / "deck.yaml").write_text("""liv: 1
meta: {title: Deck B}
slides:
  - id: b-intro
    template: free
    title: Deck B Cover
""", encoding="utf-8")

    fx_a, fx_b = Fixture(dir_a), Fixture(dir_b)
    ctx_a, pg_a, prob_a = open_page(chromium, fx_a)
    ctx_b, pg_b, prob_b = open_page(chromium, fx_b)
    try:
        # 1) Whole-slide Cmd+C in Deck A -> Cmd+V in Deck B (different port/origin!)
        pg_a.locator('.thumb[data-id="fig-a"]').click()
        pg_a.keyboard.press("ControlOrMeta+c")

        pg_b.locator('.thumb[data-id="b-intro"]').click()
        pg_b.keyboard.press("ControlOrMeta+v")

        ids_b = poll(
            lambda: [s["id"] for s in fx_b.doc()["slides"]] if len(fx_b.doc()["slides"]) == 2 else None,
            what="fig-a pasted into Deck B",
        )
        assert ids_b == ["b-intro", "fig-a"]
        pasted_slide = fx_b.slide("fig-a")
        assert pasted_slide["title"] == "Key Finding From A"
        assert pasted_slide["notes"] == "Detailed note from deck A"
        assert (dir_b / "figures" / "result.png").read_bytes() == png
        assert Deck.load(dir_b).check() == []

        # Verify the pasted slide is active in Deck B and its figure renders with naturalWidth > 0
        pg_b.wait_for_selector('#stage .slide[data-slide="fig-a"] .el[data-el="plot"] img')
        nat_w = pg_b.locator('#stage .slide[data-slide="fig-a"] .el[data-el="plot"] img').evaluate("img => img.complete ? img.naturalWidth : 0")
        assert nat_w == 320

        # 2) Element Cmd+C (the callout badge) in Deck A -> Cmd+V onto b-intro in Deck B
        el(pg_a, "badge").click()
        expect(pg_a.locator("#sel-id")).to_have_text("badge")
        pg_a.keyboard.press("ControlOrMeta+c")

        goto_slide(pg_b, "b-intro")
        settle(pg_b, fx_b)
        pg_b.keyboard.press("ControlOrMeta+v")

        pasted_badge = poll(
            lambda: next((e for e in fx_b.slide("b-intro").get("extras") or [] if e["id"] == "badge-copy"), None),
            what="badge-copy pasted cross-deck onto b-intro",
        )
        assert pasted_badge["box"] == [80, 420, 280, 48]
        assert pasted_badge["fill"] == "#fef3c7"
        assert pasted_badge["text"] == "Important callout"

        # 2b) Image element Cmd+C in Deck A -> Cmd+V onto b-intro in Deck B (imports inset.png!)
        el(pg_a, "inset").click()
        expect(pg_a.locator("#sel-id")).to_have_text("inset")
        pg_a.keyboard.press("ControlOrMeta+c")
        pg_b.keyboard.press("ControlOrMeta+v")
        pasted_img = poll(
            lambda: next((e for e in fx_b.slide("b-intro").get("extras") or [] if e["id"] == "inset-copy"), None),
            what="inset-copy image element pasted cross-deck onto b-intro",
        )
        assert pasted_img["box"] == [700, 380, 180, 120]
        assert (dir_b / pasted_img["src"]).read_bytes() == png_el
        pg_b.wait_for_selector('#stage .slide[data-slide="b-intro"] .el[data-el="inset-copy"] img')
        assert pg_b.locator('#stage .slide[data-slide="b-intro"] .el[data-el="inset-copy"] img').evaluate("img => img.complete ? img.naturalWidth : 0") == 180

        # 3) Filmstrip right-click Copy on Deck A -> right-click Paste on Deck B
        pg_a.locator('.thumb[data-id="fig-a"]').click(button="right")
        pg_a.locator('#ctx-menu button', has_text="Copy").click()
        pg_b.locator('.thumb[data-id="b-intro"]').click(button="right")
        pg_b.locator('#ctx-menu button', has_text="Paste").click()

        ids_b_after = poll(
            lambda: [s["id"] for s in fx_b.doc()["slides"]] if len(fx_b.doc()["slides"]) == 3 else None,
            what="context-menu pasted slide in Deck B",
        )
        assert ids_b_after == ["b-intro", "fig-a-copy", "fig-a"]
    finally:
        pg_a.wait_for_timeout(100)
        pg_b.wait_for_timeout(100)
        ctx_a.close()
        ctx_b.close()
        fx_a.close()
        fx_b.close()
    assert not prob_a, "\n".join(prob_a)
    assert not prob_b, "\n".join(prob_b)


def test_cross_deck_slide_copy_paste_html_to_html(chromium, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    png = _png_bytes("royalblue", (280, 180))
    sha_key = f"sha256:{hashlib.sha256(png).hexdigest()}"
    uri = f"data:image/png;base64,{base64.b64encode(png).decode('ascii')}"

    def make_html(path: Path, slides: list[dict], assets=None, asset_index=None) -> Path:
        doc = {"liv": 1, "meta": {"title": path.stem}, "slides": slides}
        if asset_index:
            doc["asset_index"] = asset_index
        deck = Deck.from_text(yamlio.dumps(doc), path)
        deck.assets = dict(assets or {})
        deck.asset_index = dict(asset_index or {})
        html_text, _, _ = bundle_mod.build_bundle(deck, no_remote=True, system_fonts=True)
        path.write_text(html_text, encoding="utf-8")
        return path

    html_a = make_html(
        tmp_path / "deck_a.html",
        slides=[{"id": "slide-a", "template": "figure", "title": "HTML Slide A", "figure": {"id": "fig", "src": "figures/a.png"}}],
        assets={sha_key: uri},
        asset_index={"figures/a.png": sha_key},
    )
    html_b = make_html(
        tmp_path / "deck_b.html",
        slides=[{"id": "slide-b", "template": "title", "title": "HTML Deck B"}],
    )

    with Background(html_a) as bg_a, Background(html_b) as bg_b:
        ctx_a, pg_a, prob_a = _open_url(chromium, bg_a.base)
        ctx_b, pg_b, prob_b = _open_url(chromium, bg_b.base)
        try:
            # Copy slide-a in HTML Deck A (no thumbnail click needed; nothing selected on stage)
            pg_a.keyboard.press("ControlOrMeta+c")

            # Paste into HTML Deck B
            pg_b.keyboard.press("ControlOrMeta+v")

            poll(
                lambda: [s["id"] for s in bg_b.session.deck.resolved()["slides"]] == ["slide-b", "slide-a"],
                what="slide-a pasted into HTML Deck B",
            )
            pg_b.wait_for_selector('#stage .slide[data-slide="slide-a"] .el[data-el="fig"] img')
            nat_w = pg_b.locator('#stage .slide[data-slide="slide-a"] .el[data-el="fig"] img').evaluate("img => img.complete ? img.naturalWidth : 0")
            assert nat_w == 280
            assert bg_b.session.dirty is True

            # Undo restores Deck B to original slide and drops pasted asset
            pg_b.keyboard.press("ControlOrMeta+z")
            poll(
                lambda: [s["id"] for s in bg_b.session.deck.resolved()["slides"]] == ["slide-b"],
                what="undo removes slide-a from HTML Deck B",
            )
            assert sha_key not in bg_b.session.deck.assets
        finally:
            pg_a.wait_for_timeout(100)
            pg_b.wait_for_timeout(100)
            ctx_a.close()
            ctx_b.close()
    assert not prob_a, "\n".join(prob_a)
    assert not prob_b, "\n".join(prob_b)


def test_copy_paste_agenda_item_adds_editable_agenda_item_and_cross_slide_extra(chromium, tmp_path: Path):
    deck_yaml = """liv: 1
meta: {title: Agenda copy}
agenda:
  - {id: intro, text: Intro}
  - {id: acc, text: Accuracy}
  - {id: end, text: Wrap-up}
slides:
  - id: ag1
    template: agenda
    title: Agenda
    focus: acc
  - id: ag2
    template: agenda
    title: Next up
    focus: end
  - id: s_free
    template: free
    title: Free slide
"""
    fx = make_fixture(tmp_path, deck_yaml)
    ctx, pg, problems = open_page(chromium, fx)
    try:
        # Copy and paste an agenda item onto the same agenda slide -> adds a deck-level agenda entry
        el(pg, "items.acc").click()
        pg.keyboard.press("ControlOrMeta+c")
        pg.keyboard.press("ControlOrMeta+v")

        poll(
            lambda: [a["id"] for a in fx.doc().get("agenda") or []] == ["intro", "acc", "acc-copy", "end"],
            what="acc-copy inserted into deck agenda after acc",
        )
        assert not fx.slide("ag1").get("extras")
        pg.wait_for_selector('#stage .slide[data-slide="ag1"] .el[data-el="items.acc-copy"]')
        expect(el(pg, "items.acc-copy")).to_have_class(re.compile(r"\bselected\b"))

        # Edit the copied agenda item inline -> saves cleanly without any error toast
        el(pg, "items.acc-copy").dblclick()
        pg.wait_for_selector('#stage .el[data-el="items.acc-copy"].editing')
        pg.keyboard.press("ControlOrMeta+a")
        pg.keyboard.type("Ravel status")
        pg.keyboard.press("Escape")

        poll(
            lambda: next((a["text"] for a in fx.doc().get("agenda") or [] if a["id"] == "acc-copy"), None) == "Ravel status",
            what="edited copied agenda item saved as 'Ravel status'",
        )
        assert pg.locator("#toasts .toast.error").count() == 0

        # The new agenda item appears on every agenda slide with the updated text
        goto_slide(pg, "ag2")
        pg.wait_for_selector('#stage .slide[data-slide="ag2"] .el[data-el="items.acc-copy"]')
        expect(el(pg, "items.acc-copy")).to_contain_text("Ravel status")

        # Duplicate on ag2 and undo -> single atomic set_agenda op
        el(pg, "items.acc-copy").click()
        pg.keyboard.press("ControlOrMeta+d")
        poll(
            lambda: [a["id"] for a in fx.doc().get("agenda") or []] == ["intro", "acc", "acc-copy", "acc-copy-copy", "end"],
            what="acc-copy-copy duplicated in deck agenda",
        )
        pg.keyboard.press("ControlOrMeta+z")
        poll(
            lambda: [a["id"] for a in fx.doc().get("agenda") or []] == ["intro", "acc", "acc-copy", "end"],
            what="undo removed duplicated agenda item",
        )

        # Copy the agenda item and paste onto a non-agenda slide -> standalone editable extra without items. prefix
        el(pg, "items.acc-copy").click()
        pg.keyboard.press("ControlOrMeta+c")
        goto_slide(pg, "s_free")
        pg.keyboard.press("ControlOrMeta+v")

        pasted = poll(
            lambda: next((e for e in fx.slide("s_free").get("extras") or [] if e["id"] == "items-acc-copy-copy"), None),
            what="items-acc-copy-copy pasted as standalone extra on s_free",
        )
        assert pasted["text"] == "Ravel status"
        assert [a["id"] for a in fx.doc().get("agenda") or []] == ["intro", "acc", "acc-copy", "end"]

        pg.wait_for_selector('#stage .slide[data-slide="s_free"] .el[data-el="items-acc-copy-copy"]')
        el(pg, "items-acc-copy-copy").dblclick()
        pg.wait_for_selector('#stage .el[data-el="items-acc-copy-copy"].editing')
        pg.keyboard.press("ControlOrMeta+a")
        pg.keyboard.type("Standalone note")
        pg.keyboard.press("Escape")

        poll(
            lambda: next((e["text"] for e in fx.slide("s_free").get("extras") or [] if e["id"] == "items-acc-copy-copy"), None) == "Standalone note",
            what="standalone copied extra edited without error",
        )
        assert pg.locator("#toasts .toast.error").count() == 0
        assert next(a["text"] for a in fx.doc()["agenda"] if a["id"] == "acc-copy") == "Ravel status"
    finally:
        pg.wait_for_timeout(100)
        ctx.close()
        fx.close()
    assert not problems, "\n".join(problems)
