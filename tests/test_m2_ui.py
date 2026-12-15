"""Playwright UI tests for HTML-first Keynote save semantics, File menu, recovery & conflict banners (M2-B)."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import Error as PlaywrightError, expect  # noqa: E402

from liv import htmldoc  # noqa: E402
from liv.model import Deck  # noqa: E402
from liv.server import Background  # noqa: E402

STARTER_YAML = """liv: 2
meta: {title: HTML Fixture Deck, author: Test Author}
slides:
  - id: title
    template: title
    title: Opening Claim
    subtitle: Standalone HTML deck
    byline: Test Author
  - id: main
    template: text
    title: Original Slide Title
    body:
      - First bullet
      - Second bullet
    notes: Initial speaker notes.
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


def make_html_deck(path: Path, yaml_text: str = STARTER_YAML) -> Path:
    deck = Deck.from_text(yaml_text, path)
    deck.storage = "html"
    deck.path = path
    htmldoc.save_html(deck, path)
    return path


class HtmlFixture:
    def __init__(self, path: Path):
        self.path = path
        self.bg = Background(path, port=0)
        self.base = self.bg.base

    def close(self) -> None:
        self.bg.close()

    def disk_doc(self) -> dict:
        return Deck.load(self.path).plain()

    def disk_slide(self, sid: str) -> dict:
        return next(s for s in self.disk_doc()["slides"] if s["id"] == sid)


@pytest.fixture
def m2_env(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("LIV_NO_NATIVE_DIALOG", "1")
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    return tmp_path


@pytest.fixture
def hfx(m2_env: Path):
    html_path = make_html_deck(m2_env / "talk.html")
    fixture = HtmlFixture(html_path)
    yield fixture
    fixture.close()


@pytest.fixture
def hpage(chromium, hfx):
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


def open_editor(pg, base: str) -> None:
    pg.goto(base + "/")
    pg.wait_for_selector("#stage .slide")
    pg.wait_for_function("performance.now() - window.__lastRender > 250")


def goto_slide(pg, sid: str) -> None:
    pg.locator(f'.thumb[data-id="{sid}"]').click()
    pg.wait_for_selector(f'#stage .slide[data-slide="{sid}"]')


def start_editing(pg, eid: str) -> None:
    def attempt():
        pg.locator(f'#stage .el[data-el="{eid}"] .txt').dblclick()
        try:
            pg.wait_for_selector(f'#stage .el.editing[data-el="{eid}"]', timeout=700)
            return True
        except PlaywrightError:
            return False
    poll(attempt, timeout=5, what=f"{eid} to enter edit mode", interval=0)


def test_dirty_indicator_undo_and_flush_save(hpage, hfx):
    open_editor(hpage, hfx.base)
    expect(hpage.locator("#dirty-badge")).to_be_visible()
    expect(hpage.locator("#dirty-badge")).to_have_text("Saved")
    expect(hpage.locator("#status")).to_have_text("talk.html")
    expect(hpage.locator("#remote-btn")).to_be_visible()
    expect(hpage.locator("#remote-dot")).to_be_visible()

    goto_slide(hpage, "main")
    start_editing(hpage, "title")
    hpage.keyboard.press("ControlOrMeta+a")
    hpage.keyboard.type("Unsaved In-Memory Title")
    hpage.keyboard.press("Escape")

    expect(hpage.locator("#dirty-badge")).to_have_text("• Edited")
    assert hfx.disk_slide("main")["title"] == "Original Slide Title"

    # Undoing back to clean clears "• Edited"
    hpage.keyboard.press("ControlOrMeta+z")
    expect(hpage.locator("#dirty-badge")).to_have_text("Saved")
    expect(hpage.locator('#stage .el[data-el="title"]')).to_contain_text("Original Slide Title")

    # Edit inline text AND type notes without blurring, then immediately press Cmd/Ctrl+S
    start_editing(hpage, "title")
    hpage.keyboard.press("ControlOrMeta+a")
    hpage.keyboard.type("Saved Title via Shortcut")
    hpage.keyboard.press("Escape")
    expect(hpage.locator("#dirty-badge")).to_have_text("• Edited")

    if hpage.locator("#panel-notes").get_attribute("open") is None:
        hpage.locator("#panel-notes summary").click()
    notes = hpage.locator("#notes")
    notes.click()
    notes.fill("Flushed immediately on save.")
    hpage.keyboard.press("ControlOrMeta+s")

    expect(hpage.locator("#dirty-badge")).to_have_text("Saved")
    poll(lambda: hfx.disk_slide("main")["title"] == "Saved Title via Shortcut", what="title saved to talk.html")
    assert hfx.disk_slide("main")["notes"] == "Flushed immediately on save."


def test_file_menu_new_save_as_export_public_and_open(hpage, hfx, m2_env: Path):
    open_editor(hpage, hfx.base)

    # Verify File menu dropdown items
    hpage.locator("#file-menu-btn").click()
    menu = hpage.locator("#file-menu")
    expect(menu).to_be_visible()
    for mid in ("#menu-new", "#menu-open", "#menu-save", "#menu-save-as", "#menu-export-html", "#menu-export-pdf"):
        expect(menu.locator(mid)).to_be_visible()

    # New… via #path-dialog fallback
    fresh_path = m2_env / "fresh.html"
    hpage.locator("#menu-new").click()
    expect(hpage.locator("#path-dialog")).to_be_visible()
    hpage.locator("#path-dialog-input").fill(str(fresh_path))
    hpage.locator("#path-dialog-ok").click()

    expect(hpage.locator("#status")).to_have_text("fresh.html")
    expect(hpage.locator("#dirty-badge")).to_have_text("Saved")
    assert fresh_path.exists()
    assert Deck.load(fresh_path).storage == "html"

    # Edit fresh.html -> dirty, then Save As… to copied.html
    start_editing(hpage, "title")
    hpage.keyboard.press("ControlOrMeta+a")
    hpage.keyboard.type("Fresh Deck Custom Title")
    hpage.keyboard.press("Escape")
    expect(hpage.locator("#dirty-badge")).to_have_text("• Edited")

    copied_path = m2_env / "copied.html"
    hpage.locator("#file-menu-btn").click()
    hpage.locator("#menu-save-as").click()
    expect(hpage.locator("#path-dialog")).to_be_visible()
    hpage.locator("#path-dialog-input").fill(str(copied_path))
    hpage.locator("#path-dialog-ok").click()

    expect(hpage.locator("#status")).to_have_text("copied.html")
    expect(hpage.locator("#dirty-badge")).to_have_text("Saved")
    assert copied_path.exists()
    assert Deck.load(copied_path).plain()["slides"][0]["title"] == "Fresh Deck Custom Title"

    # Export Public HTML… via unified Export dialog
    public_path = m2_env / "public.html"
    hpage.locator("#file-menu-btn").click()
    hpage.locator("#menu-export-html").click()
    expect(hpage.locator("#export-dialog")).to_be_visible()
    expect(hpage.locator('#export-dialog input[name="export-format"][value="html-public"]')).to_be_checked()
    hpage.locator("#export-path-input").fill(str(public_path))
    hpage.locator("#export-dialog-ok").click()

    poll(lambda: public_path.exists() and public_path.stat().st_size > 0, what="public HTML exported")
    expect(hpage.locator("#export-result")).to_be_visible()
    hpage.locator("#export-dialog-cancel").click()
    pub_text = public_path.read_text(encoding="utf-8")
    assert 'data-liv="2"' in pub_text
    assert '"publicMode": true' in pub_text or '"publicMode":true' in pub_text

    # Open… back to original talk.html
    hpage.locator("#file-menu-btn").click()
    hpage.locator("#menu-open").click()
    expect(hpage.locator("#path-dialog")).to_be_visible()
    hpage.locator("#path-dialog-input").fill(str(hfx.path))
    hpage.locator("#path-dialog-ok").click()

    expect(hpage.locator("#status")).to_have_text("talk.html")
    expect(hpage.locator("#dirty-badge")).to_have_text("Saved")
    expect(hpage.locator("#stage .slide")).to_contain_text("Opening Claim")


def test_crash_recovery_banner_restores_and_discards(chromium, m2_env: Path):
    html_path = make_html_deck(m2_env / "recover.html")

    # Session 1: edit in memory (creates recovery draft) and close without saving
    bg1 = Background(html_path, port=0)
    try:
        bg1.session.apply({"op": "set_text", "at": "main/title", "text": "Recovered Draft Title", "expect": "Original Slide Title"})
        assert bg1.session.dirty is True
    finally:
        bg1.close()

    # Session 2: reopen — recovery banner appears and Apply restores draft
    bg2 = Background(html_path, port=0)
    context = chromium.new_context(viewport={"width": 1600, "height": 1000})
    context.set_default_timeout(5000)
    problems2: list[str] = []
    context.on("weberror", lambda web_error: problems2.append(f"uncaught JS error: {web_error.error}"))
    context.on("response", lambda r: problems2.append(f"HTTP {r.status} for {r.url}") if r.status >= 400 and not r.url.endswith("/favicon.ico") else None)
    context.add_init_script(STAGE_WATCH)
    page = context.new_page()
    try:
        open_editor(page, bg2.base)
        expect(page.locator("#recovery-banner")).to_be_visible()
        expect(page.locator("#btn-recover-apply")).to_be_visible()
        expect(page.locator("#btn-recover-discard")).to_be_visible()

        page.locator("#btn-recover-apply").click()
        expect(page.locator("#recovery-banner")).to_be_hidden()
        expect(page.locator("#dirty-badge")).to_have_text("• Edited")
        goto_slide(page, "main")
        expect(page.locator('#stage .el[data-el="title"]')).to_contain_text("Recovered Draft Title")
    finally:
        page.wait_for_timeout(100)
        context.close()
        bg2.close()
    assert not problems2, "\n".join(problems2)

    # Session 3: reopen again — draft still un-saved so banner appears; Discard removes it
    bg3 = Background(html_path, port=0)
    context2 = chromium.new_context(viewport={"width": 1600, "height": 1000})
    context2.set_default_timeout(5000)
    problems3: list[str] = []
    context2.on("weberror", lambda web_error: problems3.append(f"uncaught JS error: {web_error.error}"))
    context2.on("response", lambda r: problems3.append(f"HTTP {r.status} for {r.url}") if r.status >= 400 and not r.url.endswith("/favicon.ico") else None)
    context2.add_init_script(STAGE_WATCH)
    page2 = context2.new_page()
    try:
        open_editor(page2, bg3.base)
        expect(page2.locator("#recovery-banner")).to_be_visible()
        page2.locator("#btn-recover-discard").click()
        expect(page2.locator("#recovery-banner")).to_be_hidden()
        expect(page2.locator("#dirty-badge")).to_have_text("Saved")
        goto_slide(page2, "main")
        expect(page2.locator('#stage .el[data-el="title"]')).to_contain_text("Original Slide Title")
    finally:
        page2.wait_for_timeout(100)
        context2.close()
        bg3.close()
    assert not problems3, "\n".join(problems3)


def test_external_conflict_banner_when_dirty(hpage, hfx):
    open_editor(hpage, hfx.base)
    goto_slide(hpage, "main")

    # Make browser dirty
    start_editing(hpage, "title")
    hpage.keyboard.press("ControlOrMeta+a")
    hpage.keyboard.type("Browser Unsaved Title")
    hpage.keyboard.press("Escape")
    expect(hpage.locator("#dirty-badge")).to_have_text("• Edited")

    # Modify talk.html externally on disk
    ext_deck = Deck.load(hfx.path)
    ext_deck.doc["slides"][1]["title"] = "External Disk Title"
    ext_deck.save()

    # Conflict banner must appear, badge must say Changed on disk, and browser edit must NOT be clobbered
    expect(hpage.locator("#conflict-banner")).to_be_visible(timeout=4000)
    expect(hpage.locator("#dirty-badge")).to_have_text("Changed on disk")
    expect(hpage.locator("#btn-conflict-reload")).to_be_visible()
    expect(hpage.locator("#btn-conflict-saveas")).to_be_visible()
    expect(hpage.locator("#btn-conflict-force")).to_be_visible()
    expect(hpage.locator('#stage .el[data-el="title"]')).to_contain_text("Browser Unsaved Title")

    # Overwrite disk resolves the conflict and persists browser edit
    hpage.locator("#btn-conflict-force").click()
    expect(hpage.locator("#conflict-banner")).to_be_hidden()
    expect(hpage.locator("#dirty-badge")).to_have_text("Saved")
    assert hfx.disk_slide("main")["title"] == "Browser Unsaved Title"
