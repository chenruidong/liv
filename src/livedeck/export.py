"""PDF export, page snapshots and the measured page model, through one-shot headless Chrome against the server.

``export_pdf`` prints ``/print`` (a static page: the deck JSON is inlined, nothing stays connected) and rewrites the
two PDF dates so the same deck exports byte-identically on the same machine.  ``snapshot_layout`` loads ``/snapshot``
with ``--dump-dom`` and reads the measured page model out of ``<pre id="layout">``.  ``shot`` screenshots one slide.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import urlencode

from . import chrome

FIXED_DATE = b"D:20260101000000Z"


def fix_dates(pdf: Path) -> int:
    """Replace Chrome's CreationDate/ModDate with a constant (same length, so offsets stay valid); returns the count."""
    data = pdf.read_bytes()
    pattern = re.compile(rb"/(CreationDate|ModDate)\s*\(D:\d{14}[^)]*\)")
    count = 0

    def sub(m):
        nonlocal count
        count += 1
        original = m.group(0)
        replacement = b"/" + m.group(1) + b" (" + FIXED_DATE + b")"
        return replacement.ljust(len(original), b" ") if len(replacement) <= len(original) else original

    out = pattern.sub(sub, data)
    if count:
        pdf.write_bytes(out)
    return count


def print_url(base: str, steps: str = "all", appendix: bool = True, slides: list[str] | None = None, handout: bool = False) -> str:
    params = {"steps": steps, "appendix": "1" if appendix else "0"}
    if slides:
        params["slides"] = ",".join(slides)
    return f"{base}/{'handout' if handout else 'print'}?{urlencode(params)}"


def export_pdf(base: str, out: Path, steps: str = "all", appendix: bool = True, slides: list[str] | None = None,
               handout: bool = False) -> dict:
    """Print the deck served at ``base`` (``http://127.0.0.1:PORT``) to ``out``; returns {pdf, seconds, pages?}."""
    out = Path(out)
    started = time.time()
    chrome.print_pdf(print_url(base, steps, appendix, slides, handout), out)
    fix_dates(out)
    result = {"pdf": str(out), "seconds": round(time.time() - started, 2), "bytes": out.stat().st_size}
    try:
        result["pages"] = len(chrome.page_sizes(out))
    except Exception:                                   # noqa: BLE001 - pypdf is optional
        pass
    return result


def dump_dom(url: str, timeout: float = 120.0) -> str:
    exe = chrome.find_browser()
    command = [exe, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--hide-scrollbars",
               "--virtual-time-budget=10000", "--dump-dom", url]
    run = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    if run.returncode != 0:
        raise RuntimeError(f"Chrome --dump-dom failed (exit {run.returncode}): {run.stderr.strip()[-400:]}")
    return run.stdout


def snapshot_layout(base: str) -> dict:
    """The measured page model of every slide at scale 1 (see docs/CONTRACT.md §4)."""
    html = dump_dom(f"{base}/snapshot")
    m = re.search(r'<pre id="layout"[^>]*>(.*?)</pre>', html, re.S)
    if not m:
        raise RuntimeError("the snapshot page produced no layout block")
    text = m.group(1)
    text = text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    return json.loads(text)


def shot(base: str, out: Path, slide: str, step: int = 1, scale: float = 2.0, timeout: float = 120.0) -> Path:
    """Screenshot one slide at one step into ``out`` (PNG), ``scale`` x 960 by ``scale`` x 540 pixels."""
    exe = chrome.find_browser()
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    w, h = int(round(1280 * scale)), int(round(720 * scale))
    url = f"{base}/print?{urlencode({'slides': slide, 'steps': 'one', 'step': step, 'fit': '1', 'scale': scale})}"
    command = [exe, "--headless=new", "--disable-gpu", "--no-first-run", "--hide-scrollbars", "--virtual-time-budget=10000",
               f"--window-size={w},{h}", f"--screenshot={out}", url]
    run = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    if run.returncode != 0 or not out.exists():
        raise RuntimeError(f"Chrome screenshot failed (exit {run.returncode}): {run.stderr.strip()[-400:]}")
    return out
