"""Opt-in acceptance smoke test for an already running isolated example server.

The server needs the seeded projects, `examples/interconnect/plane-feed` with ready
renders, ngspice and a running worker, because the field checks calculate real fields.

Run: uv run --with playwright==1.66.0 python tests/browser_smoke.py
"""

import base64
import os
import re
import time
from functools import partial
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import (
    BrowserContext,
    Error,
    Page,
    Request,
    expect,
    sync_playwright,
)

URL = "http://127.0.0.1:18300/#/projects/led-circuit"
SCREENSHOTS = Path(os.environ.get("TRACE_SMOKE_SCREENSHOTS", Path(__file__).resolve().parents[1] / ".sessions" / "trace"))
VIEWPORTS = {"desktop": {"width": 1440, "height": 900}, "mobile": {"width": 390, "height": 844}}
SCHEMES = ("dark", "light")
LAB_RUNS = {f"http://127.0.0.1:18300/api/projects/{name}/lab" for name in ("garage-controller", "plane-feed")}
FIELD_TIMEOUT_MS = 180_000
RUN_TIMEOUT_MS = 60_000


def starts_simulation(request: Request) -> bool:
    return request.method == "POST" and request.url.partition("?")[0] in LAB_RUNS


def block_writes(route, writes: list[str]) -> None:
    if starts_simulation(route.request):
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


def open_simulation(page: Page) -> None:
    details = page.locator("#lab-new-simulation")
    expect(details).to_be_visible()
    if details.get_attribute("open") is None:
        details.locator("summary").click()


def expect_run_ends(page: Page) -> None:
    """A run of more than a second has an entry above the results until its result takes the place."""
    expect(page.locator(".lab-run")).not_to_have_text("Running…")
    expect(page.locator('[data-lab-run]:not([data-run-state="ended"])')).to_have_count(0, timeout=RUN_TIMEOUT_MS)


def newest_report(page: Page, project: str) -> dict:
    results = f"http://127.0.0.1:18300/api/projects/{project}/lab/results"
    newest = page.request.get(results).json()["results"][0]["id"]
    return page.request.get(f"{results}/{newest}").json()["report"]


def expect_unique_ids(page: Page) -> None:
    duplicates = page.evaluate("""() => {
        const counts = new Map();
        document.querySelectorAll('[id]').forEach(el => counts.set(el.id, (counts.get(el.id) || 0) + 1));
        return [...counts].filter(([, count]) => count > 1);
    }""")
    assert not duplicates, f"Duplicate ids: {duplicates}"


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

    expect(page.get_by_role("tab", name=re.compile(r"^Notes"))).to_be_visible()
    page.get_by_role("tab", name=re.compile(r"^Notes")).click()
    expect(page.locator("#notes-empty")).to_contain_text("No notes yet")
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    assert page.locator("#notes-panel").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-notes.png"))
    page.locator("#notes-add").click()
    expect(page.locator("#notes-new")).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.locator("#notes-add")).to_be_focused()
    page.locator("#notes-add").click()
    page.locator("#notes-new").fill("An unfinished draft")
    page.get_by_role("tab", name="Schematic", exact=True).click()
    page.get_by_role("tab", name=re.compile(r"^Notes")).click()
    expect(page.locator("#notes-new")).to_have_value("An unfinished draft")
    page.get_by_role("button", name="Close Notes view").click()
    open_view(page, "Notes")
    expect(page.locator("#notes-new")).to_have_value("An unfinished draft")
    page.locator("#notes-new").press("Escape")
    expect(page.get_by_text("Discard this note? Your text will be lost.")).to_be_visible()
    page.get_by_role("button", name="Discard", exact=True).click()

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
    expect(page.locator("#package-path [data-path-step]")).to_have_count(4)
    for name in ("schematic.svg", "pcb.svg"):
        expect(page.locator(f'#files-panel [data-file-name="{name}"]')).to_be_visible()
    about_button = page.get_by_role("button", name="About this package")
    about = page.locator("#package-about")
    about_button.click()
    expect(about).to_be_visible()
    page.keyboard.press("Escape")
    expect(about).to_be_hidden()
    about_button.focus()
    about_button.press("Enter")
    expect(about).to_be_visible()
    assert about.evaluate("el => { const r = el.getBoundingClientRect(); return r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight }")
    page.keyboard.press("Escape")
    expect(about).to_be_hidden()
    expect(about_button).to_be_focused()
    expect(page.get_by_role("tab", name="Files", exact=True)).to_be_visible()
    expect(page.locator("#files-panel")).to_be_visible()
    expect(page.locator("#job-list")).to_have_count(0)
    expect(page.locator("[data-job-list-toggle]")).to_have_count(0)
    first_file = page.locator("#job-files [data-file-name]").first
    expect(first_file).to_be_visible()
    assert first_file.get_attribute("data-job-id")
    files_filter = page.locator("#job-files-filter")
    files_filter.fill("pcb.svg")
    expect(page.locator('#job-files [data-file-name="pcb.svg"]')).to_be_visible()
    expect(page.locator('#job-files [data-file-name="schematic.svg"]')).to_be_hidden()
    files_filter.fill("")
    expect(page.locator('#job-files [data-file-name="schematic.svg"]')).to_be_visible()
    chips = page.locator("#package-chips")
    expect(chips).to_be_attached()
    page.wait_for_function("() => document.querySelector('#package-chips')?.dataset.chipsState !== 'loading'")
    expect(chips).to_have_attribute("data-chips-state", re.compile(r"^(ready|empty)$"))
    firmware_details = page.locator('[data-path-step="firmware"] > details')
    firmware_tip = firmware_details.locator("summary [data-info-tip-button]")
    if firmware_tip.count():
        was_open = firmware_details.evaluate("el => el.open")
        firmware_tip.click()
        expect(page.locator("#package-firmware-about")).to_be_visible()
        assert firmware_details.evaluate("el => el.open") == was_open
        page.keyboard.press("Escape")
        expect(page.locator("#package-firmware-about")).to_be_hidden()
        firmware_tip.focus()
        firmware_tip.press("Enter")
        expect(page.locator("#package-firmware-about")).to_be_visible()
        assert firmware_details.evaluate("el => el.open") == was_open
        page.keyboard.press("Escape")
        expect(page.locator("#package-firmware-about")).to_be_hidden()
    accepted = page.locator("#package-chips-accepted")
    if accepted.count():
        details = page.locator('[data-path-step="chips"] > details')
        if details.get_attribute("open") is None:
            details.locator(":scope > summary").click()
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
    expect(page.get_by_role("tab", name="Lab", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Close Lab view")).to_have_count(0)
    page.get_by_role("button", name="Add view").click()
    expect(page.locator("#add-view-menu").get_by_role("button", name="Lab", exact=True)).to_have_count(0)
    page.keyboard.press("Escape")
    open_view(page, "Lab")
    expect(page.locator("#inspector")).to_have_count(0)
    parts = page.locator("#lab-part-switch")
    circuit = parts.get_by_role("button", name=re.compile(r"^Circuit"))
    circuit.click()
    expect(circuit).to_have_attribute("aria-pressed", "true")
    page.reload(wait_until="domcontentloaded")
    open_view(page, "Lab")
    expect(circuit).to_have_attribute("aria-pressed", "true")
    open_simulation(page)
    expect_unique_ids(page)
    page.locator('[data-lab-field="scenario"] select').select_option("lock")
    supply = page.locator('[data-lab-field="voltage"] input')
    run = page.get_by_role("button", name="Run scenario")
    supply.fill("31")
    expect(run).to_be_disabled()
    supply.fill("19.5")
    with page.expect_response(lambda res: starts_simulation(res.request)):
        run.click()
    expect_run_ends(page)
    expect(page.locator("#lab-run-summary")).to_contain_text("Simulated")
    limitations = page.locator("#lab-limitations")
    expect(limitations).to_be_hidden()
    info = page.get_by_role("button", name="Simulation limitations")
    info.press("Enter")
    expect(limitations).to_be_visible()
    expect(limitations.get_by_role("listitem")).to_have_text(newest_report(page, "garage-controller")["limitations"])
    info.click()
    expect(limitations).to_be_hidden()
    first_result = page.locator("#lab-result-list [data-lab-result]").first
    expect(first_result).to_have_attribute("aria-current", "true")
    expect(page.locator('[data-check-name="Command pulse width"]')).to_contain_text("2200")
    chart = page.locator("#lab-scope svg[role=group]")
    chart.press("End")
    expect(page.locator("#lab-readout")).to_contain_text("2800 ms")
    expect(page.locator('[data-lab-trace="LOCK LED current"]')).to_have_count(1)
    expect(page.locator('[data-lab-trace="LOCK contact"]')).to_have_count(1)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.locator("#lab-panel").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-lab.png"))
    open_view(page, "Checks")
    expect(page.locator("#lab-scope")).to_be_hidden()
    board_notes = page.locator("#design-notes")
    expect(board_notes.locator("summary")).to_contain_text("Board notes")
    expect(board_notes).not_to_contain_text("Design notes")
    board_notes.locator("summary").click()
    expect(board_notes.locator("li")).to_have_count(16)
    expect(board_notes).to_contain_text("Facts about the board, saved with revision")
    open_view(page, "Lab")
    expect(page.locator("#lab-readout")).to_contain_text("2800 ms")
    supply.fill("18")
    expect(page.locator("#lab-scope")).to_be_visible()

    info.click()
    expect(limitations).to_be_visible()
    previous_id = first_result.get_attribute("data-lab-result")
    page.locator('[data-lab-field="scenario"] select').select_option("sweep")
    supply.fill("0")
    run.click()
    expect_run_ends(page)
    expect(page.locator("#lab-run-summary")).to_contain_text("Unavailable")
    expect(limitations).to_be_visible()
    page.locator(f'[data-lab-result="{previous_id}"]').click()
    expect(page.locator("#lab-run-summary")).to_contain_text("Simulated")
    expect(limitations).to_be_hidden()


def open_bench(page: Page) -> None:
    page.goto(URL.replace("led-circuit", "plane-feed"))
    expect(page.get_by_role("combobox", name="Project", exact=True)).to_have_value("plane-feed")
    open_view(page, "Lab")
    page.locator("#lab-part-switch").get_by_role("button", name=re.compile(r"^Circuit")).click()


def run_bench(page: Page) -> None:
    run = page.get_by_role("button", name="Run bench")
    with page.expect_response(lambda res: starts_simulation(res.request)):
        run.click()
    expect_run_ends(page)


def expect_fields(page: Page) -> None:
    board = page.locator("#lab-bench-board")
    expect(board).to_have_attribute("data-field-state", "ready", timeout=FIELD_TIMEOUT_MS)
    expect(page.locator("#lab-field-status")).to_have_text("Fields ready. Calculated, not measured.")
    expect(board.locator(".field-copper")).to_be_visible()


def open_pad(page: Page, pad: str) -> None:
    mark = page.locator(f'#lab-bench-board [data-field-pad="{pad}"]').first
    mark.scroll_into_view_if_needed()
    box = mark.bounding_box()
    assert box
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    expect(page.get_by_role("dialog", name=f"Pad {pad}")).to_be_visible()


def exercise_probe_and_trigger(page: Page) -> None:
    open_pad(page, "J2.1")
    page.get_by_role("button", name="Probe current").click()
    channel = page.locator("#lab-legend [data-lab-channel]").filter(has_text="Current at J2.1")
    expect(channel).to_have_count(1)
    trigger = page.locator("#lab-trigger")
    trigger.click()
    source = page.locator("#lab-trigger-settings select").first
    name = next(text for text in source.locator("option").all_inner_texts() if "Current at J2.1" in text)
    source.select_option(label=name)
    expect(trigger).to_contain_text(re.compile(r"Current at J2\.1 rising, 600\smA"))
    page.keyboard.press("Escape")


def exercise_generator(page: Page) -> None:
    open_pad(page, "J2.1")
    page.get_by_role("button", name="Connect generator").click()
    expect(page.locator("#lab-generator-target")).to_be_focused()
    expect(page.locator("#lab-generator-target")).to_have_value("J2.1")
    conflict = page.locator("#lab-generator-error")
    expect(conflict).to_contain_text("V5 is already driven by the bench source")
    expect(page.get_by_role("button", name="Run bench")).to_be_disabled()
    page.locator("#lab-generator-inject").click()
    expect(conflict).to_have_count(0)
    run_bench(page)
    expect(page.locator("#lab-result-generator")).to_contain_text("into J2.1")
    expect_fields(page)


def exercise_field_layers(page: Page, tab: str, label: str) -> None:
    open_view(page, tab)
    page.locator("#field-show").click()
    strip = page.locator("#field-strip")
    expect(strip.locator("#field-legend")).to_be_visible()
    if tab == "Layout":
        expect(page.locator(".trace-viewer .field-copper")).to_be_visible()
    elif page.evaluate("!!document.createElement('canvas').getContext('webgl2')"):
        expect(page.locator(".viewer-model canvas")).to_be_visible()
    else:
        expect(page.locator(".trace-viewer")).to_contain_text("3D needs WebGL")
    if not page.locator("[data-field-layer]").first.is_visible():
        page.get_by_role("button", name="View", exact=True).click()
    for layer, name in (("impedance", "Impedance"), ("magnetic-field", "Magnetic field"), ("voltage-drop", "Voltage drop")):
        page.locator(f'[data-field-layer="{layer}"] input').check()
        expect(strip.locator("#field-name")).to_have_text(name)
    page.get_by_role("button", name="View", exact=True).click()
    time_control = strip.locator("#field-time")
    time_control.press("Home")
    start = time_control.get_attribute("aria-valuetext")
    time_control.press("End")
    expect(time_control).not_to_have_attribute("aria-valuetext", start or "")
    expect_unique_ids(page)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-fields-{tab.split()[0].lower()}.png"))


def answer_with(answer: dict, route) -> None:
    route.fulfill(json=answer)


def exercise_field_states(page: Page) -> None:
    """Each state of a calculation in the words of the page, from answers in the form the server gives."""
    pattern = re.compile(r"/api/projects/plane-feed/lab/results/[0-9a-f]+/fields$")
    states = (
        ("waiting", {"code": "QUEUED", "ahead": 2}, "Fields: 2 calculations go first. The time limit has not started.", "Stop"),
        ("calculating", {}, "Fields: calculating… 0:12, limit 10 minutes", "Stop"),
        ("refused", {"code": "NOT_ROUTED", "reason": "The board is not routed."}, "No fields: the board is not routed.", None),
        ("failed", {"reason": "The calculation stopped."}, "Fields failed: The calculation stopped.", "Try again"),
        ("none", {"code": "NOT_CALCULATED"}, "Fields not calculated for this result.", "Calculate fields"),
    )
    for state, more, text, action in states:
        answer = {
            "state": state, "code": None, "reason": None, "ended_by": None, "needs_seconds": None, "ahead": None, "elapsed_s": 12.4, "progress": 0.5,
            "limit_s": 600, "project_limit_s": 600, "options": {}, "summary": None, **more,
        }
        page.route(pattern, partial(answer_with, answer))
        page.reload(wait_until="domcontentloaded")
        open_view(page, "Lab")
        status = page.locator("#lab-field-status")
        expect(status).to_contain_text(text)
        expect(page.locator("#lab-bench-board .field-copper")).to_have_count(0)
        expect(status.get_by_role("button")).to_have_text([action] if action else [])
        page.unroute(pattern)


def exercise_open_runs(page: Page) -> None:
    """Simulations that go on or ended without a result, and the time limit, from answers in the form the server gives."""
    base = "http://127.0.0.1:18300/api/projects/plane-feed"
    revision = page.request.get(base).json()["revision"]
    common = {
        "revision": revision, "settings": {"bench": "load-step", "corner": "nominal"}, "profile": "general", "source": "page", "mine": True, "by": None,
        "stopped_by": None, "state": "running", "ahead": 0, "created": "2100-01-01T00:00:00Z", "started": "2100-01-01T00:00:00Z", "ended": None, "seconds": 160,
        "own_limit": False, "progress": 0.11, "reached": {"axis": "s", "value": 0.0011, "end": 0.01}, "needs_seconds": 1454, "result": None, "report_until": None, "reason": None,
    }
    server = {"limit": 600, "stopped": False, "started": []}
    writes: list[tuple[str, dict | None]] = []

    def runs() -> list[dict]:
        ended = {"state": "stopped", "ended": "2100-01-01T00:03:00Z", "reason": {"code": "STOPPED", "text": ""}} if server["stopped"] else {}
        return [
            *server["started"],
            {**common, "id": "a" * 32, "max_seconds": server["limit"], **ended},
            {**common, "id": "b" * 32, "max_seconds": server["limit"], "source": "agent", "mine": False, "by": "Maria Weber", "needs_seconds": 300},
        ]

    def start(route) -> None:
        sent = route.request.post_data_json
        server["started"] = [{**common, "id": sent["id"], "settings": sent["settings"], "max_seconds": server["limit"], "progress": None, "reached": None, "needs_seconds": None}]
        route.fulfill(status=202, json={"run": server["started"][0]})

    def answer(route) -> None:
        request = route.request
        if request.method == "GET":
            route.fulfill(json={"runs": runs(), "max_seconds": server["limit"], "default_seconds": 600})
            return
        writes.append((request.url.removeprefix(base), request.post_data_json))
        if request.url.endswith("/stop"):
            server["stopped"] = True
            route.fulfill(json={"run": runs()[0]})
        else:
            server["limit"] = request.post_data_json["max_seconds"]
            route.fulfill(json={"max_seconds": server["limit"]})

    routes = re.compile(re.escape(base) + r"/lab/(runs|limit)")
    page.route(routes, answer)
    page.route(re.compile(re.escape(base) + r"/lab(\?.*)?$"), lambda route: start(route) if route.request.method == "POST" else route.continue_())
    page.reload(wait_until="domcontentloaded")
    open_view(page, "Lab")
    open_simulation(page)
    own, agent = page.locator(f'[data-lab-run="{"a" * 32}"]'), page.locator(f'[data-lab-run="{"b" * 32}"]')
    expect(own).to_contain_text("1.1 of 10 ms")
    expect(own).to_contain_text("Needs about 25 minutes, limit 10 minutes.")
    expect(agent.locator("summary")).to_contain_text("From an agent, Maria Weber")
    expect(agent.get_by_role("button", name="Stop")).to_be_hidden()
    expect_unique_ids(page)

    own.get_by_role("button", name="Allow 30 minutes").press("Enter")
    expect(own).to_contain_text("About 25 minutes in all.")
    stop = own.get_by_role("button", name="Stop load-step, nominal")
    expect(stop).to_be_focused()
    assert stop.evaluate("element => getComputedStyle(element).outlineOffset") == "0px"  # Around the letters, not through them.
    agent.locator("summary").click()
    expect(agent).to_be_in_viewport(ratio=1)
    agent.locator("summary").click()
    expect(page.locator("#lab-limit")).to_contain_text("Time limit: 30 minutes")

    page.locator("#lab-limit-change").press("Enter")
    minutes = page.locator("#lab-limit-minutes")
    expect(minutes).to_be_focused()
    expect(page.locator("#lab-limit-note")).to_be_in_viewport(ratio=1)
    minutes.fill("ten")
    minutes.press("Enter")
    expect(page.locator("#lab-limit-error")).to_be_visible()
    minutes.fill("37,5")
    minutes.press("Enter")
    expect(page.locator("#lab-limit")).to_contain_text("Time limit: 37.5 minutes")
    expect(page.locator("#lab-limit-change")).to_be_focused()

    own.get_by_role("button", name="Stop load-step, nominal").press("Enter")
    expect(own).to_have_attribute("data-run-state", "ended")
    expect(own).to_be_focused()
    expect(own).to_contain_text("Stopped at 1.1 of 10 ms")
    own.get_by_role("button", name="Dismiss load-step, nominal").click()
    expect(own).to_have_count(0)
    assert writes == [
        ("/lab/limit", {"max_seconds": 1800, "run": "a" * 32}), ("/lab/limit", {"max_seconds": 2250}), (f"/lab/runs/{'a' * 32}/stop", None),
    ], writes

    page.locator('[data-lab-field="corner"] select').select_option(index=1)
    page.get_by_role("button", name="Run bench").click()
    started = page.locator('[data-lab-run][data-run-kind="own"]')
    expect(started).to_contain_text("Simulating…")
    expect(started).to_be_in_viewport(ratio=1)
    page.unroute_all()


def exercise_fields(context: BrowserContext, label: str) -> None:
    page = context.new_page()  # The 3D model of the other page is broken on purpose.
    open_bench(page)
    open_simulation(page)
    page.locator('[data-lab-field="bench"] select').select_option("load-step")
    page.locator('[data-lab-field="corner"] select').select_option("nominal")
    run_bench(page)
    expect_fields(page)
    expect(page.locator("#field-places button").first).to_contain_text("V5 from J1.1 to J2.1")
    page.locator("#lab-bench-board #field-time").press("End")
    expect(page.locator("#lab-readout")).to_contain_text("4 µs")
    expect_unique_ids(page)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-fields-lab.png"))
    exercise_probe_and_trigger(page)
    exercise_generator(page)
    for tab in ("Layout", "3D View"):
        exercise_field_layers(page, tab, label)
    exercise_field_states(page)
    exercise_open_runs(page)
    page.close()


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
        if starts_simulation(request):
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
    page.locator("#lab-part-switch").get_by_role("button", name=re.compile(r"^Circuit")).click()
    open_simulation(page)
    scenario = page.locator('[data-lab-field="scenario"] select')
    scenario.select_option("door")
    run = page.get_by_role("button", name="Run scenario")
    with page.expect_request(starts_simulation):
        run.click()
    selector = page.get_by_role("combobox", name="Revision")
    for selected in (other, revision):
        selector.select_option(selected)
        expect(page.locator("#lab-panel .lab-header-meta")).to_contain_text(selected[:12])
        open_simulation(page)
        if selected == revision:
            expect(run).to_be_enabled()
        else:
            expect(run).to_be_disabled()
    scenario.select_option("lock")
    run.click()
    check = page.locator('[data-check-name="Command pulse width"]')
    expect(check).to_contain_text("2200")
    delayed = pending.pop()
    with page.expect_response(lambda res: starts_simulation(res.request)):
        delayed.fulfill(response=delayed.fetch())
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    expect(check).to_contain_text("2200")


class FirmwareFake:
    def __init__(self, page: Page) -> None:
        self.base = "http://127.0.0.1:18300/api/projects/garage-controller/firmware"
        self.capabilities = page.request.get(f"{self.base}/capabilities").json()
        self.capabilities.update(assignments={}, uploads={}, runs=[], times={})
        self.revision = self.capabilities["revision"]
        self.target = next(mcu["target"] for mcu in self.capabilities["mcus"] if mcu["ref"] == "U1")
        self.image = "a" * 64
        self.run = {
            "id": "smoke-live", "revision": self.revision, "ref": "U1", "target": self.target,
            "image": self.image, "kind": "live", "origin": "local", "status": "queued", "checks": [],
            "scenario": {"id": "live", "end_ns": 60000000000, "inputs": [], "feedback": [], "pulls": {"0": 1}},
        }
        self.events = [{"at_ns": 100000000, "kind": "gpio", "gpio": 25, "level": 1},
                       {"at_ns": 200000000, "kind": "input", "gpio": 0, "level": 1}]
        self.text = 'serial marker <img src=x onerror="alert(1)"> \x1b]8;;https://example.com\x07link\x1b]8;;\x07'
        self.polls = 0
        self.session_polls = 0
        self.stopped = False
        self.requests: list[str] = []
        self.injections: list[tuple[int, float]] = []
        self.answered: list[float] = []
        self.evidence = page.request.get(
            f"http://127.0.0.1:18300/api/projects/garage-controller/lab/firmware?revision={self.revision}"
        ).json()
        self.evidence["records"] = [{
            "sha256": "c" * 64, "method": "emulated-peripheral",
            "subject": {"kind": "fixture", "target": "tinypico", "firmware_sha256": "d" * 64,
                        "source_commit": "25a9146abcdef0123456789", "source_commit_verified": True,
                        "controller_sources_sha256": {}, "toolchain": {}},
            "emulator": {"base_commit": "fe9e6cc460eef0358d409614ceeebf67bf96846c",
                         "patch_series_sha256": "f" * 64, "seed": 1},
            "models": [], "scenarios": [], "interventions": [], "not_evidence_for": [],
            "created_at": "2026-12-21T00:00:00+00:00", "gates": [], "faults": [],
        }]

    def evidence_route(self, route) -> None:
        route.fulfill(json=self.evidence)

    def handle(self, route) -> None:
        request = route.request
        path = urlsplit(request.url).path.removeprefix(urlsplit(self.base).path)
        method = request.method
        if method == "POST":
            self.requests.append(path)
        if path == "/capabilities":
            route.fulfill(json=self.capabilities)
        elif path == "/history":
            route.fulfill(json={"revision": self.revision, "older": [], "times": {}, "reusable": {}})
        elif path == "/build" and method == "POST":
            self.capabilities["assignments"]["U1"] = {"target": self.target, "image": self.image}
            route.fulfill(json={"revision": self.revision, "ref": "U1", "target": self.target, "image": self.image})
        elif path == "/live" and method == "POST":
            self.stopped = False
            self.session_polls = 0
            self.run = {**self.run, "id": f"smoke-live-{self.requests.count('/live')}", "status": "queued", "checks": []}
            self.capabilities["runs"] = [self.run.copy(), *self.capabilities["runs"]]
            route.fulfill(json=self.run)
        elif path == "/stop" and method == "POST":
            self.stopped = True
            self.run["status"] = "unknown"
            self.run["checks"] = [{"kind": "session", "status": "unknown", "detail": "stopped"}]
            self.capabilities["runs"] = [self.run.copy(), *self.capabilities["runs"][1:]]
            route.fulfill(json={"stopping": True})
        elif path == "/inject" and method == "POST":
            self.injections.append((request.post_data_json["level"], time.monotonic()))
            if request.post_data_json["level"] == 0:
                time.sleep(0.35)
                self.answered.append(time.monotonic())
            route.fulfill(json={"queued": True})
        elif path.endswith("/live"):
            self.polls += 1
            self.session_polls += 1
            phase = "off" if self.stopped else ("waiting" if self.session_polls == 1 else "starting" if self.session_polls == 2 else "on")
            query = parse_qs(urlsplit(request.url).query)
            event_after = int(query.get("events_after", ["0"])[0])
            serial_after = int(query.get("serial_after", ["0"])[0])
            data = self.text.encode()
            sent_events = self.events[event_after:] if phase in ("on", "off") else []
            serial = data[serial_after:] if phase in ("on", "off") else b""
            route.fulfill(json={
                "run": {**self.run, "status": "unknown" if self.stopped else "running" if phase in ("starting", "on") else "queued"},
                "phase": phase,
                "session": {"began": "2026-01-01T00:00:00Z" if phase in ("on", "off") else None,
                            "elapsed_ms": 1200 if phase in ("on", "off") else None, "limit_ms": 60000,
                            "stopping": False, "ended": None, "reason": None},
                "events": sent_events, "next": event_after + len(sent_events), "more": False,
                "serial": {"data": base64.b64encode(serial).decode(), "next": serial_after + len(serial),
                           "bytes": len(data) if phase in ("on", "off") else 0, "truncated": False},
                "serial_allowed": True, "injectable": [0] if phase == "on" else [],
            })
        elif path.endswith("/trace"):
            route.fulfill(json={"events": self.events, "next": len(self.events), "more": False})
        elif path.endswith("/serial"):
            route.fulfill(json={"text": self.text, "bytes": len(self.text.encode()), "truncated": False})
        elif "/runs/smoke-live-" in path:
            route.fulfill(json=self.run)
        else:
            route.fallback()


def exercise_firmware(page: Page, label: str) -> None:
    fake = FirmwareFake(page)
    page.route(f"{fake.base}/**", fake.handle)
    evidence_url = "**/api/projects/garage-controller/lab/firmware?**"
    page.route(evidence_url, fake.evidence_route)
    page.evaluate("localStorage.removeItem('trace-lab:garage-controller')")
    page.goto(URL.replace("led-circuit", "garage-controller"))
    page.reload(wait_until="domcontentloaded")
    open_view(page, "Lab")
    firmware = page.locator("#lab-part-switch").get_by_role("button", name=re.compile(r"^Firmware"))
    expect(firmware).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#lab-firmware-evidence")).to_have_count(1)
    expect(page.locator("#lab-firmware-records")).to_have_count(1)
    expect_unique_ids(page)
    device = page.locator('[data-mcu-ref="U1"]')
    bar = page.locator('[data-power-for="U1"]')
    power = bar.locator("[data-power-button]")
    expect(bar.locator("[data-power-status]")).to_have_text("Upload firmware first.")
    expect(power).to_have_attribute("aria-disabled", "true")
    expect(power).to_have_attribute("data-variant", "secondary")
    expect(device.get_by_role("button", name="Upload firmware")).to_have_attribute("data-variant", "primary")
    device.get_by_role("button", name="Upload firmware").click()
    upload = device.locator('[data-upload-for="U1"]')
    upload.locator('input[type="file"]').set_input_files([
        {"name": "bootloader.bin", "mimeType": "application/octet-stream", "buffer": b"\xe9\x00"},
        {"name": "partitions.bin", "mimeType": "application/octet-stream", "buffer": b"\xaa\x50"},
        {"name": "firmware.bin", "mimeType": "application/octet-stream", "buffer": b"\xe9" + bytes(28671)},
    ])
    for role in ("bootloader", "partitions", "firmware"):
        expect(upload.locator(f'[data-upload-role="{role}"]')).to_have_count(1)
    upload.get_by_role("button", name="Upload", exact=True).click()
    expect(power).to_be_focused()
    assert fake.requests.count("/build") == 1
    expect(power).to_have_attribute("aria-disabled", "false")
    bar.locator("[data-power-status]").evaluate("""el => {
        window.smokePowerStates = [];
        new MutationObserver(() => window.smokePowerStates.push(el.textContent)).observe(el, {childList: true, subtree: true, characterData: true});
    }""")
    power.click()
    expect(bar.locator("[data-power-status]")).to_have_text("On")
    states = page.evaluate("window.smokePowerStates")
    assert [state for state in states if state in ("Waiting for the emulator…", "Starting…", "On")] == [
        "Waiting for the emulator…", "Starting…", "On"
    ], states
    assert fake.requests.count("/live") == 1
    expect(bar).to_contain_text(re.compile(r"0:0[1-9] of 1:00"))
    expect(page.locator('[data-io-ref="K1"]')).to_have_attribute("data-io-state", "on")
    page.locator("#lab-firmware-evidence > summary").click()
    page.locator("#lab-panel").evaluate("el => { el.scrollTop = 400 }")
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    position = page.evaluate("""() => {
        const panel = document.querySelector('#lab-panel'), bar = document.querySelector('[data-power-for="U1"]');
        return {scroll: panel.scrollTop, panel: panel.getBoundingClientRect().top, bar: bar.getBoundingClientRect().top};
    }""")
    assert position["scroll"] > 0 and abs(position["panel"] - position["bar"]) < 2, position
    serial = page.locator("#firmware-serial")
    expect(serial).to_contain_text("serial marker")
    expect(serial).to_contain_text("<img src=x")
    serial.scroll_into_view_if_needed()
    expect(serial.locator("[data-serial-layer] .xterm-rows")).to_contain_text("serial marker")
    expect(serial.locator("img, a")).to_have_count(0)
    expect(page.locator('[data-firmware-gpio="25-gpio"]')).to_contain_text("K1")
    expect(page.locator('[data-firmware-gpio="25-gpio"]')).to_contain_text("Closed")
    boot = page.get_by_role("button", name="Press BOOT")
    boot.scroll_into_view_if_needed()
    box = boot.bounding_box()
    assert box
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.mouse.up()
    expect(boot).to_have_attribute("aria-pressed", "false")
    boot.focus()
    page.keyboard.down("Space")
    page.keyboard.up("Space")
    page.wait_for_timeout(1500)
    assert [level for level, _ in fake.injections] == [0, 1, 0, 1], fake.injections
    for index in range(2):
        assert fake.injections[index * 2 + 1][1] - fake.injections[index * 2][1] >= 0.25
        assert fake.injections[index * 2 + 1][1] >= fake.answered[index]
    restart = page.get_by_role("button", name="Restart", exact=True)
    restart.focus()
    expect(restart).to_be_focused()
    with page.expect_response(lambda response: response.url == f"{fake.base}/live" and response.request.method == "POST"):
        restart.press("Enter")  # WebKit takes the focus from every button on a mouse click.
    expect(bar.locator("[data-power-status]")).to_have_text("On")
    expect(restart).to_be_focused()
    assert fake.requests.count("/live") == 2
    assert fake.requests.count("/stop") == 1
    power.click()
    toggle = page.locator("[data-run-list-toggle] button")
    if toggle.is_visible():
        toggle.click()
    expect(page.locator('[data-firmware-run="smoke-live-2"]')).to_contain_text("Finished")
    expect(page.locator("#firmware-gpio-lanes").get_by_role("button", name="Play")).to_be_visible()
    slider = page.get_by_role("slider", name="Replay time")
    before = slider.input_value()
    page.locator("#firmware-gpio-lanes").get_by_role("button", name="Play").click()
    page.wait_for_timeout(150)
    assert slider.input_value() != before
    polls = fake.polls
    page.wait_for_timeout(1200)
    assert fake.polls == polls
    assert fake.requests.count("/stop") == 2
    expect_unique_ids(page)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.locator("#lab-panel").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-firmware.png"))
    page.unroute(f"{fake.base}/**", fake.handle)
    page.unroute(evidence_url, fake.evidence_route)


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
                            exercise_firmware(page, label)
                            exercise_fields(context, label)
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
