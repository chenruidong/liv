"""Dual storage tests for folder YAML decks and self-contained HTML decks (M1-B)."""
from __future__ import annotations

import base64
import hashlib
import io
import json
from pathlib import Path

import pytest
from PIL import Image

from livedeck import bundle, ops, theme as theme_mod
from livedeck.model import Deck, DeckChanged, DeckError, cache_dir, deck_lock, state_dir_for


def _png_bytes(size=(400, 300), dpi=(144, 144), color="navy") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG", dpi=dpi)
    return buf.getvalue()


def _webp_bytes(size=(320, 240), color="teal") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="WEBP")
    return buf.getvalue()


def _data_uri(data: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _make_html_text(doc: dict, assets: dict[str, str] | None = None, remote_defaults: dict | None = None) -> str:
    doc_json = json.dumps(doc, ensure_ascii=False).replace("</", "<\\/")
    assets_json = json.dumps(assets or {}, ensure_ascii=False).replace("</", "<\\/")
    remote_tag = ""
    if remote_defaults is not None:
        rem_json = json.dumps(remote_defaults, ensure_ascii=False).replace("</", "<\\/")
        remote_tag = f'\n<script id="livedeck-remote-js">window.SLIDE_REMOTE_DEFAULTS={rem_json};</script>'
    return (
        '<!doctype html>\n<html lang="en" data-livedeck="2">\n<head><meta charset="utf-8"><title>Test</title></head>\n'
        '<body>\n'
        f'<script id="livedeck-doc" type="application/json">{doc_json}</script>\n'
        f'<script id="livedeck-assets" type="application/json">{assets_json}</script>'
        f'{remote_tag}\n'
        '</body>\n</html>\n'
    )


def test_cache_dir_env_precedence(monkeypatch, tmp_path: Path):
    custom = tmp_path / "custom-cache"
    xdg = tmp_path / "xdg-cache"
    monkeypatch.setenv("LIVEDECK_CACHE_DIR", str(custom))
    monkeypatch.setenv("XDG_CACHE_HOME", str(xdg))
    assert cache_dir() == custom

    monkeypatch.delenv("LIVEDECK_CACHE_DIR")
    assert cache_dir() == xdg / "livedeck"


def test_deck_lock_no_livedeck_dir_beside_html(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("LIVEDECK_CACHE_DIR", str(tmp_path / "cache"))
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    html_file = downloads / "talk.html"
    html_file.write_text(_make_html_text({"livedeck": 2, "slides": []}), encoding="utf-8")

    with deck_lock(html_file):
        # Re-entrant within same thread
        with deck_lock(html_file):
            assert not (downloads / ".livedeck").exists()
            locks = list((cache_dir() / "locks").glob("*.lock"))
            assert len(locks) == 1

    assert not (downloads / ".livedeck").exists()
    assert state_dir_for(html_file).parent == cache_dir() / "state"

    deck_dir = tmp_path / "folder-deck"
    deck_dir.mkdir()
    with deck_lock(deck_dir):
        assert (deck_dir / ".livedeck" / "lock").exists()
    assert state_dir_for(deck_dir) == deck_dir / ".livedeck"


def test_html_load_save_preserves_unknown_keys_and_ops(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("LIVEDECK_CACHE_DIR", str(tmp_path / "cache"))

    png = _png_bytes()
    sha = f"sha256:{hashlib.sha256(png).hexdigest()}"
    doc = {
        "livedeck": 2,
        "kind": "talk",
        "meta": {"title": "HTML Talk", "author": "Tester"},
        "custom_top": {"keep": [1, 2, 3]},
        "theme": {
            "colors": {"ink": "#222222", "accent": "#0055aa"},
            "fonts": {"sans": "Inter"},
        },
        "slides": [
            {
                "id": "intro",
                "template": "figure",
                "title": "Original Title",
                "figure": {"id": "plot", "src": "figures/plot.png"},
                "takeaway": "Key point",
                "custom_slide_flag": True,
                "extras": [
                    {"id": "note", "type": "text", "text": "Side note", "box": [60, 400, 200, 40], "custom_el": 42}
                ],
            }
        ],
        "asset_index": {"figures/plot.png": sha},
    }
    html_path = tmp_path / "talk.html"
    html_path.write_text(
        _make_html_text(doc, {sha: _data_uri(png, "image/png")}, {"room": "pk_123", "token": "tok_abc"}),
        encoding="utf-8",
    )

    deck = Deck.load(html_path)
    assert deck.storage == "html"
    assert deck.path == html_path.resolve()
    assert deck.dir == tmp_path.resolve()
    assert deck.sidecar is None
    assert deck.disk_sha256 == hashlib.sha256(html_path.read_bytes()).hexdigest()
    assert deck.remote_defaults == {"room": "pk_123", "token": "tok_abc"}
    assert deck.findings == []
    assert deck.theme["colors"]["ink"] == "#222222"

    # ops.apply works identically on HTML decks loaded as CommentedMap/CommentedSeq
    ops.apply(deck, {"op": "set_text", "at": "intro/title", "text": "Updated Title", "expect": "Original Title"})
    ops.apply(deck, {"op": "set_box", "at": "intro/note", "box": [80, 380, 220, 45]})
    deck.save()

    assert not (tmp_path / ".livedeck").exists()
    reloaded = Deck.load(html_path)
    plain = reloaded.plain()
    assert plain["slides"][0]["title"] == "Updated Title"
    assert plain["slides"][0]["extras"][0]["box"] == [80, 380, 220, 45]
    assert plain["custom_top"] == {"keep": [1, 2, 3]}
    assert plain["slides"][0]["custom_slide_flag"] is True
    assert plain["slides"][0]["extras"][0]["custom_el"] == 42


def test_html_deck_changed_and_commit_retry(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("LIVEDECK_CACHE_DIR", str(tmp_path / "cache"))

    doc = {
        "livedeck": 2,
        "slides": [{"id": "s1", "template": "text", "title": "Start", "body": ["One"]}],
    }
    html_path = tmp_path / "concurrent.html"
    html_path.write_text(_make_html_text(doc), encoding="utf-8")

    deck_a = Deck.load(html_path)
    deck_b = Deck.load(html_path)

    # Writer B saves first
    ops.apply(deck_b, {"op": "set_text", "at": "s1/body.0", "text": "Edited by B", "expect": "One"})
    deck_b.save()

    # Writer A's direct save must raise DeckChanged
    ops.apply(deck_a, {"op": "set_text", "at": "s1/title", "text": "Title by A", "expect": "Start"})
    with pytest.raises(DeckChanged):
        deck_a.save()

    # ops.commit reloads and retries cleanly for a non-conflicting field
    deck_a_fresh = Deck.load(html_path)
    # Simulate stale in-memory state by reverting disk behind deck_a_fresh? Better: load before B edits:
    doc["slides"][0]["title"] = "Start"
    html_path.write_text(_make_html_text(doc), encoding="utf-8")
    writer_a = Deck.load(html_path)
    writer_b = Deck.load(html_path)
    ops.commit(writer_b, [{"op": "set_text", "at": "s1/body.0", "text": "B wins body", "expect": "One"}])

    committed, _ = ops.commit(
        writer_a,
        [{"op": "set_text", "at": "s1/title", "text": "A wins title", "expect": "Start"}],
    )
    final_plain = Deck.load(html_path).plain()
    assert committed.plain() == final_plain
    assert final_plain["slides"][0]["title"] == "A wins title"
    assert final_plain["slides"][0]["body"] == ["B wins body"]


def test_sidecar_resolution_and_missing_html(tmp_path: Path):
    sidecar = tmp_path / "source-folder"
    (sidecar / "figures").mkdir(parents=True)
    (sidecar / "figures" / "disk.png").write_bytes(_png_bytes((200, 100), dpi=(100, 100)))

    html_path = tmp_path / "built" / "talk.html"
    html_path.parent.mkdir()
    doc = {
        "livedeck": 2,
        "sidecar": {"dir": "../source-folder"},
        "slides": [{"id": "s1", "template": "figure", "title": "Sidecar", "figure": "figures/disk.png"}],
    }
    html_path.write_text(_make_html_text(doc), encoding="utf-8")

    deck = Deck.load(html_path)
    assert deck.sidecar == sidecar.resolve()
    assert deck.dir == sidecar.resolve()
    assert deck.findings == []
    assert deck.read_asset_bytes("figures/disk.png") is not None

    with pytest.raises(DeckError):
        Deck.load(tmp_path / "does-not-exist.html")


def test_assets_helpers_resolved_and_check(tmp_path: Path):
    png = _png_bytes((500, 250), dpi=(200, 200))
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 60"></svg>'
    webp = _webp_bytes((320, 240))

    doc = {
        "livedeck": 2,
        "theme": {
            "font_faces": [{"family": "Custom", "src": "fonts/custom.woff2", "weight": 400, "style": "normal"}]
        },
        "slides": [
            {
                "id": "cover",
                "template": "title",
                "title": "Cover",
                "hero": "figures/hero.png",
                "background": {"image": "figures/bg.svg", "fit": "cover"},
            },
            {
                "id": "main",
                "template": "figure",
                "title": "Embedded",
                "figures": [{"id": "f1", "src": "figures/hero.png"}, {"id": "f2", "src": "figures/compact.webp", "dpi": 150}],
                "extras": [{"id": "badge", "type": "image", "src": "figures/bg.svg", "box": [10, 10, 80, 40]}],
            },
        ],
    }
    html_path = tmp_path / "assets.html"
    html_path.write_text(_make_html_text(doc), encoding="utf-8")
    deck = Deck.load(html_path)

    # Initially missing assets produce findings
    assert any("missing" in f.message for f in deck.findings)

    png_id = deck.add_asset_bytes(png, "image/png", name="figures/hero.png")
    svg_id = deck.add_asset_bytes(svg, "image/svg+xml", name="figures/bg.svg")
    webp_id = deck.add_asset_bytes(webp, "image/webp", name="figures/compact.webp")
    font_id = deck.add_asset_bytes(b"wOF2dummy", "font/woff2", name="fonts/custom.woff2")

    assert png_id.startswith("sha256:")
    assert deck.read_asset_bytes(png_id) == png
    assert deck.read_asset_bytes("figures/hero.png") == png
    assert deck.read_asset_bytes(_data_uri(svg, "image/svg+xml")) == svg
    assert deck.read_asset_bytes("sha256:" + "0" * 64) is None

    assert deck.check() == []

    resolved = deck.resolved()
    s_cover = {e["id"]: e for e in resolved["slides"][0]["elements"]}
    assert s_cover["hero"]["asset_id"] == png_id
    assert s_cover["hero"]["natural"][:2] == [500, 250]
    assert s_cover["hero"]["natural"][2] == pytest.approx(200.0, abs=0.01)
    assert resolved["slides"][0]["background"]["asset_id"] == svg_id

    s_main = {e["id"]: e for e in resolved["slides"][1]["elements"]}
    assert s_main["f1"]["asset_id"] == png_id
    assert s_main["f1"]["natural"][:2] == [500, 250]
    assert s_main["f1"]["natural"][2] == pytest.approx(200.0, abs=0.01)
    assert s_main["f2"]["asset_id"] == webp_id
    assert s_main["f2"]["natural"] == [320, 240, 150.0]
    assert s_main["badge"]["asset_id"] == svg_id
    assert s_main["badge"]["natural"] == [120.0, 60.0, 72]
    assert resolved["theme"]["font_faces"][0]["asset_id"] == font_id


def test_load_theme_dict_inline_and_font_faces(tmp_path: Path):
    sha = "sha256:" + "a" * 64
    th = theme_mod.load_theme_dict(
        {
            "colors": {"accent": "#123456"},
            "floor": 12,
            "font_faces": [
                {"family": "DeckSerif", "src": sha, "weight": 700, "style": "italic"},
                {"family": "LocalSans", "src": "fonts/local.woff2"},
            ],
        },
        deck_dir=None,
        kind="weekly",
        asset_index={"fonts/local.woff2": "sha256:" + "b" * 64},
    )
    assert th["colors"]["paper"] == theme_mod.WEEKLY["colors"]["paper"]
    assert th["colors"]["accent"] == "#123456"
    assert th["annotation_floor"] == 12
    assert th["font_faces"][0]["asset_id"] == sha
    assert th["font_faces"][1]["weight"] == 400
    assert th["font_faces"][1]["style"] == "normal"
    assert th["font_faces"][1]["asset_id"] == "sha256:" + "b" * 64


def test_standalone_file_playback_via_playwright(chromium, monkeypatch, tmp_path: Path):
    monkeypatch.setenv("LIVEDECK_CACHE_DIR", str(tmp_path / "cache"))

    png = _png_bytes((400, 300), dpi=(150, 150))
    doc = {
        "livedeck": 2,
        "meta": {"title": "Offline Playback"},
        "slides": [
            {
                "id": "s1",
                "template": "figure",
                "title": "Standalone Slide",
                "figure": {"id": "plot", "src": "figures/plot.png"},
                "takeaway": {"text": "Step 2 takeaway", "step": 2},
            }
        ],
    }
    html_path = tmp_path / "offline.html"
    html_path.write_text(_make_html_text(doc), encoding="utf-8")
    deck = Deck.load(html_path)
    deck.add_asset_bytes(png, "image/png", name="figures/plot.png")
    html_text = bundle.bundle_html(deck, no_remote=True, system_fonts=True)
    html_path.write_text(html_text, encoding="utf-8")

    errors: list[str] = []
    context = chromium.new_context()
    try:
        page = context.new_page()
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.goto(html_path.as_uri())
        page.wait_for_selector("#stage .slide")
        slide = page.locator("#stage .slide")
        assert slide.get_attribute("data-slide") == "s1"
        assert slide.get_attribute("data-step") == "1"
        img_src = page.locator("#stage .el-image img").first.get_attribute("src")
        assert img_src and img_src.startswith("data:image/png;base64,")
        assert page.locator("#btn-remote").is_hidden()
        page.keyboard.press("ArrowRight")
        assert slide.get_attribute("data-step") == "2"
    finally:
        context.close()
    assert errors == []
