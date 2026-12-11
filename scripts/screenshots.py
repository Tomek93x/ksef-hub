"""Take README screenshots of a running instance (default http://localhost:8000).

Usage: python scripts/screenshots.py [base_url] [out_dir]
Needs Playwright with Chromium (``pip install playwright && playwright install chromium``).
Walks the demo as a guest: landing, dashboard, list, an uploaded sample with validation errors,
a sent invoice, in light and dark mode.
"""

import os
import sys
import time
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
OUT = Path(sys.argv[2] if len(sys.argv) > 2 else "docs/screenshots")


def shot(page: Page, name: str, full: bool = False) -> None:
    page.wait_for_load_state("networkidle")
    page.screenshot(path=str(OUT / f"{name}.png"), full_page=full)
    print("saved", name)


def wait_until(page: Page, text: str, timeout: float = 30) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if text in page.content():
            return
        time.sleep(1)
        page.reload()
    raise TimeoutError(text)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        # Optional: an already installed Chromium (CHROMIUM_PATH) instead of the bundled one.
        executable = os.environ.get("CHROMIUM_PATH")
        browser = p.chromium.launch(executable_path=executable or None)
        for scheme in ("light", "dark"):
            context = browser.new_context(
                viewport={"width": 1440, "height": 900}, color_scheme=scheme, device_scale_factor=1
            )
            page = context.new_page()
            suffix = "" if scheme == "light" else "-dark"
            page.goto(BASE + "/")
            shot(page, f"landing{suffix}")
            page.click("text=Wypróbuj demo")
            page.wait_for_url("**/panel")
            # In KSeF TEST mode the purchase sync runs in the worker a few seconds after login.
            try:
                wait_until(page, "Synchronizacja z KSeF", timeout=40)
            except TimeoutError:
                print("purchase sync not visible yet; taking the dashboard anyway")
            shot(page, f"dashboard{suffix}", full=True)
            if scheme == "dark":
                context.close()
                continue
            page.goto(BASE + "/faktury")
            shot(page, "invoices")
            page.goto(BASE + "/faktury/nowa")
            shot(page, "upload")
            page.locator("form[action='/faktury/przyklad/z-bledami'] button").click()
            wait_until(page, "Dane faktury")
            shot(page, "invoice-errors", full=True)
            page.goto(BASE + "/faktury/nowa")
            page.locator("form[action='/faktury/przyklad/poprawna'] button").click()
            wait_until(page, "Dane faktury")
            page.click("button[value=validate]")
            page.wait_for_load_state("networkidle")
            page.click("text=Wyślij do KSeF")
            wait_until(page, "Faktura przyjęta przez KSeF", timeout=60)
            shot(page, "invoice-accepted", full=True)
            page.set_viewport_size({"width": 390, "height": 844})
            page.goto(BASE + "/panel")
            shot(page, "mobile-dashboard")
            context.close()
        browser.close()


if __name__ == "__main__":
    main()
