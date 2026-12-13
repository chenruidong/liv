"""Tests for dynamic browser tab title in the Liv editor."""
from __future__ import annotations

import json
import os
import re
import select
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

import pytest

from liv import chrome, server

TITLE_RE = re.compile(r"<title>(.*?)</title>", re.DOTALL)


def _write_deck(deck_dir: Path, yaml_text: str) -> Path:
    deck_dir.mkdir(parents=True, exist_ok=True)
    (deck_dir / "deck.yaml").write_text(yaml_text, encoding="utf-8")
    return deck_dir


def _get_text(url: str) -> str:
    with urllib.request.urlopen(url, timeout=5) as resp:
        return resp.read().decode("utf-8")


def _post_json(url: str, body: object) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Liv": "1"},
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _extract_title(html_text: str) -> str:
    m = TITLE_RE.search(html_text)
    assert m is not None, "expected <title> tag in HTML"
    return m.group(1)


class _ChromePage:
    """Minimal stdlib-only headless Chrome CDP client over --remote-debugging-pipe."""

    def __init__(self, browser: str):
        self._buf = b""
        self._n = 0
        self._proc: subprocess.Popen | None = None
        self._profile = Path(tempfile.mkdtemp(prefix="liv-tab-title-"))
        r_cmd, w_cmd = os.pipe()
        r_out, w_out = os.pipe()
        args = [
            "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            f"--user-data-dir={self._profile}", "--remote-debugging-pipe",
            "--mute-audio", "--disable-extensions", "--window-size=1280,800", "about:blank",
        ]
        try:
            self._proc = subprocess.Popen(
                ["/bin/sh", "-c", f'exec "$0" "$@" 3<&{r_cmd} 4>&{w_out}', browser, *args],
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
            time.sleep(0.1)
        assert target is not None, "Chrome did not create a page target"
        self._session = self._call(
            "Target.attachToTarget",
            {"targetId": target["targetId"], "flatten": True},
            session=None,
        )["sessionId"]
        self._call("Page.enable")
        self._call("Runtime.enable")

    def _call(self, method: str, params: dict | None = None, *, session: str | None = ..., timeout: float = 10.0) -> dict:
        self._n += 1
        cid = self._n
        msg = {"id": cid, "method": method, "params": params or {}}
        sid = self._session if session is ... else session
        if sid:
            msg["sessionId"] = sid
        self._w.write(json.dumps(msg).encode("utf-8") + b"\0")
        end = time.monotonic() + timeout
        while True:
            while b"\0" not in self._buf:
                left = end - time.monotonic()
                if left <= 0:
                    raise TimeoutError(f"CDP timeout waiting for {method}")
                if select.select([self._r], [], [], left)[0]:
                    chunk = self._r.read(1 << 20)
                    if not chunk:
                        raise RuntimeError("Chrome closed CDP pipe")
                    self._buf += chunk
            raw, _, self._buf = self._buf.partition(b"\0")
            pkt = json.loads(raw)
            if pkt.get("id") == cid:
                if "error" in pkt:
                    raise RuntimeError(f"CDP error on {method}: {pkt['error']}")
                return pkt.get("result", {})

    def goto(self, url: str) -> None:
        self._call("Page.navigate", {"url": url})

    def eval(self, expr: str):
        res = self._call("Runtime.evaluate", {"expression": expr, "returnByValue": True})
        return res.get("result", {}).get("value")

    def poll_eval(self, expr: str, expected, timeout: float = 6.0):
        deadline = time.monotonic() + timeout
        last = None
        while True:
            last = self.eval(expr)
            if last == expected:
                return last
            if time.monotonic() > deadline:
                raise AssertionError(f"timed out waiting for {expr!r} == {expected!r}; last={last!r}")
            time.sleep(0.05)

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                self._call("Browser.close", session=None, timeout=2.0)
            except Exception:
                pass
            for stream in (getattr(self, "_w", None), getattr(self, "_r", None)):
                try:
                    stream and stream.close()
                except OSError:
                    pass
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        shutil.rmtree(self._profile, ignore_errors=True)

    def __enter__(self) -> "_ChromePage":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"deck": {"slides": [{"id": "s1", "title": "My presentation"}]}}, "My presentation - Liv"),
        ({"deck": {"slides": [{"id": "s1", "title": "  Line one\n\tLine two  "}]}}, "Line one Line two - Liv"),
        ({"deck": {"meta": {"title": "Deck Meta"}, "slides": [{"id": "s1", "title": ""}, {"id": "s2", "title": "Second"}]}}, "Liv"),
        ({"deck": {"meta": {"title": "Deck Meta"}, "slides": [{"id": "s1", "title": "   \n  "}]}}, "Liv"),
        ({"deck": {"meta": {"title": "Deck Meta"}, "slides": [{"id": "s1"}]}}, "Liv"),
        ({"deck": {"meta": {"title": "Deck Meta"}, "slides": []}}, "Liv"),
        ({"deck": None}, "Liv"),
        ({}, "Liv"),
    ],
)
def test_editor_tab_title_helper(data: dict, expected: str):
    assert server._editor_tab_title(data) == expected


def test_editor_html_title_from_first_slide(tmp_path: Path):
    deck = _write_deck(
        tmp_path / "titled",
        """liv: 1
meta: {title: Ignored Meta Title}
slides:
  - id: intro
    template: title
    title: My presentation
  - id: next
    template: text
    title: Second slide
    body: [Point]
""",
    )
    bg = server.Background(deck, port=0)
    try:
        html = _get_text(bg.base + "/")
        assert _extract_title(html) == "My presentation - Liv"
    finally:
        bg.close()


def test_editor_html_title_fallback_and_escaping(tmp_path: Path):
    untitled = _write_deck(
        tmp_path / "untitled",
        """liv: 1
meta: {title: Meta Title Should Not Be Used}
slides:
  - id: blank
    template: free
    extras:
      - {id: note, type: text, text: Hello, box: [80, 80, 400, 60]}
  - id: second
    template: text
    title: Second slide title
    body: [Point]
""",
    )
    bg = server.Background(untitled, port=0)
    try:
        html = _get_text(bg.base + "/")
        assert _extract_title(html) == "Liv"
    finally:
        bg.close()

    escaped = _write_deck(
        tmp_path / "escaped",
        """liv: 1
slides:
  - id: intro
    template: title
    title: "A & B <C>"
""",
    )
    bg2 = server.Background(escaped, port=0)
    try:
        html = _get_text(bg2.base + "/")
        assert _extract_title(html) == "A &amp; B &lt;C&gt; - Liv"
    finally:
        bg2.close()


def test_editor_browser_tab_title_updates_live(tmp_path: Path):
    if os.name != "posix":
        pytest.skip("CDP pipe test requires POSIX")
    try:
        browser = chrome.find_browser()
    except chrome.ChromeNotFound as err:
        pytest.skip(str(err))

    deck = _write_deck(
        tmp_path / "live",
        """liv: 1
meta: {title: Meta Fallback Ignored}
slides:
  - id: intro
    template: title
    title: My presentation
  - id: second
    template: text
    title: Second slide
    body: [Bullet]
""",
    )
    bg = server.Background(deck, port=0)
    try:
        with _ChromePage(browser) as page:
            page.goto(bg.base + "/")
            page.poll_eval("document.title", "My presentation - Liv")
            # Wait until editor.js has mounted the stage and connected SSE
            page.poll_eval("Boolean(document.querySelector('#stage .slide'))", True)

            # Edit first slide title -> browser tab updates live
            r = _post_json(bg.base + "/api/op", {"op": "set_text", "at": "intro/title", "text": "Updated\n  talk"})
            assert r.get("ok"), r
            page.poll_eval("document.title", "Updated talk - Liv")

            # Clear first slide title -> falls back to 'Liv' (not meta.title)
            r = _post_json(bg.base + "/api/op", {"op": "set_text", "at": "intro/title", "text": "   "})
            assert r.get("ok"), r
            page.poll_eval("document.title", "Liv")

            # Reorder second slide to first -> tab switches to new first slide's title
            r = _post_json(bg.base + "/api/op", {"op": "move_slide", "slide": "second", "to": 0})
            assert r.get("ok"), r
            page.poll_eval("document.title", "Second slide - Liv")

            # Special characters render unescaped in document.title
            r = _post_json(bg.base + "/api/op", {"op": "set_text", "at": "second/title", "text": "A & B <C>"})
            assert r.get("ok"), r
            page.poll_eval("document.title", "A & B <C> - Liv")
    finally:
        bg.close()
