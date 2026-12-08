"""Tests for Milestone M4-A: Liv.app builder, import-to-HTML, sidecar build/fig, and /api/fig-refresh."""
from __future__ import annotations

import hashlib
import io
import json
import os
import plistlib
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from liv import cache, chrome, cli, htmldoc, macos, server, trust, yamlio
from liv.model import Deck

try:
    chrome.find_browser()
except chrome.ChromeNotFound as error:                   # pragma: no cover - depends on host
    NO_BROWSER = str(error)
else:
    NO_BROWSER = ""
needs_browser = pytest.mark.skipif(bool(NO_BROWSER), reason=NO_BROWSER or "a browser")


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "cfg" / "trusted.json"))
    monkeypatch.setenv("LIV_REMOTE_CONFIG", str(tmp_path / "cfg" / "remote.json"))
    monkeypatch.setenv("LIV_DISABLE_DOTENV_FALLBACK", "1")
    for var in ("PRIMARY_RELAY", "BACKUP_RELAY", "PRESENTER_KEY", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(var, raising=False)


def _http(base: str, path: str, body=None, headers: dict | None = None) -> tuple[int, dict]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    hdrs = {"X-Liv": "1", **({"Content-Type": "application/json"} if data is not None else {}), **(headers or {})}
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


# ----------------------------------------------------------------------------------- Liv.app & install-app ---
def test_build_app_skeleton_and_plist(tmp_path: Path):
    out_dir = tmp_path / "apps"
    bundle = macos.build_app(out_dir, python_exe="/custom/bin/python3", app_name="Liv", compile_script=False)
    assert bundle == out_dir / "Liv.app"
    plist_path = bundle / "Contents" / "Info.plist"
    assert plist_path.is_file()
    pl = plistlib.loads(plist_path.read_bytes())
    assert pl["CFBundleIdentifier"] == "io.github.chenruidong.liv"
    assert pl["CFBundleName"] == "Liv"
    assert pl["CFBundleDisplayName"] == "Liv"
    assert pl["CFBundlePackageType"] == "APPL"
    exe = bundle / "Contents" / "MacOS" / pl["CFBundleExecutable"]
    assert exe.is_file() and os.access(exe, os.X_OK)

    doc_types = pl["CFBundleDocumentTypes"]
    assert isinstance(doc_types, list) and len(doc_types) == 1
    dt_entry = doc_types[0]
    assert dt_entry["LSHandlerRank"] == "Alternate"
    assert dt_entry["CFBundleTypeRole"] == "Editor"
    assert set(dt_entry["CFBundleTypeExtensions"]) == {"html", "htm"}
    assert "public.html" in dt_entry["LSItemContentTypes"]

    scpt_text = (bundle / "Contents" / "Resources" / "Scripts" / "main.applescript").read_text(encoding="utf-8")
    assert "on open theFiles" in scpt_text
    assert "POSIX path of f" in scpt_text
    assert "/custom/bin/python3 -m liv open" in scpt_text
    assert "on run" in scpt_text


def test_build_app_exact_app_path_and_cli_install_app(tmp_path: Path, capsys):
    exact = tmp_path / "CustomName.app"
    bundle = macos.build_app(exact, python_exe=sys.executable, app_name="CustomName", compile_script=True)
    assert bundle == exact
    pl = plistlib.loads((bundle / "Contents" / "Info.plist").read_bytes())
    assert pl["CFBundleIdentifier"] == "io.github.chenruidong.liv"
    assert pl["CFBundleDocumentTypes"][0]["LSHandlerRank"] == "Alternate"
    exe = bundle / "Contents" / "MacOS" / pl["CFBundleExecutable"]
    assert exe.is_file() and os.access(exe, os.X_OK)

    cli_dir = tmp_path / "cli-apps"
    cli.main(["install-app", "--out", str(cli_dir), "--python", sys.executable, "--name", "DeckLauncher", "--no-compile"])
    out = capsys.readouterr().out
    expected = cli_dir / "DeckLauncher.app"
    assert str(expected) in out and expected.is_dir()
    pl2 = plistlib.loads((expected / "Contents" / "Info.plist").read_bytes())
    assert pl2["CFBundleName"] == "DeckLauncher"
    assert pl2["CFBundleDocumentTypes"][0]["LSHandlerRank"] == "Alternate"
    assert (expected / "Contents" / "MacOS" / pl2["CFBundleExecutable"]).is_file()


def test_homebrew_cellar_paths_resolve_to_opt_and_survive_upgrade(tmp_path: Path, monkeypatch):
    """Liv.app and deck wrappers rewrite Homebrew Cellar paths to stable opt/ symlinks so brew upgrade never breaks them."""
    import shutil
    import subprocess
    from liv import guide, weekly

    brew = tmp_path / "homebrew"
    v1_bin = brew / "Cellar" / "liv" / "0.2.1" / "libexec" / "bin"
    v1_bin.mkdir(parents=True)
    v1_py = v1_bin / "python"
    v1_py.write_text('#!/bin/sh\necho "v0.2.1: $*"\n', encoding="utf-8")
    v1_py.chmod(0o755)
    v1_py315 = v1_bin / "python3.15"
    v1_py315.symlink_to("python")

    opt_dir = brew / "opt"
    opt_dir.mkdir(parents=True)
    opt_liv = opt_dir / "liv"
    opt_liv.symlink_to(Path("..") / "Cellar" / "liv" / "0.2.1")

    expected_opt_py = str(opt_liv / "libexec" / "bin" / "python")
    assert macos.stable_python_exe(v1_py315) == expected_opt_py
    assert macos.stable_python_exe(v1_py) == expected_opt_py
    assert macos.stable_python_exe("/custom/bin/python3") == "/custom/bin/python3"

    # Build Liv.app, ld wrapper, launch.json, and selection hook as if installed in Homebrew site-packages
    fake_site_file = brew / "Cellar" / "liv" / "0.2.1" / "libexec" / "lib" / "python3.15" / "site-packages" / "liv" / "macos.py"
    assert macos.editable_src_dir(fake_site_file) is None

    monkeypatch.setattr(macos, "editable_src_dir", lambda *_a, **_kw: None)
    monkeypatch.setattr(weekly, "editable_src_dir", lambda *_a, **_kw: None)
    monkeypatch.setattr(guide, "editable_src_dir", lambda *_a, **_kw: None)
    monkeypatch.setattr(sys, "executable", str(v1_py315))

    bundle = macos.build_app(tmp_path / "apps", app_name="Liv", compile_script=False)
    scpt_text = (bundle / "Contents" / "Resources" / "Scripts" / "main.applescript").read_text(encoding="utf-8")
    launcher = bundle / "Contents" / "MacOS" / "Liv"
    assert expected_opt_py in scpt_text
    assert "Cellar" not in scpt_text and "0.2.1" not in scpt_text and "PYTHONPATH" not in scpt_text
    assert expected_opt_py in launcher.read_text(encoding="utf-8")

    deck = tmp_path / "deck"
    deck.mkdir()
    (deck / "deck.yaml").write_text("liv: 1\nslides: []\n", encoding="utf-8")
    ld = weekly.write_wrapper(deck, made_by="liv new")
    launch = weekly.write_launch(deck, port=8781)
    hook_path = deck / guide.HOOK
    hook_path.parent.mkdir(parents=True, exist_ok=True)
    hook_path.write_text(guide.hook_script(), encoding="utf-8")
    hook_path.chmod(0o755)
    assert "Cellar" not in ld.read_text(encoding="utf-8")
    assert "Cellar" not in hook_path.read_text(encoding="utf-8")
    launch_cfg = json.loads(launch.read_text(encoding="utf-8"))["configurations"][0]
    assert launch_cfg["runtimeExecutable"] == expected_opt_py
    assert "env" not in launch_cfg

    # Simulate `brew upgrade liv`: install 0.3.0, repoint opt/liv, delete 0.2.1
    v2_bin = brew / "Cellar" / "liv" / "0.3.0" / "libexec" / "bin"
    v2_bin.mkdir(parents=True)
    v2_py = v2_bin / "python"
    v2_py.write_text('#!/bin/sh\necho "v0.3.0: $*"\n', encoding="utf-8")
    v2_py.chmod(0o755)
    opt_liv.unlink()
    opt_liv.symlink_to(Path("..") / "Cellar" / "liv" / "0.3.0")
    shutil.rmtree(brew / "Cellar" / "liv" / "0.2.1")

    res_app = subprocess.run([str(launcher), "talk.html"], capture_output=True, text=True, check=True, timeout=10)
    assert res_app.stdout.strip() == "v0.3.0: -m liv open talk.html"
    res_ld = subprocess.run([str(ld), "check", "."], cwd=deck, capture_output=True, text=True, check=True, timeout=10)
    assert res_ld.stdout.strip() == "v0.3.0: -m liv check ."
    res_hook = subprocess.run([str(hook_path)], cwd=deck, capture_output=True, text=True, check=True, timeout=10)
    assert res_hook.stdout.strip() == f"v0.3.0: -m liv sel {deck.resolve()} --hook"


def test_cli_version_and_vivid_easter_egg(capsys):
    from liv import __version__

    with pytest.raises(SystemExit) as exc_v:
        cli.main(["--version"])
    assert exc_v.value.code == 0
    assert f"liv {__version__}" in capsys.readouterr().out

    with pytest.raises(SystemExit) as exc_flag:
        cli.main(["--vivid"])
    assert exc_flag.value.code == 0
    assert capsys.readouterr().out.strip() == "Liv is vivid"

    cli.main(["vivid"])
    assert capsys.readouterr().out.strip() == "Liv is vivid"

    with pytest.raises(SystemExit) as exc_help:
        cli.main(["--help"])
    assert exc_help.value.code == 0
    help_out = capsys.readouterr().out
    assert "Linked Interactive Visuals" in help_out
    assert "Liv is vivid" not in help_out
    assert "vivid" not in help_out.lower()


# --------------------------------------------------------------------------------------- import -o talk.html ---
class _ProbeListener:
    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.sock.settimeout(0.1)
        self.port = self.sock.getsockname()[1]
        self.connections = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except (socket.timeout, OSError):
                continue
            self.connections += 1
            conn.close()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self):
        self._stop.set()
        self._thread.join(2)
        self.sock.close()


def _sample_external_html(probe_url: str) -> str:
    im = Image.new("RGB", (300, 200), "#3a6ea5")
    buf = io.BytesIO()
    im.save(buf, "PNG")
    import base64
    b64 = base64.b64encode(buf.getvalue()).decode()
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>External</title>
<style>
html, body {{ margin: 0; background: #222; font-family: Helvetica, Arial, sans-serif; }}
#frame {{ position: relative; width: 1280px; height: 720px; background: #fff; }}
.page {{ position: absolute; inset: 0; display: none; }} .page.on {{ display: block; }}
h1 {{ position: absolute; left: 80px; top: 60px; margin: 0; font-size: 52px; }}
img {{ position: absolute; left: 80px; top: 180px; width: 420px; height: 280px; }}
</style></head><body>
<div id="frame">
  <section class="page on"><h1>First Slide</h1><img src="data:image/png;base64,{b64}"></section>
  <section class="page"><h1>Second Slide</h1></section>
</div>
<script>
try {{ fetch({json.dumps(probe_url + "/leak")}); }} catch (e) {{}}
try {{ new WebSocket({json.dumps(probe_url.replace("http", "ws") + "/ws")}); }} catch (e) {{}}
const pages = [...document.querySelectorAll('.page')]; let idx = 0;
document.addEventListener('keydown', (e) => {{
  if (e.key === 'ArrowRight' && idx < pages.length - 1) {{
    pages[idx++].classList.remove('on'); pages[idx].classList.add('on');
  }}
}});
</script></body></html>"""


@needs_browser
def test_import_external_html_to_native_html_sandbox_and_clean_dir(tmp_path: Path, capsys):
    src = tmp_path / "external.html"
    out_dir = tmp_path / "dest"
    out_dir.mkdir()
    talk_html = out_dir / "talk.html"

    listener = _ProbeListener()
    try:
        src.write_text(_sample_external_html(listener.url), encoding="utf-8")
        cli.main(["import", str(src), "-o", str(talk_html)])
        capsys.readouterr()
    finally:
        listener.close()

    assert listener.connections == 0
    assert sorted(p.name for p in out_dir.iterdir()) == ["talk.html"]
    raw = talk_html.read_text(encoding="utf-8")
    assert '<html lang="en" data-liv="2">' in raw

    deck = Deck.load(talk_html)
    assert deck.storage == "html"
    assert not [f for f in deck.findings if f.level == "error"]
    assert len(deck.plain()["slides"]) == 2
    assert deck.assets
    assert trust.is_trusted(talk_html, deck) is True

    # Existing output file is refused before sandbox runs
    with pytest.raises(SystemExit, match="already exists"):
        cli.main(["import", str(src), "-o", str(talk_html)])


def _minimal_pptx(path: Path) -> Path:
    ns = ('xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
          'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
          'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"')
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    slide = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:sld {ns}><p:cSld><p:spTree>'
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>'
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Title"/><p:cNvSpPr/><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="457200" y="254000"/><a:ext cx="8229600" cy="762000"/></a:xfrm></p:spPr>'
        '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr lang="en" sz="4000"/><a:t>Imported PPTX</a:t></a:r></a:p></p:txBody></p:sp>'
        '</p:spTree></p:cSld></p:sld>'
    )
    pres = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:presentation {ns}>'
        '<p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst>'
        '<p:sldSz cx="9144000" cy="5143500" type="screen16x9"/></p:presentation>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
        '<Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
        '</Types>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId1" Type="{rel}/officeDocument" Target="ppt/presentation.xml"/>'
        '</Relationships>'
    )
    pres_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId1" Type="{rel}/slide" Target="slides/slide1.xml"/>'
        '</Relationships>'
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("ppt/presentation.xml", pres)
        zf.writestr("ppt/_rels/presentation.xml.rels", pres_rels)
        zf.writestr("ppt/slides/slide1.xml", slide)
    return path


def test_import_pptx_to_native_html(tmp_path: Path, capsys):
    pptx_file = _minimal_pptx(tmp_path / "deck.pptx")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    talk_html = out_dir / "talk.html"
    cli.main(["import", str(pptx_file), "-o", str(talk_html)])
    capsys.readouterr()

    assert sorted(p.name for p in out_dir.iterdir()) == ["talk.html"]
    assert '<html lang="en" data-liv="2">' in talk_html.read_text(encoding="utf-8")
    deck = Deck.load(talk_html)
    assert deck.storage == "html"
    assert not [f for f in deck.findings if f.level == "error"]
    assert len(deck.plain()["slides"]) == 1


# ------------------------------------------------------------------ build --html sidecar, fig, & /api/fig-refresh ---
DRAW = '''import argparse, json
from pathlib import Path
from PIL import Image, ImageDraw
HERE = Path(__file__).resolve().parent
p = argparse.ArgumentParser()
p.add_argument("out"); p.add_argument("--set", default="{}"); p.add_argument("--box", nargs=2, type=float)
a = p.parse_args()
s = {k: v.get("value", v.get("default")) for k, v in json.loads((HERE / "settings.json").read_text()).items()}
s.update(json.loads(a.set))
rows = [line.split(",") for line in (HERE / "data" / "table.csv").read_text().split()[1:]]
im = Image.new("RGB", (200, 120), "white")
d = ImageDraw.Draw(im)
for k, (_, val) in enumerate(rows):
    d.rectangle([10 + 30 * k, 110 - int(float(val) * 90), 10 + 30 * k + int(s["width"]), 110], fill="black")
im.save(a.out)
'''

SOURCE = '''import json
from pathlib import Path
rows = [line.split(",") for line in Path("figures/bars/data/table.csv").read_text().split()[1:]]
slides = [
    {"id": "cover", "template": "title", "title": "Sidecar Talk"},
    {"id": "result", "template": "figure", "title": f"Measured {len(rows)} points",
     "figures": [{"id": "bars", "src": "figures/bars/figure.png"}], "takeaway": "Trend holds"},
]
print(json.dumps({"liv": 1, "meta": {"title": "Sidecar Talk"}, "slides": slides}))
'''


def _setup_sidecar_deck(tmp_path: Path) -> tuple[Path, Path]:
    upstream = tmp_path / "analysis" / "table.csv"
    upstream.parent.mkdir(parents=True)
    upstream.write_text("step,val\n1,0.3\n2,0.7\n", encoding="utf-8")

    deck_dir = tmp_path / "src_deck"
    folder = deck_dir / "figures" / "bars"
    (folder / "data").mkdir(parents=True)
    (folder / "data" / "table.csv").write_text(upstream.read_text(), encoding="utf-8")
    sha = hashlib.sha256(upstream.read_bytes()).hexdigest()
    card = {"id": "bars", "code": {"entry": None, "files": []},
            "data": [{"file": "data/table.csv", "from": str(upstream), "sha256": sha, "rule": "copied"}]}
    (folder / cache.CARD).write_text(yamlio.dumps(card), encoding="utf-8")
    cache.write_settings(folder, dict(cache.DEFAULT_SETTINGS, width={"value": 10, "default": 10, "min": 2, "max": 24}))
    (folder / cache.DRAW).write_text(DRAW, encoding="utf-8")
    (deck_dir / "deck.py").write_text(SOURCE, encoding="utf-8")
    return deck_dir, upstream


def test_build_html_sidecar_fig_and_build_html_target(tmp_path: Path, capsys):
    deck_dir, upstream = _setup_sidecar_deck(tmp_path)
    out_dir = tmp_path / "dist"
    out_dir.mkdir()
    talk_html = out_dir / "talk.html"

    with pytest.raises(SystemExit) as exc:
        cli.main(["build", str(deck_dir), "--no-export", "--no-measure", "--html", str(talk_html)])
    capsys.readouterr()
    assert exc.value.code == 0
    assert talk_html.is_file()

    deck = Deck.load(talk_html)
    assert deck.sidecar == deck_dir.resolve()
    assert deck.plain()["sidecar"] == {"dir": os.path.relpath(deck_dir.resolve(), talk_html.parent.resolve())}
    sha_initial = deck.asset_index["figures/bars/figure.png"]
    assert deck.read_asset_bytes("figures/bars/figure.png") == (deck_dir / "figures" / "bars" / "figure.png").read_bytes()

    # 1. `liv fig talk.html ...` redraws in sidecar and refreshes #liv-assets in talk.html
    cli.main(["fig", str(talk_html), "result", "--set", "width=18"])
    capsys.readouterr()
    deck_after_fig = Deck.load(talk_html)
    sha_after_fig = deck_after_fig.asset_index["figures/bars/figure.png"]
    assert sha_after_fig != sha_initial
    assert deck_after_fig.read_asset_bytes("figures/bars/figure.png") == (deck_dir / "figures" / "bars" / "figure.png").read_bytes()

    # 2. `liv build talk.html --pull --no-measure` rebuilds sidecar and updates talk.html assets
    upstream.write_text("step,val\n1,0.3\n2,0.7\n3,0.95\n", encoding="utf-8")
    with pytest.raises(SystemExit) as exc2:
        cli.main(["build", str(talk_html), "--pull", "--no-measure"])
    capsys.readouterr()
    assert exc2.value.code == 0
    deck_after_build = Deck.load(talk_html)
    sha_after_build = deck_after_build.asset_index["figures/bars/figure.png"]
    assert sha_after_build != sha_after_fig
    assert deck_after_build.read_asset_bytes("figures/bars/figure.png") == (deck_dir / "figures" / "bars" / "figure.png").read_bytes()

    # 3. `liv build standalone.html --no-measure` (no sidecar) upgrades v1 -> v2 runtime cleanly
    standalone = tmp_path / "v1.html"
    doc_v1 = {"liv": 1, "meta": {"title": "Legacy"}, "slides": [{"id": "s1", "template": "text", "title": "Hi", "body": ["One"]}]}
    standalone.write_text(
        '<!doctype html><html data-liv="1"><body>'
        f'<script id="liv-doc" type="application/json">{json.dumps(doc_v1)}</script>'
        '<script id="liv-assets" type="application/json">{}</script></body></html>',
        encoding="utf-8",
    )
    with pytest.raises(SystemExit) as exc3:
        cli.main(["build", str(standalone), "--no-measure"])
    capsys.readouterr()
    assert exc3.value.code == 0
    assert 'data-liv="2"' in standalone.read_text(encoding="utf-8")
    assert Deck.load(standalone).plain()["slides"][0]["title"] == "Hi"


def test_fig_refresh_endpoint_and_cli_routing_with_running_editor(tmp_path: Path, capsys):
    deck_dir, _ = _setup_sidecar_deck(tmp_path)
    talk_html = tmp_path / "talk.html"
    with pytest.raises(SystemExit) as exc:
        cli.main(["build", str(deck_dir), "--no-export", "--no-measure", "--html", str(talk_html)])
    capsys.readouterr()
    assert exc.value.code == 0

    with server.Background(talk_html, port=0, register=True) as bg:
        assert server.find_running(talk_html) == bg.base

        # Missing X-Liv guard is rejected with 403
        req = urllib.request.Request(bg.base + "/api/fig-refresh", data=b"{}", headers={"Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req, timeout=5)
        assert err.value.code == 403

        # Make an unsaved edit in memory
        st, _ = _http(bg.base, "/api/op", {"op": "set_text", "at": "cover/title", "text": "Unsaved Editor Title", "expect": "Sidecar Talk"})
        assert st == 200
        assert bg.session.dirty is True
        disk_before = talk_html.read_text(encoding="utf-8")
        sha_before = bg.session.deck.asset_index["figures/bars/figure.png"]
        rev_before = bg.session.rev.rev

        # CLI `liv fig talk.html` routes through /api/fig-refresh without clobbering unsaved edits
        cli.main(["fig", str(talk_html), "result", "--set", "width=22"])
        capsys.readouterr()

        assert talk_html.read_text(encoding="utf-8") == disk_before  # disk untouched while dirty
        assert bg.session.dirty is True
        assert bg.session.rev.rev > rev_before
        assert bg.session.deck.plain()["slides"][0]["title"] == "Unsaved Editor Title"
        new_sha = bg.session.deck.asset_index["figures/bars/figure.png"]
        assert new_sha != sha_before
        disk_fig = (deck_dir / "figures" / "bars" / "figure.png").read_bytes()
        assert bg.session.deck.read_asset_bytes("figures/bars/figure.png") == disk_fig
        assert (bg.session.recovery_dir / "draft.json").is_file()

        # Explicit save persists both unsaved text edit and refreshed figure bytes
        st_save, save_res = _http(bg.base, "/api/save", {})
        assert st_save == 200 and save_res["dirty"] is False
        reloaded = Deck.load(talk_html)
        assert reloaded.plain()["slides"][0]["title"] == "Unsaved Editor Title"
        assert reloaded.asset_index["figures/bars/figure.png"] == new_sha
        assert reloaded.read_asset_bytes("figures/bars/figure.png") == disk_fig

        # `liv fig talk.html ... --undo` also routes through /api/fig-refresh cleanly
        cli.main(["fig", str(talk_html), "result", "--undo"])
        capsys.readouterr()
        assert bg.session.dirty is True
        assert bg.session.deck.asset_index["figures/bars/figure.png"] == sha_before
        assert bg.session.deck.read_asset_bytes("figures/bars/figure.png") == (deck_dir / "figures" / "bars" / "figure.png").read_bytes()


def test_build_html_compact_and_fig_refresh_from_self_dir(tmp_path: Path, capsys):
    # 1. `build DIR --html out.html --compact` with noisy PNG compresses to WebP while preserving sidecar
    deck_dir = tmp_path / "noisy_deck"
    figs_dir = deck_dir / "figures" / "noise"
    figs_dir.mkdir(parents=True)
    im = Image.effect_noise((300, 200), 45).convert("RGB")
    im.save(figs_dir / "figure.png", format="PNG", dpi=(150, 150))
    (figs_dir / "draw.py").write_text("import sys\n", encoding="utf-8")
    (deck_dir / "deck.yaml").write_text(
        "liv: 1\nslides:\n  - id: s1\n    template: figure\n    title: Noise\n"
        "    figures:\n      - {id: noise, src: figures/noise/figure.png}\n    takeaway: Holds\n",
        encoding="utf-8",
    )
    out_html = tmp_path / "compact.html"
    with pytest.raises(SystemExit) as exc:
        cli.main(["build", str(deck_dir), "--no-export", "--no-measure", "--html", str(out_html), "--compact"])
    capsys.readouterr()
    assert exc.value.code == 0
    compact_deck = Deck.load(out_html)
    assert compact_deck.sidecar == deck_dir.resolve()
    key = compact_deck.asset_index["figures/noise/figure.png"]
    assert compact_deck.assets[key].startswith("data:image/webp;base64,")

    # 2. `/api/fig-refresh` also works for an HTML deck without sidecar reloading updated asset from self.dir
    local_dir = tmp_path / "local"
    (local_dir / "figures").mkdir(parents=True)
    buf = io.BytesIO()
    Image.new("RGB", (80, 60), "navy").save(buf, "PNG")
    (local_dir / "figures" / "p.png").write_bytes(buf.getvalue())
    html_file = local_dir / "deck.html"
    doc = {
        "liv": 2,
        "slides": [{"id": "s1", "template": "figure", "title": "P", "figures": [{"id": "p", "src": "figures/p.png"}], "takeaway": "T"}],
    }
    server.create_starter_html(html_file, title="Local", slides=doc["slides"])
    d = Deck.load(html_file)
    d.add_asset_bytes(buf.getvalue(), "image/png", name="figures/p.png")
    htmldoc.save_html(d, html_file)

    with server.Background(html_file, port=0) as bg:
        buf2 = io.BytesIO()
        Image.new("RGB", (80, 60), "crimson").save(buf2, "PNG")
        (local_dir / "figures" / "p.png").write_bytes(buf2.getvalue())
        st, resp = _http(bg.base, "/api/fig-refresh", {"src": "figures/p.png"})
        assert st == 200 and resp["ok"] is True
        assert resp["updated"] == ["figures/p.png"]
        assert resp["dirty"] is True
        assert bg.session.deck.read_asset_bytes("figures/p.png") == buf2.getvalue()


def test_build_html_saves_before_lint_and_trusts_compacted_widget_poster(tmp_path: Path, monkeypatch, capsys):
    from liv import build as build_mod
    deck_dir, upstream = _setup_sidecar_deck(tmp_path)
    # Also add a widget with a noisy PNG poster so --compact re-keys poster in #liv-doc
    noisy = Image.effect_noise((240, 160), 45).convert("RGB")
    noisy.save(deck_dir / "figures" / "poster.png", format="PNG")
    (deck_dir / "deck.py").write_text(
        SOURCE.replace(
            '{"id": "bars", "src": "figures/bars/figure.png"}], "takeaway": "Trend holds"}',
            '{"id": "bars", "src": "figures/bars/figure.png"}], "takeaway": "Trend holds",\n'
            '     "extras": [{"id": "w1", "type": "html", "box": [48, 110, 300, 180], '
            '"html": "<div>hi</div>", "js": "export function mount(){return {};}", "poster": "figures/poster.png"}]}',
        ),
        encoding="utf-8",
    )
    talk_html = tmp_path / "talk.html"
    with pytest.raises(SystemExit) as exc:
        cli.main(["build", str(deck_dir), "--no-export", "--no-measure", "--html", str(talk_html), "--compact"])
    capsys.readouterr()
    assert exc.value.code == 0
    compacted = Deck.load(talk_html)
    assert trust.is_trusted(talk_html, compacted) is True

    # Verify _build_html saves target_html BEFORE starting Background for measure/export
    observed: dict = {}
    orig_bg = server.Background

    class _SpyBackground:
        def __init__(self, target, port=0, **kw):
            observed["disk_bytes_when_served"] = Path(target).read_bytes()
            observed["target"] = Path(target)
            self._inner = orig_bg(target, port=port, **kw)
            self.base = self._inner.base

        def close(self):
            self._inner.close()

    monkeypatch.setattr(server, "Background", _SpyBackground)
    # Modify upstream so rebuild refreshes figure bytes in talk.html
    upstream.write_text("step,val\n1,0.3\n2,0.95\n", encoding="utf-8")
    out_copy = tmp_path / "rebuilt.html"
    rep = build_mod.build(talk_html, pull=True, measure=True, export=False, html_out=out_copy)
    assert rep["ok"] is True
    assert observed["target"] == out_copy.resolve()
    assert observed["disk_bytes_when_served"] == out_copy.read_bytes()
    assert trust.is_trusted(out_copy, Deck.load(out_copy)) is True


def test_server_files_isolation_missing_sidecar_save_as_reload_and_allow_routing(tmp_path: Path, capsys):
    # 1. Standalone HTML /files/ must not leak sibling files or let disk shadow #liv-assets
    dl = tmp_path / "Downloads"
    dl.mkdir(parents=True)
    embedded_buf = io.BytesIO()
    Image.new("RGB", (40, 40), "navy").save(embedded_buf, "PNG")
    disk_buf = io.BytesIO()
    Image.new("RGB", (40, 40), "crimson").save(disk_buf, "PNG")

    talk = dl / "talk.html"
    server.create_starter_html(
        talk,
        title="Standalone",
        slides=[{"id": "s1", "template": "figure", "title": "T", "figures": [{"id": "p", "src": "figures/p.png"}], "takeaway": "K"}],
    )
    d = Deck.load(talk)
    d.add_asset_bytes(embedded_buf.getvalue(), "image/png", name="figures/p.png")
    htmldoc.save_html(d, talk)

    (dl / "secret.txt").write_text("TOP_SECRET", encoding="utf-8")
    (dl / "figures").mkdir(parents=True)
    (dl / "figures" / "p.png").write_bytes(disk_buf.getvalue())

    with server.Background(talk, port=0) as bg:
        with pytest.raises(urllib.error.HTTPError) as err404:
            urllib.request.urlopen(bg.base + "/files/secret.txt", timeout=5)
        assert err404.value.code == 404
        with urllib.request.urlopen(bg.base + "/files/figures/p.png", timeout=5) as resp:
            assert resp.read() == embedded_buf.getvalue()

    # 2. Missing sidecar falls back to standalone HTML behavior
    missing_sc_html = tmp_path / "moved.html"
    server.create_starter_html(missing_sc_html, title="Moved")
    md = Deck.load(missing_sc_html)
    md.doc["sidecar"] = {"dir": "../no_such_sidecar_folder"}
    htmldoc.save_html(md, missing_sc_html)
    s_moved = server.Session(missing_sc_html)
    assert s_moved.list_files() == {"files": []}
    import base64
    up = s_moved.upload({"name": "drop.png", "data": "data:image/png;base64," + base64.b64encode(embedded_buf.getvalue()).decode()})
    assert up["asset_id"].startswith("sha256:")
    assert not (tmp_path / "no_such_sidecar_folder").exists()

    # 3. save_as clears stale recovery draft at target before _switch_to
    a_html = tmp_path / "a.html"
    b_html = tmp_path / "b.html"
    server.create_starter_html(a_html, title="Deck A")
    server.create_starter_html(b_html, title="Deck B")
    sb = server.Session(b_html)
    sb.apply({"op": "set_text", "at": "title/title", "text": "Crash Draft B", "expect": "Deck B"})
    assert (sb.recovery_dir / "draft.json").is_file()

    with server.Background(a_html, port=0) as bg_a:
        st, _ = _http(bg_a.base, "/api/op", {"op": "set_text", "at": "title/title", "text": "Saved A->B", "expect": "Deck A"})
        assert st == 200
        st_sa, sa_resp = _http(bg_a.base, "/api/save-as", {"path": str(b_html)})
        assert st_sa == 200 and sa_resp["ok"] is True
        assert bg_a.session.payload()["recovery"] is None
    assert server.Session(b_html).payload()["recovery"] is None

    # 4. External disk reload clears undo/redo so undo cannot clobber external changes
    ext_html = tmp_path / "ext.html"
    server.create_starter_html(ext_html, title="V1")
    with server.Background(ext_html, port=0) as bg_ext:
        assert _http(bg_ext.base, "/api/op", {"op": "set_text", "at": "title/title", "text": "V2", "expect": "V1"})[0] == 200
        assert _http(bg_ext.base, "/api/save", {})[0] == 200
        assert bg_ext.session.payload()["can_undo"] is True

        d_ext = Deck.load(ext_html)
        from liv import ops as ops_mod
        ops_mod.apply(d_ext, {"op": "set_text", "at": "title/title", "text": "External V3", "expect": "V2"})
        htmldoc.save_html(d_ext, ext_html)
        bg_ext.session.watcher.poll()

        p_ext = bg_ext.session.payload()
        assert p_ext["deck"]["slides"][0]["elements"][0]["text"] == "External V3"
        assert p_ext["can_undo"] is False
        st_u, _ = _http(bg_ext.base, "/api/undo", {})
        assert st_u == 409

    # 5. `liv allow FILE.html` notifies running server via POST /api/trust
    untrusted_html = tmp_path / "untrusted.html"
    doc_w = {
        "liv": 2,
        "slides": [{
            "id": "s1",
            "template": "free",
            "title": "W",
            "extras": [{"id": "w1", "type": "html", "box": [48, 110, 400, 200], "html": "<div>x</div>", "js": "export function mount(){return {};}"}],
        }],
    }
    untrusted_html.write_text(
        '<!doctype html><html data-liv="2"><body>'
        f'<script id="liv-doc" type="application/json">{json.dumps(doc_w)}</script>'
        '<script id="liv-assets" type="application/json">{}</script></body></html>',
        encoding="utf-8",
    )
    with server.Background(untrusted_html, port=0, register=True) as bg_u:
        assert bg_u.session.untrusted is True
        rev0 = bg_u.session.rev.rev
        cli.main(["allow", str(untrusted_html)])
        capsys.readouterr()
        assert bg_u.session.untrusted is False
        assert bg_u.session.rev.rev > rev0
