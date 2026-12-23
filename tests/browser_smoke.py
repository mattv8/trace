"""Opt-in acceptance smoke test for an already running isolated example server.

Run: uv run --with playwright==1.66.0 python tests/browser_smoke.py
"""

import os
import re
from functools import partial
from pathlib import Path

from playwright.sync_api import Error, Page, expect, sync_playwright

URL = "http://127.0.0.1:18300/#/projects/led-circuit"
SCREENSHOTS = Path(os.environ.get("TRACE_SMOKE_SCREENSHOTS", Path(__file__).resolve().parents[1] / ".sessions" / "trace"))
VIEWPORTS = {"desktop": {"width": 1440, "height": 900}, "mobile": {"width": 390, "height": 844}}
SCHEMES = ("dark", "light")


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


def open_view(page: Page, name: str) -> None:
    tabs = page.get_by_role("navigation", name="Project views")
    expect(tabs).to_be_visible()
    button = tabs.get_by_role("tab", name=re.compile(rf"^{re.escape(name)}"))
    if not button.count():
        tabs.get_by_role("button", name="Add view").click()
        page.locator("#add-view-menu").get_by_role("button", name=name, exact=True).click()
    else:
        button.click()


def open_inspector(page: Page) -> None:
    toggle = page.get_by_role("button", name="Inspector", exact=True)
    if toggle.get_attribute("aria-expanded") != "true":
        toggle.click()


def open_layers(page: Page) -> None:
    if not page.locator("#layer-list").is_visible():
        page.get_by_role("button", name="View", exact=True).click()
    expect(page.locator("#layer-list [data-layer]").first).to_be_visible()


def exercise_home(page: Page, label: str) -> None:
    projects = page.request.get("http://127.0.0.1:18300/api/projects").json()
    page.goto("http://127.0.0.1:18300/", wait_until="domcontentloaded")
    home = page.locator("#project-home")
    expect(home).to_be_visible()
    assert not home.evaluate("home => home.contains(document.activeElement)")
    expect(page.locator("#brand-home")).to_have_attribute("aria-current", "page")
    expected = page.evaluate("""projects => [...projects].sort((a, b) =>
        (Date.parse(b.modified_at) || 0) - (Date.parse(a.modified_at) || 0) ||
        a.name.localeCompare(b.name)).map(p => p.name)""", projects)
    cards = page.locator("[data-project-card]")
    expect(cards).to_have_count(len(expected))
    assert cards.evaluate_all("cards => cards.map(card => card.dataset.projectCard)") == expected
    for project in projects:
        if project.get("preview", {}).get("file"):
            card = cards.filter(has=page.get_by_role("link", name=project["name"], exact=True))
            image = card.locator("img")
            image.scroll_into_view_if_needed()
            page.wait_for_function("image => image.complete && image.naturalWidth > 0", arg=image.element_handle())
    file_requests: list[str] = []
    def count_files(request) -> None:
        if "/files/" in request.url:
            file_requests.append(request.url)

    page.on("request", count_files)
    images = home.locator("img").count()
    for close in ("button", "escape"):
        page.locator("#menu-trigger").click()
        page.get_by_role("button", name="Connect AI harness…").click()
        expect(home).to_be_hidden()
        if close == "button":
            page.locator("#onboarding-close").click()
        else:
            page.keyboard.press("Escape")
        expect(home).to_be_visible()
        expect(page.locator("#menu-trigger")).to_be_focused()
        assert home.locator("img").count() == images
        assert not file_requests
    page.remove_listener("request", count_files)
    for selector in ("#view-tabs", "#inspector", "#inspector-peek", "#update-renders"):
        expect(page.locator(selector)).to_have_count(0)
    for key in ("[", "]", "/", "i", "f", "b", "m", ".", "=", "-"):
        page.keyboard.press(key)
    expect(home).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-home.png"))
    link = page.get_by_role("link", name="led-circuit", exact=True)
    link.click()
    expect_render(page, "Schematic")
    page.go_back()
    expect(home).to_be_visible()
    expect(link).to_be_focused()
    link.click()
    expect_render(page, "Schematic")
    page.locator("#brand-home").click()
    expect(home).to_be_visible()
    link.click()
    expect_render(page, "Schematic")
    page.locator("#menu-trigger").click()
    page.get_by_role("button", name="All projects").click()
    expect(home).to_be_visible()
    page.goto("http://127.0.0.1:18300/#/projects/not-a-project")
    expect(home).to_contain_text("That project doesn't exist or you no longer have access.")
    assert page.url.endswith("#/projects")


def exercise_layers(page: Page) -> None:
    board = page.get_by_role("group", name="Interactive KiCad PCB render")
    f_cu = page.get_by_role("checkbox", name="Show F.Cu", exact=True)
    f_cu_image = page.locator('[data-layer-image="F.Cu"]')
    f_cu.scroll_into_view_if_needed()
    f_cu.uncheck()
    expect(f_cu_image).to_have_count(0)
    f_cu.check()
    expect(f_cu_image).to_have_count(1)

    focus = page.get_by_role("button", name="Focus B.Cu", exact=True)
    focus.scroll_into_view_if_needed()
    focus.click()
    expect(focus).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#layout-hint")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#layout-hint")).to_be_hidden()

    flip = page.locator("#flip-board")
    flip.scroll_into_view_if_needed()
    flip.click()
    expect(flip).to_have_attribute("aria-pressed", "true")
    flip.click()
    expect(flip).to_have_attribute("aria-pressed", "false")

    measure = page.locator("#measure-distance")
    measure.scroll_into_view_if_needed()
    measure.click()
    if page.viewport_size and page.viewport_size["width"] < 720:
        page.get_by_role("button", name="Close View", exact=True).click()
    box = board.bounding_box()
    assert box, "Board render has no bounding box"
    board.click(position={"x": box["width"] * 0.35, "y": box["height"] * 0.4})
    board.click(position={"x": box["width"] * 0.65, "y": box["height"] * 0.6})
    expect(page.locator("#layout-hint")).to_contain_text(re.compile(r"\d+\.\d+ mm"))
    page.keyboard.press("Escape")
    expect(page.locator("#layout-hint")).to_have_count(0)


def exercise_saved_layers(page: Page) -> None:
    show_b = page.get_by_role("checkbox", name="Show B.Cu", exact=True)
    page.get_by_role("tab", name="Layout", exact=True).click()
    open_layers(page)
    show_b.scroll_into_view_if_needed()
    show_b.uncheck()
    expect(show_b).not_to_be_checked()
    page.reload(wait_until="domcontentloaded")
    expect(page.get_by_role("combobox", name="Project", exact=True)).to_have_value("led-circuit")
    page.get_by_role("tab", name="Layout", exact=True).click()
    open_layers(page)
    expect(show_b).not_to_be_checked()
    reset = page.get_by_role("button", name="Reset view", exact=True)
    reset.scroll_into_view_if_needed()
    reset.click()
    expect(show_b).to_be_checked()


def exercise_workspace(page: Page, label: str) -> None:
    page.goto(URL, wait_until="domcontentloaded")
    expect(page.get_by_role("combobox", name="Project", exact=True)).to_have_value("led-circuit")
    expect(page.locator("#app-bar")).to_contain_text("Trace")
    assert page.url.endswith("#/projects/led-circuit")
    expect_render(page, "Schematic")
    expect(page.get_by_role("button", name="Update renders")).to_be_in_viewport()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-schematic.png"))

    page.get_by_role("tab", name="Layout", exact=True).click()
    board = page.get_by_role("group", name="Interactive KiCad PCB render")
    expect(board).to_be_visible()
    board.locator('[data-component-ref="D1"]').click()
    open_inspector(page)
    expect(page.locator("#component-details")).to_contain_text("D1")
    page.get_by_role("button", name="View", exact=True).click()
    expect(page.locator("#layer-list [data-layer]").first).to_be_visible()
    exercise_layers(page)

    page.get_by_role("button", name="Objects", exact=True).click()
    page.get_by_placeholder("Search components…").fill("R1")
    expect(page.locator("#component-list [data-component-ref]")).to_have_count(1)
    page.locator('#component-list [data-component-ref="R1"]').click()
    expect(page.locator("#component-details")).to_contain_text("330")
    expect(page.locator("#component-details")).to_contain_text("LED_A")
    expect(board.locator('[data-component-ref="R1"]')).to_have_class(re.compile(r"\bselected\b"))
    page.get_by_role("button", name="Trace net LED_A").click()
    expect(page.locator("#net-details")).to_contain_text("LED_A")
    expect(page.locator("#net-details")).to_contain_text("R1")
    expect(board.locator('[data-component-ref="R1"]')).to_have_class(re.compile(r"\bselected\b"))
    expect(page.locator("[data-net-highlight]")).to_have_count(1)
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-pcb.png"))
    page.get_by_placeholder("Search components…").fill("")

    page.get_by_role("tab", name="3D View", exact=True).click()
    page.wait_for_function(
        """() => {
          const viewer = document.querySelector('[data-viewer="3d"]');
          return viewer && (viewer.querySelector('canvas') ||
            viewer.querySelector('img')?.naturalWidth > 0 ||
            viewer.querySelector('.viewer-notice'));
        }"""
    )
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-3d.png"))

    open_view(page, "Checks")
    expect(page.locator("#checks-panel")).to_contain_text("Design and job findings")
    expect(page.locator("#finding-list .finding").first).to_be_visible()
    page.get_by_role("tab", name="Files", exact=True).click()
    expect(page.locator("#files-panel")).to_contain_text("schematic.svg")
    expect(page.locator("#files-panel")).to_contain_text("pcb.svg")
    exercise_package_chips(page)
    exercise_tables(page)


def exercise_package_chips(page: Page) -> None:
    chips = page.locator("#package-chips")
    expect(chips).to_be_attached()
    page.wait_for_function("() => document.querySelector('#package-chips')?.dataset.chipsState !== 'loading'")
    expect(chips).to_have_attribute("data-chips-state", re.compile(r"^(ready|empty)$"))
    accepted = page.locator("#package-chips-accepted")
    if accepted.count():
        accepted.locator("summary").click()
        expect(page.locator("#package-chips-accepted-list")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")


def exercise_tables(page: Page) -> None:
    open_view(page, "Components")
    table = page.locator('[data-design-table="components"]')
    rows = table.locator("tbody tr td:first-child")
    original = rows.all_text_contents()
    assert len(original) > 1
    header = table.locator("th").first
    for direction, expected in (("Ascending", sorted(original)), ("Descending", sorted(original, reverse=True))):
        header.locator('summary[aria-label="Sort Reference"]').click()
        header.get_by_role("button", name=direction).click()
        expect(header).to_have_attribute("aria-sort", direction.lower())
        assert rows.all_text_contents() == expected
    header.locator('summary[aria-label="Sort Reference"]').click()
    header.get_by_role("button", name="Clear sort").click()
    expect(header).to_have_attribute("aria-sort", "none")
    assert rows.all_text_contents() == original
    open_view(page, "Nets")
    nets = page.locator('[data-design-table="nets"]')
    nets.get_by_role("button", name="LED_A", exact=True).click()
    expect(page.locator("#net-details")).to_contain_text("LED_A")
    expect(page.locator("#net-details")).to_contain_text("R1")


def exercise_lab(page: Page, label: str) -> None:
    page.goto(URL.replace("led-circuit", "garage-controller"))
    expect(page.get_by_role("combobox", name="Project", exact=True)).to_have_value("garage-controller")
    open_view(page, "Lab")
    expect(page.locator("#inspector")).to_have_count(0)
    page.locator('[data-lab-field="scenario"] select').select_option("lock")
    supply = page.locator('[data-lab-field="voltage"] input')
    run = page.get_by_role("button", name="Run scenario")
    supply.fill("31")
    expect(run).to_be_disabled()
    supply.fill("19.5")
    run.click()
    expect(page.locator("#lab-run-summary")).to_contain_text("Simulated")
    expect(page.locator('[data-check-name="Command pulse width"]')).to_contain_text("2200")
    chart = page.locator("#lab-scope svg[role=group]")
    chart.press("End")
    expect(page.locator("#lab-readout")).to_contain_text("2800 ms")
    expect(page.locator('[data-lab-trace="LOCK LED current"]')).to_have_count(1)
    expect(page.locator('[data-lab-trace="LOCK contact"]')).to_have_count(1)
    expect(page.locator("#lab-firmware")).to_be_visible()
    expect(page.locator("#lab-firmware-empty")).to_contain_text("No firmware evidence yet")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.locator("#lab-panel").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-lab.png"))
    open_view(page, "Checks")
    expect(page.locator("#lab-scope")).to_be_hidden()
    open_view(page, "Lab")
    expect(page.locator("#lab-readout")).to_contain_text("2800 ms")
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
    open_view(page, "Lab")
    scenario = page.locator('[data-lab-field="scenario"] select')
    scenario.select_option("door")
    run = page.get_by_role("button", name="Run scenario")
    with page.expect_request(lambda req: req.method == "POST" and req.url == f"{base}/lab"):
        run.click()
    selector = page.get_by_role("combobox", name="Revision")
    for selected in (other, revision):
        selector.select_option(selected)
        expect(page.locator("#lab-panel")).to_contain_text(selected[:12])
        if selected == revision:
            expect(run).to_be_enabled()
        else:
            expect(run).to_be_disabled()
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
    page.get_by_role("tab", name="3D View", exact=True).click()
    expect_render(page, "3D")
    expect(page.locator('[data-viewer="3d"] .viewer-canvas-source')).to_have_text("KiCad top image")


def choose_appearance(page: Page, choice: str) -> None:
    button = page.locator("#theme-switch").get_by_role("button", name=choice, exact=True)
    button.click()
    expect(page.locator("#app-menu")).to_be_visible()
    expect(button).to_have_attribute("aria-pressed", "true")


def exercise_appearance_switch(page: Page) -> None:
    pcb_requests: list[str] = []

    def count_pcb(request) -> None:
        if request.url.endswith("/files/pcb.svg"):
            pcb_requests.append(request.url)

    page.on("request", count_pcb)
    page.goto(URL, wait_until="domcontentloaded")
    expect(page.get_by_role("combobox", name="Project", exact=True)).to_have_value("led-circuit")
    page.get_by_role("tab", name="Layout", exact=True).click()
    expect(page.get_by_role("group", name="Interactive KiCad PCB render")).to_be_visible()
    source = page.locator(".viewer-canvas-source")
    html = page.locator("html")
    pcb_before = len(pcb_requests)
    page.get_by_role("button", name="Open menu").click()
    expect(page.locator("#app-menu")).to_be_visible()
    choose_appearance(page, "Light")
    expect(html).to_have_attribute("data-theme", "light")
    expect(source).to_contain_text("colours adapted for light mode")
    choose_appearance(page, "Dark")
    expect(html).to_have_attribute("data-theme", "dark")
    expect(source).to_have_text("KiCad render")
    choose_appearance(page, "Auto")
    expect(html).not_to_have_attribute("data-theme", re.compile(".*"))
    assert len(pcb_requests) == pcb_before, f"Unexpected pcb.svg requests: {pcb_requests}"
    page.keyboard.press("Escape")
    expect(page.locator("#app-menu")).to_have_count(0)
    expect(page.locator("#menu-trigger")).to_be_focused()


def exercise_mobile_add_view_pointer(page: Page) -> None:
    fresh = page.context.new_page()
    try:
        fresh.goto(URL, wait_until="domcontentloaded")
        fresh.get_by_role("tab", name="Files", exact=True).click()
        fresh.get_by_role("button", name="Add view").click()
        fresh.locator("#add-view-menu").get_by_role("button", name="Components", exact=True).click(timeout=5000)
        expect(fresh.get_by_role("tab", name="Components", exact=True)).to_be_visible()
    finally:
        fresh.close()


def exercise_onboarding(page: Page, label: str) -> None:
    page.goto(URL, wait_until="domcontentloaded")
    expect(page.get_by_role("combobox", name="Project", exact=True)).to_have_value("led-circuit")
    page.get_by_role("button", name="Open menu").click()
    page.locator("#app-menu").get_by_role("button", name="Connect AI harness…").click()
    panel = page.locator("#onboarding-panel")
    expect(panel).to_be_visible()
    expect(page.locator("#onboarding-title")).to_be_focused()
    for selector in ("#tool-rail", "#drawers", "#inspector"):
        expect(page.locator(selector)).to_have_count(0)
    expect(page.locator("#onboarding-close")).to_be_visible()
    for selector in ("#onboarding-welcome", "#onboarding-first-board", "#onboarding-listening", "#onboarding-guide"):
        expect(page.locator(selector)).to_have_count(0)
    expect(page.locator('[data-client="chatgpt"]')).to_have_count(0)
    guide = page.locator("#onboarding-guide")
    strip_label = page.get_by_role("button", name="Connect your agent to build", exact=True)
    strip_label.click()
    expect(guide).to_have_attribute("data-agent", "opencode")
    strip_label.click()
    expect(guide).to_have_count(0)
    page.locator('[data-client="opencode"]').click()
    page.locator('[data-client="opencode"]').click()
    expect(guide).to_have_count(0)
    page.locator('[data-client="opencode"]').click()
    expect(page.locator('[data-transport="stdio"]')).to_have_attribute("aria-pressed", "true")
    page.locator('[data-transport="http"]').click()
    warning = page.locator("#onboarding-local-http-warning")
    expect(warning).to_be_visible()
    expect(warning).to_contain_text("TRACE_TOKEN_FILE")
    for client in ("opencode", "claude-code", "codex", "cursor", "claude-desktop", "continue", "cline"):
        button = page.locator(f'#onboarding-clients [data-client="{client}"]')
        if button.get_attribute("aria-pressed") != "true":
            button.click()
        expect(button).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#onboarding-config-snippet")).to_contain_text(
            re.compile(r"TRACE_MCP_TOKEN|--header-file|<YOUR_TRACE_TOKEN>")
        )
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert panel.evaluate("el => el.scrollWidth <= el.clientWidth")
    page.locator("#onboarding-troubleshooting > summary").click()
    expect(page.locator('[data-issue="store-mismatch"]')).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert panel.evaluate("el => el.scrollWidth <= el.clientWidth")
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-onboarding.png"))
    page.keyboard.press("Escape")
    expect(panel).to_have_count(0)
    expect(page.locator("#menu-trigger")).to_be_focused()


def exercise_empty_onboarding(page: Page, label: str) -> None:
    projects_url = "http://127.0.0.1:18300/api/projects"
    seeded_projects = [item for item in page.request.get(projects_url).json() if item["name"] == "led-circuit"]
    state = {"empty": True}
    fresh = page.context.new_page()
    try:
        fresh.route(projects_url, lambda route: route.fulfill(json=[] if state["empty"] else seeded_projects))
        fresh.goto("http://127.0.0.1:18300/", wait_until="domcontentloaded")
        expect(fresh.locator("#onboarding-panel")).to_be_visible()
        expect(fresh.locator("#onboarding-listening")).to_be_visible()
        expect(fresh.locator("#onboarding-close")).to_have_count(0)
        expect(fresh.locator("#tool-rail")).to_have_count(0)
        expect(fresh.locator("#onboarding-hint")).to_be_visible()
        image = fresh.locator("#onboarding-first-board img")
        fresh.wait_for_function("(image) => image.complete && image.naturalWidth > 0", arg=image.element_handle())
        fresh.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-first-login.png"))
        fresh.locator('[data-client="claude-code"]').click()
        expect(fresh.locator("#onboarding-guide")).to_have_attribute("data-agent", "claude-code")
        assert fresh.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert fresh.locator("#onboarding-panel").evaluate("el => el.scrollWidth <= el.clientWidth")
        state["empty"] = False
        fresh.locator("#onboarding-refresh-projects").click()
        expect(fresh.locator("#onboarding-panel")).to_have_count(0)
        expect(fresh.locator("#project-home")).to_be_visible()
        card = fresh.get_by_role("link", name=seeded_projects[0]["name"], exact=True)
        expect(card).to_be_focused()
        card.click()
        expect_render(fresh, "Schematic")
    finally:
        fresh.close()


def main() -> None:
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    tested = []
    with sync_playwright() as playwright:
        for browser_name in ("chromium", "webkit"):
            try:
                executable = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH") if browser_name == "chromium" else None
                browser = getattr(playwright, browser_name).launch(executable_path=executable)
            except Error as error:
                print(f"SKIP {browser_name}: browser could not launch: {error}")
                continue
            try:
                for viewport_name, viewport in VIEWPORTS.items():
                    for scheme in SCHEMES:
                        label = f"{browser_name}-{viewport_name}-{scheme}"
                        context = browser.new_context(viewport=viewport, color_scheme=scheme)
                        try:
                            writes: list[str] = []
                            context.route("**/*", partial(block_writes, writes=writes))
                            page = context.new_page()
                            exercise_home(page, label)
                            exercise_onboarding(page, label)
                            exercise_empty_onboarding(page, label)
                            exercise_workspace(page, label)
                            if viewport_name == "desktop":
                                exercise_saved_layers(page)
                            exercise_model_fallback(page)
                            exercise_lab(page, label)
                            if viewport_name == "desktop":
                                exercise_late_response(page)
                                exercise_appearance_switch(page)
                            else:
                                exercise_mobile_add_view_pointer(page)
                            assert not writes, f"Unexpected write requests: {writes}"
                            print(f"PASS {label}")
                            tested.append(label)
                        finally:
                            context.close()
            finally:
                browser.close()
    if not tested:
        raise SystemExit("No browsers could be launched")


if __name__ == "__main__":
    main()
