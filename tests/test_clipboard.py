"""Unit and server API tests for cross-deck slide & element copy/paste (liv.clipboard + /api/clipboard/*)."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from PIL import Image

from liv import clipboard, htmldoc, server, yamlio
from liv.model import Deck


def _png_bytes(color="teal", size=(240, 160)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG", dpi=(144, 144))
    return buf.getvalue()


def _http(base: str, path: str, body=None) -> tuple[int, dict]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    hdrs = {"X-Liv": "1", **({"Content-Type": "application/json"} if data is not None else {})}
    req = urllib.request.Request(base + path, data=data, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def _make_folder_deck(root: Path, deck_yaml: str, files: dict[str, bytes] | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "deck.yaml").write_text(deck_yaml, encoding="utf-8")
    for rel, raw in (files or {}).items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw)
    return root


def _make_html_deck(path: Path, slides: list[dict], *, title: str = "HTML Deck", assets: dict[str, str] | None = None,
                    asset_index: dict[str, str] | None = None) -> Path:
    from liv import bundle as bundle_mod
    doc = {"liv": 1, "meta": {"title": title}, "slides": slides}
    if asset_index:
        doc["asset_index"] = asset_index
    path.parent.mkdir(parents=True, exist_ok=True)
    deck = Deck.from_text(yamlio.dumps(doc), path)
    deck.assets = dict(assets or {})
    deck.asset_index = dict(asset_index or {})
    html_text, _, _ = bundle_mod.build_bundle(deck, no_remote=True, system_fonts=True)
    path.write_text(html_text, encoding="utf-8")
    return path


def test_clipboard_store_validation_and_pruning(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    with pytest.raises(ValueError):
        clipboard.validate_clip_id("../escape")
    with pytest.raises(ValueError):
        clipboard.validate_clip_id("short")

    for i in range(15):
        cid = f"clip-entry-{i:02d}"
        clipboard.save_entry(cid, {"kind": "slides", "slides": [{"raw": {"id": f"s{i}"}}]})

    latest = clipboard.load_latest()
    assert latest is not None and latest["id"] == "clip-entry-14"
    # Pruned to 12 entries (excluding latest.json)
    files = [p.name for p in clipboard.clipboard_dir().iterdir() if p.suffix == ".json" and p.name != "latest.json"]
    assert len(files) <= 12


def test_collect_and_rewrite_slide_refs():
    sha = "sha256:" + "a" * 64
    slide = {
        "id": "s1",
        "hero": "figures/hero.png",
        "background": {"image": "figures/bg.png"},
        "figure": "figures/main.png",
        "figures": [{"id": "f1", "src": "figures/p1.png"}, "figures/p2.png"],
        "extras": [
            {"id": "img1", "type": "image", "src": "figures/ex.png", "box": [10, 10, 100, 80]},
            {"id": "w1", "type": "html", "poster": "figures/poster.png", "html": f'<img src="{sha}">', "box": [10, 10, 100, 80]},
        ],
    }
    refs = clipboard.collect_slide_refs(slide)
    assert refs == [
        "figures/hero.png",
        "figures/bg.png",
        "figures/main.png",
        "figures/p1.png",
        "figures/p2.png",
        "figures/ex.png",
        "figures/poster.png",
        sha,
    ]
    new_sha = "sha256:" + "b" * 64
    rewritten = clipboard.rewrite_slide_refs(slide, {
        "figures/hero.png": "figures/hero-2.png",
        "figures/bg.png": "figures/bg-2.png",
        "figures/main.png": "figures/main-2.png",
        "figures/p1.png": "figures/p1-2.png",
        "figures/p2.png": "figures/p2-2.png",
        "figures/ex.png": "figures/ex-2.png",
        "figures/poster.png": "figures/poster-2.png",
        sha: new_sha,
    })
    assert rewritten["hero"] == "figures/hero-2.png"
    assert rewritten["background"]["image"] == "figures/bg-2.png"
    assert rewritten["figure"] == "figures/main-2.png"
    assert rewritten["figures"][0]["src"] == "figures/p1-2.png"
    assert rewritten["figures"][1] == "figures/p2-2.png"
    assert rewritten["extras"][0]["src"] == "figures/ex-2.png"
    assert rewritten["extras"][1]["poster"] == "figures/poster-2.png"
    assert new_sha in rewritten["extras"][1]["html"]


def test_cross_deck_folder_to_folder_slides_assets_extends_and_undo(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    png_a = _png_bytes("crimson", (200, 150))
    png_b_existing = _png_bytes("navy", (200, 150))

    deck_a = _make_folder_deck(
        tmp_path / "deck_a",
        """liv: 1
meta: {title: Deck A}
agenda:
  - {id: part1, text: Part 1}
slides:
  - id: base
    template: figure
    title: Base Title
    figure:
      id: fig-a
      src: figures/chart.png
    notes: Speaker note from A
  - id: derived
    extends: base
    title: Derived Title
    focus: part1
    extras:
      - id: callout
        type: text
        text: Cross-deck callout
        box: [60, 420, 260, 44]
""",
        files={"figures/chart.png": png_a},
    )
    deck_b = _make_folder_deck(
        tmp_path / "deck_b",
        """liv: 1
meta: {title: Deck B}
slides:
  - id: intro
    template: title
    title: Deck B Intro
  - id: end
    template: text
    title: End
""",
        # Pre-existing different file with the same name figures/chart.png -> should not clobber!
        files={"figures/chart.png": png_b_existing},
    )

    with server.Background(deck_a) as bg_a, server.Background(deck_b) as bg_b:
        st, cp = _http(bg_a.base, "/api/clipboard/copy", {
            "id": "clip-folder-to-folder-1",
            "kind": "slides",
            "slide_ids": ["derived"],
        })
        assert st == 200 and cp["ok"] and cp["assets"] == 1

        st, ps = _http(bg_b.base, "/api/clipboard/paste", {
            "clip_id": "clip-folder-to-folder-1",
            "after": "intro",
        })
        assert st == 200 and ps["ok"] and ps["kind"] == "slides"
        assert ps["slide_ids"] == ["derived"]

        loaded_b = Deck.load(deck_b)
        assert loaded_b.check() == []
        ids = [s["id"] for s in loaded_b.resolved()["slides"]]
        assert ids == ["intro", "derived", "end"]
        raw_derived = next(s for s in loaded_b.plain()["slides"] if s["id"] == "derived")
        assert "extends" not in raw_derived
        assert "focus" not in raw_derived
        assert raw_derived["title"] == "Derived Title"
        assert raw_derived["notes"] == "Speaker note from A"
        # Existing figures/chart.png preserved; copied figure written to figures/chart-2.png
        assert (deck_b / "figures/chart.png").read_bytes() == png_b_existing
        assert raw_derived["figure"]["src"] == "figures/chart-2.png"
        assert (deck_b / "figures/chart-2.png").read_bytes() == png_a

        # Second paste reuses figures/chart-2.png (deduplicated) and gets id derived-copy
        st, ps2 = _http(bg_b.base, "/api/clipboard/paste", {
            "clip_id": "clip-folder-to-folder-1",
            "after": "derived",
        })
        assert st == 200 and ps2["slide_ids"] == ["derived-copy"]
        assert not (deck_b / "figures/chart-3.png").exists()

        # Single undo removes derived-copy, another removes derived
        st, u1 = _http(bg_b.base, "/api/undo", {})
        assert st == 200 and u1["ok"]
        assert [s["id"] for s in Deck.load(deck_b).resolved()["slides"]] == ["intro", "derived", "end"]
        st, u2 = _http(bg_b.base, "/api/undo", {})
        assert st == 200 and u2["ok"]
        assert [s["id"] for s in Deck.load(deck_b).resolved()["slides"]] == ["intro", "end"]


def test_cross_deck_html_and_folder_interchange_with_undo(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    png = _png_bytes("forestgreen", (300, 200))
    sha_key = f"sha256:{hashlib.sha256(png).hexdigest()}"
    uri = f"data:image/png;base64,{base64.b64encode(png).decode('ascii')}"

    html_a = _make_html_deck(
        tmp_path / "a.html",
        slides=[
            {"id": "a1", "template": "figure", "title": "From HTML A", "figure": {"id": "fa", "src": "figures/from_a.png"}},
        ],
        title="Deck A HTML",
        assets={sha_key: uri},
        asset_index={"figures/from_a.png": sha_key},
    )
    html_b = _make_html_deck(
        tmp_path / "b.html",
        slides=[{"id": "b1", "template": "title", "title": "Deck B HTML"}],
        title="Deck B HTML",
    )
    folder_c = _make_folder_deck(
        tmp_path / "deck_c",
        "liv: 1\nmeta: {title: Deck C}\nslides:\n  - {id: c1, template: title, title: Deck C}\n",
    )

    with server.Background(html_a) as bg_a, server.Background(html_b) as bg_b, server.Background(folder_c) as bg_c:
        st, cp = _http(bg_a.base, "/api/clipboard/copy", {
            "id": "clip-html-source-1",
            "kind": "slides",
            "slide_ids": ["a1"],
        })
        assert st == 200 and cp["ok"] and cp["assets"] == 1

        # HTML A -> HTML B
        st, ps_b = _http(bg_b.base, "/api/clipboard/paste", {"clip_id": "clip-html-source-1", "after": "b1"})
        assert st == 200 and ps_b["slide_ids"] == ["a1"] and ps_b["dirty"] is True
        assert sha_key in bg_b.session.deck.assets
        assert bg_b.session.deck.check() == []

        # Single undo in HTML B restores both doc and assets!
        st, ub = _http(bg_b.base, "/api/undo", {})
        assert st == 200 and ub["ok"]
        assert [s["id"] for s in bg_b.session.deck.resolved()["slides"]] == ["b1"]
        assert sha_key not in bg_b.session.deck.assets

        # Redo and save HTML B -> survives reload from disk!
        st, rb = _http(bg_b.base, "/api/redo", {})
        assert st == 200 and rb["ok"]
        st, sb = _http(bg_b.base, "/api/save", {})
        assert st == 200 and sb["ok"]
        reloaded_b = Deck.load(html_b)
        assert [s["id"] for s in reloaded_b.resolved()["slides"]] == ["b1", "a1"]
        assert reloaded_b.read_asset_bytes(sha_key) == png

        # HTML A -> Folder C
        st, ps_c = _http(bg_c.base, "/api/clipboard/paste", {"clip_id": "clip-html-source-1", "after": "c1"})
        assert st == 200 and ps_c["slide_ids"] == ["a1"]
        reloaded_c = Deck.load(folder_c)
        assert reloaded_c.check() == []
        assert [s["id"] for s in reloaded_c.resolved()["slides"]] == ["c1", "a1"]
        assert (folder_c / "figures/from_a.png").read_bytes() == png
