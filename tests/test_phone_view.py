"""Tests for Liv editor Phone view (stacked Lite mode for mobile / tailnet)."""
from __future__ import annotations

import json
import os
import select
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import pytest

from liv import chrome
from liv.server import Background, create_starter_html


def test_phone_view_markup_css_and_js_served(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    deck_html = tmp_path / "phone_test.html"
    create_starter_html(deck_html, title="Phone Test Deck")
    with Background(deck_html, port=0) as bg:
        html = urllib.request.urlopen(bg.base + "/").read().decode("utf-8")
        css = urllib.request.urlopen(bg.base + "/web/css/editor.css").read().decode("utf-8")
        js = urllib.request.urlopen(bg.base + "/web/js/editor.js").read().decode("utf-8")
        chat_js = urllib.request.urlopen(bg.base + "/web/js/chat.js").read().decode("utf-8")

    assert "viewport-fit=cover" in html
    assert 'id="phone-opts-btn"' in html
    assert 'id="phone-multi-btn"' in html
    assert 'id="phone-clear-sel"' in html
    assert "body.phone.lite #layout" in css
    assert "body.phone.lite #agent-select" in css
    assert "font-size: 16px" in css
    assert "function syncPhoneMode(" in js
    assert "function handlePhoneTap(" in js
    assert "async function flushState(" in js
    assert "async function handleSlideSwitch(" in chat_js


class _PhoneChrome:
    """Minimal stdlib headless Chrome CDP driver with mobile viewport emulation."""

    def __init__(self, width: int = 390, height: int = 844, mobile: bool = True, scale: float = 1):
        self._buf = b""
        self._n = 0
        self._responses: dict[int, dict] = {}
        self._profile = Path(tempfile.mkdtemp(prefix="liv-phone-test-"))
        exe = chrome.find_browser()
        r_cmd, w_cmd = os.pipe()
        r_out, w_out = os.pipe()
        args = [
            "--headless=new", "--no-first-run", "--no-default-browser-check",
            f"--user-data-dir={self._profile}", "--remote-debugging-pipe",
            "--hide-scrollbars", "--mute-audio", "--disable-extensions",
            f"--force-device-scale-factor={scale}", f"--window-size={width},{height}", "about:blank",
        ]
        try:
            self._proc = subprocess.Popen(
                ["/bin/sh", "-c", f'exec "$0" "$@" 3<&{r_cmd} 4>&{w_out}', exe, *args],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                pass_fds=(r_cmd, w_out),
            )
        finally:
            os.close(r_cmd)
            os.close(w_out)
        self._w = os.fdopen(w_cmd, "wb", buffering=0)
        self._r = os.fdopen(r_out, "rb", buffering=0)
        target = None
        for _ in range(100):
            targets = self._call("Target.getTargets", session=None)["targetInfos"]
            target = next((t for t in targets if t["type"] == "page"), None)
            if target:
                break
            time.sleep(0.05)
        assert target is not None, "Chrome opened no page"
        self._sid = self._call(
            "Target.attachToTarget", {"targetId": target["targetId"], "flatten": True}, session=None
        )["sessionId"]
        self._call("Page.enable")
        self._call("Runtime.enable")
        self._call(
            "Emulation.setDeviceMetricsOverride",
            {"width": width, "height": height, "deviceScaleFactor": scale, "mobile": mobile},
        )

    def _call(self, method: str, params: dict | None = None, session: str | None = "DEFAULT") -> dict:
        sid = self._sid if session == "DEFAULT" else session
        self._n += 1
        mid = self._n
        msg = {"id": mid, "method": method, "params": params or {}}
        if sid:
            msg["sessionId"] = sid
        self._w.write(json.dumps(msg).encode() + b"\0")
        end = time.time() + 30.0
        while mid not in self._responses:
            while b"\0" not in self._buf:
                left = end - time.time()
                if left <= 0:
                    raise TimeoutError(method)
                if select.select([self._r], [], [], left)[0]:
                    self._buf += self._r.read(1 << 20)
            raw, _, self._buf = self._buf.partition(b"\0")
            m = json.loads(raw)
            if "id" in m:
                self._responses[m["id"]] = m
        ans = self._responses.pop(mid)
        if "error" in ans:
            raise RuntimeError(ans["error"])
        return ans.get("result", {})

    def goto(self, url: str) -> None:
        self._call("Page.navigate", {"url": url})
        deadline = time.time() + 10.0
        while time.time() < deadline:
            ready = self.eval("document.readyState === 'complete' && Boolean(document.getElementById('agent-panel'))")
            if ready:
                time.sleep(0.3)
                return
            time.sleep(0.05)
        raise TimeoutError(f"Page did not load: {url}")

    def eval(self, expr: str):
        r = self._call("Runtime.evaluate", {"expression": expr, "returnByValue": True})
        if "exceptionDetails" in r:
            raise RuntimeError(f"JS exception: {r['exceptionDetails']}")
        return (r.get("result") or {}).get("value")

    def close(self) -> None:
        try:
            self._call("Browser.close", session=None)
        except Exception:
            pass
        for f in (self._w, self._r):
            try:
                f.close()
            except Exception:
                pass
        try:
            self._proc.wait(timeout=3)
        except Exception:
            self._proc.kill()
        shutil.rmtree(self._profile, ignore_errors=True)


def _make_fake_agent_config(tmp_path: Path) -> Path:
    bot = tmp_path / "fake_bot.py"
    bot.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "prompt = sys.stdin.read().strip() or ' '.join(sys.argv[1:])\n"
        "print('Echo reply: ' + prompt.splitlines()[-1][:80])\n",
        encoding="utf-8",
    )
    bot.chmod(bot.stat().st_mode | stat.S_IEXEC)
    cfg = tmp_path / "agent.json"
    cfg.write_text(
        json.dumps({
            "default": "bot",
            "agents": {
                "agy": False,
                "claude": False,
                "codex": False,
                "bot": {
                    "kind": "custom",
                    "label": "Fast Bot",
                    "command": str(bot),
                    "args": ["{prompt}"],
                },
                "alt": {
                    "kind": "custom",
                    "label": "Alt Bot",
                    "command": str(bot),
                    "args": ["{prompt}"],
                },
            },
        }),
        encoding="utf-8",
    )
    return cfg


def test_phone_view_layout_selection_swipe_and_auto_new_request(tmp_path: Path, monkeypatch):
    try:
        chrome.find_browser()
    except chrome.ChromeNotFound:
        pytest.skip("No Chromium-family browser installed")

    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))
    monkeypatch.setenv("LIV_AGENT_CONFIG", str(_make_fake_agent_config(tmp_path)))

    deck_html = tmp_path / "phone_browser.html"
    create_starter_html(deck_html, title="Phone Deck")

    with Background(deck_html, port=0) as bg:
        br = _PhoneChrome(390, 844, mobile=True)
        try:
            br.goto(bg.base + "/")

            # 1. Auto-defaults to phone + Lite mode with stacked slide (top) and agent panel (bottom)
            st0 = br.eval("""(() => {
                const main = document.getElementById('main').getBoundingClientRect();
                const agent = document.getElementById('agent-panel').getBoundingClientRect();
                const sel = document.getElementById('agent-select');
                const inp = document.getElementById('agent-input');
                return {
                    phone: document.body.classList.contains('phone'),
                    lite: document.body.classList.contains('lite'),
                    agentHidden: document.getElementById('agent-panel').hidden,
                    stacked: main.bottom <= agent.top + 2 && main.top < agent.top,
                    noHorizOverflow: document.documentElement.scrollWidth <= window.innerWidth + 1,
                    selectVisible: getComputedStyle(sel).display !== 'none',
                    selectOptions: [...sel.options].map(o => o.value),
                    inputFontPx: parseFloat(getComputedStyle(inp).fontSize),
                    selectFontPx: parseFloat(getComputedStyle(sel).fontSize),
                    inputFocused: document.activeElement === inp,
                    navBtns: document.querySelectorAll('#lite-slides .lite-nav-btn').length,
                };
            })()""")
            assert st0["phone"] is True
            assert st0["lite"] is True
            assert st0["agentHidden"] is False
            assert st0["stacked"] is True
            assert st0["noHorizOverflow"] is True
            assert st0["selectVisible"] is True
            assert st0["selectOptions"] == ["bot", "alt"]
            assert st0["inputFontPx"] >= 16.0
            assert st0["selectFontPx"] >= 16.0
            assert st0["inputFocused"] is False
            assert st0["navBtns"] == 2

            # 2. Tap-to-select on slide updates Sees: without entering inline text edit; Multi selects multiple
            tap_res = br.eval("""(() => {
                const el = document.querySelector('#stage .el[data-el="title"]');
                const r = el.getBoundingClientRect();
                const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
                el.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, clientX: cx, clientY: cy, pointerId: 1, pointerType: 'touch' }));
                window.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, clientX: cx, clientY: cy, pointerId: 1, pointerType: 'touch' }));
                return {
                    selText: document.getElementById('agent-sel').textContent.trim(),
                    editing: document.getElementById('stage').classList.contains('editing'),
                    clearHidden: document.getElementById('phone-clear-sel').hidden,
                };
            })()""")
            assert "/ title" in tap_res["selText"]
            assert tap_res["editing"] is False
            assert tap_res["clearHidden"] is False

            # Toggle Multi and tap second element -> 2 elements selected
            multi_res = br.eval("""(() => {
                document.getElementById('phone-multi-btn').click();
                const els = [...document.querySelectorAll('#stage .el[data-el]')];
                const second = els.find(n => n.dataset.el !== 'title');
                const r = second.getBoundingClientRect();
                const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
                second.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, clientX: cx, clientY: cy, pointerId: 2, pointerType: 'touch' }));
                window.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, clientX: cx, clientY: cy, pointerId: 2, pointerType: 'touch' }));
                return document.getElementById('agent-sel').textContent.trim();
            })()""")
            assert "2 elements" in multi_res

            # Clear selection button works
            br.eval("document.getElementById('phone-clear-sel').click()")
            assert "/" not in br.eval("document.getElementById('agent-sel').textContent.trim()")

            # 3. Switch agent picker, send a request on Slide 1, wait for reply
            br.eval("""(() => {
                const sel = document.getElementById('agent-select');
                sel.value = 'alt';
                sel.dispatchEvent(new Event('change', { bubbles: true }));
                const inp = document.getElementById('agent-input');
                inp.value = 'Polish slide one headline';
                inp.dispatchEvent(new Event('input', { bubbles: true }));
                document.getElementById('agent-send').click();
            })()""")

            deadline = time.time() + 8.0
            while time.time() < deadline:
                done = br.eval("document.querySelectorAll('#agent-messages .msg-asst:not(.is-running)').length")
                if done >= 1:
                    break
                time.sleep(0.1)
            assert br.eval("document.querySelectorAll('#agent-messages .msg-asst:not(.is-running)').length") >= 1
            first_slide = br.eval("document.querySelector('#lite-slides .lite-slide-pill.is-active').dataset.liteSlide")
            first_tab = br.eval("document.querySelector('#agent-tabs .agent-tab.is-active')?.dataset.taskTab || ''")
            assert first_tab

            # 4. Swipe left on #stage-wrap -> flips to Slide 2 AND automatically opens a new empty agent request!
            br.eval("""(() => {
                const wrap = document.getElementById('stage-wrap');
                const r = wrap.getBoundingClientRect();
                const y = r.top + r.height / 2;
                wrap.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, clientX: r.right - 30, clientY: y, pointerId: 3, pointerType: 'touch' }));
                window.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, clientX: r.left + 30, clientY: y, pointerId: 3, pointerType: 'touch' }));
                window.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, clientX: r.left + 30, clientY: y, pointerId: 3, pointerType: 'touch' }));
            })()""")

            deadline = time.time() + 5.0
            while time.time() < deadline:
                cur_tab = br.eval("document.querySelector('#agent-tabs .agent-tab.is-active')?.dataset.taskTab || ''")
                if cur_tab and cur_tab != first_tab:
                    break
                time.sleep(0.08)

            after_swipe = br.eval("""({
                slideId: document.querySelector('#lite-slides .lite-slide-pill.is-active').dataset.liteSlide,
                activeTab: document.querySelector('#agent-tabs .agent-tab.is-active')?.dataset.taskTab || '',
                msgCount: document.querySelectorAll('#agent-messages .msg').length,
                tabCount: document.querySelectorAll('#agent-tabs .agent-tab').length,
                selText: document.getElementById('agent-sel').textContent.trim(),
                inputFocused: document.activeElement === document.getElementById('agent-input'),
            })""")
            assert after_swipe["slideId"] != first_slide
            assert after_swipe["activeTab"] != first_tab
            assert after_swipe["msgCount"] == 0
            assert after_swipe["tabCount"] >= 2
            assert "p2 " in after_swipe["selText"]
            assert after_swipe["inputFocused"] is False

            # 5. On the same slide (Slide 2), select an element, send a request, then click + New for another request
            br.eval("""(() => {
                const el = document.querySelector('#stage .el[data-el]');
                const r = el.getBoundingClientRect();
                const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
                el.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, clientX: cx, clientY: cy, pointerId: 4, pointerType: 'touch' }));
                window.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, clientX: cx, clientY: cy, pointerId: 4, pointerType: 'touch' }));
                const inp = document.getElementById('agent-input');
                inp.value = 'Tighten slide two copy';
                inp.dispatchEvent(new Event('input', { bubbles: true }));
                document.getElementById('agent-send').click();
            })()""")
            deadline = time.time() + 8.0
            while time.time() < deadline:
                if br.eval("document.querySelectorAll('#agent-messages .msg-asst:not(.is-running)').length") >= 1:
                    break
                time.sleep(0.1)
            second_tab = br.eval("document.querySelector('#agent-tabs .agent-tab.is-active')?.dataset.taskTab || ''")
            assert second_tab != first_tab

            # Click + New on the same slide -> opens a third empty request while staying on Slide 2
            br.eval("document.getElementById('agent-new').click()")
            deadline = time.time() + 5.0
            while time.time() < deadline:
                t = br.eval("document.querySelector('#agent-tabs .agent-tab.is-active')?.dataset.taskTab || ''")
                if t and t != second_tab:
                    break
                time.sleep(0.08)
            third_state = br.eval("""({
                slideId: document.querySelector('#lite-slides .lite-slide-pill.is-active').dataset.liteSlide,
                activeTab: document.querySelector('#agent-tabs .agent-tab.is-active')?.dataset.taskTab || '',
                msgCount: document.querySelectorAll('#agent-messages .msg').length,
            })""")
            assert third_state["slideId"] == after_swipe["slideId"]
            assert third_state["activeTab"] != second_tab
            assert third_state["msgCount"] == 0

            # 6. Click prev button (<) -> flips back to Slide 1
            br.eval("""document.querySelector('#lite-slides [data-lite-nav="-1"]').click()""")
            time.sleep(0.15)
            assert br.eval("document.querySelector('#lite-slides .lite-slide-pill.is-active').dataset.liteSlide") == first_slide

            # 7. ?phone=0 opts out of phone mode even on narrow viewport
            br.goto(bg.base + "/?phone=0")
            assert br.eval("document.body.classList.contains('phone')") is False
        finally:
            br.close()

        # 8. ?phone=1 forces phone view even on desktop 1280x800 viewport
        desk = _PhoneChrome(1280, 800, mobile=False)
        try:
            desk.goto(bg.base + "/?phone=1")
            assert desk.eval("document.body.classList.contains('phone') && document.body.classList.contains('lite')") is True
        finally:
            desk.close()
