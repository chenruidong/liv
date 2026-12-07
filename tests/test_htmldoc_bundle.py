"""Tests for M1-A: WOFF2 font inventory, httpbase MIME, htmldoc codec, and standalone bundle."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import mimetypes
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from livedeck import bundle, htmldoc, httpbase, yamlio
from livedeck.model import Deck, DeckChanged, DeckError

FONTS_DIR = Path(__file__).resolve().parents[1] / "src" / "livedeck" / "web" / "fonts"


class _TagCollector(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.html_attrs: dict[str, str | None] = {}
        self.ids: set[str] = set()
        self.scripts: dict[str, str] = {}
        self.styles: dict[str, str] = {}
        self._cap_kind: str | None = None
        self._cap_id: str | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        amap = dict(attrs)
        if tag.lower() == "html":
            self.html_attrs = amap
        if amap.get("id"):
            self.ids.add(amap["id"])
        if tag.lower() in ("script", "style") and amap.get("id"):
            self._cap_kind = tag.lower()
            self._cap_id = amap["id"]
            self._buf = []

    def handle_data(self, data):
        if self._cap_kind is not None:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag.lower() == self._cap_kind and self._cap_id is not None:
            text = "".join(self._buf)
            if self._cap_kind == "script":
                self.scripts[self._cap_id] = text
            else:
                self.styles[self._cap_id] = text
            self._cap_kind = None
            self._cap_id = None
            self._buf = []


def _make_deck(tmp_path: Path, deck_dict: dict, files: dict[str, bytes] | None = None) -> Deck:
    deck_dir = tmp_path / "deck"
    deck_dir.mkdir(parents=True, exist_ok=True)
    for rel, data in (files or {}).items():
        p = deck_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    yamlio.dump(deck_dict, deck_dir / "deck.yaml")
    return Deck.load(deck_dir)


def _compressible_png(width: int = 800, height: int = 600, dpi: int = 300) -> bytes:
    im = Image.new("RGB", (width, height), (245, 245, 245))
    draw = ImageDraw.Draw(im)
    for i in range(0, width, 40):
        draw.rectangle([i, 0, i + 20, height], fill=(40 + (i % 150), 90, 160))
    for j in range(0, height, 60):
        draw.line([(0, j), (width, j)], fill=(20, 20, 20), width=2)
    buf = io.BytesIO()
    im.save(buf, format="PNG", dpi=(dpi, dpi), compress_level=0)
    return buf.getvalue()


def _tiny_svg() -> bytes:
    return b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50"><rect width="100" height="50" fill="#123456"/></svg>'


# -------------------------------------------------------------------------------------- fonts & httpbase ---
def test_woff2_inventory_and_notice():
    ttfs = sorted(FONTS_DIR.glob("*.ttf"))
    woff2s = sorted(FONTS_DIR.glob("*.woff2"))
    assert len(ttfs) == 19
    assert len(woff2s) == 19
    for ttf in ttfs:
        w2 = ttf.with_suffix(".woff2")
        assert w2.is_file(), f"missing {w2.name}"
        raw = w2.read_bytes()
        assert raw[:4] == b"wOF2"
        assert 10_000 < len(raw) < ttf.stat().st_size

    notice = (FONTS_DIR / "NOTICE.md").read_text(encoding="utf-8")
    assert "SIL Open Font License 1.1" in notice
    for fam in ("Liberation Serif", "Liberation Sans", "Liberation Mono", "Carlito", "Inter", "Space Grotesk"):
        assert fam in notice
    assert ".woff2" in notice


def test_httpbase_registers_woff2_mime():
    _ = httpbase.App
    assert mimetypes.guess_type("Inter-Variable.woff2")[0] == "font/woff2"


# -------------------------------------------------------------------------------------- htmldoc codec ---
def test_htmldoc_load_verify_and_escaping(tmp_path: Path):
    deck = _make_deck(
        tmp_path,
        {
            "livedeck": 1,
            "meta": {"title": "Escaping </script> Test"},
            "slides": [
                {
                    "id": "s1",
                    "template": "text",
                    "title": "Code </script> & </STYLE>",
                    "body": "Line 1\u2028Line 2\u2029Line 3",
                    "notes": "Speaker </script> note",
                }
            ],
        },
    )
    html_text = bundle.bundle_html(deck)
    assert htmldoc.is_livedeck_html(html_text) is True

    out = tmp_path / "talk.html"
    htmldoc.save_html(deck, out)
    assert out.is_file()
    assert not (tmp_path / ".livedeck").exists()
    assert htmldoc.is_livedeck_html(out) is True
    assert htmldoc.is_livedeck_html(str(out)) is True

    loaded_doc, loaded_assets, raw = htmldoc.load_html(out)
    assert loaded_doc["livedeck"] == 2
    assert loaded_doc["slides"][0]["title"] == "Code </script> & </STYLE>"
    assert loaded_doc["slides"][0]["body"] == "Line 1\u2028Line 2\u2029Line 3"
    assert loaded_assets == {}
    assert "\u2028" not in raw and "\u2029" not in raw

    htmldoc.verify_roundtrip(raw, loaded_doc, set())

    # Tampering breaks verify_roundtrip
    with pytest.raises(DeckError):
        htmldoc.verify_roundtrip(raw, {**loaded_doc, "meta": {"title": "Changed"}}, set())
    with pytest.raises(DeckError):
        htmldoc.verify_roundtrip(raw, loaded_doc, {"sha256:" + "0" * 64})


def test_htmldoc_errors_on_invalid_inputs(tmp_path: Path):
    assert htmldoc.is_livedeck_html("<html><body>hello</body></html>") is False
    assert htmldoc.is_livedeck_html(tmp_path / "missing.html") is False

    bad1 = tmp_path / "no-doc.html"
    bad1.write_text("<html><body>plain</body></html>", encoding="utf-8")
    with pytest.raises(DeckError):
        htmldoc.load_html(bad1)

    bad2 = tmp_path / "bad-json.html"
    bad2.write_text('<html><script id="livedeck-doc" type="application/json">{broken</script></html>', encoding="utf-8")
    with pytest.raises(DeckError):
        htmldoc.load_html(bad2)

    bad3 = tmp_path / "array-doc.html"
    bad3.write_text('<html><script id="livedeck-doc" type="application/json">[1,2,3]</script></html>', encoding="utf-8")
    with pytest.raises(DeckError):
        htmldoc.load_html(bad3)


# -------------------------------------------------------------------------------------- selective fonts ---
def test_selective_woff2_embedding_excludes_unused_families(tmp_path: Path):
    # Only body text (Liberation Sans normal 400); empty title should NOT pull in Liberation Serif.
    deck = _make_deck(
        tmp_path,
        {
            "livedeck": 2,
            "slides": [{"id": "s1", "template": "text", "title": "", "body": "Only sans body text"}],
        },
    )
    resolved = deck.resolved()
    faces = bundle.used_font_faces(resolved)
    assert [(f["family"], f["file"]) for f in faces] == [("Liberation Sans", "LiberationSans-Regular.woff2")]

    html_text = bundle.bundle_html(deck)
    col = _TagCollector()
    col.feed(html_text)
    fonts_css = col.styles["livedeck-fonts"]
    assert 'font-family:"Liberation Sans"' in fonts_css
    assert "font-weight:400" in fonts_css
    assert "font-weight:700" not in fonts_css
    for unused in ("Liberation Serif", "Liberation Mono", "Carlito", "Inter", "Space Grotesk"):
        assert unused not in fonts_css

    # system_fonts=True embeds zero WOFF2 rules
    sys_html = bundle.bundle_html(deck, system_fonts=True)
    col2 = _TagCollector()
    col2.feed(sys_html)
    assert col2.styles["livedeck-fonts"].strip() == ""


def test_selective_fonts_lines_variable_and_widget(tmp_path: Path):
    resolved = {
        "theme": {
            "fonts": {"serif": "Liberation Serif", "sans": "Inter", "mono": "Liberation Mono"},
            "font_faces": [{"family": "CustomFace", "src": "fonts/Custom.ttf", "weight": 400, "style": "normal"}],
        },
        "slides": [
            {
                "id": "s1",
                "elements": [
                    {
                        "id": "body",
                        "kind": "text",
                        "text": "Normal and bold and code",
                        "style": {"font": "Inter", "weight": "normal", "italic": False},
                        "lines": [
                            {"text": "Normal"},
                            {"text": "Bold", "weight": "bold"},
                            {"text": "Code", "family": "mono"},
                        ],
                    },
                    {
                        "id": "w1",
                        "kind": "html",
                        "html": '<div class="h">Hi</div>',
                        "css": ".h { font-family: 'Space Grotesk', sans-serif; font-style: italic; }",
                    },
                    {
                        "id": "c1",
                        "kind": "text",
                        "text": "Custom",
                        "style": {"font": "CustomFace", "weight": 400, "italic": False},
                    },
                ],
            }
        ],
    }
    faces = bundle.used_font_faces(resolved)
    files = {f.get("file") or f.get("src") for f in faces}
    assert "Inter-Variable.woff2" in files
    assert "Inter-Italic-Variable.woff2" not in files
    assert "LiberationMono-Regular.woff2" in files
    assert "SpaceGrotesk-Variable.woff2" in files
    assert "fonts/Custom.ttf" in files
    assert "Carlito-Regular.woff2" not in files


# -------------------------------------------------------------------------------------- asset dedup & compact ---
def test_asset_deduplication_and_compact_webp(tmp_path: Path):
    png_bytes = _compressible_png()
    svg_bytes = _tiny_svg()
    deck = _make_deck(
        tmp_path,
        {
            "livedeck": 2,
            "slides": [
                {"id": "s1", "template": "figure", "title": "Fig 1", "figure": {"src": "figures/a.png"}},
                {"id": "s2", "template": "figure", "title": "Fig 2", "figure": {"src": "figures/b.png"}},
                {"id": "s3", "template": "figure", "title": "Fig 3", "figure": {"src": "figures/c.svg"}},
            ],
        },
        files={"figures/a.png": png_bytes, "figures/b.png": png_bytes, "figures/c.svg": svg_bytes},
    )

    # Default: bit-for-bit byte preservation + SHA-256 deduplication
    html_raw = bundle.bundle_html(deck)
    doc_raw, assets_raw = htmldoc.parse_html(html_raw)
    assert len(assets_raw) == 2  # a.png & b.png share one key; c.svg is second
    png_key = "sha256:" + hashlib.sha256(png_bytes).hexdigest()
    svg_key = "sha256:" + hashlib.sha256(svg_bytes).hexdigest()
    assert doc_raw["asset_index"]["figures/a.png"] == png_key
    assert doc_raw["asset_index"]["figures/b.png"] == png_key
    assert doc_raw["asset_index"]["figures/c.svg"] == svg_key
    decoded_png = base64.b64decode(assets_raw[png_key].split(",", 1)[1])
    assert decoded_png == png_bytes

    # Compact: WebP smaller than PNG, preserves DPI metadata, SVG untouched
    html_cmp = bundle.bundle_html(deck, compact=True)
    doc_cmp, assets_cmp = htmldoc.parse_html(html_cmp)
    webp_key = doc_cmp["asset_index"]["figures/a.png"]
    assert webp_key == doc_cmp["asset_index"]["figures/b.png"]
    assert webp_key != png_key
    assert assets_cmp[webp_key].startswith("data:image/webp;base64,")
    webp_bytes = base64.b64decode(assets_cmp[webp_key].split(",", 1)[1])
    assert len(webp_bytes) < len(png_bytes)
    assert doc_cmp["asset_meta"][webp_key]["natural"][:2] == [800, 600]
    assert doc_cmp["asset_meta"][webp_key]["natural"][2] == pytest.approx(300.0, abs=0.01)
    assert doc_cmp["slides"][0]["figure"]["natural"][:2] == [800, 600]
    assert doc_cmp["slides"][0]["figure"]["natural"][2] == pytest.approx(300.0, abs=0.01)
    assert doc_cmp["asset_index"]["figures/c.svg"] == svg_key


# -------------------------------------------------------------------------------------- upgrade, DOM, JS & leaks ---
def test_runtime_upgrade_and_external_conflict_check(tmp_path: Path):
    png_bytes = _compressible_png(120, 90, dpi=150)
    png_key = "sha256:" + hashlib.sha256(png_bytes).hexdigest()
    png_uri = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
    stale_key = "sha256:" + ("a" * 64)

    old_doc = {
        "livedeck": 1,
        "custom_top": {"keep": True},
        "meta": {"title": "V1 Talk"},
        "asset_index": {"figures/keep.png": png_key},
        "slides": [
            {
                "id": "s1",
                "template": "figure",
                "custom_slide": 42,
                "title": "Old",
                "figure": {"src": "figures/keep.png"},
            }
        ],
    }
    old_assets = {png_key: png_uri, stale_key: "data:font/woff2;base64,AAAA"}
    old_html = (
        '<!doctype html><html data-livedeck="1"><head></head><body>'
        f'<script id="livedeck-doc" type="application/json">{json.dumps(old_doc)}</script>'
        f'<script id="livedeck-assets" type="application/json">{json.dumps(old_assets)}</script>'
        '<script id="livedeck-runtime-js">/* old v1 runtime */</script>'
        "</body></html>"
    )
    html_path = tmp_path / "talk.html"
    html_path.write_text(old_html, encoding="utf-8")

    # Build a Deck-like object from loaded v1 doc (compatible before/after M1-B lands)
    deck_dir = tmp_path / "empty_dir"
    deck_dir.mkdir()
    doc_loaded, assets_loaded, _ = htmldoc.load_html(html_path)
    yamlio.dump(doc_loaded, deck_dir / "deck.yaml")
    deck = Deck.load(deck_dir)
    deck.path = html_path
    deck.assets = assets_loaded
    deck.disk_sha256 = hashlib.sha256(old_html.encode("utf-8")).hexdigest()

    saved = htmldoc.save_html(deck)
    col = _TagCollector()
    col.feed(saved)
    assert col.html_attrs.get("data-livedeck") == "2"
    assert "/* old v1 runtime */" not in saved

    new_doc, new_assets = htmldoc.parse_html(saved)
    assert new_doc["livedeck"] == 2
    assert new_doc["custom_top"] == {"keep": True}
    assert new_doc["slides"][0]["custom_slide"] == 42
    assert png_key in new_assets
    assert stale_key not in new_assets

    # External disk edit triggers DeckChanged
    html_path.write_text(saved + "<!-- external edit -->", encoding="utf-8")
    with pytest.raises(DeckChanged):
        htmldoc.save_html(deck)


def test_standalone_dom_widget_scoping_runtime_iife_and_public_export(tmp_path: Path):
    deck = _make_deck(
        tmp_path,
        {
            "livedeck": 2,
            "meta": {"title": "Standalone DOM"},
            "slides": [
                {
                    "id": "s1",
                    "template": "text",
                    "title": "Slide 1",
                    "body": "Body",
                    "notes": "Private speaker note",
                    "figure": {"src": "fig.svg", "source": "/secret/data.csv", "recipe": {"min_font": 12}},
                }
            ],
        },
        files={"fig.svg": _tiny_svg()},
    )
    # Inject a widget into resolved() output to verify #livedeck-widget-css scoping
    orig_resolved = deck.resolved()
    orig_resolved["slides"][0]["elements"].append(
        {
            "id": "w1",
            "kind": "html",
            "html": "<div>widget</div>",
            "css": ":root { color: red; } body { margin: 0; } .box { color: blue; } /* </style> */",
        }
    )
    deck.resolved = lambda: orig_resolved

    html_text = bundle.bundle_html(deck, public=True, strip_notes=True)
    col = _TagCollector()
    col.feed(html_text)

    required_ids = {
        "livedeck-fonts",
        "livedeck-stage-css",
        "livedeck-widget-css",
        "wrap",
        "frame",
        "stage",
        "presenter-panel",
        "controls",
        "btn-prev",
        "hud",
        "btn-next",
        "btn-laser",
        "btn-presenter",
        "btn-remote",
        "remote-dot",
        "btn-black",
        "btn-white",
        "btn-full",
        "laser",
        "black",
        "white",
        "goto-dialog",
        "slide-overview",
        "livedeck-doc",
        "livedeck-resolved",
        "livedeck-assets",
        "livedeck-remote-js",
        "livedeck-runtime-js",
    }
    assert required_ids.issubset(col.ids)
    assert "/web/fonts/" not in col.styles["livedeck-stage-css"]
    assert "</style" not in col.styles["livedeck-widget-css"].lower()
    assert '@scope ([data-slide="s1"] [data-el="w1"] > .widget-root)' in col.styles["livedeck-widget-css"]
    assert ":scope { color: red; }" in col.styles["livedeck-widget-css"]
    assert ":scope { margin: 0; }" in col.styles["livedeck-widget-css"]

    runtime_js = col.scripts["livedeck-runtime-js"]
    assert "window.__LIVEDECK_STANDALONE__ = true" in runtime_js
    assert not re.search(r"^[ \t]*(?:import|export)\s", runtime_js, re.MULTILINE)
    if shutil.which("node"):
        proc = subprocess.run(["node", "--check", "-"], input=runtime_js, text=True, capture_output=True, check=False)
        assert proc.returncode == 0, proc.stderr

    # strip_notes removed notes/source/recipe in both #livedeck-doc and #livedeck-resolved
    doc = json.loads(col.scripts["livedeck-doc"])
    res = json.loads(col.scripts["livedeck-resolved"])
    assert "notes" not in doc["slides"][0]
    assert "source" not in doc["slides"][0]["figure"]
    assert "recipe" not in doc["slides"][0]["figure"]
    assert res["slides"][0]["notes"] == ""
    assert res["slides"][0]["sources"] == []
    assert "dir" not in res

    # Public defaults & leak checks
    assert htmldoc.parse_remote_defaults(html_text) == {"publicMode": True}
    with pytest.raises(DeckError):
        bundle.assert_no_public_leaks('<script id="livedeck-remote-js">window.SLIDE_REMOTE_DEFAULTS={"relayBase":"https://x.workers.dev"};</script>')
    with pytest.raises(DeckError):
        bundle.assert_no_public_leaks("<html>https://my-mac.tail123.ts.net/</html>")
    with pytest.raises(DeckError):
        bundle.assert_no_public_leaks("<html>secret-presenter-key</html>", {"presenter_key": "secret-presenter-key"})

    # --no-remote omits #livedeck-remote-js completely
    no_remote_html = bundle.bundle_html(deck, no_remote=True)
    col_nr = _TagCollector()
    col_nr.feed(no_remote_html)
    assert "livedeck-remote-js" not in col_nr.scripts
