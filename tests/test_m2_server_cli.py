"""Tests for Milestone M2-A: HTML Session dirty/recovery/save/save-as/switch, registry, and CLI routing."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest
from PIL import Image

from livedeck import cli, htmldoc, selection, server
from livedeck.httpbase import HttpError
from livedeck.model import Deck, cache_dir, state_dir_for

SRC = Path(__file__).resolve().parents[1] / "src"


def _png_bytes(color="navy", size=(320, 240)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG", dpi=(144, 144))
    return buf.getvalue()


def _http(base: str, path: str, body=None, headers: dict | None = None) -> tuple[int, dict]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    hdrs = {"X-Livedeck": "1", **({"Content-Type": "application/json"} if data is not None else {}), **(headers or {})}
    req = urllib.request.Request(base + path, data=data, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def _make_html_deck(path: Path, title: str = "Talk Title", *, with_image: bool = False) -> Path:
    assets: dict[str, str] = {}
    asset_index: dict[str, str] = {}
    slides = [
        {"id": "intro", "template": "title", "title": title, "subtitle": "Sub", "byline": "Author"},
        {"id": "s1", "template": "text", "title": "First Claim", "body": ["Point A"]},
    ]
    if with_image:
        png = _png_bytes("teal", (400, 300))
        key = f"sha256:{hashlib.sha256(png).hexdigest()}"
        assets[key] = f"data:image/png;base64,{base64.b64encode(png).decode('ascii')}"
        asset_index["figures/plot.png"] = key
        slides.append({
            "id": "fig1",
            "template": "figure",
            "title": "Plot",
            "figure": {"id": "plot", "src": "figures/plot.png"},
            "takeaway": "Clear signal",
        })
    server.create_starter_html(path, title=title, slides=slides, assets=assets, asset_index=asset_index)
    return path


@pytest.fixture(autouse=True)
def _isolated_cache(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("LIVEDECK_CACHE_DIR", str(tmp_path / "cache"))


# ---------------------------------------------------------------------------------- Session dirty & undo ---
def test_html_session_dirty_undo_and_no_side_dirs(tmp_path: Path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    talk = _make_html_deck(downloads / "talk.html", "Original")
    disk_before = talk.read_text(encoding="utf-8")

    s = server.Session(talk)
    assert s.storage == "html"
    assert not (downloads / ".livedeck").exists()
    assert s.state_dir.parent == cache_dir() / "state"

    p0 = s.payload()
    assert p0["storage"] == "html"
    assert p0["filename"] == "talk.html"
    assert p0["dirty"] is False
    assert p0["external_conflict"] is False
    assert p0["recovery"] is None
    assert p0["untrusted"] is False
    assert p0["sidecar"] is None
    assert p0["git"] is None

    # Apply edit in memory -> disk unchanged, dirty=True
    res = s.apply({"op": "set_text", "at": "s1/title", "text": "Edited Title", "expect": "First Claim"})
    assert res["dirty"] is True
    assert s.dirty is True
    assert talk.read_text(encoding="utf-8") == disk_before
    assert not (downloads / ".livedeck").exists()
    assert (s.recovery_dir / "draft.json").is_file()
    assert (s.recovery_dir / "journal.jsonl").is_file()

    # Undo back to clean -> dirty=False, draft.json cleared
    undo_res = s.step("undo")
    assert undo_res["dirty"] is False
    assert s.dirty is False
    assert not (s.recovery_dir / "draft.json").exists()

    # Redo -> dirty=True, save -> clean, undo past save -> dirty=True
    s.step("redo")
    assert s.dirty is True
    save_res = s.save({})
    assert save_res["dirty"] is False
    assert s.dirty is False
    assert "Edited Title" in talk.read_text(encoding="utf-8")
    assert not (s.recovery_dir / "draft.json").exists()

    s.step("undo")
    assert s.dirty is True
    assert s.payload()["deck"]["slides"][1]["title"] == "First Claim"


# ---------------------------------------------------------------------------------- recovery & uploads ---
def test_html_upload_recovery_apply_and_discard(tmp_path: Path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    talk = _make_html_deck(downloads / "talk.html")

    s = server.Session(talk)
    png = _png_bytes("crimson", (200, 150))
    b64 = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
    up = s.upload({"name": "new-fig.png", "data": b64})
    key = up["asset_id"]
    assert key.startswith("sha256:")
    assert up["path"] == key
    # Never creates ~/Downloads/figures/ or ~/Downloads/.livedeck/
    assert not (downloads / "figures").exists()
    assert not (downloads / ".livedeck").exists()
    assert list((s.recovery_dir / "assets").glob("*.png"))

    s.apply({"op": "add_element", "slide": "s1", "element": {"id": "pic", "type": "image", "src": key, "box": [100, 150, 300, 200]}})
    assert s.dirty is True
    assert (s.recovery_dir / "draft.json").is_file()

    # Simulate crash & restart
    s2 = server.Session(talk)
    rec_info = s2.payload()["recovery"]
    assert rec_info is not None
    assert rec_info["ops"] >= 2
    assert rec_info["matches_disk"] is True

    # Apply recovery restores both doc and pending asset blob
    out = s2.recover({"action": "apply"})
    assert out["recovered"] is True
    assert out["dirty"] is True
    assert key in s2.deck.assets
    assert any(e["id"] == "pic" for e in s2.payload()["deck"]["slides"][1]["elements"])

    # Restart again and discard recovery
    s3 = server.Session(talk)
    assert s3.payload()["recovery"] is not None
    disc = s3.recover({"action": "discard"})
    assert disc["discarded"] is True
    assert not (s3.recovery_dir / "draft.json").exists()
    assert not (s3.recovery_dir / "assets").exists()
    assert s3.payload()["recovery"] is None


# ---------------------------------------------------------------------------------- save conflict & watcher ---
def test_html_save_conflict_409_force_and_watcher(tmp_path: Path):
    talk = _make_html_deck(tmp_path / "talk.html", "Init")
    with server.Background(talk, port=0) as bg:
        # Clean reload via watcher when external edit happens while not dirty
        other = Deck.load(talk)
        other.doc["slides"][1]["title"] = "External Clean"
        htmldoc.save_html(other, talk)
        bg.session.watcher.poll()
        assert bg.session.payload()["deck"]["slides"][1]["title"] == "External Clean"
        assert bg.session.dirty is False
        assert bg.session.external_conflict is False

        # Make in-memory edit -> dirty=True
        st, _ = _http(bg.base, "/api/op", {"op": "set_text", "at": "s1/title", "text": "In Memory"})
        assert st == 200
        assert bg.session.dirty is True

        # External edit on disk while dirty -> watcher sets external_conflict without overwriting unsaved edits
        other2 = Deck.load(talk)
        other2.doc["slides"][1]["title"] = "External Conflict"
        htmldoc.save_html(other2, talk)
        bg.session.watcher.poll()
        p = bg.session.payload()
        assert p["external_conflict"] is True
        assert p["deck"]["slides"][1]["title"] == "In Memory"

        # Save without force -> HTTP 409 {"ok": false, "conflict": true, ...}
        st, err = _http(bg.base, "/api/save", {})
        assert st == 409
        assert err["ok"] is False
        assert err["conflict"] is True

        # Save with force=True -> succeeds, clears dirty and external_conflict
        st, ok = _http(bg.base, "/api/save", {"force": True})
        assert st == 200
        assert ok["ok"] is True
        assert ok["dirty"] is False
        assert bg.session.external_conflict is False
        assert Deck.load(talk).plain()["slides"][1]["title"] == "In Memory"


# ---------------------------------------------------------------------------------- save-as, export-html, /files ---
def test_html_save_as_export_html_and_files_route(tmp_path: Path):
    talk = _make_html_deck(tmp_path / "talk.html", "Main", with_image=True)
    copy_path = tmp_path / "copy.html"
    pub_path = tmp_path / "public.html"

    with server.Background(talk, port=0, register=True) as bg:
        assert server.find_running(talk) == bg.base

        # /files/ serves embedded sha256 and asset_index bytes with ETag & Cache-Control
        fig_el = bg.session.payload()["deck"]["slides"][2]["elements"][1]
        aid = fig_el["asset_id"]
        with urllib.request.urlopen(f"{bg.base}/files/{urllib.parse.quote(aid, safe='')}", timeout=5) as r:
            assert r.status == 200
            assert r.headers["Content-Type"] == "image/png"
            assert r.headers["Cache-Control"] == "no-cache"
            assert r.headers["ETag"]
            assert r.read().startswith(b"\x89PNG")
        with urllib.request.urlopen(f"{bg.base}/files/figures/plot.png", timeout=5) as r:
            assert r.status == 200 and r.read().startswith(b"\x89PNG")
        with pytest.raises(urllib.error.HTTPError) as nf:
            urllib.request.urlopen(f"{bg.base}/files/../talk.html", timeout=5)
        assert nf.value.code == 404

        # Dirty edit -> export-html --public (strips notes, checks leaks, keeps session on talk.html & dirty)
        st_op, _ = _http(bg.base, "/api/op", {"op": "set_notes", "slide": "s1", "text": "Secret speaker note"})
        assert st_op == 200
        assert bg.session.dirty is True
        st, exp = _http(bg.base, "/api/export-html", {
            "out": str(pub_path),
            "public": True,
            "strip_notes": True,
        })
        assert st == 200 and exp["ok"] is True and exp["leaks_checked"] is True
        assert pub_path.is_file()
        pub_doc, _ = htmldoc.parse_html(pub_path.read_text(encoding="utf-8"))
        assert "notes" not in pub_doc["slides"][1]
        defaults = htmldoc.parse_remote_defaults(pub_path.read_text(encoding="utf-8"))
        assert defaults == {"publicMode": True}
        assert bg.session.path == talk.resolve() and bg.session.dirty is True

        # save-as switches session path, updates registry, clears dirty & old recovery draft
        old_rec = bg.session.recovery_dir
        st, sa = _http(bg.base, "/api/save-as", {"path": str(copy_path), "public": True})
        assert st == 200 and sa["ok"] is True and sa["file"] == str(copy_path.resolve())
        assert bg.session.path == copy_path.resolve()
        assert bg.session.dirty is False
        assert not (old_rec / "draft.json").exists()
        assert server.find_running(talk) is None
        assert server.find_running(copy_path) == bg.base


# ---------------------------------------------------------------------------------- new / open / dialog ---
def test_api_new_open_dirty_guard_and_dialogs(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("LIVEDECK_NO_NATIVE_DIALOG", "1")
    a_html = _make_html_deck(tmp_path / "a.html", "Deck A")
    b_html = _make_html_deck(tmp_path / "b.html", "Deck B")
    c_html = tmp_path / "c.html"

    with server.Background(a_html, port=0, register=True) as bg:
        st, dlg1 = _http(bg.base, "/api/dialog/open", {})
        assert st == 200 and dlg1.get("fallback") is True
        st, dlg2 = _http(bg.base, "/api/dialog/save", {"defaultName": "a.html"})
        assert st == 200 and dlg2.get("fallback") is True

        # Dirty guard on /api/open and /api/new
        _http(bg.base, "/api/op", {"op": "set_text", "at": "s1/title", "text": "Unsaved"})
        st, err = _http(bg.base, "/api/open", {"path": str(b_html)})
        assert st == 409 and err["dirty"] is True
        st, err2 = _http(bg.base, "/api/new", {"path": str(c_html), "title": "Deck C"})
        assert st == 409 and err2["dirty"] is True

        # Open with discard=True switches cleanly & updates registry
        st, opened = _http(bg.base, "/api/open", {"path": str(b_html), "discard": True})
        assert st == 200 and opened["file"] == str(b_html.resolve())
        assert bg.session.dirty is False
        assert bg.session.payload()["deck"]["slides"][0]["title"] == "Deck B"
        assert server.find_running(a_html) is None
        assert server.find_running(b_html) == bg.base

        # Reload current file
        _http(bg.base, "/api/op", {"op": "set_text", "at": "s1/title", "text": "Dirty Again"})
        st, reloaded = _http(bg.base, "/api/open", {"action": "reload", "discard": True})
        assert st == 200 and reloaded["file"] == str(b_html.resolve())
        assert bg.session.dirty is False
        assert bg.session.payload()["deck"]["slides"][1]["title"] == "First Claim"

        # New .html switches cleanly
        st, created = _http(bg.base, "/api/new", {"path": str(c_html), "title": "Deck C"})
        assert st == 200 and created["storage"] == "html"
        assert c_html.is_file()
        assert bg.session.path == c_html.resolve()
        assert bg.session.payload()["deck"]["slides"][0]["title"] == "Deck C"


# ---------------------------------------------------------------------------------- registry & find_running ---
def test_registry_isolation_same_dir_and_stale_pid_cleanup(tmp_path: Path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    one = _make_html_deck(downloads / "one.html", "One")
    two = _make_html_deck(downloads / "two.html", "Two")

    # Stale dead-PID registry entry is unlinked automatically
    sdir = cache_dir() / "servers"
    sdir.mkdir(parents=True, exist_ok=True)
    stale = sdir / "999999-59999.json"
    stale.write_text(json.dumps({
        "pid": 999999,
        "port": 59999,
        "file": str(one.resolve()),
        "dir": str(downloads.resolve()),
        "storage": "html",
    }), encoding="utf-8")

    # Background(register=False) does not register
    with server.Background(one, port=0, register=False):
        assert server.find_running(one) is None
        assert not stale.exists()  # cleaned up during scan

    # Two HTML decks in the same folder do not collide
    with server.Background(one, port=0, register=True) as bg1:
        assert server.find_running(one) == bg1.base
        assert server.find_running(two) is None
        st, h = _http(bg1.base, "/api/health")
        assert st == 200 and h["file"] == str(one.resolve()) and h["pid"] == os.getpid()

    assert server.find_running(one) is None


# ---------------------------------------------------------------------------------- CLI routing & new/open ---
def test_cli_routes_through_running_server_while_dirty_and_direct_when_idle(tmp_path: Path, capsys):
    talk = _make_html_deck(tmp_path / "talk.html", "CLI Talk", with_image=True)

    # 1. Idle (no running server): CLI edits talk.html directly under cache lock, no .livedeck/ beside talk.html
    cli.main(["op", str(talk), json.dumps({"op": "set_text", "at": "s1/title", "text": "Offline Edit"})])
    capsys.readouterr()
    assert not (tmp_path / ".livedeck").exists()
    assert Deck.load(talk).plain()["slides"][1]["title"] == "Offline Edit"

    # Reversed argument order & --dry-run
    cli.main(["op", json.dumps({"op": "set_text", "at": "s1/title", "text": "Dry"}), str(talk), "--dry-run"])
    dry_out = capsys.readouterr().out
    assert "Dry" in dry_out
    assert Deck.load(talk).plain()["slides"][1]["title"] == "Offline Edit"

    # 2. Running server with unsaved browser edit: CLI routes through server without touching disk!
    with server.Background(talk, port=0, register=True) as bg:
        _http(bg.base, "/api/op", {"op": "set_text", "at": "s1/title", "text": "Unsaved Browser"})
        bg.session.page_stream("tab1", True)
        bg.session.set_state({"slide": "s1", "step": 1, "selection": "title", "tab": "tab1", "ago": 100})

        # `livedeck op` applies onto live in-memory working deck (and disk keeps "Offline Edit")
        cli.main(["op", str(talk), json.dumps({"op": "set_text", "at": "s1/title", "text": "Agent On Live", "expect": "Unsaved Browser"})])
        op_out = capsys.readouterr().out
        assert "Agent On Live" in op_out
        assert bg.session.dirty is True
        assert Deck.load(talk).plain()["slides"][1]["title"] == "Offline Edit"

        # `livedeck show` and `livedeck outline` and `livedeck lint` see live unsaved state
        cli.main(["show", str(talk), "s1", "--json"])
        shown = json.loads(capsys.readouterr().out)
        assert shown["title"] == "Agent On Live"

        cli.main(["outline", str(talk), "--json"])
        outlined = json.loads(capsys.readouterr().out)
        assert outlined[1]["title"] == "Agent On Live"

    # Re-test lint and callout and sel cleanly inside a fresh Background
    with server.Background(talk, port=0, register=True) as bg:
        bg.session.page_stream("tab2", True)
        bg.session.set_state({"slide": "s1", "step": 1, "selection": "title", "tab": "tab2", "ago": 100})
        _http(bg.base, "/api/op", {"op": "set_text", "at": "s1/title", "text": "Live Title"})

        with pytest.raises(SystemExit) as ex:
            cli.main(["lint", str(talk), "--json"])
        assert ex.value.code in (0, 1)
        lint_out = json.loads(capsys.readouterr().out)
        assert "findings" in lint_out

        # `livedeck sel` works on .html target and reads live state from server
        with pytest.raises(SystemExit) as sel_ex:
            cli.main(["sel", str(talk), "--json"])
        assert sel_ex.value.code == 0
        sel_info = json.loads(capsys.readouterr().out)
        assert sel_info["status"] == "selected"
        assert sel_info["element"]["text"] == "Live Title"
        assert not (tmp_path / ".livedeck").exists()

        # `livedeck callout` routes through running server while dirty
        cli.main(["callout", str(talk), "fig1", "--frac", "0.1", "0.1", "0.5", "0.5", "--text", "Peak"])
        call_out = capsys.readouterr().out
        assert "highlight" in call_out
        fig_els = bg.session.payload()["deck"]["slides"][2]["elements"]
        assert any(e["id"] == "plot-callout" for e in fig_els)
        # Disk file still untouched
        assert len(Deck.load(talk).plain()["slides"][2].get("extras") or []) == 0

        # `livedeck open` reuses running server without spawning a duplicate
        cli.main(["open", str(talk), "--no-open"])
        open_out = capsys.readouterr().out
        assert bg.base in open_out


def test_cli_new_html_file_and_selection_read_state_dir(tmp_path: Path, capsys):
    figs_dir = tmp_path / "figs"
    figs_dir.mkdir()
    Image.new("RGB", (300, 200), "purple").save(figs_dir / "chart.png")

    out_html = tmp_path / "standalone.html"
    cli.main(["new", str(out_html), "--title", "My Standalone Talk", "--from", str(figs_dir)])
    out = capsys.readouterr().out
    assert "created" in out
    assert out_html.is_file()
    assert not (tmp_path / ".livedeck").exists()

    deck = Deck.load(out_html)
    assert deck.storage == "html"
    assert deck.plain()["livedeck"] == 2
    assert deck.plain()["meta"]["title"] == "My Standalone Talk"
    assert len(deck.plain()["slides"]) == 2
    assert deck.assets  # chart.png embedded in #livedeck-assets

    # Offline selection.read uses state_dir_for(out_html)
    sdir = state_dir_for(out_html)
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "state.json").write_text(json.dumps({"slide": "title", "step": 1, "selection": "title"}), encoding="utf-8")
    rec = selection.read(out_html)
    assert rec["state"]["slide"] == "title"
    assert rec["source"] == "file"


def test_session_export_default_pdf_path_and_route(monkeypatch, tmp_path: Path):
    talk = _make_html_deck(tmp_path / "deck.html", "PDF Test")
    with server.Background(talk, port=0) as bg:
        def fake_export_pdf(base, out, steps="all", appendix=True, slides=None, handout=False):
            Path(out).write_bytes(b"%PDF-1.4\n%fake\n")
            return {"pdf": str(out), "seconds": 0.1, "bytes": 16, "pages": 2}

        monkeypatch.setattr(server.export_mod, "export_pdf", fake_export_pdf)
        st, resp = _http(bg.base, "/api/export", {})
        assert st == 200
        assert resp["ok"] is True
        assert resp["pdf"] == str((tmp_path / "deck.pdf").resolve())
        assert resp["url"] == "/api/exported-pdf"
        assert (tmp_path / "deck.pdf").is_file()

        with urllib.request.urlopen(bg.base + resp["url"], timeout=5) as r:
            assert r.status == 200
            assert r.headers["Content-Type"] == "application/pdf"
            assert r.read().startswith(b"%PDF-1.4")
