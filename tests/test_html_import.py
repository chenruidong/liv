"""The HTML importer (``livedeck import FILE.html``): a deck made of HTML is run in a sandbox that reaches nothing, read
by pressing its key, and written as a free-slide deck.  The fixture is a small deck of our own with its own engine (a
frame inside a window-sized shell, three pages, three reveals, a picture, an SVG, a canvas, a live change, a dark last
page); nothing here comes from a deck of the user's.

The tests that need a browser skip when none is installed (``chrome.find_browser``); the others run on plain data."""
from __future__ import annotations

import base64
import io
import json
import re
import socket
import threading
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from livedeck import cli, chrome, html_build, html_read, htmlrender, importer
from livedeck.model import Deck

try:
    chrome.find_browser()
except chrome.ChromeNotFound as error:                   # pragma: no cover - depends on the machine
    NO_BROWSER = str(error)
else:
    NO_BROWSER = ""
needs_browser = pytest.mark.skipif(bool(NO_BROWSER), reason=NO_BROWSER or "a browser")


def picture() -> str:
    """A 300 x 200 PNG (a few coloured blocks) as base64."""
    image = Image.new("RGB", (300, 200), "#3a6ea5")
    draw = ImageDraw.Draw(image)
    draw.rectangle([20, 20, 140, 120], fill="#f2c14e")
    draw.ellipse([170, 60, 280, 170], fill="#c8553d")
    out = io.BytesIO()
    image.save(out, "PNG")
    return base64.b64encode(out.getvalue()).decode()


ENGINE = """
const pages = [...document.querySelectorAll('.page')], frame = document.getElementById('frame');
const items = [...document.querySelectorAll('li')];
let at = 0, shown = 0, ran = false;
function go(n) { at = n; pages.forEach((p, i) => p.classList.toggle('on', i === n)); frame.classList.toggle('dark', n === 2);
                 location.hash = '#p' + (n + 1); }
const ctx = document.getElementById('cv').getContext('2d');
ctx.fillStyle = '#2a7f62'; ctx.fillRect(0, 0, 480, 320); ctx.fillStyle = '#f0c040'; ctx.fillRect(40, 40, 200, 120);
document.addEventListener('keydown', (e) => {
  if (e.key !== 'ArrowRight') return;
  if (at === 0 && shown < items.length) { items[shown++].classList.add('on'); return; }
  if (at === 1 && !ran) { ran = true; document.getElementById('status').textContent = 'Running'; return; }
  if (at < pages.length - 1) go(at + 1);
});
location.hash = '#p1';
"""


def probe_script(url: str, leave: bool = False) -> str:
    """Every way a page can try to reach ``url``: the fixture runs all of them and the tests prove none got there.
    ``leave`` adds the ones that take the page itself away (a download link, a form, a navigation), which end the run."""
    return f"""
const U = {json.dumps(url)};
const tries = [
  () => fetch(U + '/fetch'), () => fetch(U + '/post', {{method: 'POST', body: 'x'}}),
  () => {{ const r = new XMLHttpRequest(); r.open('GET', U + '/xhr'); r.send(); }},
  () => new WebSocket(U.replace('http', 'ws') + '/ws'), () => new EventSource(U + '/sse'),
  () => navigator.sendBeacon(U + '/beacon', 'x'), () => {{ new Image().src = U + '/img'; }},
  () => {{ const s = document.createElement('script'); s.src = U + '/script.js'; document.head.appendChild(s); }},
  () => {{ const l = document.createElement('link'); l.rel = 'stylesheet'; l.href = U + '/style.css'; document.head.appendChild(l); }},
  () => {{ const f = document.createElement('iframe'); f.src = U + '/frame'; document.body.appendChild(f); }},
  () => window.open(U + '/window'),
  () => fetch('https://deck.livedeck.invalid/other?token=secret'), () => {{ new Image().src = 'https://example.invalid/x.png?token=secret'; }},
];
if ({'true' if leave else 'false'}) tries.push(
  () => {{ const a = document.createElement('a'); a.href = U + '/file'; a.download = 'x'; a.click(); }},
  () => {{ const f = document.createElement('form'); f.action = U + '/form'; f.method = 'post'; document.body.appendChild(f); f.submit(); }},
  () => {{ location.href = U + '/navigate'; }});
for (const t of tries) {{ try {{ t(); }} catch (e) {{ /* refused is fine */ }} }}
"""


def fixture_html(probe: str = "") -> str:
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Fixture talk</title>
<style>
html, body {{ margin: 0; height: 100%; background: #1b1b1b; font-family: Helvetica, Arial, sans-serif; color: #102030; }}
#shell {{ position: fixed; inset: 0; display: flex; align-items: center; justify-content: center; }}
#frame {{ position: relative; width: 1280px; height: 720px; background: #ffffff; overflow: hidden; }}
#frame.dark {{ background: #0b1d2c; color: #f4f4f4; }}
.page {{ position: absolute; inset: 0; display: none; }}
.page.on {{ display: block; }}
.t {{ position: absolute; left: 80px; top: 60px; width: 1100px; margin: 0; font-size: 56px; font-weight: 700; line-height: 1.1; }}
.sub {{ position: absolute; left: 80px; top: 150px; width: 900px; margin: 0; font-size: 28px; color: #4a5a6a; }}
ul {{ position: absolute; left: 80px; top: 230px; width: 560px; margin: 0; padding: 0; list-style: none; font-size: 30px; line-height: 1.4; }}
li {{ visibility: hidden; }} li.on {{ visibility: visible; }}
#pic {{ position: absolute; left: 760px; top: 240px; width: 420px; height: 280px; }}
#art {{ position: absolute; left: 80px; top: 560px; width: 80px; height: 80px; }}
.code {{ position: absolute; left: 200px; top: 580px; width: 400px; margin: 0; font: 24px ui-monospace, Menlo, monospace; }}
#cv {{ position: absolute; left: 80px; top: 230px; width: 480px; height: 320px; }}
#status {{ position: absolute; left: 640px; top: 260px; width: 500px; margin: 0; font-size: 36px; font-weight: 700; }}
</style></head><body>
<div id="shell"><div id="frame">
 <section class="page on" id="p1"><h1 class="t">Fixture title</h1><p class="sub">A deck made for the importer's tests</p>
  <ul><li>First reveal</li><li>Second reveal</li><li>Third reveal</li></ul>
  <img id="pic" alt="" src="data:image/png;base64,{picture()}">
  <p class="code">plot_v3.py</p>
  <svg id="art" viewBox="0 0 80 80"><circle cx="40" cy="40" r="30" fill="#e07020" stroke="#102030" stroke-width="4"/></svg></section>
 <section class="page" id="p2"><h1 class="t">Second page</h1><canvas id="cv" width="480" height="320"></canvas>
  <p id="status">Waiting</p></section>
 <section class="page" id="p3"><h1 class="t">Last page</h1><p class="sub">Dark and plain</p></section>
</div></div>
<script>{probe}</script>
<script>{ENGINE}</script></body></html>
"""


class Listener:
    """A TCP listener on 127.0.0.1 that counts every connection made to it (the proof that nothing got out)."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(64)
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

    def wait_for(self, n: int, seconds: float = 3.0) -> bool:
        end = time.time() + seconds
        while self.connections < n and time.time() < end:
            time.sleep(0.02)
        return self.connections >= n

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self):
        self._stop.set()
        self._thread.join(2)
        self.sock.close()


@pytest.fixture
def listener():
    server = Listener()
    yield server
    server.close()


# ------------------------------------------------------------------------------------------ plain data, no browser ---
def scene(*items, hash="#a"):
    return {"hash": hash, "items": list(items)}


def text(key, words, box=(0, 0, 100, 20), **more):
    return dict({"kind": "text", "key": key, "text": words, "box": list(box), "path": [1, len(key)]}, **more)


def test_classify_tells_a_new_slide_a_step_a_live_change_and_nothing():
    a = scene(text("t", "Title"), text("x", "One"), text("y", "Two"))
    assert html_read.classify(a, a) == "none"
    assert html_read.classify(a, scene(*a["items"], text("z", "Three"))) == "step"          # more of the same stage
    assert html_read.classify(a, scene(a["items"][0], a["items"][1])) == "step"             # a reveal that hides something
    assert html_read.classify(a, scene(a["items"][0], a["items"][1], text("y", "Else"))) == "live"
    assert html_read.classify(a, scene(text("q", "Other"), text("r", "Page"), text("s", "Entirely"))) == "slide"
    more = scene(*a["items"], text("z", "Three"), hash="#b")
    assert html_read.classify(a, more) == "slide"                                           # the address says so
    assert html_read.classify(a, scene(*a["items"], hash="#b")) == "none"                   # nothing to see: not a slide


def test_the_pixels_of_a_canvas_are_not_what_a_slide_is_made_of():
    def canvas(sha):
        return {"kind": "raster", "key": "c", "element": "canvas", "file": sha, "box": [0, 0, 10, 10], "path": [1]}
    a, b = scene(text("t", "Title"), canvas("aaaa")), scene(text("t", "Title"), canvas("bbbb"))
    assert html_read._content(a) == html_read._content(b)
    assert html_read._signature(a) == html_read._signature(b) and html_read.classify(a, b) == "none"


def test_merge_gives_each_element_the_press_that_shows_it_and_the_one_that_hides_it():
    first = scene(text("t", "Title", path=[1]), text("x", "One", path=[2]))
    second = scene(text("t", "Title", path=[1]), text("x", "One", path=[2]), text("y", "Two", path=[3]))
    third = scene(text("t", "Title", path=[1]), text("y", "Two", path=[3]), text("x", "One!", path=[2]))
    got = [(e["item"]["text"], e["step"], e["until"]) for e in html_build.merge([first, second, third])]
    assert got == [("Title", 1, None), ("One", 1, 3), ("One!", 3, None), ("Two", 2, None)]


def test_the_sandbox_refuses_everything_but_the_page_itself():
    assert htmlrender.DOCUMENT_URL.startswith("https://") and htmlrender.DOCUMENT_URL.endswith(".invalid/deck.html")
    for directive in ("connect-src data: blob:", "frame-src 'none'", "form-action 'none'", "object-src 'none'"):
        assert directive in htmlrender.CSP
    assert "http:" not in htmlrender.CSP and "https:" not in htmlrender.CSP and "ws:" not in htmlrender.CSP


def test_a_folder_that_holds_a_deck_is_refused_before_the_page_is_run(tmp_path: Path):
    out = tmp_path / "deck"
    out.mkdir()
    (out / "deck.yaml").write_text("livedeck: 1\nslides: []\n")
    page = tmp_path / "talk.html"
    page.write_text("<!doctype html><title>x</title><script>throw new Error('must not run')</script>")
    with pytest.raises(importer.ImportFailed, match="holds a deck already"):
        importer.import_file(page, out)
    assert (out / "deck.yaml").read_text() == "livedeck: 1\nslides: []\n" and sorted(p.name for p in out.iterdir()) == ["deck.yaml"]


def test_an_unknown_kind_of_file_is_refused_and_the_message_names_html(tmp_path: Path):
    other = tmp_path / "talk.txt"
    other.write_text("x")
    with pytest.raises(importer.ImportFailed, match=r"HTML deck"):
        importer.import_file(other, tmp_path / "deck")
    with pytest.raises(importer.ImportFailed, match=r"HTML deck"):
        importer.import_file(tmp_path, tmp_path / "deck")


def test_without_a_browser_the_import_says_so(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIVEDECK_CHROME", str(tmp_path / "no-such-browser"))
    page = tmp_path / "talk.html"
    page.write_text("<!doctype html><title>x</title>")
    with pytest.raises(importer.ImportFailed, match="needs Chrome"):
        importer.import_file(page, tmp_path / "deck")
    assert not (tmp_path / "deck").exists()


# ------------------------------------------------------------------------------------------------ with a browser ---
@needs_browser
def test_a_page_that_tries_every_way_out_reaches_nothing(listener):
    """The proof: a listener on 127.0.0.1 counts connections while the page tries fetch, XHR, WebSocket, EventSource, a
    beacon, a picture, a script, a stylesheet, a frame, a window, a download, a form and a navigation, all aimed at it."""
    with socket.create_connection(("127.0.0.1", listener.port), timeout=3):
        pass                                                                    # the control: the listener does count
    assert listener.wait_for(1)
    for leave in (False, True):
        page = fixture_html(probe_script(listener.url, leave)).encode()
        with htmlrender.Sandbox() as sb:
            sb.load(page)
            sb.advance(5000)
            sb.settle()
            sb.pump(0.5)
            reached = sb.reached()
        time.sleep(0.3)
        assert listener.connections == 1                                        # only the control: nothing the page did arrived
        assert listener.url in reached                                          # refused, not just unnoticed
        assert leave or {"ws://127.0.0.1:%d" % listener.port, "https://example.invalid"} <= set(reached)   # (a page that left has no list)
        assert not any("token" in u or "/" in u.split("://", 1)[-1] for u in reached)   # origins only: no path, no token


@needs_browser
def test_time_and_chance_are_the_importers():
    page = b"<!doctype html><title>t</title><script>window.hits = []; setTimeout(() => hits.push('t'), 5000); " \
           b"setInterval(() => hits.push('i'), 2000); requestAnimationFrame(() => hits.push('f'));</script>"
    got = []
    for _ in range(2):
        with htmlrender.Sandbox() as sb:
            sb.load(page)
            first = sb.eval("[Math.random(), Date.now(), performance.now(), hits.join('')]")
            sb.advance(3000)
            second = sb.eval("hits.join('')")
            got.append((first, second))
    assert got[0] == got[1]
    assert got[0][0][3] == "f" and "i" in got[0][1] and "t" not in got[0][1]  # 5 s have not passed (about 0.7 + 3 s)


@pytest.fixture(scope="module")
def imported(tmp_path_factory):
    """The fixture deck, probing the way out the whole time, imported once: (page, deck folder, report, listener)."""
    root = tmp_path_factory.mktemp("html")
    server = Listener()
    page = root / "talk.html"
    page.write_text(fixture_html(probe_script(server.url)), encoding="utf-8")
    try:
        report = importer.import_file(page, root / "deck")
    finally:
        server.close()
    return page, root / "deck", report, server


def slides_of(folder: Path) -> dict:
    return {s["id"]: s for s in Deck.load(folder).plain()["slides"]}


@needs_browser
def test_the_import_made_a_deck_that_checks_clean_and_reached_nothing(imported):
    page, folder, report, server = imported
    deck = Deck.load(folder)
    assert not [f for f in deck.findings if f.level == "error"]
    assert report["kind"] == "html" and report["slides"] == 3 and report["counts"]["steps"] == 3
    assert server.connections == 0 and server.url in report["html"]["refused"]
    for name in ("deck.yaml", "theme.yaml"):
        assert not re.search(r"https?://|127\.0\.0\.1|example\.invalid", (folder / name).read_text())


@needs_browser
def test_the_three_pages_become_three_free_slides_with_their_titles(imported):
    _, folder, _, _ = imported
    slides = slides_of(folder)
    assert list(slides) == ["fixture-title", "second-page", "last-page"]
    assert [s["template"] for s in slides.values()] == ["free"] * 3
    assert [s["title"] for s in slides.values()] == ["Fixture title", "Second page", "Last page"]


@needs_browser
def test_the_reveals_are_steps_in_the_order_they_came(imported):
    _, folder, _, _ = imported
    extras = {e["text"]: e for e in slides_of(folder)["fixture-title"]["extras"] if e["type"] == "text"}
    assert "step" not in extras["A deck made for the importer's tests"]
    assert [extras[w].get("step") for w in ("First reveal", "Second reveal", "Third reveal")] == [2, 3, 4]


@needs_browser
def test_a_big_picture_is_a_figure_and_svg_art_is_an_image_extra(imported):
    _, folder, _, _ = imported
    first = slides_of(folder)["fixture-title"]
    (figure,) = first["figures"]
    assert (folder / figure["src"]).is_file() and first["boxes"][figure["id"]][2] == pytest.approx(315, abs=1)   # 420 px at 0.75
    (art,) = [e for e in first["extras"] if e["type"] == "image"]
    assert art["src"].endswith(".svg") and (folder / art["src"]).read_text().lstrip().startswith("<svg")


@needs_browser
def test_a_monospace_stack_is_set_in_the_vendored_monospace_face(imported):
    _, folder, report, _ = imported
    extras = {e["text"]: e for e in slides_of(folder)["fixture-title"]["extras"] if e["type"] == "text"}
    assert extras["plot_v3.py"]["style"]["family"] == "mono" and "family" not in extras["First reveal"]["style"]
    assert list(report["substituted"].values()) == ["Liberation Mono"]
    resolved = [e for e in Deck.load(folder).resolved()["slides"][0]["elements"] if e.get("text") == "plot_v3.py"]
    assert resolved and resolved[0]["style"]["font"] == "Liberation Mono"


def test_liberation_mono_is_vendored_with_its_licence_and_the_stage_loads_it():
    from livedeck import guide
    fonts = guide.WEB / "fonts"
    for face in ("Regular", "Bold", "Italic", "BoldItalic"):
        assert (fonts / f"LiberationMono-{face}.ttf").stat().st_size > 100_000
        assert f"LiberationMono-{face}.ttf" in (guide.WEB / "css" / "stage.css").read_text()
    assert "SIL OPEN FONT LICENSE Version 1.1" in (fonts / "OFL-Liberation.txt").read_text()
    assert "Liberation Mono" in (fonts / "NOTICE.md").read_text()


@needs_browser
def test_a_live_change_keeps_the_opening_state_and_says_what_was_lost(imported):
    _, folder, report, _ = imported
    second = slides_of(folder)["second-page"]
    assert [e["text"] for e in second["extras"] if e["type"] == "text"] == ["Waiting"]          # how it opens, not "Running"
    assert "Live part" in second["notes"] and "Running" in second["notes"] and "not imported" in second["notes"]
    assert any(sid == "second-page" and "in place" in message for sid, message in report["messages"])
    assert [f["id"] for f in second["figures"]] == ["canvas"]                                   # the canvas, as a picture
    assert report["dropped"].get("picture of a canvas") == 1


@needs_browser
def test_a_dark_page_gives_its_slide_a_background_and_a_light_title(imported):
    _, folder, _, _ = imported
    last = slides_of(folder)["last-page"]
    assert last["background"].lower() == "#0b1d2c" and last["styles"]["title"]["color"].lower() == "#f4f4f4"


@needs_browser
def test_the_same_page_gives_the_same_deck(imported, tmp_path: Path):
    page, folder, _, _ = imported
    other = tmp_path / "again"
    importer.import_file(page, other)

    def files(root: Path) -> dict:
        got = {}
        for path in sorted(p for p in root.rglob("*") if p.is_file() and p.name != "CLAUDE.md"):
            data = path.read_bytes()
            if path.name == "figure.yaml":
                data = re.sub(rb"(?m)^added:.*$", b"", data)                  # the one thing that is the time of the run
            got[str(path.relative_to(root))] = data
        return got

    a, b = files(folder), files(other)
    assert a.keys() == b.keys() and a == b


@needs_browser
def test_importing_into_the_same_folder_again_is_refused_and_changes_nothing(imported):
    page, folder, _, _ = imported
    before = (folder / "deck.yaml").read_bytes()
    with pytest.raises(importer.ImportFailed, match="holds a deck already"):
        importer.import_file(page, folder)
    assert (folder / "deck.yaml").read_bytes() == before


@needs_browser
def test_a_page_with_no_slide_shaped_box_says_how_to_name_one(tmp_path: Path):
    page = tmp_path / "plain.html"
    page.write_text("<!doctype html><title>x</title><body><p>Just a paragraph.</p></body>")
    with pytest.raises(importer.ImportFailed, match=r"--stage"):
        importer.import_file(page, tmp_path / "deck")
    assert not (tmp_path / "deck").exists()


@needs_browser
def test_a_page_that_navigates_away_is_refused_with_that_said(tmp_path: Path, listener):
    page = tmp_path / "leaves.html"
    page.write_text(f"<!doctype html><title>x</title><div style='width:1280px;height:720px'></div>"
                    f"<script>location.href = {json.dumps(listener.url + '/next')}</script>")
    with pytest.raises(importer.ImportFailed, match="navigated away"):
        importer.import_file(page, tmp_path / "deck")
    assert listener.connections == 0 and not (tmp_path / "deck").exists()


@needs_browser
def test_a_picture_sits_where_object_position_puts_it(tmp_path: Path):
    """A 300 x 200 picture contained in a 600 x 500 px box and pinned to its top (`object-position: 50% 0%`) is drawn at the
    top of the box, not centred in it."""
    page = tmp_path / "talk.html"
    page.write_text(f"<!doctype html><title>x</title><body style='margin:0;background:#222'><div id='frame' style='position:relative;"
                    f"width:1280px;height:720px;background:#fff;margin:20px auto'><h1 style='position:absolute;left:60px;top:20px;"
                    f"margin:0;font-size:48px'>Pinned</h1><img src='data:image/png;base64,{picture()}' style='position:absolute;left:100px;"
                    f"top:200px;width:600px;height:500px;object-fit:contain;object-position:50% 0%'></div></body>")
    importer.import_file(page, tmp_path / "deck")
    (slide,) = slides_of(tmp_path / "deck").values()
    (fig,) = slide["figures"]
    x, y, w, h = slide["boxes"][fig["id"]]
    assert (x, y, w, h) == pytest.approx((75, 150, 450, 300), abs=0.6)         # 600 x 400 drawn, from the box's top (200 px = 150 pt)


@needs_browser
def test_key_is_the_key_pressed_to_advance(tmp_path: Path):
    page = tmp_path / "talk.html"
    page.write_text(fixture_html(), encoding="utf-8")
    report = importer.import_file(page, tmp_path / "deck", key="ArrowLeft")       # this deck does nothing for it
    assert report["slides"] == 1 and report["counts"]["steps"] == 0


@needs_browser
def test_stage_names_the_box_when_the_page_has_several(tmp_path: Path):
    page = tmp_path / "talk.html"
    page.write_text(fixture_html(), encoding="utf-8")
    report = importer.import_file(page, tmp_path / "deck", stage="#frame")
    assert report["slides"] == 3
    with pytest.raises(importer.ImportFailed, match="no element matches"):
        importer.import_file(page, tmp_path / "other", stage="#nothing")


@needs_browser
def test_the_command_prints_what_was_kept_and_what_was_not(tmp_path: Path, capsys):
    page = tmp_path / "talk.html"
    page.write_text(fixture_html(), encoding="utf-8")
    cli.main(["import", str(page), "-o", str(tmp_path / "deck")])
    out = capsys.readouterr().out
    assert "3 slides (all free), 3 steps from 9 presses" in out
    assert "1 SVG picture and" in out and "2 pictures as figures" in out
    assert "a note on 1 slide that holds a live part" in out and "1 x picture of a canvas" in out
    assert "the page reached for no address, every request refused" in out and "0 finding(s), 0 error(s)" in out
    assert "slide      second-page: advancing changed text in place" in out
    assert (tmp_path / "deck" / "CLAUDE.md").exists()


@needs_browser
def test_single_side_border_emits_no_empty_ghost_rect_and_figures_keep_look(tmp_path: Path):
    """A container with only a single-side border emits the border bar without an invisible empty rect, and a figure
    preserves its rounded corners, drop shadow, and opacity."""
    page = tmp_path / "talk.html"
    page.write_text(
        f"<!doctype html><title>x</title><body style='margin:0;background:#222'>"
        f"<div id='frame' style='position:relative;width:1280px;height:720px;background:#fff'>"
        f"<div style='position:absolute;left:60px;top:60px;width:400px;height:140px;border-top:4px solid #12604d'>"
        f"<h1 style='margin:16px 0 0;font-size:36px'>Card</h1></div>"
        f"<img src='data:image/png;base64,{picture()}' style='position:absolute;left:60px;top:240px;width:400px;height:260px;"
        f"border-radius:16px;box-shadow:0 8px 20px rgba(0,0,0,0.25);opacity:0.8'>"
        f"</div></body>",
        encoding="utf-8",
    )
    importer.import_file(page, tmp_path / "deck")
    (slide,) = slides_of(tmp_path / "deck").values()
    ghosts = [e for e in slide.get("extras") or [] if e.get("type") == "rect" and not e.get("fill") and not e.get("stroke") and not e.get("shadow")]
    assert ghosts == []
    (fig,) = slide["figures"]
    assert fig.get("radius") and fig.get("shadow") and fig.get("opacity") == pytest.approx(0.8, abs=0.02)
