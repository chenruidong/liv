"""Adversarial security, trust gate, public leak, import sandbox, and concurrency probes."""
from __future__ import annotations

import hashlib
import http.server
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

playwright_sync = pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect  # noqa: E402

from livedeck import bundle, export as export_mod, htmldoc, remote_cfg, theme as theme_mod, trust  # noqa: E402
from livedeck.model import Deck, DeckError, _to_ruamel  # noqa: E402
from livedeck.server import Background  # noqa: E402

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"


def _isolated_env(tmp_path: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(SRC_ROOT)
    env["LIVEDECK_CACHE_DIR"] = str(tmp_path / "cache")
    env["LIVEDECK_TRUST_FILE"] = str(tmp_path / "cfg" / "trusted.json")
    env["LIVEDECK_REMOTE_CONFIG"] = str(tmp_path / "cfg" / "remote.json")
    env["LIVEDECK_DISABLE_DOTENV_FALLBACK"] = "1"
    env["LIVEDECK_NO_NATIVE_DIALOG"] = "1"
    for var in ("PRIMARY_RELAY", "BACKUP_RELAY", "PRESENTER_KEY", "XDG_CONFIG_HOME", "XDG_CACHE_HOME"):
        env.pop(var, None)
    if extra:
        env.update(extra)
    return env


@pytest.fixture
def sec_env(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("LIVEDECK_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIVEDECK_TRUST_FILE", str(tmp_path / "cfg" / "trusted.json"))
    monkeypatch.setenv("LIVEDECK_REMOTE_CONFIG", str(tmp_path / "cfg" / "remote.json"))
    monkeypatch.setenv("LIVEDECK_DISABLE_DOTENV_FALLBACK", "1")
    monkeypatch.setenv("LIVEDECK_NO_NATIVE_DIALOG", "1")
    for var in ("PRIMARY_RELAY", "BACKUP_RELAY", "PRESENTER_KEY", "XDG_CONFIG_HOME", "XDG_CACHE_HOME"):
        monkeypatch.delenv(var, raising=False)
    return tmp_path


def _make_html_deck(path: Path, doc: dict, assets: dict[str, str] | None = None) -> Path:
    deck = Deck(
        dir=path.parent,
        path=path,
        doc=_to_ruamel(doc),
        theme=theme_mod.load_theme(path.parent, None),
        storage="html",
        assets=dict(assets or {}),
        asset_index=dict(doc.get("asset_index") or {}),
    )
    htmldoc.save_html(deck, path)
    return path


def _xss_doc() -> dict:
    return {
        "livedeck": 2,
        "meta": {"title": "XSS Probe Deck"},
        "slides": [
            {
                "id": "s1",
                "template": "free",
                "title": "Trust Probe",
                "extras": [
                    {
                        "id": "w_js",
                        "type": "html",
                        "box": [40, 100, 260, 150],
                        "html": '<div class="js-ok">js widget</div>',
                        "js": "export function mount(root) { window.__pwn = 1; root.dataset.mounted = '1'; }",
                    },
                    {
                        "id": "w_img",
                        "type": "html",
                        "box": [320, 100, 260, 150],
                        "html": '<img src="x" onerror="window.__pwn=2"><div class="img-ok">img widget</div>',
                        "js": "",
                    },
                    {
                        "id": "w_css",
                        "type": "html",
                        "box": [600, 100, 260, 150],
                        "html": '<div class="css-ok">css widget</div>',
                        "css": "</style><script>window.__pwn=3</script><style>.css-ok { color: rgb(0, 128, 0); }",
                        "js": "",
                    },
                ],
            }
        ],
    }


def test_trust_gate_editor_blocks_all_xss_vectors_until_allowed(chromium, sec_env: Path):
    deck_path = _make_html_deck(sec_env / "untrusted.html", _xss_doc())
    assert not trust.is_trusted(deck_path, Deck.load(deck_path))

    bg = Background(deck_path, port=0)
    assert bg.session.untrusted is True
    ctx = chromium.new_context(viewport={"width": 1440, "height": 900})
    pg = ctx.new_page()
    try:
        pg.goto(bg.base + "/")
        pg.wait_for_selector("#stage .slide")
        pg.wait_for_timeout(300)

        expect(pg.locator("#trust-banner")).to_be_visible()
        assert pg.evaluate("window.__pwn") is None
        assert pg.locator("#stage .widget-untrusted").count() == 3

        pg.locator("#btn-trust-allow").click()
        expect(pg.locator("#trust-banner")).to_be_hidden()
        pg.wait_for_function("window.__pwn === 1 || window.__pwn === 2")
        assert pg.locator('#stage [data-el="w_js"] > .widget-root').get_attribute("data-mounted") == "1"
        assert pg.evaluate("window.__pwn") != 3
        injected = pg.locator('script:not([type="application/json"])').evaluate_all(
            "els => els.filter(e => (e.textContent || '').includes('window.__pwn=3')).length"
        )
        assert injected == 0
    finally:
        ctx.close()
        bg.close()


def test_trust_gate_blocks_untrusted_present_and_print(chromium, sec_env: Path):
    """Regression: /present, /print, and /snapshot must respect session.untrusted and block untrusted widgets."""
    deck_path = _make_html_deck(sec_env / "untrusted_routes.html", _xss_doc())
    bg = Background(deck_path, port=0)
    assert bg.session.untrusted is True

    ctx = chromium.new_context(viewport={"width": 1280, "height": 720})
    leaked: list[str] = []
    try:
        pg_pres = ctx.new_page()
        pg_pres.goto(bg.base + "/present")
        pg_pres.wait_for_selector("#stage .slide")
        pg_pres.wait_for_timeout(300)
        pwn_pres = pg_pres.evaluate("window.__pwn")
        if pwn_pres is not None:
            leaked.append(f"/present executed untrusted widget (window.__pwn={pwn_pres!r})")

        pg_print = ctx.new_page()
        pg_print.goto(bg.base + "/print")
        pg_print.wait_for_selector('html[data-ready="1"]', state="attached")
        pwn_print = pg_print.evaluate("window.__pwn")
        if pwn_print is not None:
            leaked.append(f"/print executed untrusted widget (window.__pwn={pwn_print!r})")

        pg_snap = ctx.new_page()
        pg_snap.goto(bg.base + "/snapshot")
        pg_snap.wait_for_selector('pre#layout[data-ready="1"]', state="attached")
        pwn_snap = pg_snap.evaluate("window.__pwn")
        if pwn_snap is not None:
            leaked.append(f"/snapshot executed untrusted widget (window.__pwn={pwn_snap!r})")
    finally:
        ctx.close()
        bg.close()
    assert not leaked, "; ".join(leaked)


def test_public_export_leak_probe(monkeypatch, sec_env: Path):
    primary = "https://secret.example.workers.dev"
    backup = "https://myhost.tail999.ts.net"
    key = "super-secret-presenter-key"
    monkeypatch.setenv("PRIMARY_RELAY", primary)
    monkeypatch.setenv("BACKUP_RELAY", backup)
    monkeypatch.setenv("PRESENTER_KEY", key)

    deck_dir = sec_env / "deck"
    deck_dir.mkdir()
    (deck_dir / "deck.yaml").write_text(
        "livedeck: 2\n"
        "meta:\n  title: Leak Probe\n"
        "slides:\n"
        "  - id: s1\n"
        "    template: text\n"
        "    title: Secret Notes Test\n"
        "    body: Public visible body\n"
        "    notes: CONFIDENTIAL SPEAKER NOTES DO NOT LEAK\n"
        "    source: /secret/local/path/analysis.py\n"
        "    recipe:\n      min_font: 12\n",
        encoding="utf-8",
    )

    derived = remote_cfg.derive_key_credentials(key)
    assert derived is not None

    pres_out = sec_env / "presenter.html"
    export_mod.export_html(deck_dir, pres_out)
    pres_html = pres_out.read_text(encoding="utf-8")
    assert key not in pres_html
    assert htmldoc.parse_remote_defaults(pres_html) == {
        "relayBase": primary,
        "backupRelay": backup,
        "room": derived["room"],
        "token": derived["token"],
        "persistent": True,
    }

    pub_out = sec_env / "public.html"
    res = export_mod.export_html(pres_out, pub_out, public=True, strip_notes=True)
    assert res["leaks_checked"] is True
    pub_html = pub_out.read_text(encoding="utf-8")
    assert htmldoc.parse_remote_defaults(pub_html) == {"publicMode": True}

    # Verify zero secret/credential strings anywhere in HTML, and zero relay keys in SLIDE_REMOTE_DEFAULTS/outside remote.js
    for secret in (
        "secret.example.workers.dev",
        "myhost.tail999.ts.net",
        key,
        derived["room"],
        derived["token"],
        "CONFIDENTIAL SPEAKER NOTES DO NOT LEAK",
        "/secret/local/path/analysis.py",
    ):
        assert secret not in pub_html

    outside_remote_js = pub_html.split('<script id="livedeck-remote-js">', 1)[0] + pub_html.split(
        '<script id="livedeck-runtime-js">', 1
    )[1]
    for cfg_key in ("relayBase", "backupRelay", "claimRelay"):
        assert cfg_key not in outside_remote_js

    for bad_url in ("https://evil.workers.dev/ws", "https://evil.tail123.ts.net/app"):
        with pytest.raises(DeckError):
            bundle.assert_no_public_leaks(pub_html + f"\n<!-- {bad_url} -->")


def test_public_export_strip_notes_removes_extra_source_and_recipe(sec_env: Path):
    """Regression: --strip-notes must strip source/recipe from slide extras in #livedeck-doc too."""
    deck_dir = sec_env / "extra_strip_deck"
    deck_dir.mkdir()
    (deck_dir / "deck.yaml").write_text(
        "livedeck: 2\n"
        "slides:\n"
        "  - id: s1\n"
        "    template: free\n"
        "    title: T\n"
        "    extras:\n"
        "      - id: ex1\n"
        "        type: text\n"
        "        text: visible\n"
        "        box: [40, 100, 200, 40]\n"
        "        source: /private/extra/script.py\n"
        "        recipe:\n          secret_param: 42\n",
        encoding="utf-8",
    )
    pub_out = sec_env / "pub_extras.html"
    export_mod.export_html(deck_dir, pub_out, public=True, strip_notes=True)
    pub_html = pub_out.read_text(encoding="utf-8")
    assert "/private/extra/script.py" not in pub_html
    assert "secret_param" not in pub_html


def test_assert_no_public_leaks_rejects_wss_relay_urls():
    """Regression: assert_no_public_leaks must catch wss:// and ws:// relay URLs too."""
    for bad in (
        "<html>wss://evil-relay.workers.dev/ws</html>",
        "<html>wss://evil-node.tail123.ts.net/ws</html>",
    ):
        with pytest.raises(DeckError):
            remote_cfg.assert_no_public_leaks(bad, {})


def test_import_sandbox_blocks_local_fetch_and_websocket(sec_env: Path):
    hits: list[str] = []

    class TrapHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(f"GET {self.path}")
            self.send_response(200)
            self.end_headers()

        def do_POST(self):
            hits.append(f"POST {self.path}")
            self.send_response(200)
            self.end_headers()

        def log_message(self, fmt, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), TrapHandler)
    port = srv.server_port
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        adv_html = sec_env / "adversarial.html"
        adv_html.write_text(
            f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Adversarial</title>
<style>html,body{{margin:0;width:1280px;height:720px;background:#fff}}.slide{{box-sizing:border-box;width:1280px;height:720px;padding:60px;font-family:sans-serif;display:flex;flex-direction:column;justify-content:center}}</style>
</head><body>
  <div class="slide"><h1>Sandbox Test</h1><p>Clean slide content</p></div>
  <img src="http://127.0.0.1:{port}/img" width="10" height="10">
  <script>
    try {{ fetch("http://127.0.0.1:{port}/ping").catch(() => {{}}); }} catch (e) {{}}
    try {{ new WebSocket("ws://127.0.0.1:{port}/ws"); }} catch (e) {{}}
    try {{ navigator.sendBeacon("http://127.0.0.1:{port}/beacon", "x"); }} catch (e) {{}}
  </script>
</body></html>""",
            encoding="utf-8",
        )
        out_html = sec_env / "talk.html"
        env = _isolated_env(sec_env)
        res = subprocess.run(
            [sys.executable, "-m", "livedeck", "import", str(adv_html), "-o", str(out_html)],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert res.returncode == 0, res.stderr
        assert hits == []
        assert out_html.is_file()
        html_text = out_html.read_text(encoding="utf-8")
        assert '<html lang="en" data-livedeck="2">' in html_text
        doc, _ = htmldoc.parse_html(html_text)
        assert len(doc.get("slides") or []) >= 1
    finally:
        srv.shutdown()
        srv.server_close()


def _http_get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=5.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_post(url: str, body: dict) -> tuple[int, dict]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Livedeck": "1"},
    )
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def test_html_concurrency_cli_routing_no_livedeck_and_conflict(sec_env: Path):
    env = _isolated_env(sec_env)
    deck_area = sec_env / "deck_area"
    deck_area.mkdir()
    talk_html = deck_area / "talk.html"

    subprocess.run(
        [sys.executable, "-m", "livedeck", "new", str(talk_html), "--title", "Concurrency Probe"],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    assert not (deck_area / ".livedeck").exists()
    disk_sha = hashlib.sha256(talk_html.read_bytes()).hexdigest()

    srv = subprocess.Popen(
        [sys.executable, "-m", "livedeck", "serve", str(talk_html), "--port", "0", "--no-open"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        sdir = Path(env["LIVEDECK_CACHE_DIR"]) / "servers"
        port = None
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if sdir.is_dir():
                for reg in sdir.glob("*.json"):
                    info = json.loads(reg.read_text(encoding="utf-8"))
                    if info.get("pid") == srv.pid and info.get("port"):
                        port = info["port"]
                        break
            if port:
                break
            time.sleep(0.05)
        assert port is not None
        base = f"http://127.0.0.1:{port}"
        for _ in range(40):
            try:
                if _http_get(base + "/api/health").get("ok"):
                    break
            except Exception:
                time.sleep(0.05)

        st, resp = _http_post(base + "/api/op", {"op": "set_text", "at": "title/title", "text": "Unsaved API Title"})
        assert st == 200 and resp.get("dirty") is True
        assert hashlib.sha256(talk_html.read_bytes()).hexdigest() == disk_sha

        op_res = subprocess.run(
            [sys.executable, "-m", "livedeck", "op", str(talk_html), json.dumps({"op": "set_text", "at": "title/subtitle", "text": "CLI Sub"})],
            env=env, capture_output=True, text=True, check=True,
        )
        assert "CLI Sub" in op_res.stdout
        assert hashlib.sha256(talk_html.read_bytes()).hexdigest() == disk_sha

        show_res = subprocess.run(
            [sys.executable, "-m", "livedeck", "show", str(talk_html), "title", "--json"],
            env=env, capture_output=True, text=True, check=True,
        )
        els = {e["id"]: e for e in json.loads(show_res.stdout)["elements"]}
        assert els["title"]["text"] == "Unsaved API Title"
        assert els["subtitle"]["text"] == "CLI Sub"

        st_sel, _ = _http_post(base + "/api/state", {"slide": "title", "step": 1, "selection": "title", "tab": "t1", "ago": 10})
        assert st_sel == 200
        sel_res = subprocess.run(
            [sys.executable, "-m", "livedeck", "sel", str(talk_html), "--json"],
            env=env, capture_output=True, text=True, check=True,
        )
        assert json.loads(sel_res.stdout)["element"]["id"] == "title"

        lint_res = subprocess.run(
            [sys.executable, "-m", "livedeck", "lint", str(talk_html), "--json"],
            env=env, capture_output=True, text=True, check=True,
        )
        assert "findings" in json.loads(lint_res.stdout)
        assert not (deck_area / ".livedeck").exists()
        assert hashlib.sha256(talk_html.read_bytes()).hexdigest() == disk_sha

        # External modification while dirty triggers DeckChanged 409 on /api/save
        talk_html.write_text(talk_html.read_text(encoding="utf-8") + "\n<!-- external -->\n", encoding="utf-8")
        ext_sha = hashlib.sha256(talk_html.read_bytes()).hexdigest()
        save_status, save_resp = _http_post(base + "/api/save", {})
        assert save_status == 409
        assert save_resp.get("conflict") is True
        assert hashlib.sha256(talk_html.read_bytes()).hexdigest() == ext_sha
        assert not (deck_area / ".livedeck").exists()
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv.kill()
            srv.wait()
