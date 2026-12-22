"""Every page in a real browser: axe-core (accessibility incl. contrast, light and dark), no CSP violation, no
script error, no failed load, nothing wider than a phone. Also the click path preview -> confirm and discard."""

import pytest

from .conftest import DESKTOP, PAGES, PHONE, open_order

axe_api = pytest.importorskip("axe_playwright_python.sync_playwright")


def _problems(page, url: str, phone: bool) -> list[str]:
    errors: list[str] = []
    # A failed load is reported with its URL below; the browser's own favicon request has no response event.
    page.on("console", lambda m: errors.append(m.text)
            if m.type == "error" and not m.text.startswith("Failed to load resource") else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("response", lambda r: errors.append(f"{r.status} {r.url}") if r.status >= 400 else None)
    page.goto(url)
    found = [f"{v['id']}: {n['target']} {n['failureSummary']}"
             for v in axe_api.Axe().run(page).response["violations"] for n in v["nodes"][:3]]
    found += [f"console: {e}" for e in errors]
    if phone and page.evaluate("document.documentElement.scrollWidth > window.innerWidth"):
        found.append("wider than the phone screen")
    return found


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("viewport", [PHONE, DESKTOP], ids=["phone", "desktop"])
def test_every_page_passes_axe_csp_and_fits(site, browser, scheme, viewport):
    context = browser.new_context(color_scheme=scheme, viewport=viewport)
    page = context.new_page()
    report = {"/anmelden-app": _problems(page, site["url"] + "/anmelden-app", viewport is PHONE)}
    key = open_order(page, site)
    for path in PAGES:
        report[path] = _problems(context.new_page(), site["url"] + path.format(order=key), viewport is PHONE)
    context.close()
    assert not {p: f for p, f in report.items() if f}


def test_preview_discard_and_confirm_by_clicking(site, browser):
    context = browser.new_context(viewport=PHONE)
    page = context.new_page()
    open_order(page, site)
    assert page.locator("[data-countdown]").inner_text().startswith("1")  # 14:5x, ticking
    page.click("text=Verwerfen")
    page.wait_for_url("**/plan")
    assert "nichts wurde ausgeführt" in page.content()
    page.click("button[aria-label='Vorschau Kauf AAA']")
    page.wait_for_url("**/order/*")
    page.click("button.danger")
    page.wait_for_url("**/plan")
    assert "übermittelt" in page.content()
    assert page.locator("button[aria-label='Vorschau Kauf AAA']").count() == 0
    context.close()
