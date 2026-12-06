"""Read an HTML deck by running it as an audience would: the reader half of ``livedeck import FILE.html``.

``read`` loads the file in the sandbox (htmlrender.py: nothing it runs reaches anything outside the browser), finds the
stage (the box that shows one slide), and presses the key that advances the deck, over and over, until presses change
nothing.  After every press it reads the stage (``web/import/extract.js``) and decides what the press was:

* **a new slide**: the page's address changed (a deck that names its slides in the hash), or less than half of what the
  stage showed is still there (same place, same text, same picture);
* **a step**: the stage shows the same things and more, or the same things and fewer, in the same places (a reveal);
* **live behaviour**: text that is still where it was says something else now (a demo that started, a counter that
  changed): not a step, and the importer says so;
* **nothing**: no visible change (a press the deck swallowed, or the end).

The reader knows no deck's names (no ``SLIDES``, no ``show()``): a stage, a key, and what is visible.  What it returns,
a :class:`HtmlDeck`, is plain data (every slide's scenes: items at boxes in pt, with their pictures kept apart), so
html_build.py, which turns it into a deck, needs no browser.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote_to_bytes

from .chrome import ChromeNotFound
from .htmlrender import Sandbox, SandboxError

EXTRACT_JS = Path(__file__).with_name("web") / "import" / "extract.js"
MAX_FILE = 256 << 20
"""A file larger than this is not read."""
MAX_PRESSES = 3000
MAX_STEPS = 60
"""A slide that takes more presses than this to finish stops there (the rest is not imported, and the report says so)."""
LEAF = ("text", "image", "svg", "raster")
SUFFIXES = {"image/png": ".png", "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/webp": ".webp", "image/gif": ".gif",
            "image/svg+xml": ".svg"}


class ReadFailed(RuntimeError):
    """The page could not be run, or no stage was found."""


@dataclass
class HtmlSlide:
    index: int
    address: str
    states: list = field(default_factory=list)       # scenes, the first as the slide arrives, then one per step
    live: list = field(default_factory=list)         # what live behaviour a press showed: [(press, what changed)]
    presses: int = 0                                 # presses that moved within the slide (steps, live, nothing)
    truncated: bool = False


@dataclass
class HtmlDeck:
    path: Path
    title: str
    stage: dict
    slides: list
    files: dict                                      # sha256 -> (suffix, bytes) of every picture
    refused: list                                    # origins the page reached for (all refused, never a path)
    messages: list                                   # errors the page logged
    presses: int = 0
    dead_presses: int = 0


def _signature(scene: dict) -> str:
    """The stage as a string, without the pixels of what is drawn on a canvas (it may move by itself)."""
    return json.dumps([{k: v for k, v in it.items() if not (k == "file" and it["kind"] == "raster")} for it in scene["items"]],
                      sort_keys=True, separators=(",", ":"))


def _content(scene: dict) -> dict:
    """What a slide is made of for telling slides apart: leaf key -> its text, picture or element (a canvas's pixels are
    not content: it may draw itself)."""
    return {it["key"]: str(it.get("text") or (it.get("element") if it["kind"] == "raster" else it.get("file")) or it.get("element") or "")
            for it in scene["items"] if it["kind"] in LEAF}


def classify(prev: dict, new: dict) -> str:
    """What a press that changed the stage was: ``slide``, ``step`` or ``live`` (``none`` when nothing changed)."""
    if _signature(prev) == _signature(new):
        return "none"
    if new["hash"] != prev["hash"]:
        return "slide"
    a, b = _content(prev), _content(new)
    if a:
        same = sum(1 for k, v in a.items() if b.get(k) == v)
        if same / len(a) < 0.5:
            return "slide"
    if any(k in b and b[k] != v for k, v in a.items()):
        return "live"                                # a text that is still there says something else
    return "step"


def _decode_data_url(url: str) -> tuple[str, bytes] | None:
    m = re.match(r"data:([^;,]*)((?:;[^;,]*)*),(.*)$", url, re.S)
    if not m:
        return None
    mime, params, body = m.group(1).lower() or "text/plain", m.group(2), m.group(3)
    try:
        data = base64.b64decode(body) if ";base64" in params else unquote_to_bytes(body)
    except ValueError:
        return None
    suffix = SUFFIXES.get(mime)
    return (suffix, data) if suffix else None


class _Reader:
    def __init__(self, sandbox: Sandbox):
        self.sb = sandbox
        self.files: dict[str, tuple[str, bytes]] = {}
        self.asset_sha: dict[int, str | None] = {}

    def keep(self, suffix: str, data: bytes) -> str:
        sha = hashlib.sha256(data).hexdigest()
        self.files.setdefault(sha, (suffix, data))
        return sha

    def scene(self) -> dict:
        scene = self.sb.eval("__ld.scene()")
        for item in scene["items"]:
            if item.get("asset") is not None:
                i = item["asset"]
                if i not in self.asset_sha:
                    got = self.sb.eval(f"__ld.asset({int(i)})")
                    if got["kind"] == "svg":
                        self.asset_sha[i] = self.keep(".svg", got["value"].encode("utf-8"))
                    else:
                        decoded = _decode_data_url(got["value"])
                        self.asset_sha[i] = self.keep(*decoded) if decoded else None
                sha = self.asset_sha[i]
                item.pop("asset")
                if sha:
                    item["file"] = sha
                else:
                    item["kind"], item["element"] = "raster", "img"
                    item["raster"] = True
            if item["kind"] == "raster" or item.get("raster"):
                self.capture(item)
        scene["items"] = [it for it in scene["items"] if it.get("file") or it["kind"] not in ("image", "raster", "svg")]
        return scene

    def capture(self, item: dict) -> None:
        """A picture of what only a picture can carry: the element alone on a transparent page, at 2 pixels per CSS pixel."""
        rect = self.sb.eval(f"__ld.isolate({json.dumps(item['key'])})")
        try:
            if not rect or rect[2] < 1 or rect[3] < 1:
                item["capture"] = False
                return
            png = self.sb.screenshot(clip=tuple(rect), scale=2.0, transparent=True)
            item["file"] = self.keep(".png", png)
            item["kind"] = "image" if item["kind"] != "raster" else "raster"
            item.pop("raster", None)
        finally:
            self.sb.eval("__ld.release()")


def _left(sb: Sandbox) -> str:
    """Why there is nothing to read when the page has navigated away from itself (to an address that was refused), else ''."""
    try:
        gone = sb.eval("location.protocol") == "chrome-error:"
    except SandboxError:
        gone = False
    return ("the page navigated away from itself to an address that is refused here (a link, a form or location.href), "
            "so there is nothing left to read") if gone else ""


def read(path: Path, stage: str | None = None, key: str = "ArrowRight", log=None, sandbox: Sandbox | None = None,
         observe=None) -> HtmlDeck:
    """Run the HTML file at ``path`` and read its slides (see the module docstring).  ``stage`` is a CSS selector for the
    box that shows a slide (found by its proportions when absent); ``key`` advances the deck.  ``log(text)`` is told of
    progress; ``observe(sandbox, slide, state, scene)`` is called while the page shows each state that is kept (slide number and
    state number from 1), for a caller that wants to look at the original there (a screenshot to compare the import with)."""
    path = Path(path)
    size = path.stat().st_size
    if size > MAX_FILE:
        raise ReadFailed(f"{path.name} is {size >> 20} MB: too large to read")
    html = path.read_bytes()
    say = log or (lambda text: None)
    own = sandbox is None
    try:
        sb = sandbox or Sandbox()
    except (SandboxError, ChromeNotFound) as error:
        raise ReadFailed(f"{error}: reading an HTML deck needs Chrome or Chromium (set LIVEDECK_CHROME to its path)") from None
    try:
        try:
            sb.load(html)
            if _left(sb):
                raise ReadFailed(_left(sb))
            sb.eval(EXTRACT_JS.read_text(encoding="utf-8"))
            if not sb.eval(f"__ld.findStage({json.dumps(stage)})"):
                raise ReadFailed((f"no element matches {stage!r}" if stage else
                                  "no box with a slide's proportions (16:9, 16:10, 4:3) is on the page: name the box that shows a "
                                  "slide with --stage SELECTOR"))
            info = sb.eval("__ld.stageInfo()")
            title = sb.eval("document.title") or path.stem
            reader = _Reader(sb)
            slides: list[HtmlSlide] = []
            scene = reader.scene()
            current = HtmlSlide(1, scene["hash"], [scene])
            slides.append(current)
            if observe:
                observe(sb, 1, 1, scene)
            say(f"stage {info['tag']}{'#' + info['id'] if info['id'] else ''}, {round(info['rect'][2])} x {round(info['rect'][3])} px")
            dead = presses = dead_total = 0
            while presses < MAX_PRESSES:
                presses += 1
                sb.advance(2000)                      # a deck that makes a press wait (a demo that must run first) is waited out
                sb.press(key)
                sb.settle()
                new = reader.scene()
                kind = classify(scene, new)
                if kind == "none":
                    dead += 1
                    dead_total += 1
                    current.presses += 1
                elif kind == "slide":
                    dead = 0
                    current = HtmlSlide(len(slides) + 1, new["hash"], [new])
                    slides.append(current)
                    say(f"slide {current.index}")
                    if observe:
                        observe(sb, current.index, 1, new)
                elif kind == "live":
                    dead += 1
                    current.presses += 1
                    before, after = _content(scene), _content(new)
                    changed = [after[k] for k, v in before.items() if k in after and after[k] != v and after[k]]
                    current.live.append((current.presses, changed[:3]))
                else:
                    dead = 0
                    current.presses += 1
                    if len(current.states) >= MAX_STEPS:
                        current.truncated = True
                    else:
                        current.states.append(new)
                        if observe:
                            observe(sb, current.index, len(current.states), new)
                scene = new
                if dead >= 3:
                    break
            else:
                raise ReadFailed(f"the deck was still advancing after {MAX_PRESSES} presses")
            return HtmlDeck(path, title, info, slides, reader.files, sb.reached(),
                            [m for m in dict.fromkeys(sb.messages) if m], presses, dead_total)
        except SandboxError as error:
            raise ReadFailed(_left(sb) or str(error)) from None
    finally:
        if own:
            sb.close()
