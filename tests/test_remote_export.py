"""Tests for M3-B: ptr (Phone To Remote) vendoring, remote_sync, remote_cfg, bundle wiring, and export_html."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from liv import bundle, export, htmldoc, remote_cfg, remote_sync, yamlio
from liv.model import Deck, DeckError

SIBLING_REMOTE = remote_sync.resolve_ptr_dir() or (Path.home() / "code" / "ptr")
VENDOR_DIR = Path(__file__).resolve().parents[1] / "src" / "liv" / "web" / "remote"

SYNTH_PRIMARY = "https://example-primary.invalid"
SYNTH_BACKUP = "https://example-backup.invalid"
SYNTH_KEY = "test-presenter-key-1234"


def _make_folder_deck(tmp_path: Path) -> Path:
    deck_dir = tmp_path / "deck"
    deck_dir.mkdir(parents=True, exist_ok=True)
    yamlio.dump(
        {
            "liv": 2,
            "meta": {"title": "Remote Export Test"},
            "slides": [
                {
                    "id": "s1",
                    "template": "text",
                    "title": "Hello Remote",
                    "body": "Slide body",
                    "notes": "Private speaker note",
                    "source": "/private/data.csv",
                    "recipe": {"min_font": 12},
                }
            ],
        },
        deck_dir / "deck.yaml",
    )
    return deck_dir


@pytest.fixture(autouse=True)
def _isolate_remote_env(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("LIV_DISABLE_DOTENV_FALLBACK", "1")
    monkeypatch.setenv("LIV_REMOTE_CONFIG", str(tmp_path / "no-such-remote.json"))
    for var in ("PRIMARY_RELAY", "BACKUP_RELAY", "PRESENTER_KEY", "XDG_CONFIG_HOME", "PTR_CONFIG", "PTR_ENV_FILE"):
        monkeypatch.delenv(var, raising=False)


# -------------------------------------------------------------------------------------- remote_sync ---
def test_vendored_remote_assets_exist_and_match_sibling():
    assert (VENDOR_DIR / "remote.js").is_file()
    assert (VENDOR_DIR / "LICENSE").is_file()
    version_text = (VENDOR_DIR / "VERSION").read_text(encoding="utf-8")
    assert "remote_js_sha256:" in version_text
    assert "commit:" in version_text

    if SIBLING_REMOTE.is_dir() and (SIBLING_REMOTE / "remote.js").is_file():
        res = remote_sync.check_sync(SIBLING_REMOTE)
        assert res["status"] == "ok"
        assert res["in_sync"] is True
        assert res["license_in_sync"] is True
        assert res["vendor_sha256"] == res["source_sha256"]
        assert res["vendor_sha256"] in version_text


def test_remote_sync_missing_and_roundtrip(tmp_path: Path):
    missing_none = remote_sync.check_sync(None)
    assert missing_none["status"] == "missing"
    assert missing_none["in_sync"] is None

    missing_dir = remote_sync.check_sync(tmp_path / "does-not-exist")
    assert missing_dir["status"] == "missing"
    assert missing_dir["in_sync"] is None

    src_dir = tmp_path / "src_remote"
    dst_dir = tmp_path / "dst_remote"
    src_dir.mkdir()
    (src_dir / "remote.js").write_text("// remote v2\nwindow.SlideRemote = {};\n", encoding="utf-8")
    (src_dir / "LICENSE").write_text("MIT License\n", encoding="utf-8")

    assert remote_sync.check_sync(src_dir, dst_dir)["status"] == "unvendored"
    synced = remote_sync.sync_from(src_dir, dst_dir)
    assert synced["status"] == "ok"
    assert synced["in_sync"] is True
    assert (dst_dir / "VERSION").is_file()

    (src_dir / "remote.js").write_text("// remote v3\nwindow.SlideRemote = {v:3};\n", encoding="utf-8")
    drift = remote_sync.check_sync(src_dir, dst_dir)
    assert drift["status"] == "out_of_sync"
    assert drift["in_sync"] is False


# -------------------------------------------------------------------------------------- derive_key_credentials ---
@pytest.mark.parametrize(
    "key,expected_room,expected_token",
    [
        (
            "test-presenter-key-1234",
            "pk_e530ea24bae0e9f54649b08d",
            "8b9405e50e4928508ffee2fc39f44ea0",
        ),
        (
            "  synthetic-key-alpha-99  ",
            "pk_23b604a6172b57c0a65c67f8",
            "a553c02e4de8740cce6bde1027188131",
        ),
    ],
)
def test_derive_key_credentials_matches_pwa_mjs(key: str, expected_room: str, expected_token: str):
    assert remote_cfg.derive_key_credentials("short") is None
    assert remote_cfg.derive_key_credentials("   1234567   ") is None

    creds = remote_cfg.derive_key_credentials(key)
    assert creds == {
        "room": expected_room,
        "token": expected_token,
        "persistent": True,
    }

    pwa_mjs = SIBLING_REMOTE / "pwa.mjs"
    if pwa_mjs.is_file() and shutil.which("node"):
        script = (
            f"import {{ deriveKeyCredentials }} from {json.dumps(pwa_mjs.as_uri())};"
            f"const c = deriveKeyCredentials({json.dumps(key)});"
            "console.log(JSON.stringify({room: c.room, token: c.token, persistent: c.persistent}));"
        )
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(proc.stdout) == creds


# -------------------------------------------------------------------------------------- config precedence ---
def test_remote_cfg_precedence(monkeypatch, tmp_path: Path):
    dotenv_file = tmp_path / "synthetic.env"
    dotenv_file.write_text(
        "# comment\n"
        'PRIMARY_RELAY="https://dotenv-primary.invalid/"\n'
        "BACKUP_RELAY='https://dotenv-backup.invalid'\n"
        "PRESENTER_KEY=dotenv-synthetic-key-1234\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("LIV_DISABLE_DOTENV_FALLBACK", raising=False)

    # Level 4: dotenv fallback
    c4 = remote_cfg.load_config(dotenv_path=dotenv_file)
    assert c4 == {
        "primary_relay": "https://dotenv-primary.invalid",
        "backup_relay": "https://dotenv-backup.invalid",
        "presenter_key": "dotenv-synthetic-key-1234",
    }

    # Level 3: remote.json (via XDG_CONFIG_HOME and LIV_REMOTE_CONFIG) beats dotenv
    xdg = tmp_path / "xdg"
    xdg_cfg = xdg / "liv" / "remote.json"
    xdg_cfg.parent.mkdir(parents=True)
    xdg_cfg.write_text(
        json.dumps(
            {
                "primary_relay": "https://xdg-primary.invalid/",
                "presenter_key": "xdg-synthetic-key-5678",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.delenv("LIV_REMOTE_CONFIG", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    c3_xdg = remote_cfg.load_config(dotenv_path=dotenv_file)
    assert c3_xdg["primary_relay"] == "https://xdg-primary.invalid"
    assert c3_xdg["backup_relay"] == "https://dotenv-backup.invalid"
    assert c3_xdg["presenter_key"] == "xdg-synthetic-key-5678"

    custom_cfg = tmp_path / "custom-remote.json"
    custom_cfg.write_text(json.dumps({"backup_relay": "https://json-backup.invalid"}), encoding="utf-8")
    monkeypatch.setenv("LIV_REMOTE_CONFIG", str(custom_cfg))
    c3_custom = remote_cfg.load_config(dotenv_path=dotenv_file)
    assert c3_custom["primary_relay"] == "https://dotenv-primary.invalid"
    assert c3_custom["backup_relay"] == "https://json-backup.invalid"

    # Level 2: env vars beat remote.json
    monkeypatch.setenv("PRIMARY_RELAY", "https://env-primary.invalid/")
    monkeypatch.setenv("PRESENTER_KEY", "env-synthetic-key-9999")
    c2 = remote_cfg.load_config(dotenv_path=dotenv_file)
    assert c2["primary_relay"] == "https://env-primary.invalid"
    assert c2["backup_relay"] == "https://json-backup.invalid"
    assert c2["presenter_key"] == "env-synthetic-key-9999"

    # Level 1: explicit overrides beat env vars
    c1 = remote_cfg.load_config(
        primary="https://override-primary.invalid/",
        backup="https://override-backup.invalid/",
        key="override-synthetic-key",
        dotenv_path=dotenv_file,
    )
    assert c1 == {
        "primary_relay": "https://override-primary.invalid",
        "backup_relay": "https://override-backup.invalid",
        "presenter_key": "override-synthetic-key",
    }

    # LIV_DISABLE_DOTENV_FALLBACK=1 suppresses dotenv
    monkeypatch.setenv("LIV_DISABLE_DOTENV_FALLBACK", "1")
    monkeypatch.delenv("PRIMARY_RELAY", raising=False)
    monkeypatch.delenv("PRESENTER_KEY", raising=False)
    monkeypatch.setenv("LIV_REMOTE_CONFIG", str(tmp_path / "missing.json"))
    assert remote_cfg.load_config(dotenv_path=dotenv_file) == {
        "primary_relay": "",
        "backup_relay": "",
        "presenter_key": "",
    }


def test_remote_cfg_reads_ptr_config_fallback(monkeypatch, tmp_path: Path):
    xdg = tmp_path / "xdg"
    ptr_cfg = xdg / "ptr" / "config.json"
    ptr_cfg.parent.mkdir(parents=True)
    ptr_cfg.write_text(
        json.dumps(
            {
                "primary_relay": "https://ptr-primary.invalid/",
                "backup_relay": "https://ptr-backup.invalid/",
                "presenter_key": "srk_ptr_config_key_12345",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.delenv("LIV_REMOTE_CONFIG", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    cfg = remote_cfg.load_config(dotenv_path=None)
    assert cfg == {
        "primary_relay": "https://ptr-primary.invalid",
        "backup_relay": "https://ptr-backup.invalid",
        "presenter_key": "srk_ptr_config_key_12345",
    }

    # liv's remote.json overrides ptr's config.json on conflicting fields while inheriting others
    liv_cfg = xdg / "liv" / "remote.json"
    liv_cfg.parent.mkdir(parents=True)
    liv_cfg.write_text(json.dumps({"primary_relay": "https://liv-wins.invalid/"}), encoding="utf-8")
    merged = remote_cfg.load_config(dotenv_path=None)
    assert merged == {
        "primary_relay": "https://liv-wins.invalid",
        "backup_relay": "https://ptr-backup.invalid",
        "presenter_key": "srk_ptr_config_key_12345",
    }


def test_presenter_and_public_defaults():
    p = remote_cfg.presenter_defaults(
        {
            "primary_relay": SYNTH_PRIMARY + "/",
            "backup_relay": "",
            "presenter_key": SYNTH_KEY,
        }
    )
    derived = remote_cfg.derive_key_credentials(SYNTH_KEY)
    assert p == {
        "relayBase": SYNTH_PRIMARY,
        "room": derived["room"],
        "token": derived["token"],
        "persistent": True,
    }
    assert "backupRelay" not in p
    assert "presenter_key" not in p
    assert SYNTH_KEY not in json.dumps(p)

    assert remote_cfg.public_defaults() == {"publicMode": True}


# -------------------------------------------------------------------------------------- export_html & leak check ---
def test_export_html_profiles_and_leak_detection(monkeypatch, tmp_path: Path):
    deck_dir = _make_folder_deck(tmp_path)
    monkeypatch.setenv("PRIMARY_RELAY", SYNTH_PRIMARY)
    monkeypatch.setenv("BACKUP_RELAY", SYNTH_BACKUP)
    monkeypatch.setenv("PRESENTER_KEY", SYNTH_KEY)

    derived = remote_cfg.derive_key_credentials(SYNTH_KEY)
    assert derived is not None

    # 1. Presenter HTML: embeds derived room/token and relay URLs, NEVER raw PRESENTER_KEY
    pres_out = tmp_path / "presenter.html"
    pres_res = export.export_html(deck_dir, pres_out)
    assert pres_res == {
        "ok": True,
        "file": str(pres_out.resolve()),
        "bytes": pres_out.stat().st_size,
        "leaks_checked": False,
    }
    pres_html = pres_out.read_text(encoding="utf-8")
    assert SYNTH_KEY not in pres_html
    assert 'id="liv-remote-js"' in pres_html
    assert "SlideRemote" in pres_html
    assert htmldoc.parse_remote_defaults(pres_html) == {
        "relayBase": SYNTH_PRIMARY,
        "backupRelay": SYNTH_BACKUP,
        "room": derived["room"],
        "token": derived["token"],
        "persistent": True,
    }

    # 2. Public HTML (+ strip_notes): strips all relays/tokens/notes and passes assert_no_public_leaks
    pub_out = tmp_path / "public.html"
    pub_res = export.export_html(pres_out, pub_out, public=True, strip_notes=True)
    assert pub_res == {
        "ok": True,
        "file": str(pub_out.resolve()),
        "bytes": pub_out.stat().st_size,
        "leaks_checked": True,
    }
    pub_html = pub_out.read_text(encoding="utf-8")
    assert 'id="liv-remote-js"' in pub_html
    assert htmldoc.parse_remote_defaults(pub_html) == {"publicMode": True}
    assert SYNTH_PRIMARY not in pub_html
    assert SYNTH_BACKUP not in pub_html
    assert SYNTH_KEY not in pub_html
    assert derived["room"] not in pub_html
    assert derived["token"] not in pub_html
    doc_pub, _ = htmldoc.parse_html(pub_html)
    assert "notes" not in doc_pub["slides"][0]
    assert "source" not in doc_pub["slides"][0]
    assert "recipe" not in doc_pub["slides"][0]
    remote_cfg.assert_no_public_leaks(pub_html)

    # 3. --no-remote omits #liv-remote-js completely and hides #btn-remote
    norem_out = tmp_path / "no-remote.html"
    norem_res = export.export_html(deck_dir, norem_out, no_remote=True)
    assert norem_res["ok"] is True
    norem_html = norem_out.read_text(encoding="utf-8")
    assert 'id="liv-remote-js"' not in norem_html
    assert 'id="btn-remote"' in norem_html
    assert 'id="btn-remote" title="Phone remote (R)" hidden' in norem_html


def test_assert_no_public_leaks_catches_synthetic_leaks():
    derived = remote_cfg.derive_key_credentials(SYNTH_KEY)
    assert derived is not None
    cfg = {"primary_relay": SYNTH_PRIMARY, "backup_relay": SYNTH_BACKUP, "presenter_key": SYNTH_KEY}

    # Placeholder workers.dev and tailnet hosts from remote.js UI placeholders are allowed
    safe_html = (
        '<script id="liv-remote-js">window.SLIDE_REMOTE_DEFAULTS={"publicMode":true};'
        '/* https://slides-remote.you.workers.dev https://machine.tailnet.ts.net:10000 */</script>'
    )
    remote_cfg.assert_no_public_leaks(safe_html, cfg)

    bad_cases = [
        ('<script id="liv-remote-js">window.SLIDE_REMOTE_DEFAULTS={"relayBase":"https://x.invalid"};</script>', {}),
        ('<script id="liv-remote-js">window.SLIDE_REMOTE_DEFAULTS={"backupRelay":"https://x.invalid"};</script>', {}),
        ('<script id="liv-remote-js">window.SLIDE_REMOTE_DEFAULTS={"claimRelay":"https://x.invalid"};</script>', {}),
        ("<html>https://custom-relay.workers.dev/ws</html>", {}),
        ("<html>https://mybox.tail1234.ts.net/app</html>", {}),
        (f"<html>{SYNTH_KEY}</html>", cfg),
        (f"<html>{derived['room']}</html>", cfg),
        (f"<html>{derived['token']}</html>", cfg),
        (f"<html>{SYNTH_PRIMARY}</html>", cfg),
        (f"<html>{SYNTH_BACKUP}</html>", cfg),
    ]
    for bad_html, bad_cfg in bad_cases:
        with pytest.raises(DeckError):
            remote_cfg.assert_no_public_leaks(bad_html, bad_cfg)


def test_export_html_refuses_when_slide_contains_secret_in_public_mode(monkeypatch, tmp_path: Path):
    deck_dir = tmp_path / "leaky_deck"
    deck_dir.mkdir()
    yamlio.dump(
        {
            "liv": 2,
            "slides": [{"id": "s1", "template": "text", "title": "Leak", "body": f"Join {SYNTH_PRIMARY}"}],
        },
        deck_dir / "deck.yaml",
    )
    monkeypatch.setenv("PRIMARY_RELAY", SYNTH_PRIMARY)
    with pytest.raises(DeckError):
        export.export_html(deck_dir, tmp_path / "out.html", public=True)
    assert not (tmp_path / "out.html").exists()


def test_export_pdf_supports_html_path_and_folder(monkeypatch, tmp_path: Path):
    deck_dir = _make_folder_deck(tmp_path)
    html_deck = tmp_path / "talk.html"
    export.export_html(deck_dir, html_deck, no_remote=True)

    seen_urls: list[str] = []

    def fake_print_pdf(url: str, out: Path, timeout: float = 120.0, browser: str | None = None) -> float:
        seen_urls.append(url)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"%PDF-1.4\n/CreationDate (D:20261207000000Z)\n%%EOF\n")
        return 0.05

    monkeypatch.setattr(export.chrome, "print_pdf", fake_print_pdf)
    pdf_out = tmp_path / "talk.pdf"
    res = export.export_pdf(html_deck, pdf_out)
    assert res["pdf"] == str(pdf_out)
    assert pdf_out.is_file()
    assert len(seen_urls) == 1
    assert seen_urls[0].startswith("http://127.0.0.1:")
    assert "/print?" in seen_urls[0]
    assert export.FIXED_DATE in pdf_out.read_bytes()


def test_compact_rekeys_resolved_background_widgets_and_html_comment_escaping(tmp_path: Path):
    import base64
    import hashlib
    import io
    import re
    from PIL import Image, ImageDraw
    from liv.model import _to_ruamel
    from liv import theme as theme_mod

    def make_png(color_offset: int) -> bytes:
        im = Image.new("RGB", (400, 300), (240, 240, 240))
        d = ImageDraw.Draw(im)
        for i in range(0, 400, 20):
            d.rectangle([i, 0, i + 10, 300], fill=((i + color_offset) % 255, 80, 170))
        buf = io.BytesIO()
        im.save(buf, format="PNG", compress_level=0)
        return buf.getvalue()

    bg_png = make_png(10)
    poster_png = make_png(50)
    inline_png = make_png(90)
    bg_key = "sha256:" + hashlib.sha256(bg_png).hexdigest()
    poster_key = "sha256:" + hashlib.sha256(poster_png).hexdigest()
    inline_key = "sha256:" + hashlib.sha256(inline_png).hexdigest()
    font_bytes = b"wOF2" + b"\x00" * 64
    font_key = "sha256:" + hashlib.sha256(font_bytes).hexdigest()

    assets = {
        bg_key: "data:image/png;base64," + base64.b64encode(bg_png).decode("ascii"),
        poster_key: "data:image/png;base64," + base64.b64encode(poster_png).decode("ascii"),
        inline_key: "data:image/png;base64," + base64.b64encode(inline_png).decode("ascii"),
        font_key: "data:font/woff2;base64," + base64.b64encode(font_bytes).decode("ascii"),
    }
    doc_dict = {
        "liv": 2,
        "meta": {"title": "Compact <!-- Escape Test"},
        "theme": {
            "font_faces": [{"family": "InMemCustom", "src": "fonts/custom.woff2", "weight": 400, "style": "normal"}],
        },
        "asset_index": {"fonts/custom.woff2": font_key},
        "slides": [
            {
                "id": "s1",
                "template": "free",
                "title": "<!-- comment </script>",
                "background": {"image": bg_key},
                "extras": [
                    {
                        "id": "c1",
                        "type": "text",
                        "text": "Custom font text",
                        "box": [40, 40, 300, 40],
                        "style": {"font": "InMemCustom"},
                        "source": "/secret/extra.py",
                        "recipe": {"secret": 1},
                    },
                    {
                        "id": "w1",
                        "type": "html",
                        "box": [40, 100, 400, 200],
                        "poster": poster_key,
                        "html": f'<img data-k="{inline_key}">',
                        "css": f'.w {{ background: url("{inline_key}"); }}',
                        "js": f'export function mount(root, ctx) {{ return ctx.asset("{inline_key}"); }}',
                    },
                ],
            }
        ],
    }
    html_path = tmp_path / "inmem.html"
    deck = Deck(
        dir=tmp_path,
        path=html_path,
        doc=_to_ruamel(doc_dict),
        theme=theme_mod.load_theme_dict(doc_dict["theme"], tmp_path, asset_index=doc_dict["asset_index"]),
        storage="html",
        assets=assets,
        asset_index=doc_dict["asset_index"],
    )

    out_html = bundle.bundle_html(deck, public=True, strip_notes=True, compact=True)
    # 1. HTML comment escape in JSON and script escaping
    doc_raw_m = re.search(r'<script id="liv-doc" type="application/json">(.*?)</script>', out_html, re.S)
    assert doc_raw_m is not None
    assert "<!--" not in doc_raw_m.group(1)
    assert r"\u003c!--" in doc_raw_m.group(1)
    assert "<!--" not in bundle._escape_script('console.log("<!-- </script>");')

    # 2. Custom font resolved from in-memory asset_index without fonts/ on disk
    fonts_m = re.search(r'<style id="liv-fonts">(.*?)</style>', out_html, re.S)
    assert fonts_m is not None
    assert 'font-family:"InMemCustom"' in fonts_m.group(1)
    assert "data:font/woff2;base64," in fonts_m.group(1)

    # 3. Extras source/recipe stripped
    doc_out, assets_out = htmldoc.parse_html(out_html)
    assert "source" not in doc_out["slides"][0]["extras"][0]
    assert "recipe" not in doc_out["slides"][0]["extras"][0]

    # 4. Compact rekeyed background.asset_id, widget poster/poster_asset_id, and html/css/js in #liv-resolved
    res_m = re.search(r'<script id="liv-resolved" type="application/json">(.*?)</script>', out_html, re.S)
    assert res_m is not None
    res_out = json.loads(res_m.group(1))
    s1_res = res_out["slides"][0]
    new_bg = s1_res["background"]["image"]
    assert new_bg != bg_key and new_bg in assets_out
    assert s1_res["background"]["asset_id"] == new_bg

    w_res = next(e for e in s1_res["elements"] if e["id"] == "w1")
    new_poster = w_res["poster"]
    assert new_poster != poster_key and new_poster in assets_out
    assert w_res["poster_asset_id"] == new_poster
    assert inline_key not in w_res["html"]
    assert inline_key not in w_res["css"]
    assert inline_key not in w_res["js"]
    assert any(k in w_res["html"] and k in w_res["css"] and k in w_res["js"] for k in assets_out)


def test_assert_no_public_leaks_catches_ws_and_wss():
    for bad in (
        "<html>ws://evil.workers.dev/ws</html>",
        "<html>wss://evil.workers.dev/ws</html>",
        "<html>ws://host.tail123.ts.net/ws</html>",
        "<html>wss://host.tail123.ts.net/ws</html>",
    ):
        with pytest.raises(DeckError):
            remote_cfg.assert_no_public_leaks(bad, {})


def test_standalone_html_assets_not_shadowed_by_sibling_files(tmp_path: Path):
    import base64
    import hashlib
    import io
    from PIL import Image

    def png_bytes(color: str) -> bytes:
        buf = io.BytesIO()
        Image.new("RGB", (60, 40), color).save(buf, format="PNG")
        return buf.getvalue()

    orig_png = png_bytes("navy")
    decoy_png = png_bytes("red")
    orig_key = "sha256:" + hashlib.sha256(orig_png).hexdigest()
    decoy_key = "sha256:" + hashlib.sha256(decoy_png).hexdigest()

    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    (downloads / "figures").mkdir()
    (downloads / "figures" / "plot.png").write_bytes(decoy_png)

    deck_dir = tmp_path / "src_deck"
    deck_dir.mkdir()
    (deck_dir / "figures").mkdir()
    (deck_dir / "figures" / "plot.png").write_bytes(orig_png)
    yamlio.dump(
        {
            "liv": 2,
            "slides": [{"id": "s1", "template": "figure", "title": "Pic", "figure": {"src": "figures/plot.png"}}],
        },
        deck_dir / "deck.yaml",
    )

    talk_html = downloads / "talk.html"
    export.export_html(deck_dir, talk_html, no_remote=True)

    loaded = Deck.load(talk_html)
    assert loaded.storage == "html"
    assert loaded.sidecar is None
    resaved = bundle.bundle_html(loaded, no_remote=True)
    doc_out, assets_out = htmldoc.parse_html(resaved)
    assert doc_out["asset_index"]["figures/plot.png"] == orig_key
    assert orig_key in assets_out
    assert decoy_key not in assets_out
    assert base64.b64decode(assets_out[orig_key].split(",", 1)[1]) == orig_png


def test_remote_json_supports_prederived_room_and_token(monkeypatch, tmp_path: Path):
    cfg_file = tmp_path / "remote.json"
    cfg_file.write_text(
        json.dumps(
            {
                "primary_relay": SYNTH_PRIMARY + "/",
                "room": "pk_0123456789abcdef01234567",
                "token": "0123456789abcdef0123456789abcdef",
                "persistent": True,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("LIV_REMOTE_CONFIG", str(cfg_file))

    assert remote_cfg.is_configured() is True
    assert remote_cfg.load_defaults() == {
        "relayBase": SYNTH_PRIMARY,
        "room": "pk_0123456789abcdef01234567",
        "token": "0123456789abcdef0123456789abcdef",
        "persistent": True,
    }
    # Leak check catches pre-derived room/token from remote.json
    with pytest.raises(DeckError, match="room"):
        remote_cfg.assert_no_public_leaks("<html>pk_0123456789abcdef01234567</html>")
    with pytest.raises(DeckError, match="token"):
        remote_cfg.assert_no_public_leaks("<html>0123456789abcdef0123456789abcdef</html>")

    # PRESENTER_KEY env override supersedes pre-derived room/token cleanly
    monkeypatch.setenv("PRESENTER_KEY", SYNTH_KEY)
    derived = remote_cfg.derive_key_credentials(SYNTH_KEY)
    assert derived is not None
    assert remote_cfg.load_defaults() == {
        "relayBase": SYNTH_PRIMARY,
        "room": derived["room"],
        "token": derived["token"],
        "persistent": True,
    }


def test_parse_remote_defaults_and_import_fallback(monkeypatch, tmp_path: Path):
    from liv import importer

    foreign_defaults = {
        "relayBase": SYNTH_PRIMARY,
        "room": "pk_abcdef0123456789abcdef01",
        "token": "fedcba9876543210fedcba9876543210",
        "persistent": True,
    }
    foreign_html = (
        "<!doctype html><html><head><title>Foreign</title></head><body>"
        '<script type="application/json">{"note":"window.SLIDE_REMOTE_DEFAULTS={\\"room\\":\\"ignore\\"}"}</script>'
        f"<script>\nwindow.SLIDE_REMOTE_DEFAULTS={json.dumps(foreign_defaults)};\n/* remote.js */\n</script>"
        "</body></html>"
    )
    assert htmldoc.parse_remote_defaults(foreign_html) == foreign_defaults

    src = tmp_path / "foreign.standalone.html"
    src.write_text(foreign_html, encoding="utf-8")
    pub_src = tmp_path / "public.standalone.html"
    pub_src.write_text(
        '<!doctype html><html><body><script>window.SLIDE_REMOTE_DEFAULTS={"publicMode":true};</script></body></html>',
        encoding="utf-8",
    )

    deck_dir = _make_folder_deck(tmp_path)
    deck = Deck.load(deck_dir)

    # Without local remote.json, import preserves foreign non-public defaults and ignores publicMode
    assert importer._resolve_import_remote(deck, src) == foreign_defaults
    assert importer._resolve_import_remote(deck, pub_src) is None

    # With local remote config, local config takes precedence over foreign defaults
    monkeypatch.setenv("PRIMARY_RELAY", SYNTH_BACKUP)
    assert importer._resolve_import_remote(deck, src) == {"relayBase": SYNTH_BACKUP}


def test_server_present_injects_remote_defaults_and_info_fallback(monkeypatch, tmp_path: Path):
    import urllib.request
    from liv import server

    embedded = {
        "relayBase": SYNTH_PRIMARY,
        "room": "pk_111122223333444455556666",
        "token": "aaaabbbbccccddddeeeeffff00001111",
        "persistent": True,
    }
    deck_dir = _make_folder_deck(tmp_path)
    talk_html = tmp_path / "embedded.html"
    export.export_html(deck_dir, talk_html, remote_profile=embedded)

    # Local remote.json is isolated/absent by autouse fixture: server falls back to embedded defaults
    with server.Background(talk_html, port=0) as bg:
        assert bg.session.payload()["remote_configured"] is True
        info = json.loads(urllib.request.urlopen(bg.base + "/api/remote-info").read().decode("utf-8"))
        assert info == {
            "configured": True,
            "room": embedded["room"],
            "has_backup": False,
            "persistent": True,
        }
        assert embedded["token"] not in json.dumps(info)

        present_html = urllib.request.urlopen(bg.base + "/present").read().decode("utf-8")
        assert htmldoc.parse_remote_defaults(present_html) == embedded

