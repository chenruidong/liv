"""Print a page to PDF with a headless Chromium-family browser already on the machine (no download, no SDK).

The editor's print view lays every slide out as one 960 x 540 pt page (@page size, zero margin), so the PDF is exactly
what the browser shows.  ``find_browser`` looks for Google Chrome, Chromium, Edge or Brave on macOS, Linux and Windows,
then for Playwright's Chromium; ``print_pdf`` runs it once per export (about 2-5 s, most of it process start-up).
"""
from __future__ import annotations

import glob
import os
import platform
import shutil
import subprocess
import time
from pathlib import Path

MAC_APPS = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
]
LINUX_BINARIES = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "brave-browser"]
WINDOWS_APPS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
]


class ChromeNotFound(RuntimeError):
    pass


def playwright_chromium() -> str | None:
    """The Chromium Playwright installed (``playwright install chromium``), if any."""
    home = Path.home()
    roots = [home / "Library" / "Caches" / "ms-playwright", home / ".cache" / "ms-playwright",
             Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"]
    patterns = ["chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium", "chromium-*/chrome-linux/chrome",
                "chromium-*/chrome-win/chrome.exe"]
    for root in roots:
        for pattern in patterns:
            hits = sorted(glob.glob(str(root / pattern)))
            if hits:
                return hits[-1]
    return None


def find_browser() -> str:
    """Path of a Chromium-family browser; ``LIVEDECK_CHROME`` overrides the search."""
    override = os.environ.get("LIVEDECK_CHROME")
    if override:
        if Path(override).exists():
            return override
        raise ChromeNotFound(f"LIVEDECK_CHROME={override!r} does not exist")
    system = platform.system()
    candidates = MAC_APPS if system == "Darwin" else WINDOWS_APPS if system == "Windows" else []
    for path in candidates:
        if Path(path).exists():
            return path
    for name in LINUX_BINARIES:
        found = shutil.which(name)
        if found:
            return found
    found = playwright_chromium()
    if found:
        return found
    raise ChromeNotFound("no Chrome, Chromium, Edge or Brave found; install one, run `playwright install chromium`, "
                         "or set LIVEDECK_CHROME to the browser binary")


def print_pdf(url: str, out: Path, timeout: float = 120.0, browser: str | None = None) -> float:
    """Print ``url`` to ``out`` with headless Chrome; returns the seconds it took.  The page decides its size via @page."""
    exe = browser or find_browser()
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    started = time.time()
    # No --user-data-dir: a fresh profile makes Chrome 141 hang in headless print mode on macOS (tested 2026-10-06).
    command = [exe, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--hide-scrollbars",
               "--no-pdf-header-footer", "--virtual-time-budget=10000",     # fonts and images finish loading before the print
               f"--print-to-pdf={out}", url]
    run = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    if run.returncode != 0 or not out.exists():
        tail = "\n".join((run.stderr or run.stdout).strip().splitlines()[-6:])
        raise RuntimeError(f"Chrome did not write {out} (exit {run.returncode}):\n{tail}")
    return time.time() - started


def page_sizes(pdf: Path) -> list[tuple[float, float]]:
    """(width, height) in points of every page; needs pypdf (the [pdf] extra)."""
    from pypdf import PdfReader
    return [(float(p.mediabox.width), float(p.mediabox.height)) for p in PdfReader(str(pdf)).pages]
