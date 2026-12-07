import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


@pytest.fixture(scope="session")
def chromium():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except sync_api.Error as error:
            try:                                          # no Playwright download: drive the Google Chrome already installed
                browser = p.chromium.launch(channel="chrome")
            except sync_api.Error:
                pytest.skip(f"Playwright's Chromium is not installed: {str(error).splitlines()[0]}")
        yield browser
        browser.close()

