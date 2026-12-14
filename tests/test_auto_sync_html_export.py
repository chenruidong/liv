"""Tests for folder-as-source-of-truth auto-synced root HTML, source routing, and the unified Export dialog."""
from __future__ import annotations

import json
import shutil
import time
import urllib.request
from pathlib import Path

import pytest
from PIL import Image

from liv import cli, export as export_mod, htmldoc, ops, server
from liv.model import Deck


def _poll(check, *, timeout: float = 10.0, what: str = "condition"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            if check():
                return
        except Exception as err:                        # noqa: BLE001
            last = err
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}" + (f" (last error: {last})" if last else ""))


def _make_png(path: Path, color: tuple[int, int, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 48), color).save(path, format="PNG")


def _make_folder_deck(deck_dir: Path, title: str = "Folder Source Deck") -> Path:
    deck_dir.mkdir(parents=True, exist_ok=True)
    _make_png(deck_dir / "figures" / "plot.png", (20, 120, 180))
    (deck_dir / "deck.yaml").write_text(
        "liv: 1\n"
        f"meta:\n  title: {title}\n"
        "slides:\n"
        "  - id: title\n"
        "    template: title\n"
        f"    title: {title}\n"
        "  - id: fig1\n"
        "    template: figure\n"
        "    title: Initial claim\n"
        "    figure: figures/plot.png\n"
        "    takeaway: First takeaway\n"
        "    notes: Private speaker note\n",
        encoding="utf-8",
    )
    return deck_dir


def test_folder_new_op_and_opt_out_sync_root_html(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_DISABLE_DOTENV_FALLBACK", "1")
    monkeypatch.setenv("LIV_REMOTE_CONFIG", str(tmp_path / "remote.json"))
    (tmp_path / "remote.json").write_text(
        json.dumps({"primary_relay": "https://relay.example.com", "presenter_key": "secret-key-123"}),
        encoding="utf-8",
    )

    deck_dir = tmp_path / "weekly-demo"
    cli.main(["new", str(deck_dir), "--title", "Weekly Demo"])
    root_html = deck_dir / "weekly-demo.html"
    assert root_html.is_file(), "liv new should create root standalone HTML"

    doc, _, raw = htmldoc.load_html(root_html)
    assert doc["synced_from"] == "deck.yaml"
    assert doc["slides"][0]["title"] == "Weekly Demo"
    defaults = htmldoc.parse_remote_defaults(raw)
    assert defaults and not defaults.get("publicMode"), "default synced HTML should be presenter copy"
    assert "secret-key-123" not in raw

    # Headless CLI op updates deck.yaml AND refreshes root HTML
    cli.main(["op", str(deck_dir), json.dumps({"op": "set_text", "at": "title/title", "text": "Updated Title", "expect": "Weekly Demo"})])
    doc2, _, _ = htmldoc.load_html(root_html)
    assert doc2["slides"][0]["title"] == "Updated Title"

    # Zero-churn: syncing again without changes leaves mtime/bytes untouched
    before_bytes = root_html.read_bytes()
    before_ns = root_html.stat().st_mtime_ns
    export_mod.sync_folder_html(deck_dir, reload=True)
    assert root_html.read_bytes() == before_bytes
    assert root_html.stat().st_mtime_ns == before_ns

    # Opt-out via sync_html: false
    opt_out = _make_folder_deck(tmp_path / "no-sync")
    (opt_out / "deck.yaml").write_text("sync_html: false\n" + (opt_out / "deck.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    assert export_mod.sync_folder_html(opt_out, reload=True) is None
    assert not (opt_out / "no-sync.html").exists()


def test_sync_refuses_to_overwrite_unrelated_html(tmp_path: Path):
    deck_dir = _make_folder_deck(tmp_path / "custom-site")
    unrelated = deck_dir / "custom-site.html"
    unrelated.write_text("<!doctype html><html><body>Custom non-liv page</body></html>", encoding="utf-8")
    assert export_mod.sync_folder_html(deck_dir, reload=True) is None
    assert "Custom non-liv page" in unrelated.read_text(encoding="utf-8")


def test_session_auto_syncs_on_start_edits_undo_and_figure_updates(tmp_path: Path):
    deck_dir = _make_folder_deck(tmp_path / "live-deck")
    root_html = deck_dir / "live-deck.html"
    assert not root_html.exists()

    with server.Background(deck_dir, port=0) as bg:
        assert root_html.is_file(), "Session start should create/refresh root HTML"
        doc0, assets0, _ = htmldoc.load_html(root_html)
        assert doc0["slides"][1]["title"] == "Initial claim"
        orig_asset_key = doc0["asset_index"]["figures/plot.png"]
        assert orig_asset_key in assets0

        # Editor op -> debounced auto-sync
        bg.session.apply({"op": "set_text", "at": "fig1/title", "text": "Edited live", "expect": "Initial claim"})
        _poll(lambda: htmldoc.load_html(root_html)[0]["slides"][1]["title"] == "Edited live", what="op synced to root HTML")

        # Undo -> debounced auto-sync
        bg.session.step("undo")
        _poll(lambda: htmldoc.load_html(root_html)[0]["slides"][1]["title"] == "Initial claim", what="undo synced to root HTML")

        # External figure redraw (e.g. scripts/make_figures.py) -> watcher triggers sync
        _make_png(deck_dir / "figures" / "plot.png", (220, 40, 40))
        _poll(
            lambda: htmldoc.load_html(root_html)[0]["asset_index"]["figures/plot.png"] != orig_asset_key,
            what="updated figure synced to root HTML",
        )

        # /api/exported-html?synced=1&download=1 serves the latest root HTML as attachment
        with urllib.request.urlopen(bg.base + "/api/exported-html?synced=1&download=1", timeout=5) as resp:
            assert resp.status == 200
            assert "attachment" in resp.headers.get("Content-Disposition", "")
            assert 'live-deck.html' in resp.headers.get("Content-Disposition", "")
            body = resp.read().decode("utf-8")
            assert 'data-liv="2"' in body


def test_source_routing_folder_exists_vs_detached_standalone(tmp_path: Path):
    deck_dir = _make_folder_deck(tmp_path / "routed-deck")
    root_html = export_mod.sync_folder_html(deck_dir, reload=True)
    assert root_html == deck_dir / "routed-deck.html"

    # When folder (deck.yaml) exists beside synced HTML, opening the HTML routes to the folder
    assert htmldoc.resolve_source_target(root_html) == deck_dir.resolve()
    with server.Background(root_html, port=0) as bg:
        assert bg.session.storage == "yaml"
        assert bg.session.dir == deck_dir.resolve()
        # find_running on the synced HTML path finds the running folder server
        assert server.find_running(root_html, ports=[bg.session.port]) == bg.base

    # CLI op targeting the synced HTML edits deck.yaml and refreshes root HTML
    cli.main(["op", str(root_html), json.dumps({"op": "set_text", "at": "fig1/title", "text": "Via HTML Path", "expect": "Initial claim"})])
    assert Deck.load(deck_dir).plain()["slides"][1]["title"] == "Via HTML Path"
    assert htmldoc.load_html(root_html)[0]["slides"][1]["title"] == "Via HTML Path"

    # When copied elsewhere without deck.yaml, HTML becomes the single source of truth
    detached_dir = tmp_path / "elsewhere"
    detached_dir.mkdir()
    detached_html = detached_dir / "routed-deck.html"
    shutil.copy2(root_html, detached_html)

    assert htmldoc.resolve_source_target(detached_html) == detached_html.resolve()
    with server.Background(detached_html, port=0) as bg:
        assert bg.session.storage == "html"
        assert bg.session.path == detached_html.resolve()
        bg.session.apply({"op": "set_text", "at": "fig1/title", "text": "Detached Edit", "expect": "Via HTML Path"})
        bg.session.save({})

    detached_doc, _, _ = htmldoc.load_html(detached_html)
    assert detached_doc["slides"][1]["title"] == "Detached Edit"
    assert "synced_from" not in detached_doc, "saving detached standalone HTML strips stale synced_from"
    # Original folder is untouched
    assert Deck.load(deck_dir).plain()["slides"][1]["title"] == "Via HTML Path"


def test_export_dialog_ui_pdf_private_and_public_html(chromium, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_NO_NATIVE_DIALOG", "1")
    monkeypatch.setenv("LIV_DISABLE_DOTENV_FALLBACK", "1")
    monkeypatch.setenv("LIV_REMOTE_CONFIG", str(tmp_path / "remote.json"))
    (tmp_path / "remote.json").write_text(
        json.dumps({"primary_relay": "https://relay.example.com", "presenter_key": "super-secret-xyz"}),
        encoding="utf-8",
    )
    deck_dir = _make_folder_deck(tmp_path / "ui-export-deck")

    with server.Background(deck_dir, port=0) as bg:
        page = chromium.new_page(viewport={"width": 1280, "height": 800})
        try:
            page.goto(bg.base + "/", wait_until="domcontentloaded")
            page.wait_for_selector("#stage .slide")

            # Toolbar button says "Export" and opens unified dialog
            btn = page.locator("#export")
            assert btn.text_content() == "Export"
            btn.click()

            dlg = page.locator("#export-dialog")
            dlg.wait_for(state="visible")
            assert page.locator("#export-sync-banner").is_visible()
            assert "ui-export-deck.html" in page.locator("#export-sync-text").text_content()

            # Three format choices exist: pdf, html-private, html-public
            for fmt in ("pdf", "html-private", "html-public"):
                assert page.locator(f'#export-dialog input[name="export-format"][value="{fmt}"]').count() == 1

            # Export HTML (private)
            priv_out = tmp_path / "custom-private.html"
            page.locator('#export-dialog input[name="export-format"][value="html-private"]').check()
            page.locator("#export-path-input").fill(str(priv_out))
            page.locator("#export-dialog-ok").click()
            _poll(lambda: priv_out.is_file() and priv_out.stat().st_size > 0, what="private HTML written")
            priv_raw = priv_out.read_text(encoding="utf-8")
            priv_defaults = htmldoc.parse_remote_defaults(priv_raw)
            assert priv_defaults and not priv_defaults.get("publicMode")
            assert page.locator("#export-result").is_visible()
            assert "custom-private.html" in page.locator("#export-result-text").text_content()

            # Export HTML (public) with strip notes
            pub_out = tmp_path / "custom-public.html"
            page.locator('#export-dialog input[name="export-format"][value="html-public"]').check()
            page.locator("#export-path-input").fill(str(pub_out))
            page.locator("#export-opt-strip-notes").check()
            page.locator("#export-dialog-ok").click()
            _poll(lambda: pub_out.is_file() and pub_out.stat().st_size > 0, what="public HTML written")
            pub_raw = pub_out.read_text(encoding="utf-8")
            pub_defaults = htmldoc.parse_remote_defaults(pub_raw)
            assert pub_defaults and pub_defaults.get("publicMode") is True
            assert "Private speaker note" not in pub_raw
            assert "super-secret-xyz" not in pub_raw
            assert "leaks checked" in page.locator("#export-result-text").text_content()

            # Download link for exported HTML works
            dl_href = page.locator("#export-result-download").get_attribute("href")
            assert dl_href and "/api/exported-html?download=1" in dl_href
            with urllib.request.urlopen(bg.base + dl_href, timeout=5) as resp:
                assert resp.status == 200
                assert "attachment" in resp.headers.get("Content-Disposition", "")
        finally:
            page.close()


def test_sync_skips_write_when_only_machine_remote_defaults_differ(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_DISABLE_DOTENV_FALLBACK", "1")
    cfg_a = tmp_path / "remote-macmini.json"
    cfg_b = tmp_path / "remote-imac.json"
    cfg_a.write_text(
        json.dumps({
            "primary_relay": "https://macmini.tail62f972.ts.net:10000",
            "backup_relay": "https://relay.example.workers.dev",
            "presenter_key": "shared-key-1234",
        }),
        encoding="utf-8",
    )
    cfg_b.write_text(
        json.dumps({
            "primary_relay": "https://relay.example.workers.dev",
            "presenter_key": "shared-key-1234",
        }),
        encoding="utf-8",
    )

    deck_dir = _make_folder_deck(tmp_path / "cross-machine")
    root_html = deck_dir / "cross-machine.html"

    # Machine A writes the initial synced HTML
    monkeypatch.setenv("LIV_REMOTE_CONFIG", str(cfg_a))
    export_mod.sync_folder_html(deck_dir, reload=True)
    before_bytes = root_html.read_bytes()
    before_ns = root_html.stat().st_mtime_ns
    assert "macmini.tail62f972.ts.net" in root_html.read_text(encoding="utf-8")

    # Machine B has different local remote_defaults but identical deck + assets -> must NOT overwrite
    monkeypatch.setenv("LIV_REMOTE_CONFIG", str(cfg_b))
    export_mod.sync_folder_html(deck_dir, reload=True)
    assert root_html.read_bytes() == before_bytes
    assert root_html.stat().st_mtime_ns == before_ns

    # Switching sync_html to public mode DOES rewrite
    yaml_path = deck_dir / "deck.yaml"
    yaml_text = yaml_path.read_text(encoding="utf-8")
    yaml_path.write_text("sync_html:\n  public: true\n" + yaml_text, encoding="utf-8")
    export_mod.sync_folder_html(deck_dir, reload=True)
    pub_defaults = htmldoc.parse_remote_defaults(root_html.read_text(encoding="utf-8"))
    assert pub_defaults and pub_defaults.get("publicMode") is True

    # Actual content edit in private mode rewrites with current machine's remote defaults
    yaml_path.write_text(yaml_text.replace("Initial claim", "Edited on Machine B"), encoding="utf-8")
    export_mod.sync_folder_html(deck_dir, reload=True)
    doc_after, _, raw_after = htmldoc.load_html(root_html)
    assert doc_after["slides"][1]["title"] == "Edited on Machine B"
    defaults_after = htmldoc.parse_remote_defaults(raw_after)
    assert defaults_after and defaults_after.get("relayBase") == "https://relay.example.workers.dev"


def test_is_cloud_synced_path_detection(tmp_path: Path):
    local_dir = tmp_path / "work" / "talk"
    local_dir.mkdir(parents=True)
    assert not export_mod.is_cloud_synced_path(local_dir)

    for rel in (
        "MIT Dropbox/Ruidong/weekly-2026-12-12",
        "Dropbox/talk",
        "Dropbox (Personal)/talk",
        "Google Drive/talks/deck",
        "OneDrive - MIT/deck",
        "Library/CloudStorage/Dropbox/deck",
        "Library/Mobile Documents/com~apple~CloudDocs/deck",
    ):
        p = tmp_path / rel
        p.mkdir(parents=True, exist_ok=True)
        assert export_mod.is_cloud_synced_path(p), f"expected cloud detection for {rel}"

    # Marker-based detection (.dropbox or .stfolder in an arbitrarily named root)
    custom_root = tmp_path / "synced-root"
    nested = custom_root / "presentations" / "talk"
    nested.mkdir(parents=True)
    assert not export_mod.is_cloud_synced_path(nested)
    (custom_root / ".dropbox").write_text("{}", encoding="utf-8")
    assert export_mod.is_cloud_synced_path(nested)

    st_root = tmp_path / "syncthing-root"
    st_nested = st_root / "talk"
    st_nested.mkdir(parents=True)
    (st_root / ".stfolder").mkdir()
    assert export_mod.is_cloud_synced_path(st_nested)


def test_cloud_synced_folder_keeps_passive_watcher_and_open_read_only(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("LIV_SYNC_HTML_ON_WATCH", raising=False)
    dropbox_root = tmp_path / "MIT Dropbox"
    dropbox_root.mkdir()
    (dropbox_root / ".dropbox").write_text("{}", encoding="utf-8")
    deck_dir = _make_folder_deck(dropbox_root / "weekly-sync")
    root_html = deck_dir / "weekly-sync.html"

    # First open creates a missing root HTML even inside Dropbox
    with server.Background(deck_dir, port=0):
        assert root_html.is_file()

    # Simulate another machine having synced an older HTML (or in-flight Dropbox lag) while deck.yaml is ahead
    before_bytes = root_html.read_bytes()
    before_ns = root_html.stat().st_mtime_ns
    yaml_path = deck_dir / "deck.yaml"
    yaml_path.write_text(
        yaml_path.read_text(encoding="utf-8").replace("Initial claim", "Synced from Machine A"),
        encoding="utf-8",
    )

    # Opening a passive session on Machine B must NOT overwrite the existing HTML on startup, on watcher reloads,
    # or on close — eliminating Dropbox conflict copies.
    with server.Background(deck_dir, port=0) as bg:
        assert bg.session.deck.plain()["slides"][1]["title"] == "Synced from Machine A"
        assert root_html.read_bytes() == before_bytes
        assert root_html.stat().st_mtime_ns == before_ns

        # Another remote edit arrives via Dropbox (deck.yaml + figure update)
        yaml_path.write_text(
            yaml_path.read_text(encoding="utf-8").replace("Synced from Machine A", "Second remote edit"),
            encoding="utf-8",
        )
        _make_png(deck_dir / "figures" / "plot.png", (180, 30, 30))
        _poll(
            lambda: bg.session.deck.plain()["slides"][1]["title"] == "Second remote edit",
            what="passive watcher reloaded deck.yaml",
        )
        time.sleep(0.5)
        assert root_html.read_bytes() == before_bytes
        assert root_html.stat().st_mtime_ns == before_ns

    # Closing the passive session must NOT flush a write either
    assert root_html.read_bytes() == before_bytes
    assert root_html.stat().st_mtime_ns == before_ns

    # Explicit active edits in this session DO sync the root HTML, and /api/exported-html?synced=1 refreshes on demand
    with server.Background(deck_dir, port=0) as bg:
        with urllib.request.urlopen(bg.base + "/api/exported-html?synced=1&download=1", timeout=5) as resp:
            assert resp.status == 200
            body = resp.read().decode("utf-8")
            assert "Second remote edit" in body
        assert htmldoc.load_html(root_html)[0]["slides"][1]["title"] == "Second remote edit"

        bg.session.apply({"op": "set_text", "at": "fig1/title", "text": "Active Local Edit", "expect": "Second remote edit"})
        _poll(
            lambda: htmldoc.load_html(root_html)[0]["slides"][1]["title"] == "Active Local Edit",
            what="active edit synced to root HTML in cloud folder",
        )


def test_sync_html_watch_override_config(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("LIV_SYNC_HTML_ON_WATCH", raising=False)
    # Local folder with explicit watch: false behaves like read-only watcher
    local_dir = _make_folder_deck(tmp_path / "local-no-watch")
    yaml_path = local_dir / "deck.yaml"
    yaml_path.write_text("sync_html:\n  watch: false\n" + yaml_path.read_text(encoding="utf-8"), encoding="utf-8")
    root_html = local_dir / "local-no-watch.html"

    with server.Background(local_dir, port=0) as bg:
        assert root_html.is_file()
        before_ns = root_html.stat().st_mtime_ns
        yaml_path.write_text(
            yaml_path.read_text(encoding="utf-8").replace("Initial claim", "External edit ignored by watcher"),
            encoding="utf-8",
        )
        _poll(
            lambda: bg.session.deck.plain()["slides"][1]["title"] == "External edit ignored by watcher",
            what="reloaded external edit",
        )
        time.sleep(0.5)
        assert root_html.stat().st_mtime_ns == before_ns
