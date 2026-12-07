"""Playwright UI tests for M3-C: type:html widgets, CSS @scope, shield vs interact, inspector, trust gate, SlideRemote & /print."""
from __future__ import annotations

import base64
import io
import json
import re
import time
from pathlib import Path

import pytest
from PIL import Image

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import Error as PlaywrightError, expect  # noqa: E402

from livedeck import bundle, export as export_mod, htmldoc, theme as theme_mod  # noqa: E402
from livedeck.model import Deck, _to_ruamel  # noqa: E402
from livedeck.server import Background  # noqa: E402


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


def _png_data_uri(color: str = "teal", size=(80, 60)) -> str:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def make_html_deck(path: Path, doc: dict, assets: dict[str, str] | None = None) -> Path:
    deck = Deck(
        dir=path.parent,
        path=path,
        doc=_to_ruamel(doc),
        theme=theme_mod.load_theme(path.parent, None),
        storage="html",
        assets=dict(assets or {}),
        asset_index=dict(doc.get("asset_index") or {}),
    )
    htmldoc.save_html(deck, path)
    return path


@pytest.fixture
def m3_env(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("LIVEDECK_NO_NATIVE_DIALOG", "1")
    monkeypatch.setenv("LIVEDECK_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIVEDECK_TRUST_FILE", str(tmp_path / "cfg" / "trusted.json"))
    return tmp_path


def make_page(chromium):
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
    return context, pg, problems


def open_editor(pg, base: str) -> None:
    pg.goto(base + "/")
    pg.wait_for_selector("#stage .slide")
    pg.wait_for_function("performance.now() - window.__lastRender > 250")


def test_widget_css_scope_shield_interact_and_code_inspector(chromium, m3_env: Path):
    widget_js = """
export function mount(root, ctx) {
  window.__mountCalls = (window.__mountCalls || 0) + 1;
  let count = 0;
  const out = root.querySelector('.w-count');
  const stepEl = root.querySelector('.w-step');
  const btn = root.querySelector('.w-btn');
  const slider = root.querySelector('.w-slider');
  const canvas = root.querySelector('.w-canvas');
  if (canvas) canvas.__liveToken = 'keep-me';
  if (stepEl) stepEl.textContent = String(ctx.step);
  btn?.addEventListener('click', () => {
    count += 1;
    out.textContent = String(count);
  });
  slider?.addEventListener('input', () => {
    root.querySelector('.w-val').textContent = slider.value;
  });
  return {
    onStep(s) {
      if (stepEl) stepEl.textContent = String(s);
    },
    destroy() {
      window.__destroyCalls = (window.__destroyCalls || 0) + 1;
    }
  };
}
"""
    doc = {
        "livedeck": 2,
        "meta": {"title": "Widget Test Deck"},
        "slides": [
            {
                "id": "s1",
                "template": "free",
                "title": "Widget Slide",
                "extras": [
                    {
                        "id": "sibling",
                        "type": "text",
                        "text": "Outside box",
                        "box": [48, 460, 220, 40],
                        "style": {"size": 20},
                    },
                    {
                        "id": "demo",
                        "type": "html",
                        "box": [100, 120, 420, 260],
                        "html": '<div class="box"><button class="w-btn" type="button">Bump</button> <span class="w-count">0</span> <span class="w-step">1</span> <input class="w-slider" type="range" min="0" max="10" value="3"> <span class="w-val">3</span><canvas class="w-canvas" width="40" height="20"></canvas></div>',
                        "css": "body { background: rgb(255, 0, 0); }\n.box { color: rgb(255, 0, 255); background: rgb(240, 248, 255); padding: 8px; }",
                        "js": widget_js,
                    },
                ],
            },
            {
                "id": "s2",
                "template": "free",
                "title": "Second Slide",
            },
        ],
    }
    html_path = make_html_deck(m3_env / "widget.html", doc)
    # Pre-trust via trust store so editor mounts widget live
    from livedeck import trust
    trust.allow_file(html_path, Deck.load(html_path))

    bg = Background(html_path, port=0)
    context, pg, problems = make_page(chromium)
    try:
        open_editor(pg, bg.base)
        expect(pg.locator("#trust-banner")).to_be_hidden()

        # 1. Mounted ONLY on primary stage (not in #thumbs)
        pg.wait_for_function("window.__mountCalls === 1")
        assert pg.evaluate("window.__mountCalls") == 1

        # 2. CSS @scope isolation: widget .box is magenta, document.body is NOT red, sibling text is NOT magenta
        box_color = pg.locator('#stage .el-html[data-el="demo"] .box').evaluate("el => getComputedStyle(el).color")
        body_bg = pg.evaluate("getComputedStyle(document.body).backgroundColor")
        sib_color = pg.locator('#stage .el[data-el="sibling"]').evaluate("el => getComputedStyle(el).color")
        assert box_color == "rgb(255, 0, 255)"
        assert body_bg != "rgb(255, 0, 0)"
        assert sib_color != "rgb(255, 0, 255)"

        # 3. Shield mode: clicking inside widget selects it and does NOT click .w-btn; dragging moves widget
        btn_box = pg.locator('#stage .el-html[data-el="demo"] .w-btn').bounding_box()
        pg.mouse.click(btn_box["x"] + btn_box["width"] / 2, btn_box["y"] + btn_box["height"] / 2)
        expect(pg.locator("#sel-id")).to_have_text("demo")
        expect(pg.locator('#stage .el-html[data-el="demo"] .w-count')).to_have_text("0")

        # Drag widget while shielded
        w_box = pg.locator('#stage .el-html[data-el="demo"]').bounding_box()
        pg.mouse.move(w_box["x"] + w_box["width"] / 2, w_box["y"] + w_box["height"] / 2)
        pg.mouse.down()
        pg.mouse.move(w_box["x"] + w_box["width"] / 2 + 40, w_box["y"] + w_box["height"] / 2 + 20, steps=4)
        pg.mouse.up()
        expect(pg.locator("#dirty-badge")).to_have_text("• Edited")
        moved_x = next(e for e in bg.session.deck.resolved()["slides"][0]["elements"] if e["id"] == "demo")["box"][0]
        assert moved_x > 105

        # Rotate handle live preview does NOT destroy <canvas> live DOM state mid-drag
        rot = pg.locator("#overlay .rot-handle")
        rb = rot.bounding_box()
        pg.mouse.move(rb["x"] + rb["width"] / 2, rb["y"] + rb["height"] / 2)
        pg.mouse.down()
        pg.mouse.move(rb["x"] + 30, rb["y"] + 10, steps=3)
        assert pg.evaluate("document.querySelector('#stage .w-canvas')?.__liveToken") == "keep-me"
        pg.mouse.up()

        # 4. Enter Interact mode via #ins-interact (and test live button + slider + bypassed stage keys)
        expect(pg.locator("#ins-interact")).to_be_visible()
        pg.locator("#ins-interact").click()
        expect(pg.locator('#stage .el-html[data-el="demo"]')).to_have_class(re.compile(r"is-interacting"))
        expect(pg.locator("#ins-interact")).to_have_text("Exit Interact")

        pg.locator('#stage .el-html[data-el="demo"] .w-btn').click()
        expect(pg.locator('#stage .el-html[data-el="demo"] .w-count')).to_have_text("1")

        # Pressing Space / R / Backspace in Interact mode must NOT advance/open remote/delete widget
        pg.keyboard.press(" ")
        pg.keyboard.press("r")
        pg.keyboard.press("Backspace")
        expect(pg.locator('#stage .el-html[data-el="demo"]')).to_be_visible()
        expect(pg.locator("#remote-dialog")).to_have_count(0)

        # Escape exits Interact mode and restores .widget-shield
        pg.keyboard.press("Escape")
        expect(pg.locator("#ins-interact")).to_have_text("Interact")
        assert "is-interacting" not in (pg.locator('#stage .el-html[data-el="demo"]').get_attribute("class") or "")

        # Double-clicking .el-html also enters Interact mode
        w_box2 = pg.locator('#stage .el-html[data-el="demo"]').bounding_box()
        pg.mouse.dblclick(w_box2["x"] + w_box2["width"] / 2, w_box2["y"] + w_box2["height"] / 2)
        expect(pg.locator("#ins-interact")).to_have_text("Exit Interact")
        # Clicking outside exits Interact mode
        pg.locator('#stage .el[data-el="sibling"]').click()
        expect(pg.locator("#ins-interact")).to_have_count(0)

        # 5. Widget code inspector: edit HTML and Apply Code, then Undo
        pg.locator('#stage .el-html[data-el="demo"]').click()
        expect(pg.locator("#ins-widget-code")).to_be_visible()
        pg.locator("#ins-w-html").fill('<div class="box"><span class="updated">Live Edited</span></div>')
        pg.locator("#ins-w-apply").click()
        expect(pg.locator('#stage .el-html[data-el="demo"] .updated')).to_have_text("Live Edited")

        # Undo restores original widget HTML
        pg.keyboard.press("ControlOrMeta+z")
        expect(pg.locator('#stage .el-html[data-el="demo"] .w-btn')).to_be_visible()

        # 6. Editor Remote dialog via R hotkey
        pg.keyboard.press("r")
        expect(pg.locator("#remote-dialog")).to_be_visible()
        pg.locator("#remote-dialog-close").click()
        expect(pg.locator("#remote-dialog")).to_be_hidden()
    finally:
        pg.wait_for_timeout(100)
        context.close()
        bg.close()
    assert not problems, "\n".join(problems)


def test_trust_gate_blocks_xss_until_allowed(chromium, m3_env: Path):
    doc = {
        "livedeck": 2,
        "meta": {"title": "Untrusted Deck"},
        "slides": [
            {
                "id": "s1",
                "template": "free",
                "title": "Check Trust",
                "extras": [
                    {
                        "id": "evil",
                        "type": "html",
                        "box": [48, 110, 400, 220],
                        "html": '<img src="x" onerror="window.__xssHtml=1"><div class="ok">Trusted Content</div>',
                        "js": "export function mount(root) { window.__xssJs = 1; }",
                    }
                ],
            }
        ],
    }
    # Write untrusted.html directly without calling trust.allow_file
    html_path = make_html_deck(m3_env / "untrusted.html", doc)
    bg = Background(html_path, port=0)
    # Ensure session starts untrusted if M3-D hasn't set it or did set it
    if not bg.session.untrusted:
        bg.session.untrusted = True

    context, pg, problems = make_page(chromium)
    try:
        open_editor(pg, bg.base)
        expect(pg.locator("#trust-banner")).to_be_visible()
        expect(pg.locator('#stage .el-html[data-el="evil"] .widget-untrusted')).to_be_visible()
        assert pg.evaluate("window.__xssHtml") is None
        assert pg.evaluate("window.__xssJs") is None

        # Inspect Scripts selects widget and shows code safely without executing
        pg.locator("#btn-trust-inspect").click()
        expect(pg.locator("#sel-id")).to_have_text("evil")
        expect(pg.locator("#ins-w-html")).to_be_visible()
        assert "onerror" in pg.locator("#ins-w-html").input_value()
        assert pg.evaluate("window.__xssHtml") is None
        assert pg.evaluate("window.__xssJs") is None

        # If server implements POST /api/trust (M3-D), verify clicking Allow & Run Scripts mounts live
        import urllib.request
        import urllib.error
        req = urllib.request.Request(bg.base + "/api/trust", data=b"{}", headers={"Content-Type": "application/json", "X-Livedeck": "1"})
        try:
            with urllib.request.urlopen(req, timeout=2) as resp:
                has_trust_api = resp.status == 200
        except urllib.error.HTTPError as e:
            has_trust_api = e.code != 404

        if has_trust_api:
            # Re-open untrusted for clean UI click verification
            bg.session.untrusted = True
            open_editor(pg, bg.base)
            expect(pg.locator("#trust-banner")).to_be_visible()
            pg.locator("#btn-trust-allow").click()
            expect(pg.locator("#trust-banner")).to_be_hidden()
            pg.wait_for_function("window.__xssJs === 1")
            expect(pg.locator('#stage .el-html[data-el="evil"] .ok')).to_have_text("Trusted Content")
            # Ignore expected 404 from <img src="x"> only AFTER trust was granted
            problems[:] = [p for p in problems if not p.endswith("/x")]
    finally:
        pg.wait_for_timeout(100)
        context.close()
        bg.close()
    assert not problems, "\n".join(problems)


def test_present_and_standalone_slideremote_controls_steps_and_print(chromium, m3_env: Path):
    poster_uri = _png_data_uri("navy")
    widget_js = """
export function mount(root, ctx) {
  let active = false;
  let val = 42;
  const stepEl = root.querySelector('.s-step');
  const valEl = root.querySelector('.s-val');
  const modeEl = root.querySelector('.s-mode');
  const imgEl = root.querySelector('.s-img');
  if (imgEl) imgEl.src = ctx.asset('sha256:' + 'a'.repeat(64));
  const syncUi = () => {
    if (stepEl) stepEl.textContent = String(ctx.step);
    if (valEl) valEl.textContent = String(val);
    if (modeEl) modeEl.textContent = active ? 'ON' : 'OFF';
    ctx.setControls({
      title: 'Live Sim',
      items: [
        { type: 'slider', label: 'Gain', min: 0, max: 100, step: 1, value: val, action: 'set_gain' },
        { type: 'button', label: 'Toggle', action: 'toggle_mode', active }
      ]
    });
  };
  syncUi();
  return {
    onStep(s) {
      if (stepEl) stepEl.textContent = String(s);
    },
    onAction(action, payload) {
      if (action === 'toggle_mode') active = !active;
      if (action === 'set_gain') val = Number(payload);
      syncUi();
    }
  };
}
"""
    import hashlib
    raw_png = base64.b64decode(poster_uri.split(",", 1)[1])
    fake_sha = "sha256:" + "a" * 64
    real_sha = "sha256:" + hashlib.sha256(raw_png).hexdigest()
    widget_js = widget_js.replace("'sha256:' + 'a'.repeat(64)", json.dumps(real_sha))

    doc = {
        "livedeck": 2,
        "meta": {"title": "Present Remote Deck"},
        "slides": [
            {
                "id": "s1",
                "template": "free",
                "title": "Interactive Present",
                "extras": [
                    {
                        "id": "ctrl",
                        "type": "html",
                        "box": [48, 110, 600, 300],
                        "html": '<div class="panel"><span class="s-step"></span> <span class="s-val"></span> <span class="s-mode"></span><img class="s-img" width="20" height="20"></div>',
                        "css": ".panel { font-size: 20pt; color: #0f172a; }",
                        "js": widget_js,
                    },
                    {
                        "id": "later",
                        "type": "text",
                        "text": "Step 2 text",
                        "box": [48, 430, 300, 40],
                        "step": 2,
                    },
                ],
            }
        ],
    }
    assets = {real_sha: poster_uri}
    html_path = make_html_deck(m3_env / "present_deck.html", doc, assets=assets)
    from livedeck import trust
    trust.allow_file(html_path, Deck.load(html_path))

    # Standalone file:// verification
    standalone_path = m3_env / "standalone.html"
    standalone_html = bundle.bundle_html(Deck.load(html_path), assets=assets, public=True)
    standalone_path.write_text(standalone_html, encoding="utf-8")

    bg = Background(html_path, port=0)
    context, pg, problems = make_page(chromium)
    try:
        for url in (bg.base + "/present", standalone_path.as_uri()):
            pg.goto(url)
            if url.startswith("file://"):
                # Verify stale localStorage slide id falls back to first slide instead of blank stage
                pg.evaluate(
                    "() => { localStorage.setItem('livedeck.present.at:' + location.pathname, JSON.stringify({ id: 'nonexistent-slide', step: 1 })); }"
                )
                pg.reload()
            pg.wait_for_selector("#stage .slide")
            expect(pg.locator("#stage .s-val")).to_have_text("42")
            expect(pg.locator("#stage .s-mode")).to_have_text("OFF")
            expect(pg.locator("#stage .s-step")).to_have_text("1")

            # Step advance calls onStep without remounting
            pg.keyboard.press("ArrowRight")
            expect(pg.locator("#stage .s-step")).to_have_text("2")

            # Press R -> SlideRemote modal -> Test Phone Simulator
            pg.keyboard.press("r")
            expect(pg.locator(".sr-modal-bg")).to_be_visible()
            pg.locator('[data-sr-m="sim"]').click()
            expect(pg.locator(".sr-sim-drawer")).to_be_visible()

            # Simulator controls render from ctx.setControls and drive onAction
            sim_controls = pg.locator('.sr-sim-drawer [data-sr="controls"]')
            expect(sim_controls).to_contain_text("Live Sim")
            sim_controls.get_by_role("button", name="Toggle").click()
            expect(pg.locator("#stage .s-mode")).to_have_text("ON")

            slider = sim_controls.locator('input[type="range"]')
            slider.fill("77")
            slider.dispatch_event("input")
            expect(pg.locator("#stage .s-val")).to_have_text("77")

            # Laser button + mouse laser on #frame
            pg.locator("#btn-laser").click()
            fbox = pg.locator("#frame").bounding_box()
            pg.mouse.move(fbox["x"] + 120, fbox["y"] + 80)
            expect(pg.locator("#frame #laser")).to_be_visible()
            pg.locator("#btn-laser").click()

        # /print waits for widgets and exports non-empty PDF
        pg.goto(bg.base + "/print?steps=all")
        pg.wait_for_selector('html[data-ready="1"]', state="attached")
        expect(pg.locator(".page").first.locator(".s-val")).to_have_text("42")
        pdf_out = m3_env / "out.pdf"
        res = export_mod.export_pdf(bg.base, pdf_out, steps="all")
        assert pdf_out.is_file() and pdf_out.stat().st_size > 1000
        assert res["pages"] == 2
    finally:
        pg.wait_for_timeout(100)
        context.close()
        bg.close()
    assert not problems, "\n".join(problems)


def test_widget_error_reported_in_snapshot_and_measure(chromium, m3_env: Path):
    doc = {
        "livedeck": 2,
        "meta": {"title": "Broken Widget"},
        "slides": [
            {
                "id": "s1",
                "template": "free",
                "title": "Broken",
                "extras": [
                    {
                        "id": "boom",
                        "type": "html",
                        "box": [48, 110, 400, 200],
                        "html": "<div>ok</div>",
                        "js": "export function mount() { throw new Error('boom inside widget'); }",
                    }
                ],
            }
        ],
    }
    html_path = make_html_deck(m3_env / "broken.html", doc)
    from livedeck import trust
    trust.allow_file(html_path, Deck.load(html_path))

    bg = Background(html_path, port=0)
    context, pg, problems = make_page(chromium)
    try:
        pg.goto(bg.base + "/snapshot")
        pg.wait_for_selector('pre#layout[data-ready="1"]', state="attached")
        layout = json.loads(pg.locator("pre#layout").textContent() if hasattr(pg.locator("pre#layout"), "textContent") else pg.locator("pre#layout").text_content())
        err = layout["slides"]["s1"]["elements"]["boom"].get("widget_error", "")
        assert "boom inside widget" in err
    finally:
        pg.wait_for_timeout(100)
        context.close()
        bg.close()
    assert not problems, "\n".join(problems)
