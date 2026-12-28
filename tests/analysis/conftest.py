import shutil
from pathlib import Path

import pytest


@pytest.fixture
def review_browser():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as driver:
        chromium = shutil.which("chromium") or driver.chromium.executable_path
        if not Path(chromium).is_file():
            pytest.skip("Chromium is required for the browser regression")
        with driver.chromium.launch(executable_path=chromium, args=["--no-sandbox"]) as browser:
            yield browser, playwright.expect
