"""Tests for Liv editor Lite mode (focused agent-editing workspace)."""
from __future__ import annotations

import base64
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


def test_lite_mode_markup_css_and_shortcuts_served(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    deck_html = tmp_path / "lite_test.html"
    create_starter_html(deck_html, title="Lite Test Deck")
    with Background(deck_html, port=0) as bg:
        html = urllib.request.urlopen(bg.base + "/").read().decode("utf-8")
        css = urllib.request.urlopen(bg.base + "/web/css/editor.css").read().decode("utf-8")
        js = urllib.request.urlopen(bg.base + "/web/js/editor.js").read().decode("utf-8")

    assert 'id="lite-btn"' in html
    assert 'id="lite-slides"' in html
    assert "⇧⌘L" in html
    assert "body.lite #film" in css
    assert "body.lite #agent-panel" in css
    assert ".lite-slide-pill.is-active" in css
    assert "function toggleLite(" in js
    assert "function renderLiteSlides(" in js


class _PipeChrome:
    """Minimal stdlib headless Chrome CDP driver for real browser verification."""

    def __init__(self, width: int = 1280, height: int = 800):
        self._buf = b""
        self._n = 0
        self._responses: dict[int, dict] = {}
        self._profile = Path(tempfile.mkdtemp(prefix="liv-lite-test-"))
        exe = chrome.find_browser()
        r_cmd, w_cmd = os.pipe()
        r_out, w_out = os.pipe()
        args = [
            "--headless=new", "--no-first-run", "--no-default-browser-check",
            f"--user-data-dir={self._profile}", "--remote-debugging-pipe",
            "--hide-scrollbars", "--mute-audio", "--disable-extensions",
            "--force-device-scale-factor=1", f"--window-size={width},{height}", "about:blank",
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
            {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False},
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
            ready = self.eval("document.readyState === 'complete' && Boolean(document.getElementById('lite-btn'))")
            if ready:
                time.sleep(0.25)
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


def test_lite_mode_toggle_slide_pills_and_restore_in_browser(tmp_path: Path, monkeypatch):
    try:
        chrome.find_browser()
    except chrome.ChromeNotFound:
        pytest.skip("No Chromium-family browser installed")

    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))
    deck_html = tmp_path / "lite_browser.html"
    create_starter_html(deck_html, title="Lite Browser Deck")

    with Background(deck_html, port=0) as bg:
        br = _PipeChrome(1280, 800)
        try:
            br.goto(bg.base + "/")

            # Initial full-editor state: Lite off, Properties open, Agent closed, #lite-slides hidden
            st0 = br.eval("""({
                lite: document.body.classList.contains('lite'),
                liteLabel: document.getElementById('lite-btn').textContent.trim(),
                propsHidden: document.getElementById('side').hidden,
                agentHidden: document.getElementById('agent-panel').hidden,
                pillsHidden: document.getElementById('lite-slides').hidden,
            })""")
            assert st0 == {
                "lite": False,
                "liteLabel": "Lite",
                "propsHidden": False,
                "agentHidden": True,
                "pillsHidden": True,
            }

            # Click Lite button -> enters Lite mode, hides clutter, opens Agent Chat, shows slide pills
            br.eval("document.getElementById('lite-btn').click()")
            time.sleep(0.15)
            st1 = br.eval("""({
                lite: document.body.classList.contains('lite'),
                liteLabel: document.getElementById('lite-btn').textContent.trim(),
                propsHidden: document.getElementById('side').hidden,
                agentHidden: document.getElementById('agent-panel').hidden,
                pillsHidden: document.getElementById('lite-slides').hidden,
                pillCount: document.querySelectorAll('#lite-slides .lite-slide-pill').length,
                filmDisp: getComputedStyle(document.getElementById('film')).display,
                slideHeadDisp: getComputedStyle(document.getElementById('slide-head')).display,
                stepsDisp: getComputedStyle(document.getElementById('steps')).display,
                saveDisp: getComputedStyle(document.getElementById('save')).display,
                modelDisp: getComputedStyle(document.getElementById('agent-opts')).display,
            })""")
            assert st1["lite"] is True
            assert st1["liteLabel"] == "Full editor"
            assert st1["propsHidden"] is True
            assert st1["agentHidden"] is False
            assert st1["pillsHidden"] is False
            assert st1["pillCount"] >= 2
            assert st1["filmDisp"] == "none"
            assert st1["slideHeadDisp"] == "none"
            assert st1["stepsDisp"] == "none"
            assert st1["saveDisp"] == "none"
            assert st1["modelDisp"] == "none"

            # Click second slide pill -> switches active slide cleanly
            first_id = br.eval("document.querySelector('#lite-slides .lite-slide-pill.is-active').dataset.liteSlide")
            br.eval("document.querySelectorAll('#lite-slides .lite-slide-pill')[1].click()")
            time.sleep(0.1)
            second_id = br.eval("document.querySelector('#lite-slides .lite-slide-pill.is-active').dataset.liteSlide")
            assert second_id != first_id

            # Click Full editor -> exits Lite mode and restores pre-Lite panel states!
            br.eval("document.getElementById('lite-btn').click()")
            time.sleep(0.15)
            st2 = br.eval("""({
                lite: document.body.classList.contains('lite'),
                liteLabel: document.getElementById('lite-btn').textContent.trim(),
                propsHidden: document.getElementById('side').hidden,
                agentHidden: document.getElementById('agent-panel').hidden,
                pillsHidden: document.getElementById('lite-slides').hidden,
                filmDisp: getComputedStyle(document.getElementById('film')).display,
            })""")
            assert st2["lite"] is False
            assert st2["liteLabel"] == "Lite"
            assert st2["propsHidden"] is False
            assert st2["agentHidden"] is True
            assert st2["pillsHidden"] is True
            assert st2["filmDisp"] != "none"

            # ?lite=1 URL param opens directly in Lite mode
            br.goto(bg.base + "/?lite=1")
            assert br.eval("document.body.classList.contains('lite') && !document.getElementById('agent-panel').hidden") is True
        finally:
            br.close()
