"""Tests for saving latest changes to disk and shutting down the server on editor close."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from PIL import Image

from liv import htmldoc, server, trust
from liv.model import Deck

SRC = Path(__file__).resolve().parents[1] / "src"


def _poll(fn, timeout: float = 8.0, what: str = "condition", interval: float = 0.05):
    deadline = time.monotonic() + timeout
    last = None
    while True:
        try:
            last = fn()
        except Exception as error:  # noqa: BLE001
            last = f"{type(error).__name__}: {error}"
        else:
            if last:
                return last
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out after {timeout:g} s waiting for {what}; last value: {last!r}")
        time.sleep(interval)


def _post(base: str, path: str, body: dict) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        base + path,
        data=data,
        headers={"Content-Type": "application/json", "X-Liv": "1"},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def _make_html_deck(path: Path, title: str = "Original Slide Title", *, with_widget: bool = False) -> Path:
    slides = [
        {"id": "title", "template": "title", "title": "Opening Claim", "subtitle": "Sub", "byline": "Author"},
        {
            "id": "main",
            "template": "text",
            "title": title,
            "body": ["First bullet", "Second bullet"],
            "notes": "Initial notes.",
        },
    ]
    if with_widget:
        slides[1]["extras"] = [{
            "id": "w1",
            "type": "html",
            "box": [48, 280, 300, 120],
            "html": "<div>widget</div>",
            "js": "export function mount(root) { root.dataset.ran = '1'; }",
        }]
    server.create_starter_html(path, title="Test Deck", slides=slides)
    return path


def _make_yaml_deck(deck_dir: Path) -> Path:
    deck_dir.mkdir(parents=True, exist_ok=True)
    (deck_dir / "figures").mkdir(exist_ok=True)
    Image.new("RGB", (400, 300), "white").save(deck_dir / "figures" / "a.png", dpi=(150, 150))
    (deck_dir / "deck.yaml").write_text(
        "liv: 1\n"
        "slides:\n"
        "  - id: main\n"
        "    template: text\n"
        "    title: Original YAML Title\n"
        "    body:\n"
        "      - Bullet one\n"
        "    notes: Initial YAML notes.\n",
        encoding="utf-8",
    )
    return deck_dir


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "cfg" / "trusted.json"))
    monkeypatch.setenv("LIV_NO_NATIVE_DIALOG", "1")


def test_hard_disconnect_saves_html_and_shuts_down(tmp_path: Path):
    """Even if a browser exits without firing pagehide, SSE disconnect saves dirty HTML and stops the server."""
    talk = _make_html_deck(tmp_path / "talk.html")
    bg = server.Background(talk, port=0, register=True, close_grace=0.25)
    reg_path = bg.session._registry_path
    assert reg_path is not None and reg_path.is_file()
    try:
        stream = urllib.request.urlopen(bg.base + "/events?tab=crash1", timeout=5)
        assert stream.readline().startswith(b"event: deck")
        stream.readline()
        stream.readline()

        st, res = _post(bg.base, "/api/op", {
            "op": "set_text", "at": "main/title", "text": "Saved After Hard Disconnect", "expect": "Original Slide Title",
        })
        assert st == 200 and res["dirty"] is True
        assert Deck.load(talk).plain()["slides"][1]["title"] == "Original Slide Title"

        # Drop SSE connection directly without POST /api/page-close
        stream.close()

        _poll(lambda: not bg.thread.is_alive(), timeout=6.0, what="server thread to stop after SSE disconnect")
        assert Deck.load(talk).plain()["slides"][1]["title"] == "Saved After Hard Disconnect"
        assert not (bg.session.recovery_dir / "draft.json").exists()
        assert not reg_path.exists()
        assert server.health(bg.server.server_port) is None
    finally:
        bg.close()


def test_external_conflict_is_not_clobbered_on_close(tmp_path: Path):
    """If talk.html changed externally on disk while dirty, closing skips overwrite and keeps recovery draft."""
    talk = _make_html_deck(tmp_path / "conflict.html")
    bg = server.Background(talk, port=0, close_grace=0.2)
    try:
        stream = urllib.request.urlopen(bg.base + "/events?tab=c1", timeout=5)
        stream.readline()
        stream.readline()
        stream.readline()

        st, _ = _post(bg.base, "/api/op", {
            "op": "set_text", "at": "main/title", "text": "Unsaved Editor Edit", "expect": "Original Slide Title",
        })
        assert st == 200 and bg.session.dirty is True

        # External writer modifies file on disk
        ext = Deck.load(talk)
        ext.doc["slides"][1]["title"] = "External Writer Version"
        htmldoc.save_html(ext, talk)

        st, close_res = _post(bg.base, "/api/page-close", {"tab": "c1", "ops": []})
        assert st == 200 and close_res["saved"] is False
        stream.close()

        _poll(lambda: not bg.thread.is_alive(), timeout=6.0, what="server to shut down on conflict close")
        # External file stays intact and recovery draft is preserved
        assert Deck.load(talk).plain()["slides"][1]["title"] == "External Writer Version"
        assert (bg.session.recovery_dir / "draft.json").is_file()
    finally:
        bg.close()


def test_untrusted_html_saves_text_without_auto_trusting_scripts(tmp_path: Path):
    """Auto-saving an untrusted .html deck on close persists text edits without trusting untrusted widget JS."""
    talk = _make_html_deck(tmp_path / "untrusted.html", with_widget=True)
    # Remove trust so the file loads as untrusted
    trust_file = Path(os.environ["LIV_TRUST_FILE"])
    if trust_file.exists():
        trust_file.unlink()
    assert not trust.is_trusted(talk, Deck.load(talk))

    bg = server.Background(talk, port=0, close_grace=0.2)
    try:
        assert bg.session.untrusted is True
        st, close_res = _post(bg.base, "/api/page-close", {
            "tab": "u1",
            "ops": [{"op": "set_text", "at": "main/title", "text": "Edited Untrusted Title", "expect": "Original Slide Title"}],
        })
        assert st == 200 and close_res["applied"] == 1 and close_res["saved"] is True
        _poll(lambda: not bg.thread.is_alive(), timeout=6.0, what="server shutdown for untrusted deck")

        reloaded = Deck.load(talk)
        assert reloaded.plain()["slides"][1]["title"] == "Edited Untrusted Title"
        assert not trust.is_trusted(talk, reloaded)
    finally:
        bg.close()


def test_cli_serve_subprocess_saves_and_exits_and_keep_alive_stays_up(tmp_path: Path):
    """`liv serve` shuts down cleanly when the last editor closes; `--keep-alive` saves but stays running."""
    talk = _make_html_deck(tmp_path / "sub.html")
    env = {**os.environ, "PYTHONPATH": str(SRC), "LIV_CLOSE_GRACE": "0.25"}

    def start_serve(*extra_args: str):
        proc = subprocess.Popen(
            [sys.executable, "-m", "liv", "serve", str(talk), "--port", "0", "--no-open", *extra_args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        assert proc.stdout is not None
        m = None
        seen: list[str] = []
        for _ in range(10):
            line = proc.stdout.readline()
            if not line:
                break
            seen.append(line)
            m = re.search(r"http://127\.0\.0\.1:(\d+)/", line)
            if m:
                break
        assert m, f"unexpected startup output: {seen!r}"
        return proc, f"http://127.0.0.1:{m.group(1)}"

    # 1. Default `liv serve`: stays up before any client connects, then saves and exits on close
    proc, base = start_serve()
    try:
        time.sleep(0.5)
        assert proc.poll() is None, "must not shut down before any browser connects"
        st, res = _post(base, "/api/page-close", {
            "tab": "cli1",
            "ops": [{"op": "set_text", "at": "main/title", "text": "Saved By CLI Serve", "expect": "Original Slide Title"}],
        })
        assert st == 200 and res["saved"] is True and res["shutdown_scheduled"] is True
        rc = proc.wait(timeout=6.0)
        assert rc == 0
        assert Deck.load(talk).plain()["slides"][1]["title"] == "Saved By CLI Serve"
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)

    # 2. `liv serve --keep-alive`: still saves on close, but keeps running
    proc2, base2 = start_serve("--keep-alive")
    try:
        st, res = _post(base2, "/api/page-close", {
            "tab": "cli2",
            "ops": [{"op": "set_text", "at": "main/title", "text": "Saved With Keep Alive", "expect": "Saved By CLI Serve"}],
        })
        assert st == 200 and res["saved"] is True and res["shutdown_scheduled"] is False
        time.sleep(0.6)
        assert proc2.poll() is None, "--keep-alive server must stay running after editor close"
        assert Deck.load(talk).plain()["slides"][1]["title"] == "Saved With Keep Alive"
    finally:
        if proc2.poll() is None:
            proc2.terminate()
            proc2.wait(timeout=5)


# ---------------------------------------------------------------------------------- Playwright E2E ---
def _open_editor(pg, base: str) -> None:
    pg.goto(base + "/")
    pg.wait_for_selector("#stage .slide")
    pg.wait_for_timeout(200)


def _goto_slide(pg, sid: str) -> None:
    pg.locator(f'.thumb[data-id="{sid}"]').click()
    pg.wait_for_selector(f'#stage .slide[data-slide="{sid}"]')


def test_ui_closing_html_editor_flushes_inline_and_notes_saves_and_shuts_down(chromium, tmp_path: Path):
    """Closing the editor tab while mid-edit flushes inline text + debounced notes to talk.html and stops the server."""
    talk = _make_html_deck(tmp_path / "e2e.html")
    bg = server.Background(talk, port=0, register=True, close_grace=0.35)
    context = chromium.new_context(viewport={"width": 1440, "height": 900})
    context.set_default_timeout(5000)
    try:
        pg = context.new_page()
        _open_editor(pg, bg.base)
        _goto_slide(pg, "main")

        # Type notes (within 600ms debounce) AND enter inline text edit without pressing Escape
        if pg.locator("#panel-notes").get_attribute("open") is None:
            pg.locator("#panel-notes summary").click()
        notes = pg.locator("#notes")
        notes.click()
        notes.fill("Notes flushed on tab close.")

        pg.locator('#stage .el[data-el="title"] .txt').dblclick()
        pg.wait_for_selector('#stage .el.editing[data-el="title"]')
        pg.keyboard.press("ControlOrMeta+a")
        pg.keyboard.type("Inline Title Flushed On Close")

        # Close tab immediately while still editing!
        pg.close()

        _poll(lambda: not bg.thread.is_alive(), timeout=6.0, what="server to shut down after editor tab closed")
        disk_slide = Deck.load(talk).plain()["slides"][1]
        assert disk_slide["title"] == "Inline Title Flushed On Close"
        assert disk_slide["notes"] == "Notes flushed on tab close."
        assert not (bg.session.recovery_dir / "draft.json").exists()
    finally:
        context.close()
        bg.close()


def test_ui_closing_yaml_editor_flushes_inline_edit_and_shuts_down(chromium, tmp_path: Path):
    """Closing a YAML deck editor flushes pending inline edit to deck.yaml and shuts down the server."""
    deck_dir = _make_yaml_deck(tmp_path / "yaml-deck")
    bg = server.Background(deck_dir, port=0, close_grace=0.35)
    context = chromium.new_context(viewport={"width": 1440, "height": 900})
    context.set_default_timeout(5000)
    try:
        pg = context.new_page()
        _open_editor(pg, bg.base)

        pg.locator('#stage .el[data-el="title"] .txt').dblclick()
        pg.wait_for_selector('#stage .el.editing[data-el="title"]')
        pg.keyboard.press("ControlOrMeta+a")
        pg.keyboard.type("YAML Title Saved On Close")

        pg.close()

        _poll(lambda: not bg.thread.is_alive(), timeout=6.0, what="YAML server to shut down on editor close")
        assert "YAML Title Saved On Close" in (deck_dir / "deck.yaml").read_text(encoding="utf-8")
    finally:
        context.close()
        bg.close()


def test_ui_reload_does_not_shut_down_server(chromium, tmp_path: Path):
    """Reloading the editor page cancels the close-grace shutdown and keeps the server alive."""
    talk = _make_html_deck(tmp_path / "reload.html")
    bg = server.Background(talk, port=0, close_grace=0.4)
    context = chromium.new_context(viewport={"width": 1440, "height": 900})
    context.set_default_timeout(5000)
    try:
        pg = context.new_page()
        _open_editor(pg, bg.base)

        pg.reload()
        pg.wait_for_selector("#stage .slide")
        time.sleep(0.8)  # longer than close_grace

        assert bg.thread.is_alive(), "server must stay alive after page reload"
        assert server.health(bg.server.server_port) is not None

        # Now actually close the page -> server shuts down
        pg.close()
        _poll(lambda: not bg.thread.is_alive(), timeout=6.0, what="server to shut down after final close")
    finally:
        context.close()
        bg.close()


def test_ui_multi_tab_and_present_keep_server_alive_until_last_closes(chromium, tmp_path: Path):
    """Server stays alive while a second editor tab or /present is open, saving on editor close and stopping when all close."""
    talk = _make_html_deck(tmp_path / "multi.html")
    bg = server.Background(talk, port=0, close_grace=0.35)
    context = chromium.new_context(viewport={"width": 1440, "height": 900})
    context.set_default_timeout(5000)
    try:
        ed1 = context.new_page()
        ed2 = context.new_page()
        _open_editor(ed1, bg.base)
        _open_editor(ed2, bg.base)

        # Open projector tab too
        pres = context.new_page()
        pres.goto(bg.base + "/present")
        pres.wait_for_selector("#stage .slide")
        pres.wait_for_timeout(200)

        # Edit in ed1, close ed1 -> ed2 + pres still open, server stays up
        _goto_slide(ed1, "main")
        ed1.locator('#stage .el[data-el="title"] .txt').dblclick()
        ed1.wait_for_selector('#stage .el.editing[data-el="title"]')
        ed1.keyboard.press("ControlOrMeta+a")
        ed1.keyboard.type("Multi Tab Edit")
        ed1.close()

        time.sleep(0.6)
        assert bg.thread.is_alive(), "server must stay up while second editor tab is open"

        # Close ed2 (last editor tab) -> saves to disk immediately, but /present keeps server alive
        ed2.close()
        _poll(
            lambda: Deck.load(talk).plain()["slides"][1]["title"] == "Multi Tab Edit",
            timeout=5.0,
            what="multi-tab edit saved to disk when last editor closed",
        )
        time.sleep(0.6)
        assert bg.thread.is_alive(), "server must stay up while /present is still open"

        # Close /present -> now server shuts down cleanly
        pres.close()
        _poll(lambda: not bg.thread.is_alive(), timeout=6.0, what="server to shut down after /present closed")
    finally:
        context.close()
        bg.close()
