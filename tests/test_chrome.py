"""The headless-Chrome exporter prints a two-slide page as two 960 x 540 pt pages."""
from pathlib import Path

import pytest

from livedeck import chrome

HTML = """<!doctype html><html><head><meta charset="utf-8"><style>
@page { size: 960pt 540pt; margin: 0; } html, body { margin: 0; }
.slide { width: 960pt; height: 540pt; position: relative; overflow: hidden; break-after: page; }
.slide:last-child { break-after: auto; }
</style></head><body><section class="slide">one</section><section class="slide">two</section></body></html>"""


def test_print_two_pages(tmp_path: Path):
    try:
        browser = chrome.find_browser()
    except chrome.ChromeNotFound as error:
        pytest.skip(str(error))
    page = tmp_path / "deck.html"
    page.write_text(HTML)
    out = tmp_path / "deck.pdf"
    seconds = chrome.print_pdf(page.as_uri(), out, browser=browser)
    assert out.exists() and seconds < 60
    pytest.importorskip("pypdf")
    assert chrome.page_sizes(out) == [(960.0, 540.0), (960.0, 540.0)]
