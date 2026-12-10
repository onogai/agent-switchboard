"""Real Manager browser approval using disposable PIN and operation."""
import sys
from playwright.sync_api import sync_playwright, expect

pin, operation, digest, revision = sys.argv[1:]
with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=True)
    page = browser.new_page(locale="en-US")
    page.goto("http://127.0.0.1:18770/admin/host")
    page.get_by_label("PIN", exact=True).fill(pin)
    page.get_by_role("button", name="Sign in", exact=True).click()
    expect(page.get_by_role("heading", name="MCP Host", exact=True)).to_be_visible(timeout=20000)
    page.get_by_role("tab", name="Recipes", exact=True).click()
    expect(page.get_by_text("uifixture", exact=True)).to_be_visible(timeout=15000)
    page.get_by_role("tab", name="Installed", exact=True).click()
    row = page.get_by_text("Install · uifixture", exact=True).locator("..")
    row.get_by_role("button", name="Inspect request").click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_text("Digest: " + digest, exact=True)).to_be_visible()
    expect(dialog.locator("pre")).to_contain_text(revision)
    expect(dialog.locator("pre")).to_contain_text(operation)
    dialog.get_by_role("button", name="Approve exact plan").click()
    expect(dialog).not_to_be_visible(timeout=15000)
    expect(page.get_by_text("uifixture", exact=True)).to_be_visible(timeout=180000)
    print("PASS: real Chromium Manager login, recipe view, immutable plan and approval", flush=True)
    browser.close()
