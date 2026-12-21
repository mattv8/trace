"""Opt-in acceptance smoke test for an already running isolated example server.

Run: uv run --with playwright==1.66.0 python tests/browser_smoke.py
"""

import re
from functools import partial
from pathlib import Path

from playwright.sync_api import Error, Page, expect, sync_playwright

URL = "http://127.0.0.1:18300/#/projects/led-circuit"
SCREENSHOTS = Path(__file__).resolve().parents[1] / ".sessions" / "trace"
VIEWPORTS = {"desktop": {"width": 1440, "height": 900}, "mobile": {"width": 390, "height": 844}}


def block_writes(route, writes: list[str]) -> None:
    if route.request.method == "POST" and route.request.url == "http://127.0.0.1:18300/api/projects/garage-controller/lab":
        route.continue_()
        return
    if route.request.method not in ("GET", "HEAD", "OPTIONS"):
        writes.append(f"{route.request.method} {route.request.url}")
        route.abort()
    else:
        route.continue_()


def expect_render(page: Page, tab: str) -> None:
    image = page.get_by_role("img", name=f"{tab} KiCad render")
    expect(image).to_be_visible()
    page.wait_for_function(
        "(image) => image.complete && image.naturalWidth > 0",
        arg=image.element_handle(),
    )


def exercise_workspace(page: Page, label: str) -> None:
    page.goto(URL, wait_until="domcontentloaded")
    expect(page.get_by_role("combobox", name="Project", exact=True)).to_have_value("led-circuit")
    expect(page.locator("#view-toolbar")).to_contain_text("led-circuit")
    assert page.url.endswith("#/projects/led-circuit")
    expect_render(page, "Schematic")
    expect(page.get_by_role("button", name="Run preview")).to_be_in_viewport()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-schematic.png"))

    page.get_by_role("button", name="PCB", exact=True).click()
    board = page.get_by_role("img", name="Interactive KiCad PCB render")
    expect(board).to_be_visible()
    board.locator('[data-component-ref="D1"]').click()
    expect(page.locator("#component-details")).to_contain_text("D1")
    expect(page.get_by_label("PCB layer")).to_be_visible()

    page.get_by_placeholder("Search components…").fill("R1")
    expect(page.locator("#component-list [data-component-ref]")).to_have_count(1)
    page.locator('#component-list [data-component-ref="R1"]').click()
    expect(page.locator("#component-details")).to_contain_text("330")
    expect(page.locator("#component-details")).to_contain_text("LED_A")
    expect(board.locator('[data-component-ref="R1"]')).to_have_class(re.compile(r"\bselected\b"))
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-pcb.png"))
    page.get_by_placeholder("Search components…").fill("")

    page.get_by_role("button", name="3D", exact=True).click()
    page.wait_for_function(
        """() => {
          const viewer = document.querySelector('[data-viewer="3d"]');
          return viewer && (viewer.querySelector('canvas') ||
            viewer.querySelector('img')?.naturalWidth > 0 ||
            viewer.querySelector('.viewer-notice'));
        }"""
    )
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-3d.png"))

    page.get_by_role("button", name=re.compile(r"^Checks")).click()
    expect(page.locator("#checks-panel")).to_contain_text("Design and job findings")
    expect(page.locator("#finding-list .finding").first).to_be_visible()
    page.get_by_role("button", name="Files", exact=True).click()
    expect(page.locator("#files-panel")).to_contain_text("schematic.svg")
    expect(page.locator("#files-panel")).to_contain_text("pcb.svg")


def exercise_lab(page: Page, label: str) -> None:
    page.goto(URL.replace("led-circuit", "garage-controller"))
    expect(page.locator("#view-toolbar")).to_contain_text("garage-controller")
    page.get_by_role("button", name="Lab", exact=True).click()
    expect(page.locator("#inspector")).to_have_count(0)
    page.locator('[data-lab-field="scenario"] select').select_option("lock")
    supply = page.locator('[data-lab-field="voltage"] input')
    run = page.get_by_role("button", name="Run scenario")
    supply.fill("31")
    expect(run).to_be_disabled()
    supply.fill("19.5")
    run.click()
    expect(page.locator("#lab-run-summary")).to_contain_text("Partial")
    expect(page.locator('[data-check-name="Command pulse width"]')).to_contain_text("2200")
    chart = page.locator("#lab-scope svg[role=group]")
    chart.press("End")
    expect(page.locator("#lab-readout")).to_contain_text("2400 ms")
    expect(page.locator('[data-lab-trace="LOCK LED current"]')).to_have_count(1)
    expect(page.locator('[data-lab-trace="LOCK contact"]')).to_have_count(1)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.locator("#lab-panel").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-lab.png"))
    page.get_by_role("button", name=re.compile(r"^Checks")).click()
    expect(page.locator("#lab-scope")).to_be_hidden()
    page.get_by_role("button", name="Lab", exact=True).click()
    expect(page.locator("#lab-readout")).to_contain_text("2400 ms")
    supply.fill("18")
    expect(page.locator("#lab-scope")).to_have_count(0)


def exercise_late_response(page: Page) -> None:
    """Hold an A result until after switching to B and running a new A scenario."""
    base = "http://127.0.0.1:18300/api/projects/garage-controller"
    project = page.request.get(base).json()
    revision = project["revision"]
    other = "f" * 32
    project["history"] = [revision, other]
    info = page.request.get(f"{base}/lab").json()
    pending = []

    def intercept(route):
        request = route.request
        if request.method == "POST" and request.url == f"{base}/lab":
            if request.post_data_json["settings"]["scenario"] == "door":
                pending.append(route)
            else:
                route.continue_()
        elif request.url.startswith(f"{base}/lab?"):
            route.fulfill(json={**info, "revision": other if other in request.url else revision})
        elif request.url == base or request.url.startswith(f"{base}/revisions/"):
            route.fulfill(json={**project, "revision": other if other in request.url else revision})
        else:
            route.fallback()

    page.route(f"{base}**", intercept)
    page.reload()
    page.get_by_role("button", name="Lab", exact=True).click()
    scenario = page.locator('[data-lab-field="scenario"] select')
    scenario.select_option("door")
    run = page.get_by_role("button", name="Run scenario")
    with page.expect_request(lambda req: req.method == "POST" and req.url == f"{base}/lab"):
        run.click()
    selector = page.get_by_role("combobox", name="Revision")
    for selected in (other, revision):
        selector.select_option(selected)
        expect(page.locator("#lab-panel")).to_contain_text(selected[:12])
        expect(run).to_be_enabled()
    scenario.select_option("lock")
    run.click()
    check = page.locator('[data-check-name="Command pulse width"]')
    expect(check).to_contain_text("2200")
    delayed = pending.pop()
    with page.expect_response(lambda res: res.url == f"{base}/lab" and res.request.method == "POST"):
        delayed.fulfill(response=delayed.fetch())
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    expect(check).to_contain_text("2200")


def exercise_model_fallback(page: Page) -> None:
    page.route("**/files/board.glb", lambda route: route.fulfill(status=503, body="unavailable"))
    page.goto(URL, wait_until="domcontentloaded")
    expect(page.get_by_role("combobox", name="Project", exact=True)).to_have_value("led-circuit")
    page.get_by_role("button", name="3D", exact=True).click()
    expect_render(page, "3D")
    expect(page.locator('[data-viewer="3d"] .viewer-source')).to_have_text("KiCad top image")


def main() -> None:
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    tested = []
    with sync_playwright() as playwright:
        for browser_name in ("chromium", "webkit"):
            try:
                browser = getattr(playwright, browser_name).launch()
            except Error as error:
                print(f"SKIP {browser_name}: browser could not launch: {error}")
                continue
            try:
                for viewport_name, viewport in VIEWPORTS.items():
                    context = browser.new_context(viewport=viewport)
                    try:
                        writes: list[str] = []
                        context.route("**/*", partial(block_writes, writes=writes))
                        page = context.new_page()
                        exercise_workspace(page, f"{browser_name}-{viewport_name}")
                        exercise_model_fallback(page)
                        exercise_lab(page, f"{browser_name}-{viewport_name}")
                        if viewport_name == "desktop":
                            exercise_late_response(page)
                        assert not writes, f"Unexpected write requests: {writes}"
                        print(f"PASS {browser_name} {viewport_name}")
                        tested.append(f"{browser_name}/{viewport_name}")
                    finally:
                        context.close()
            finally:
                browser.close()
    if not tested:
        raise SystemExit("No browsers could be launched")


if __name__ == "__main__":
    main()
