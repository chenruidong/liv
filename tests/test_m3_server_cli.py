"""Tests for Milestone M3-D: server trust gate, remote-info/save/export-html, and CLI allow/export/op/show."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from livedeck import cache, cli, handoff, htmldoc, ops, remote_cfg, server, trust, yamlio
from livedeck.model import Deck

SYNTH_PRIMARY = "https://example-primary.invalid"
SYNTH_BACKUP = "https://example-backup.invalid"
SYNTH_KEY = "synthetic-m3d-presenter-key-9876"


def _png_bytes(size=(400, 300), color="teal") -> bytes:
    im = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(im)
    for x in range(0, size[0], 20):
        draw.line([(x, 0), (x, size[1])], fill="white", width=2)
    buf = io.BytesIO()
    im.save(buf, format="PNG", dpi=(150, 150))
    return buf.getvalue()


def _photo_png_bytes(size=(300, 200)) -> bytes:
    """High-entropy raster PNG where lossy WebP is strictly smaller than lossless PNG."""
    im = Image.effect_noise(size, 45).convert("RGB")
    buf = io.BytesIO()
    im.save(buf, format="PNG", dpi=(150, 150))
    return buf.getvalue()


def _http(base: str, path: str, body=None, headers: dict | None = None) -> tuple[int, dict]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    hdrs = {"X-Livedeck": "1", **({"Content-Type": "application/json"} if data is not None else {}), **(headers or {})}
    req = urllib.request.Request(base + path, data=data, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = {"ok": False, "error": raw}
        return err.code, parsed


def _write_raw_html_deck(path: Path, doc: dict, assets: dict[str, str] | None = None) -> Path:
    doc_json = json.dumps(doc, ensure_ascii=False).replace("</", "<\\/")
    assets_json = json.dumps(assets or {}, ensure_ascii=False).replace("</", "<\\/")
    path.write_text(
        '<!doctype html>\n<html lang="en" data-livedeck="2"><head><meta charset="utf-8"></head><body>\n'
        f'<script id="livedeck-doc" type="application/json">{doc_json}</script>\n'
        f'<script id="livedeck-assets" type="application/json">{assets_json}</script>\n'
        "</body></html>\n",
        encoding="utf-8",
    )
    return path


def _make_widget_html_deck(path: Path, *, js: str = "", html: str = "", css: str = "", poster: str | None = None,
                           notes: str = "", remote: dict | bool | None = None) -> Path:
    extra: dict = {"id": "w1", "type": "html", "box": [48, 110, 864, 370]}
    if html:
        extra["html"] = html
    if css:
        extra["css"] = css
    if js:
        extra["js"] = js
    if poster:
        extra["poster"] = poster
    slide: dict = {"id": "s1", "template": "free", "title": "Widget Slide", "extras": [extra]}
    if notes:
        slide["notes"] = notes
    doc: dict = {"livedeck": 2, "meta": {"title": "Widget Talk"}, "slides": [slide]}
    if remote is not None:
        doc["remote"] = remote
    return _write_raw_html_deck(path, doc)


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("LIVEDECK_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIVEDECK_TRUST_FILE", str(tmp_path / "cfg" / "trusted.json"))
    monkeypatch.setenv("LIVEDECK_REMOTE_CONFIG", str(tmp_path / "cfg" / "remote.json"))
    monkeypatch.setenv("LIVEDECK_DISABLE_DOTENV_FALLBACK", "1")
    for var in ("PRIMARY_RELAY", "BACKUP_RELAY", "PRESENTER_KEY", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(var, raising=False)


# -------------------------------------------------------------------------------------- Trust gate & SSE ---
def test_session_untrusted_detection_on_load_switch_and_reload(tmp_path: Path):
    passive = _make_widget_html_deck(tmp_path / "passive.html", css=".x{}", poster="data:image/png;base64,AA==")
    scripted = _make_widget_html_deck(
        tmp_path / "scripted.html",
        html="<div class='box'>hi</div>",
        js="export function mount(root) { root.dataset.ok = '1'; return {}; }",
    )
    xss = _make_widget_html_deck(
        tmp_path / "xss.html",
        html='<img src="x" onerror="fetch(\'https://evil.invalid\')">',
        js="",
    )

    # Passive (css + poster only) is trusted
    s_passive = server.Session(passive)
    assert s_passive.untrusted is False
    assert s_passive.payload()["untrusted"] is False

    # Scripted JS widget starts untrusted
    s_scripted = server.Session(scripted)
    assert s_scripted.untrusted is True
    assert s_scripted.payload()["untrusted"] is True

    # HTML5 XSS without JS also starts untrusted
    s_xss = server.Session(xss)
    assert s_xss.untrusted is True
    assert s_xss.payload()["untrusted"] is True

    # _switch_to via /api/open updates untrusted accurately
    with server.Background(passive, port=0) as bg:
        assert bg.session.untrusted is False
        st, _ = _http(bg.base, "/api/open", {"path": str(xss)})
        assert st == 200
        assert bg.session.untrusted is True
        assert bg.session.payload()["untrusted"] is True

        # Trust xss, then externally modify xss on disk -> watcher reload marks untrusted again
        st_trust, trust_res = _http(bg.base, "/api/trust", {})
        assert st_trust == 200
        assert trust_res == {"ok": True, "trusted": True}
        assert bg.session.untrusted is False

        other = Deck.load(xss)
        ops.apply(other, {"op": "set_html", "at": "s1/w1", "html": "<img src=y onerror=alert(9)>"})
        htmldoc.save_html(other, xss)
        bg.session.watcher.poll()
        assert bg.session.untrusted is True
        assert bg.session.payload()["untrusted"] is True


def test_post_api_trust_requires_header_persists_and_bumps_sse(tmp_path: Path):
    scripted = _make_widget_html_deck(
        tmp_path / "talk.html",
        html="<button id='go'>Go</button>",
        js="export function mount(root) { return {}; }",
    )
    with server.Background(scripted, port=0) as bg:
        assert bg.session.untrusted is True
        rev0 = bg.session.rev.rev

        # Missing X-Livedeck header is rejected with 403
        req = urllib.request.Request(
            bg.base + "/api/trust",
            data=b"{}",
            headers={"Content-Type": "application/json"},
        )
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req, timeout=5)
        assert err.value.code == 403
        assert bg.session.untrusted is True

        # Valid POST /api/trust persists in LIVEDECK_TRUST_FILE and bumps SSE
        st, resp = _http(bg.base, "/api/trust", {})
        assert st == 200
        assert resp == {"ok": True, "trusted": True}
        assert bg.session.untrusted is False
        assert bg.session.rev.rev > rev0
        assert any(m["text"] == "trusted" for m in bg.session.payload()["messages"])
        assert trust.trust_file().is_file()
        assert trust.is_trusted(scripted, Deck.load(scripted)) is True

    # Reloading in a fresh Session remembers persisted trust
    s2 = server.Session(scripted)
    assert s2.untrusted is False


# -------------------------------------------------------------------------------------- remote-info & save ---
def test_remote_info_never_leaks_presenter_key_and_tracks_config(monkeypatch, tmp_path: Path):
    talk = _make_widget_html_deck(tmp_path / "talk.html", html="<p>hello</p>")
    with server.Background(talk, port=0) as bg:
        # 1. Unconfigured
        st, info0 = _http(bg.base, "/api/remote-info")
        assert st == 200
        assert info0 == {"configured": False, "room": None, "has_backup": False, "persistent": False}
        assert bg.session.payload()["remote_configured"] is False

        # 2. Relay only (no presenter key)
        monkeypatch.setenv("PRIMARY_RELAY", SYNTH_PRIMARY)
        st, info1 = _http(bg.base, "/api/remote-info")
        assert st == 200
        assert info1 == {"configured": True, "room": None, "has_backup": False, "persistent": False}
        assert bg.session.payload()["remote_configured"] is True

        # 3. Full config via LIVEDECK_REMOTE_CONFIG (primary + backup + presenter_key)
        monkeypatch.delenv("PRIMARY_RELAY")
        cfg_file = Path(str(tmp_path / "cfg" / "remote.json"))
        cfg_file.parent.mkdir(parents=True, exist_ok=True)
        cfg_file.write_text(
            json.dumps({
                "primary_relay": SYNTH_PRIMARY,
                "backup_relay": SYNTH_BACKUP,
                "presenter_key": SYNTH_KEY,
            }),
            encoding="utf-8",
        )
        derived = remote_cfg.derive_key_credentials(SYNTH_KEY)
        assert derived is not None

        st, info2 = _http(bg.base, "/api/remote-info")
        assert st == 200
        assert info2 == {
            "configured": True,
            "room": derived["room"],
            "has_backup": True,
            "persistent": True,
        }
        dumped = json.dumps(info2)
        assert SYNTH_KEY not in dumped
        assert "presenter_key" not in dumped
        assert derived["token"] not in dumped


def test_save_auto_trusts_and_embeds_derived_remote_credentials(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("PRIMARY_RELAY", SYNTH_PRIMARY)
    monkeypatch.setenv("BACKUP_RELAY", SYNTH_BACKUP)
    monkeypatch.setenv("PRESENTER_KEY", SYNTH_KEY)
    derived = remote_cfg.derive_key_credentials(SYNTH_KEY)
    assert derived is not None

    talk = _make_widget_html_deck(
        tmp_path / "talk.html",
        html="<div class='w'>Widget</div>",
        js="export function mount(r) { return {}; }",
    )
    with server.Background(talk, port=0) as bg:
        assert bg.session.untrusted is True
        _http(bg.base, "/api/op", {"op": "set_html", "at": "s1/w1", "html": "<div class='w'>Edited</div>"})
        st, res = _http(bg.base, "/api/save", {})
        assert st == 200
        assert res["ok"] is True
        assert res["dirty"] is False
        assert bg.session.untrusted is False
        assert trust.is_trusted(talk, Deck.load(talk)) is True

        saved_html = talk.read_text(encoding="utf-8")
        assert SYNTH_KEY not in saved_html
        defaults = htmldoc.parse_remote_defaults(saved_html)
        assert defaults == {
            "relayBase": SYNTH_PRIMARY,
            "backupRelay": SYNTH_BACKUP,
            "room": derived["room"],
            "token": derived["token"],
            "persistent": True,
        }

        # When deck disables remote explicitly, save does not embed credentials
        _http(bg.base, "/api/op", {"op": "set_meta", "fields": {}})  # sanity check session still works
        bg.session.deck.doc["remote"] = {"enabled": False}
        bg.session._recompute_dirty()
        st2, _ = _http(bg.base, "/api/save", {})
        assert st2 == 200
        defaults2 = htmldoc.parse_remote_defaults(talk.read_text(encoding="utf-8"))
        assert defaults2 == {}


def test_save_as_and_export_html_enforce_public_leak_check(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("PRIMARY_RELAY", SYNTH_PRIMARY)
    monkeypatch.setenv("BACKUP_RELAY", SYNTH_BACKUP)
    monkeypatch.setenv("PRESENTER_KEY", SYNTH_KEY)
    derived = remote_cfg.derive_key_credentials(SYNTH_KEY)
    assert derived is not None

    talk = _make_widget_html_deck(
        tmp_path / "talk.html",
        html="<p>Clean widget</p>",
        js="export function mount() { return {}; }",
        notes="Speaker secret note",
    )
    pub_out = tmp_path / "public.html"
    copy_out = tmp_path / "copy.html"

    with server.Background(talk, port=0) as bg:
        # Clean public export succeeds and strips secrets + notes
        st, exp = _http(bg.base, "/api/export-html", {
            "out": str(pub_out),
            "public": True,
            "strip_notes": True,
        })
        assert st == 200 and exp["ok"] is True and exp["leaks_checked"] is True
        pub_html = pub_out.read_text(encoding="utf-8")
        assert htmldoc.parse_remote_defaults(pub_html) == {"publicMode": True}
        assert SYNTH_PRIMARY not in pub_html
        assert SYNTH_KEY not in pub_html
        assert derived["room"] not in pub_html
        assert derived["token"] not in pub_html

        # Inject a secret into slide content -> both export-html(public=True) and save-as(public=True) MUST return 409!
        _http(bg.base, "/api/op", {"op": "set_html", "at": "s1/w1", "html": f"<p>Relay: {SYNTH_PRIMARY}</p>"})
        leak_out = tmp_path / "leaky.html"
        st_leak, err_leak = _http(bg.base, "/api/export-html", {"out": str(leak_out), "public": True})
        assert st_leak == 409
        assert err_leak["ok"] is False
        assert "leak" in err_leak["error"].lower()
        assert not leak_out.exists()

        st_sa_leak, err_sa = _http(bg.base, "/api/save-as", {"path": str(copy_out), "public": True})
        assert st_sa_leak == 409
        assert err_sa["ok"] is False
        assert not copy_out.exists()
        assert bg.session.path == talk.resolve()

        # Fix the leak -> save-as(public=True) succeeds and auto-trusts copy_out
        _http(bg.base, "/api/op", {"op": "set_html", "at": "s1/w1", "html": "<p>Safe again</p>"})
        st_sa, ok_sa = _http(bg.base, "/api/save-as", {"path": str(copy_out), "public": True})
        assert st_sa == 200 and ok_sa["ok"] is True
        assert bg.session.path == copy_out.resolve()
        assert bg.session.untrusted is False
        assert trust.is_trusted(copy_out, Deck.load(copy_out)) is True


# -------------------------------------------------------------------------------------- CLI allow ---
def test_cli_allow_html_file_and_folder_regression(tmp_path: Path, capsys):
    # 1. HTML file with active widget script
    html_talk = _make_widget_html_deck(
        tmp_path / "untrusted.html",
        html="<div>Interactive</div>",
        js="export function mount() { return {}; }",
    )
    deck = Deck.load(html_talk)
    digest = trust.scripts_digest(deck)
    assert digest is not None
    assert trust.is_trusted(html_talk, deck) is False

    # Passing figure names to .html target is rejected
    with pytest.raises(SystemExit, match="takes no figure names"):
        cli.main(["allow", str(html_talk), "fig1"])

    cli.main(["allow", str(html_talk)])
    out1 = capsys.readouterr().out
    assert digest in out1
    assert "trusted" in out1
    assert trust.is_trusted(html_talk, deck) is True

    # Running again reports already trusted
    cli.main(["allow", str(html_talk)])
    out2 = capsys.readouterr().out
    assert "already trusted" in out2
    assert digest in out2

    # HTML file with no active widget scripts/markup
    plain_html = tmp_path / "plain.html"
    server.create_starter_html(plain_html, title="Plain")
    cli.main(["allow", str(plain_html)])
    out3 = capsys.readouterr().out
    assert "no active widget" in out3

    # 2. Folder regression: handed-over figure cache `livedeck allow DIR ...` still works
    deck_dir = tmp_path / "folder_deck"
    cli.main(["new", str(deck_dir), "--title", "Folder Allow"])
    capsys.readouterr()
    pic = tmp_path / "pic.png"
    pic.write_bytes(_png_bytes((120, 80), "navy"))
    cache.add_image(deck_dir, pic, "fig-a", {"presentation": "~/t.pptx", "alt": "Plot A"})
    cache.add_image(deck_dir, pic, "fig-b", {"presentation": "~/t.pptx", "alt": "Plot B"})
    ops.commit(Deck.load(deck_dir), [{
        "op": "add_slide",
        "slide": {"id": "p", "template": "free", "title": "Plots",
                  "figures": [{"id": "a", "src": "figures/fig-a/figure.png"},
                              {"id": "b", "src": "figures/fig-b/figure.png"}]},
    }])
    hand = tmp_path / "handoff"
    (hand / "plots").mkdir(parents=True)
    (hand / "data").mkdir()
    (hand / "plots" / "draw.py").write_text("def draw(d, out, *, w=1):\n    pass\n", encoding="utf-8")
    (hand / "data" / "t.csv").write_text("x\n1\n", encoding="utf-8")
    (hand / "manifest.csv").write_text(
        "slide_number,slide_id,order_on_slide,alt_text,kind,how_made,script_file,data_files,options\n"
        "3,p,1,Plot A,plot,script you ran,plots/draw.py,data/t.csv,\n"
        "3,p,2,Plot B,plot,script you ran,plots/draw.py,data/t.csv,\n",
        encoding="utf-8",
    )
    handoff.fill(deck_dir, hand)
    assert cache.waits(deck_dir / "figures" / "fig-a")
    assert cache.waits(deck_dir / "figures" / "fig-b")

    # Listing waiting figures with no figure args
    with pytest.raises(SystemExit, match="name the figures"):
        cli.main(["allow", str(deck_dir)])
    list_out = capsys.readouterr().out
    assert "fig-a" in list_out and "fig-b" in list_out

    # Approve single figure
    cli.main(["allow", str(deck_dir), "fig-a"])
    single_out = capsys.readouterr().out
    assert "fig-a: allowed by" in single_out
    assert not cache.waits(deck_dir / "figures" / "fig-a")
    assert cache.waits(deck_dir / "figures" / "fig-b")

    # Approve remaining with --all
    cli.main(["allow", str(deck_dir), "--all"])
    all_out = capsys.readouterr().out
    assert "fig-b: allowed by" in all_out
    assert not cache.waits(deck_dir / "figures" / "fig-b")


# -------------------------------------------------------------------------------------- CLI export & op/show ---
def test_cli_export_html_flags_offline_and_while_running(monkeypatch, tmp_path: Path, capsys):
    monkeypatch.setenv("PRIMARY_RELAY", SYNTH_PRIMARY)
    monkeypatch.setenv("BACKUP_RELAY", SYNTH_BACKUP)
    monkeypatch.setenv("PRESENTER_KEY", SYNTH_KEY)
    derived = remote_cfg.derive_key_credentials(SYNTH_KEY)
    assert derived is not None

    # Folder deck with a compressible PNG figure, speaker notes, and source
    deck_dir = tmp_path / "talk_dir"
    (deck_dir / "figures").mkdir(parents=True)
    png_raw = _photo_png_bytes((300, 200))
    (deck_dir / "figures" / "big.png").write_bytes(png_raw)
    yamlio.dump({
        "livedeck": 2,
        "meta": {"title": "CLI Export Deck"},
        "slides": [
            {
                "id": "s1",
                "template": "figure",
                "title": "Claim",
                "figure": {"id": "big", "src": "figures/big.png"},
                "takeaway": "So what",
                "notes": "Private speaker note",
                "source": "/secret/path.csv",
            }
        ],
    }, deck_dir / "deck.yaml")

    # Guard: --public without --html or -o *.html fails cleanly
    with pytest.raises(SystemExit, match="require --html"):
        cli.main(["export", str(deck_dir), "--public"])

    # 1. Offline full export with --html --public --strip-notes --compact --system-fonts
    pub_out = tmp_path / "offline-pub.html"
    cli.main([
        "export", str(deck_dir),
        "--html", "-o", str(pub_out),
        "--public", "--strip-notes", "--compact", "--system-fonts", "--json",
    ])
    res_pub = json.loads(capsys.readouterr().out)
    assert res_pub["ok"] is True and res_pub["leaks_checked"] is True
    assert pub_out.is_file()
    pub_html = pub_out.read_text(encoding="utf-8")
    assert htmldoc.parse_remote_defaults(pub_html) == {"publicMode": True}
    assert SYNTH_PRIMARY not in pub_html and SYNTH_KEY not in pub_html
    assert derived["room"] not in pub_html and derived["token"] not in pub_html
    assert '<style id="livedeck-fonts"></style>' in pub_html  # --system-fonts omits WOFF2
    doc_pub, assets_pub = htmldoc.parse_html(pub_html)
    assert "notes" not in doc_pub["slides"][0]
    assert "source" not in doc_pub["slides"][0]
    assert any(uri.startswith("data:image/webp;base64,") for uri in assets_pub.values())

    # 2. Offline --no-remote (triggered automatically by -o *.html)
    norem_out = tmp_path / "offline-noremote.html"
    cli.main(["export", str(deck_dir), "-o", str(norem_out), "--no-remote"])
    assert "wrote " in capsys.readouterr().out
    norem_html = norem_out.read_text(encoding="utf-8")
    assert 'id="livedeck-remote-js"' not in norem_html
    assert 'id="btn-remote" title="Phone remote (R)" hidden' in norem_html

    # 3. Online: HTML deck open in running editor with unsaved edits -> `livedeck export` routes via server!
    live_html = tmp_path / "live.html"
    server.create_starter_html(live_html, title="Live Deck", slides=[
        {"id": "s1", "template": "text", "title": "On Disk", "body": ["A"], "notes": "Secret note"},
    ])
    with server.Background(live_html, port=0, register=True) as bg:
        st, _ = _http(bg.base, "/api/op", {"op": "set_text", "at": "s1/title", "text": "Unsaved In Memory"})
        assert st == 200 and bg.session.dirty is True

        live_pub = tmp_path / "live-public.html"
        cli.main(["export", str(live_html), "--html", "-o", str(live_pub), "--public", "--strip-notes"])
        out_msg = capsys.readouterr().out
        assert "public: leaks checked" in out_msg
        live_pub_html = live_pub.read_text(encoding="utf-8")
        exported_doc, _ = htmldoc.parse_html(live_pub_html)
        assert exported_doc["slides"][0]["title"] == "Unsaved In Memory"
        assert "notes" not in exported_doc["slides"][0]
        assert htmldoc.parse_remote_defaults(live_pub_html) == {"publicMode": True}
        # Original file on disk stays untouched with "On Disk"
        assert Deck.load(live_html).plain()["slides"][0]["title"] == "On Disk"

        # Leak during running export -> exits 1 with refused message
        _http(bg.base, "/api/op", {"op": "set_text", "at": "s1/title", "text": f"Bad {SYNTH_PRIMARY}"})
        bad_pub = tmp_path / "bad-public.html"
        with pytest.raises(SystemExit, match="refused:"):
            cli.main(["export", str(live_html), "--html", "-o", str(bad_pub), "--public"])
        assert not bad_pub.exists()


def test_cli_op_and_show_type_html_online_and_offline(tmp_path: Path, capsys):
    talk = tmp_path / "widgets.html"
    server.create_starter_html(talk, title="Widget CLI", slides=[
        {"id": "s1", "template": "free", "title": "Demo"},
    ])

    # Offline add_element + set_html + show
    cli.main([
        "op", str(talk),
        json.dumps({
            "op": "add_element",
            "slide": "s1",
            "element": {
                "id": "sim",
                "type": "html",
                "box": [48, 110, 864, 370],
                "html": "<div id='v'>0</div>",
                "css": "#v { color: red; }",
                "js": "export function mount() { return {}; }",
            },
        }),
    ])
    assert "html sim added" in capsys.readouterr().out

    cli.main([
        "op", str(talk),
        json.dumps({
            "op": "set_html",
            "at": "s1/sim",
            "html": "<div id='v'>1</div>",
            "expect": "<div id='v'>0</div>",
        }),
    ])
    assert "sim html updated" in capsys.readouterr().out

    # Offline show (text + --json)
    cli.main(["show", str(talk), "s1"])
    show_text = capsys.readouterr().out
    assert "sim" in show_text and "html" in show_text and "html:" in show_text

    cli.main(["show", str(talk), "s1", "--json"])
    show_json = json.loads(capsys.readouterr().out)
    sim_el = next(e for e in show_json["elements"] if e["id"] == "sim")
    assert sim_el["kind"] == "html" and sim_el["html"] == "<div id='v'>1</div>"

    # Online routing while dirty
    with server.Background(talk, port=0, register=True) as bg:
        cli.main([
            "op", str(talk),
            json.dumps({
                "op": "set_html",
                "at": "s1/sim",
                "html": "<div id='v'>2</div>",
                "js": "export function mount(r) { r.dataset.v = '2'; return {}; }",
                "expect": {"html": "<div id='v'>1</div>"},
            }),
        ])
        assert "sim html updated" in capsys.readouterr().out
        assert bg.session.dirty is True

        # Stale expect via CLI refuses cleanly
        with pytest.raises(SystemExit, match="refused:"):
            cli.main([
                "op", str(talk),
                json.dumps({"op": "set_html", "at": "s1/sim", "html": "x", "expect": "<div id='v'>1</div>"}),
            ])

        # Online show sees unsaved widget edits while disk keeps v=1
        cli.main(["show", str(talk), "s1", "--json"])
        live_show = json.loads(capsys.readouterr().out)
        live_sim = next(e for e in live_show["elements"] if e["id"] == "sim")
        assert live_sim["html"] == "<div id='v'>2</div>"
        assert "r.dataset.v = '2'" in live_sim["js"]

        cli.main(["show", str(talk), "s1"])
        live_text = capsys.readouterr().out
        assert "sim" in live_text and "html:" in live_text and "js:" in live_text

        # Disk still has v=1
        disk_sim = next(e for e in Deck.load(talk).resolved()["slides"][0]["elements"] if e["id"] == "sim")
        assert disk_sim["html"] == "<div id='v'>1</div>"
