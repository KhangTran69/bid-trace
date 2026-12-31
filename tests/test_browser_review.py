import csv
import os
import socket
from pathlib import Path
from threading import Thread
from time import monotonic, sleep

import pytest
import uvicorn

from app.config import Settings
from app.main import create_app

pytestmark = pytest.mark.skipif(
    os.environ.get("BIDTRACE_BROWSER_TEST") != "1",
    reason="set BIDTRACE_BROWSER_TEST=1 to run the Chromium review",
)


@pytest.fixture
def bidtrace_url(database_url, clean_database, tmp_path):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        app = create_app(
            Settings(
                database_url=database_url,
                upload_dir=tmp_path / "uploads",
                allowed_review_origins=(url,),
                auth_enabled=False,
            )
        )
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 10
            while thread.is_alive() and not server.started and monotonic() < deadline:
                sleep(0.02)
            assert server.started, "BidTrace did not start on its test port."
            yield url
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive(), "BidTrace did not stop after the browser test."


def test_browser_import_correct_approve_and_export(bidtrace_url, fixtures_dir):
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.goto(bidtrace_url)
        page.get_by_label("Project name").fill("Synthetic Browser Review")
        page.get_by_label("Vendor name").fill("Demo Concrete")
        page.get_by_label("Bid file").set_input_files(Path(fixtures_dir) / "bid-demo.csv")
        page.get_by_role("button", name="Import for review").click()
        expect(page.get_by_role("heading", name="Synthetic Browser Review")).to_be_visible()
        export = page.get_by_role("link", name="Export approved CSV")
        expect(export).to_have_count(0)

        first_item = page.get_by_role("article", name="Item 1")
        first_item.get_by_label("Quantity").fill("13")
        first_item.get_by_role("button", name="Save correction").click()
        expect(first_item.get_by_label("Quantity")).to_have_value("13.000")
        expect(first_item.get_by_text("Extracted: Concrete pour", exact=False)).to_contain_text(
            "12.000"
        )
        first_item.get_by_role("button", name="Approve item").click()
        expect(page.get_by_text("1/2 approved")).to_be_visible()
        expect(export).to_have_count(0)
        second_item = page.get_by_role("article", name="Item 2")
        second_item.get_by_role("button", name="Approve item").click()
        expect(page.get_by_text("2/2 approved")).to_be_visible()

        with page.expect_download() as download:
            export.click()
        with download.value.path().open(encoding="utf-8", newline="") as csv_file:
            rows = list(csv.DictReader(csv_file))
        reviewed_values = [
            (row["description"], row["quantity"], row["amount"], row["source_locator"])
            for row in rows
        ]
        assert reviewed_values == [
            ("Concrete pour", "13.000", "1891.50", "row:2"),
            ("Rebar installation", "850.000", "2040.00", "row:3"),
        ]
        browser.close()
