"""Real headless-Chrome end-to-end tests for editor UX defaults:
1. Speaker notes demoted to collapsed-by-default <details> panel with optional/has-notes meta
2. Agenda UI management (list, focus, reorder, add, delete via UI & Backspace/Delete, layout buttons)
3. Animation pane group-aware step controls + auto-keep takeaway on last step
4. Lint pane one-click "Fix with agent" button
"""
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
from pathlib import Path

import pytest

from liv import chrome, yamlio
from liv.server import Background


class _PipeChrome:
    """Minimal stdlib headless Chrome CDP driver for real browser verification."""

    def __init__(self, width: int = 1440, height: int = 900):
        self._buf = b""
        self._n = 0
        self._responses: dict[int, dict] = {}
        self._profile = Path(tempfile.mkdtemp(prefix="liv-ux-test-"))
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
            ready = self.eval("document.readyState === 'complete' && Boolean(document.querySelector('#stage .slide'))")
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


def _poll(fn, timeout: float = 6.0, what: str = "condition", interval: float = 0.05):
    deadline = time.monotonic() + timeout
    last = None
    while True:
        last = fn()
        if last:
            return last
        if time.monotonic() > deadline:
            raise AssertionError(f"Timed out waiting for {what}; last={last!r}")
        time.sleep(interval)


def _read_doc(deck_dir: Path) -> dict:
    return yamlio.plain(yamlio.loads((deck_dir / "deck.yaml").read_text(encoding="utf-8")))


def _make_fake_agent_config(tmp_path: Path) -> Path:
    bot = tmp_path / "fake_bot.py"
    bot.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "prompt = sys.stdin.read().strip() or ' '.join(sys.argv[1:])\n"
        "print('Agent fixed: ' + prompt.splitlines()[-1][:120])\n",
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
            },
        }),
        encoding="utf-8",
    )
    return cfg


def _require_browser():
    try:
        chrome.find_browser()
    except chrome.ChromeNotFound:
        pytest.skip("No Chromium-family browser installed")


def test_speaker_notes_collapsed_by_default_and_meta_indicator(tmp_path: Path, monkeypatch):
    _require_browser()
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))

    deck_dir = tmp_path / "notes_deck"
    deck_dir.mkdir(parents=True)
    (deck_dir / "deck.yaml").write_text(
        """liv: 1
meta: {title: Notes UX Deck, author: Test}
slides:
  - id: empty-notes
    template: free
    title: Slide without notes
  - id: with-notes
    template: free
    title: Slide with notes
    notes: Remember to mention the calibration offset.
""",
        encoding="utf-8",
    )

    with Background(deck_dir, port=0) as bg:
        br = _PipeChrome(1440, 900)
        try:
            br.goto(bg.base + "/")

            st0 = br.eval("""(() => {
                const p = document.getElementById('panel-notes');
                const meta = document.getElementById('notes-meta');
                const ta = document.getElementById('notes');
                return {
                    tag: p.tagName.toLowerCase(),
                    open: p.open,
                    meta: meta.textContent.trim(),
                    taHeight: ta.getBoundingClientRect().height,
                    panelHeight: p.getBoundingClientRect().height,
                };
            })()""")
            assert st0["tag"] == "details"
            assert st0["open"] is False
            assert st0["meta"] == "optional"
            assert st0["taHeight"] == 0
            assert st0["panelHeight"] < 60

            # Switch to slide with notes: meta updates to "has notes", panel stays collapsed!
            br.eval('document.querySelector(\'#thumbs .thumb[data-id="with-notes"]\').click()')
            time.sleep(0.15)
            st1 = br.eval("""(() => {
                const p = document.getElementById('panel-notes');
                return {
                    open: p.open,
                    meta: document.getElementById('notes-meta').textContent.trim(),
                    val: document.getElementById('notes').value,
                };
            })()""")
            assert st1["open"] is False
            assert st1["meta"] == "has notes"
            assert "calibration offset" in st1["val"]

            # Clicking summary expands cleanly and exposes textarea
            br.eval("document.querySelector('#panel-notes summary').click()")
            time.sleep(0.1)
            st2 = br.eval("""(() => {
                const p = document.getElementById('panel-notes');
                const ta = document.getElementById('notes');
                return { open: p.open, taHeight: ta.getBoundingClientRect().height, val: ta.value };
            })()""")
            assert st2["open"] is True
            assert st2["taHeight"] >= 100
            assert "calibration offset" in st2["val"]
        finally:
            br.close()


def test_agenda_ui_controls_reorder_add_and_delete_via_backspace(tmp_path: Path, monkeypatch):
    _require_browser()
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))

    deck_dir = tmp_path / "agenda_deck"
    deck_dir.mkdir(parents=True)
    (deck_dir / "deck.yaml").write_text(
        """liv: 1
meta: {title: Agenda UX Deck, author: Test}
agenda:
  - {id: intro, text: Introduction}
  - {id: method, text: Methods}
  - {id: results, text: Results}
slides:
  - id: ag
    template: agenda
    title: Outline
    focus: method
""",
        encoding="utf-8",
    )

    with Background(deck_dir, port=0) as bg:
        br = _PipeChrome(1440, 900)
        try:
            br.goto(bg.base + "/")

            # Agenda controls render even when nothing is selected on the slide
            st0 = br.eval("""(() => {
                const box = document.getElementById('agenda-controls');
                const rows = [...document.querySelectorAll('#agenda-controls .agenda-row')].map(r => ({
                    id: r.dataset.agendaId,
                    text: r.querySelector('.agenda-item-btn').textContent.trim(),
                    focused: r.classList.contains('is-focus'),
                }));
                return {
                    present: Boolean(box),
                    rows,
                    hasAdd: Boolean(document.getElementById('agenda-add-item')),
                    hasSections: Boolean(document.getElementById('agenda-ensure-sections')),
                    hasSync: Boolean(document.getElementById('agenda-sync-layout')),
                    hasReset: Boolean(document.getElementById('agenda-reset-layout')),
                };
            })()""")
            assert st0["present"] is True
            assert st0["rows"] == [
                {"id": "intro", "text": "Introduction", "focused": False},
                {"id": "method", "text": "Methods", "focused": True},
                {"id": "results", "text": "Results", "focused": False},
            ]
            assert st0["hasAdd"] is True
            assert st0["hasSections"] is True
            assert st0["hasSync"] is True
            assert st0["hasReset"] is True

            # Click ↑ on "method" -> reorders deck.agenda to [method, intro, results]
            br.eval('document.querySelector(\'.agenda-row[data-agenda-id="method"] .agenda-up\').click()')
            _poll(
                lambda: [a["id"] for a in _read_doc(deck_dir).get("agenda", [])] == ["method", "intro", "results"],
                what="method moved up in deck.agenda",
            )

            # Click ↓ on "method" -> reorders back to [intro, method, results]
            _poll(
                lambda: br.eval("document.querySelectorAll('#agenda-controls .agenda-row')[0]?.dataset.agendaId") == "method",
                what="UI reflects reordered agenda",
            )
            br.eval('document.querySelector(\'.agenda-row[data-agenda-id="method"] .agenda-down\').click()')
            _poll(
                lambda: [a["id"] for a in _read_doc(deck_dir).get("agenda", [])] == ["intro", "method", "results"],
                what="method moved back down in deck.agenda",
            )

            # Click + Add agenda item -> adds a 4th item
            br.eval("document.getElementById('agenda-add-item').click()")
            _poll(
                lambda: len(_read_doc(deck_dir).get("agenda", [])) == 4,
                what="new agenda item added",
            )

            # Select items.results on stage and press Backspace -> removes it via set_agenda with NO error toast
            _poll(
                lambda: br.eval('Boolean(document.querySelector(\'#stage .el[data-el="items.results"]\'))'),
                what="items.results rendered on stage",
            )
            br.eval("""(() => {
                const el = document.querySelector('#stage .el[data-el="items.results"]');
                const r = el.getBoundingClientRect();
                el.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0, clientX: r.left + 10, clientY: r.top + 10 }));
                window.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, button: 0, clientX: r.left + 10, clientY: r.top + 10 }));
            })()""")
            _poll(
                lambda: br.eval("document.getElementById('sel-id').textContent.trim()") == "items.results",
                what="items.results selected",
            )
            br.eval("document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Backspace', bubbles: true }))")
            _poll(
                lambda: "results" not in [a["id"] for a in _read_doc(deck_dir).get("agenda", [])],
                what="items.results deleted via Backspace using set_agenda",
            )
            err_toasts = br.eval("document.querySelectorAll('#toasts .toast.error').length")
            assert err_toasts == 0

            # Click "Section slides" (#agenda-ensure-sections) -> inserts focused agenda slides for every remaining item
            br.eval("document.getElementById('agenda-ensure-sections').click()")
            _poll(
                lambda: len(_read_doc(deck_dir).get("slides", [])) == len(_read_doc(deck_dir).get("agenda", [])),
                what="ensure_section_slides creates one focused agenda slide per agenda item",
            )
            doc_after_sec = _read_doc(deck_dir)
            assert {s.get("focus") for s in doc_after_sec["slides"]} == {a["id"] for a in doc_after_sec["agenda"]}

            # Pin a box on slide 0, click "Sync layout" (#agenda-sync-layout) -> propagates to all agenda slides;
            # then click "Reset layout" (#agenda-reset-layout) -> clears pinned items.* boxes across all agenda slides
            br.eval("""(async () => {
                await fetch('/api/op', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json', 'X-Liv': '1'},
                    body: JSON.stringify({op: 'set_box', at: 'ag/items.intro', box: [60, 120, 700, 50]})
                });
            })()""")
            _poll(
                lambda: (_read_doc(deck_dir)["slides"][0].get("boxes") or {}).get("items.intro") == [60, 120, 700, 50],
                what="pinned box on ag/items.intro",
            )
            br.eval("document.getElementById('agenda-sync-layout').click()")
            _poll(
                lambda: all((s.get("boxes") or {}).get("items.intro") == [60, 120, 700, 50] for s in _read_doc(deck_dir)["slides"]),
                what="sync_agenda_layout propagates box to every agenda slide",
            )
            br.eval("document.getElementById('agenda-reset-layout').click()")
            _poll(
                lambda: all(not any(k.startswith("items.") for k in (s.get("boxes") or {})) for s in _read_doc(deck_dir)["slides"]),
                what="reset layout clears pinned items.* boxes across all agenda slides",
            )
            assert br.eval("document.querySelectorAll('#toasts .toast.error').length") == 0
        finally:
            br.close()


def test_animation_pane_groups_and_keep_takeaway_last(tmp_path: Path, monkeypatch):
    _require_browser()
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))

    deck_dir = tmp_path / "anim_ux_deck"
    deck_dir.mkdir(parents=True)
    (deck_dir / "deck.yaml").write_text(
        """liv: 1
meta: {title: Anim UX Deck, author: Test}
slides:
  - id: s1
    template: free
    title: Grouped elements with takeaway
    takeaway: {text: Key conclusion always last, step: 2}
    extras:
      - {id: g1, type: text, text: Alpha Box, box: [80, 140, 240, 50], step: 1, group: grp1, style: {size: 22}}
      - {id: g2, type: text, text: Beta Box, box: [360, 140, 240, 50], step: 1, group: grp1, style: {size: 22}}
      - {id: solo, type: text, text: Solo Note, box: [80, 230, 240, 50], step: 1, style: {size: 22}}
""",
        encoding="utf-8",
    )

    def slide_state():
        sl = _read_doc(deck_dir)["slides"][0]
        ex = {e["id"]: e for e in sl.get("extras", [])}
        tw = sl.get("takeaway")
        tw_step = tw.get("step", 1) if isinstance(tw, dict) else 1
        return ex, tw_step

    with Background(deck_dir, port=0) as bg:
        br = _PipeChrome(1440, 900)
        try:
            br.goto(bg.base + "/")

            # Open Animation pane
            br.eval("document.getElementById('animation-btn').click()")
            _poll(lambda: br.eval("document.getElementById('animation-panel').open"), what="animation panel opened")

            # Verify grp1 renders as one .anim-group row while solo and takeaway stay .anim-item
            st0 = br.eval("""({
                groupCount: document.querySelectorAll('.anim-step[data-step="1"] .anim-group').length,
                groupText: document.querySelector('.anim-step[data-step="1"] .anim-group .anim-name')?.textContent.trim(),
                groupId: document.querySelector('.anim-step[data-step="1"] .anim-group')?.dataset.group,
                soloPresent: Boolean(document.querySelector('.anim-step[data-step="1"] .anim-item[data-el="solo"]')),
                takeawayStep2: Boolean(document.querySelector('.anim-step[data-step="2"] .anim-item[data-el="takeaway"]')),
            })""")
            assert st0["groupCount"] == 1
            assert st0["groupId"] == "grp1"
            assert st0["groupText"].startswith("Group (2): Alpha Box")
            assert st0["soloPresent"] is True
            assert st0["takeawayStep2"] is True

            # Clicking group label selects both members
            br.eval('document.querySelector(\'.anim-group[data-group="grp1"] .anim-name\').click()')
            _poll(
                lambda: br.eval("document.getElementById('sel-id').textContent.trim()") == "2 elements",
                what="group click selects both members",
            )

            # Clicking ↓ on .anim-group moves g1 & g2 to step 2 AND auto-pushes takeaway to step 3!
            br.eval('document.querySelector(\'.anim-group[data-group="grp1"] .anim-el-down\').click()')
            _poll(
                lambda: (
                    slide_state()[0]["g1"].get("step") == 2
                    and slide_state()[0]["g2"].get("step") == 2
                    and slide_state()[1] == 3
                ),
                what="group moved to step 2 and takeaway pushed to step 3",
            )

            # Wait for UI to show 3 steps, then select solo and click "+ New step (4) from selection"
            _poll(
                lambda: br.eval("document.getElementById('animation-count').textContent.trim()") == "3 steps",
                what="animation count updates to 3 steps",
            )
            br.eval('document.querySelector(\'.anim-item[data-el="solo"] .anim-name\').click()')
            _poll(
                lambda: br.eval("document.querySelector('.anim-new-step')?.textContent.trim()") == "+ New step (4) from selection",
                what="new step button shows step 4",
            )
            br.eval("document.querySelector('.anim-new-step').click()")
            _poll(
                lambda: slide_state()[0]["solo"].get("step") == 4 and slide_state()[1] == 5,
                what="solo moved to step 4 and takeaway auto-kept as last step (5)",
            )
        finally:
            br.close()


def test_lint_pane_fix_with_agent_button(tmp_path: Path, monkeypatch):
    _require_browser()
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))
    monkeypatch.setenv("LIV_AGENT_CONFIG", str(_make_fake_agent_config(tmp_path)))

    deck_dir = tmp_path / "lint_agent_deck"
    deck_dir.mkdir(parents=True)
    (deck_dir / "deck.yaml").write_text(
        """liv: 1
meta: {title: Lint Agent Deck, author: Test}
slides:
  - id: intro
    template: title
    title: Clean Intro
  - id: tiny
    template: free
    title: Slide with tiny text
    extras:
      - {id: note1, type: text, text: Tiny label, box: [100, 200, 260, 50], style: {size: 10}}
""",
        encoding="utf-8",
    )

    with Background(deck_dir, port=0) as bg:
        br = _PipeChrome(1440, 900)
        try:
            br.goto(bg.base + "/")

            # Open Lint pane via top-bar count button
            br.eval("document.getElementById('lint-sum').click()")
            _poll(
                lambda: br.eval("document.querySelectorAll('#lint-pane-list .lpn-item .lpn-agent').length > 0"),
                what="lint pane renders Fix with agent button",
            )
            assert br.eval("document.getElementById('agent-panel').hidden") is True

            # Find the min_pt finding on tiny/note1 and click its "Fix with agent" button
            clicked = br.eval("""(() => {
                const items = [...document.querySelectorAll('#lint-pane-list .lpn-item')];
                const hit = items.find(it => it.querySelector('.lp-rule')?.textContent.trim() === 'min_pt');
                if (!hit) return false;
                const btn = hit.querySelector('.lpn-agent');
                if (!btn || btn.textContent.trim() !== 'Fix with agent') return false;
                btn.click();
                return true;
            })()""")
            assert clicked is True

            # Agent panel opens, jumps to slide 'tiny' & selects 'note1', and dispatches prompt to fake bot
            _poll(
                lambda: br.eval("!document.getElementById('agent-panel').hidden"),
                what="agent panel opens",
            )
            _poll(
                lambda: br.eval("document.querySelectorAll('#agent-messages .msg-asst:not(.is-running)').length >= 1"),
                timeout=8.0,
                what="fake agent replies to lint fix prompt",
            )
            res = br.eval("""({
                slide: document.querySelector('#stage .slide')?.dataset.slide,
                sel: document.getElementById('sel-id')?.textContent.trim(),
                userText: document.querySelector('#agent-messages .msg-user .msg-body')?.textContent || '',
                asstText: document.querySelector('#agent-messages .msg-asst .msg-body')?.textContent || '',
            })""")
            assert res["slide"] == "tiny"
            assert res["sel"] == "note1"
            assert "Fix lint" in res["userText"]
            assert "min_pt" in res["userText"]
            assert "tiny/note1" in res["userText"]
            assert "Agent fixed:" in res["asstText"]
        finally:
            br.close()
