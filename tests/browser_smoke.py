"""Opt-in acceptance smoke test for an already running isolated example server.

The server needs the seeded projects, `examples/interconnect/plane-feed` with ready
renders, ngspice and a running worker, because the field checks calculate real fields.

Run: uv run --with playwright==1.66.0 python tests/browser_smoke.py
Set TRACE_SMOKE_BROWSERS=chromium (comma-separated engines) to run only some engines;
each engine named must then launch, or the run fails.
"""

import base64
import bisect
import os
import re
import struct
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from copy import deepcopy
from functools import partial
from itertools import combinations
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import (
    BrowserContext,
    Error,
    Locator,
    Page,
    Request,
    expect,
    sync_playwright,
)

BASE_URL = os.environ.get("TRACE_SMOKE_URL", "http://127.0.0.1:18300").rstrip("/")
URL = f"{BASE_URL}/#/projects/led-circuit"
SCREENSHOTS = Path(os.environ.get("TRACE_SMOKE_SCREENSHOTS", Path(__file__).resolve().parents[1] / ".sessions" / "trace"))
VIEWPORTS = {"desktop": {"width": 1440, "height": 900}, "mobile": {"width": 390, "height": 844}}
SCHEMES = ("dark", "light")
LAB_RUNS = {f"{BASE_URL}/api/projects/{name}/lab" for name in ("garage-controller", "plane-feed")}
FIELD_TIMEOUT_MS = 180_000
RUN_TIMEOUT_MS = 60_000
CHECKS_STAGES = ("kicad", "package")
REVIEW_ARCHIVE = "manufacturing-review.zip"
LAB_RUN_ROUTES = re.compile(r"/api/projects/garage-controller/lab/(runs|limit)")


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
    results = f"{BASE_URL}/api/projects/{project}/lab/results"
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


def close_inspector(page: Page) -> None:
    page.get_by_role("button", name="Close inspector", exact=True).click()
    expect(page.locator("#inspector")).to_have_count(0)


def inspector_toggle_icon_color(page: Page) -> str:
    """Return the computed colour of the Inspector toggle's icon."""
    return page.locator("#inspector-toggle svg").evaluate("(icon) => getComputedStyle(icon).color")


def expect_view_tabs_layout(page: Page) -> None:
    """The view tabs, Lab part tray and inspector toggle fit the viewport without overlap."""
    width = page.viewport_size["width"]
    boxes = []
    for selector in ("#view-tabs > .tab-group", "#lab-part-switch", "#inspector-toggle"):
        box = page.locator(selector).bounding_box()
        assert box is not None, f"{selector} has no box"
        assert box["x"] >= -1 and box["x"] + box["width"] <= width + 1, f"{selector} leaves the viewport: {box}"
        boxes.append(box)
    for first, second in combinations(boxes, 2):
        apart = (
            first["x"] + first["width"] <= second["x"] + 1
            or second["x"] + second["width"] <= first["x"] + 1
            or first["y"] + first["height"] <= second["y"] + 1
            or second["y"] + second["height"] <= first["y"] + 1
        )
        assert apart, f"view tabs overlap: {first} and {second}"
    style = page.locator("#inspector-toggle").evaluate("""(toggle) => {
        const style = getComputedStyle(toggle)
        return {
            expanded: toggle.getAttribute('aria-expanded') === 'true',
            background: style.backgroundColor,
            border: style.borderTopWidth,
        }
    }""")
    if style["expanded"]:
        assert style["background"] != "rgba(0, 0, 0, 0)", style
    else:
        assert style["background"] == "rgba(0, 0, 0, 0)" and style["border"] == "0px", style


def set_fold(section: Locator, opened: bool) -> None:
    """Opens or folds a section of the inspector by its summary, as a person does."""
    if (section.get_attribute("open") is not None) != opened:
        section.locator("summary").click()


def result_ids(page: Page, project: str, count: int) -> list[str]:
    """The ids of the newest results of a project, the newest first."""
    results = page.request.get(f"{BASE_URL}/api/projects/{project}/lab/results").json()["results"]
    return [result["id"] for result in results[:count]]


def expect_picture_ready(page: Page) -> None:
    """The run on display has its fields: no status line in the inspector, and a legend."""
    expect(page.locator("#simulation-status")).to_have_count(0)
    expect(page.locator("#field-legend")).to_be_visible()


def open_layers(page: Page) -> None:
    if not page.locator("#layer-list").is_visible():
        page.get_by_role("button", name="Layers", exact=True).click()
    expect(page.locator("#layer-list [data-layer]").first).to_be_visible()


def exercise_home(page: Page, label: str) -> None:
    exercise_home_render_pills(page)
    projects = page.request.get(f"{BASE_URL}/api/projects").json()
    page.goto(f"{BASE_URL}/", wait_until="domcontentloaded")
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
    page.goto(f"{BASE_URL}/#/projects/not-a-project")
    expect(home).to_contain_text("That project doesn't exist or you no longer have access.")
    assert page.url.endswith("#/projects")


def exercise_home_render_pills(page: Page) -> None:
    fresh = page.context.new_page()
    names = ("led-circuit", "garage-controller")
    head = "head-revision"
    summaries = [
        {"name": names[0], "revision": head, "preview": {
            "job_id": "0" * 32, "revision": "oldrev", "file": None, "state": "outdated",
        }},
        {"name": names[1], "revision": head, "preview": {
            "job_id": None, "revision": None, "file": None, "state": "failed",
        }},
    ]
    calls: list[tuple[str, str, object]] = []
    state = {"started": False, "complete": False, "error": False, "viewer": False, "stale_polls": 1}

    def mock_projects(route) -> None:
        request = route.request
        path = request.url.split("?", 1)[0].split("/api/projects", 1)[1]
        if not path and request.method == "GET":
            projects = [{**project, "preview": dict(project["preview"])} for project in summaries]
            if state["started"]:
                if state["stale_polls"] > 0:
                    # Serve one stale poll so React replaces `projects` and runs the prune effect.
                    state["stale_polls"] -= 1
                    projects[0]["modified_at"] = "2026-01-01T00:00:00Z"
                else:
                    projects[0]["preview"]["state"] = "rendering"
            if state["complete"]:
                projects[1]["preview"]["state"] = "current"
            if state["viewer"]:
                projects[0]["role"] = "viewer"
            route.fulfill(json=projects)
        elif request.method == "GET" and path in (f"/{name}" for name in names):
            calls.append(("GET", path, None))
            route.fulfill(json={"revision": head, "jobs": [], "history": []})
        elif request.method == "POST" and path in (f"/{name}/jobs" for name in names):
            calls.append(("POST", path, request.post_data_json))
            if state["error"]:
                route.fulfill(status=500, json={"detail": "failed"})
            else:
                if path == f"/{names[1]}/jobs":
                    state["complete"] = True
                else:
                    state["started"] = True
                route.fulfill(json={"id": "1" * 32})
        else:
            route.abort()

    try:
        fresh.route("**/api/projects**", mock_projects)
        fresh.goto(f"{BASE_URL}/#/projects", wait_until="domcontentloaded")
        outdated = fresh.locator(f'[data-project-render-update="{names[0]}"]')
        failed = fresh.locator(f'[data-project-render-update="{names[1]}"]')
        expect(outdated).to_be_visible()
        expect(failed).to_be_visible()
        expect(outdated.locator("svg")).to_have_count(0)
        expect(failed.locator("svg")).to_have_count(0)
        expect(outdated).to_have_accessible_name(re.compile(r"^Render out of date"))
        expect(failed).to_have_accessible_name(re.compile(r"^Render failed"))
        assert fresh.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        card = fresh.locator(f'[data-project-card="{names[0]}"]')
        with (
            fresh.expect_response(
                lambda res: res.request.method == "GET" and res.url.split("?", 1)[0].endswith("/api/projects")
            ),
            fresh.expect_response(f"**/api/projects/{names[0]}/jobs"),
        ):
            if fresh.evaluate("matchMedia('(pointer: coarse)').matches"):
                box = outdated.bounding_box()
                card_box = card.bounding_box()
                assert box and card_box and box["height"] >= 44 and box["y"] >= card_box["y"]
                outdated.tap()
            else:
                background = card.evaluate("el => getComputedStyle(el).backgroundColor")
                outdated.hover()
                assert card.evaluate("el => getComputedStyle(el).backgroundColor") == background
                outdated.click()
        # The stale GET /api/projects has landed; the render must still show as in progress.
        expect(outdated).to_have_attribute("aria-disabled", "true")
        expect(outdated).to_have_attribute("data-rendering", "true")
        expect(outdated.locator(".spinner")).to_be_visible()
        expect(outdated).to_contain_text("Rendering")
        expect(fresh.locator("#project-home-status")).to_have_text(f"Rendering {names[0]}")
        assert outdated.evaluate("el => getComputedStyle(el).cursor") == "progress"
        expect(fresh.locator("#project-home")).to_be_visible()
        assert fresh.url.endswith("#/projects")
        assert calls == [
            ("GET", f"/{names[0]}", None),
            ("POST", f"/{names[0]}/jobs", {"revision": head, "kind": "preview"}),
        ]
        failed.focus()
        failed.press("Enter")
        expect(fresh.locator(f'[data-project-card="{names[1]}"] h3 a')).to_be_focused(timeout=10000)
        expect(failed).to_have_count(0)
        expect(fresh.locator("#project-home-status")).to_have_text("")
        assert calls[2:] == [
            ("GET", f"/{names[1]}", None),
            ("POST", f"/{names[1]}/jobs", {"revision": head, "kind": "preview"}),
        ]

        state["error"] = True
        state["started"] = False
        fresh.reload(wait_until="domcontentloaded")
        outdated.click()
        error = fresh.locator(f'[data-project-card="{names[0]}"] [data-project-render-error="{names[0]}"]')
        expect(error).to_be_visible()
        expect(error).to_have_attribute("role", "alert")
        expect(fresh.locator("#error-banner")).to_have_count(0)

        state["viewer"] = True
        fresh.reload(wait_until="domcontentloaded")
        card = fresh.locator(f'[data-project-card="{names[0]}"]')
        expect(card.get_by_text("Render out of date", exact=True)).to_have_count(1)
        expect(card.locator("[data-project-render-update]")).to_have_count(0)
    finally:
        fresh.close()


def exercise_render_controls(page: Page) -> None:
    base = f"{BASE_URL}/api/projects/led-circuit"
    project = page.request.get(base).json()
    preview = next(job for job in project["jobs"] if job["kind"] == "preview")
    revision = project["revision"]
    previous = "e" * 32
    fresh = page.context.new_page()
    state = {"render": "missing", "viewer": False}
    held = []

    def mock_project(route) -> None:
        if route.request.method == "POST":
            held.append(route)
            return
        kind = state["render"]
        jobs = {
            "missing": [],
            "outdated": [{**preview, "revision": previous}],
            "failed": [{**preview, "revision": revision, "status": "failed", "files": [], "findings": []}],
            "queued": [{**preview, "revision": revision, "status": "queued", "files": []}],
            "ready": [{**preview, "revision": revision, "status": "completed"}],
        }[kind]
        route.fulfill(json={**project, "history": [revision, previous], "jobs": jobs})

    def mock_projects(route) -> None:
        response = route.fetch()
        projects = response.json()
        route.fulfill(json=[{**item, "role": "viewer" if state["viewer"] else "owner"} for item in projects])

    try:
        fresh.route(base, mock_project)
        fresh.route(f"{base}/jobs", mock_project)
        fresh.route(f"{BASE_URL}/api/projects", mock_projects)
        fresh.route("**/api/auth/me", lambda route: route.fulfill(json={
            "mode": "accounts", "user": {"id": "smoke", "email": "smoke@example.com", "name": "Smoke"},
        }))
        for kind in ("outdated", "missing", "failed"):
            state["render"] = kind
            fresh.goto(URL, wait_until="domcontentloaded")
            pill = fresh.locator(".viewer-canvas #viewer-render-update")
            toolbar = fresh.locator("#update-renders.app-bar-update")
            expect(pill).to_be_visible()
            expect(pill).to_have_attribute("data-viewer-render-update", kind)
            expect(toolbar).to_be_visible()
            for control in (pill, toolbar):
                expect(control.locator("svg, .spinner")).to_have_count(0)
            for status in ("#render-status", "#render-status-banner"):
                expect(fresh.locator(status)).not_to_contain_text(re.compile(r"Renders out of date|No renders yet"))
            pill.evaluate("""pill => {
                const canvas = pill.closest('.viewer-canvas')
                window.smokeCapture = 0
                canvas.addEventListener('gotpointercapture', () => window.smokeCapture++)
            }""")
            with fresh.expect_request(lambda request: request.url == f"{base}/jobs" and request.method == "POST") as sent:
                pill.click()
            assert sent.value.post_data_json == {"revision": revision, "kind": "preview"}
            expect(pill.locator(".spinner")).to_be_visible()
            expect(toolbar.locator(".spinner")).to_be_visible()
            expect(pill.locator("svg")).to_have_count(0)
            expect(toolbar.locator("svg")).to_have_count(0)
            assert fresh.evaluate("window.smokeCapture") == 0
            held.pop().fulfill(json={**preview, "revision": revision, "status": "queued", "files": []})
        for viewport, control, focus_target in (
            ("desktop", "#update-renders", "#revision-picker"),
            ("mobile", "#update-renders", "#menu-trigger"),
            ("desktop", "#viewer-render-update", "#zoom-controls button"),
        ):
            fresh.set_viewport_size(VIEWPORTS[viewport])
            state["render"] = "missing"
            fresh.goto(URL, wait_until="domcontentloaded")
            trigger = fresh.locator(control)
            trigger.focus()
            expect(trigger).to_be_focused()
            with fresh.expect_request(lambda request: request.url == f"{base}/jobs" and request.method == "POST"):
                trigger.press("Enter")
            state["render"] = "queued"
            held.pop().fulfill(json={**preview, "revision": revision, "status": "queued", "files": []})
            expect(fresh.locator("#render-status")).to_contain_text("Renders queued", timeout=12000)
            expect(trigger).to_be_focused()
            state["render"] = "ready"
            expect(fresh.locator("#viewer-render-update, #update-renders")).to_have_count(0, timeout=12000)
            expect(fresh.locator("#render-status")).to_contain_text("Renders updated")
            expect(fresh.locator(focus_target).first).to_be_focused()
        state["render"] = "ready"
        fresh.goto(URL, wait_until="domcontentloaded")
        expect(fresh.locator("#viewer-render-update, #update-renders")).to_have_count(0)
        state.update(render="missing", viewer=True)
        with fresh.expect_response(lambda response: response.url == base and response.request.method == "GET"):
            fresh.goto(URL, wait_until="domcontentloaded")
        expect(fresh.locator("#update-renders")).to_have_count(0)
        tag = fresh.locator(".viewer-canvas #viewer-render-update")
        expect(tag).to_be_visible()
        assert tag.evaluate("element => element.tagName") == "SPAN"
        expect(tag.locator("svg")).to_have_count(0)
    finally:
        for route in held:
            route.abort()
        fresh.close()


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
    expect(page.locator("#canvas-layers")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#canvas-layers")).to_have_count(0)
    expect(page.locator("#layers-trigger")).to_be_focused()
    open_layers(page)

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
        page.get_by_role("button", name="Close Layers", exact=True).click()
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
    expect(page.locator("#canvas-tools #objects-trigger")).to_be_visible()
    expect(page.locator("#layers-trigger")).to_have_count(0)
    expect(page.locator("#update-renders")).to_have_count(0)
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
    expect(page.locator("#canvas-tools #objects-trigger")).to_be_visible()
    expect(page.locator("#canvas-tools #layers-trigger")).to_be_visible()
    expect_canvas_status_clear_of_tools(page)
    board.locator('[data-component-ref="D1"]').click()
    open_inspector(page)
    expect(page.locator("#component-details")).to_contain_text("D1")
    for section in ("checks", "bom"):
        expect(page.locator(f"#inspector-{section}")).not_to_have_attribute("open", "")
    status = page.locator("#project-status")
    for name in ("checks", "package", "bom"):
        expect(status.locator(f'[data-status-row="{name}"]')).to_have_count(0)
    bom = page.locator("#inspector-bom")
    set_fold(bom, True)
    ref = bom.locator("[data-bom-ref]").first
    selected_ref = ref.get_attribute("data-bom-ref")
    ref.click()
    expect(page.locator("#component-details")).to_contain_text(selected_ref or "")
    expect(bom).to_have_attribute("open", "")
    expect(page.get_by_role("tab", name="Layout", exact=True)).to_have_attribute("aria-selected", "true")
    if page.viewport_size and page.viewport_size["width"] >= 1360:
        original_viewport = page.viewport_size
        page.set_viewport_size({"width": 768, "height": 1024})
        expect(page.locator("#inspector")).to_have_count(0)
        open_inspector(page)
        tools = page.locator("#canvas-tools").bounding_box()
        inspector = page.locator("#inspector").bounding_box()
        assert tools and inspector and tools["x"] + tools["width"] <= inspector["x"]
        page.locator("#layers-trigger").click()
        expect(page.locator("#canvas-layers")).to_be_visible()
        layers_box = page.locator("#canvas-layers").bounding_box()
        assert layers_box and layers_box["x"] + layers_box["width"] <= inspector["x"]
        board_box = board.bounding_box()
        assert board_box and board_box["width"] >= 80 and board_box["height"] >= 80
        page.locator("#objects-trigger").click()
        expect(page.locator("#canvas-layers")).to_have_count(0)
        objects = page.locator("#objects-panel").bounding_box()
        status_box = page.locator("#canvas-status").bounding_box()
        assert objects and status_box
        assert status_box["x"] >= objects["x"] + objects["width"]
        assert status_box["x"] + status_box["width"] <= inspector["x"]
        assert status_box["y"] >= tools["y"] + tools["height"]
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.locator("#objects-trigger").click()
        page.set_viewport_size(original_viewport)
        open_inspector(page)
    if page.viewport_size and page.viewport_size["width"] < 720:
        close_inspector(page)
    page.get_by_role("button", name="Layers", exact=True).click()
    expect(page.locator("#canvas-layers")).to_be_visible()
    if page.viewport_size and page.viewport_size["width"] >= 720:
        expect_unique_ids(page)
        box = board.bounding_box()
        assert box
        x, y = box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.5
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + 30, y + 30, steps=4)
        page.mouse.move(x, y, steps=4)
        page.mouse.up()
        expect(page.locator("#canvas-layers")).to_be_visible()
        page.locator("#app-bar").click(position={"x": 5, "y": 5})
        expect(page.locator("#canvas-layers")).to_have_count(0)
        open_layers(page)
    expect(page.locator("#layer-list [data-layer]").first).to_be_visible()
    exercise_layers(page)

    page.get_by_role("button", name="Objects", exact=True).click()
    page.get_by_placeholder("Search components…").fill("R1")
    expect(page.locator("#component-list [data-component-ref]")).to_have_count(1)
    page.locator('#component-list [data-component-ref="R1"]').click()
    if page.viewport_size and page.viewport_size["width"] < 720:
        expect(page.locator("#drawers")).to_have_count(0)
        expect(page.locator("#inspector")).to_be_visible()
    expect(page.locator("#component-details")).to_contain_text("330")
    expect(page.locator("#component-details")).to_contain_text("LED_A")
    expect(board.locator('[data-component-ref="R1"]')).to_have_class(re.compile(r"\bselected\b"))
    page.get_by_role("button", name="Trace net LED_A").click()
    expect(page.locator("#net-details")).to_contain_text("LED_A")
    expect(page.locator("#net-details")).to_contain_text("R1")
    expect(board.locator('[data-component-ref="R1"]')).to_have_class(re.compile(r"\bselected\b"))
    expect(page.locator("[data-net-highlight]")).to_have_count(1)
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-pcb.png"))
    search = page.get_by_placeholder("Search components…")
    if search.is_visible():
        search.fill("")

    page.get_by_role("tab", name="3D View", exact=True).click()
    page.wait_for_function(
        """() => {
          const viewer = document.querySelector('[data-viewer="3d"]');
          return viewer && (viewer.querySelector('canvas') ||
            viewer.querySelector('img')?.naturalWidth > 0 ||
            viewer.querySelector('.viewer-notice'));
        }"""
    )
    expect_canvas_status_clear_of_tools(page)
    if page.evaluate("!!document.createElement('canvas').getContext('webgl2')"):
        page.locator("#layers-trigger").click()
        for name in ("board", "components"):
            checkbox = page.locator(f'[data-model-layer="{name}"] input')
            expect(checkbox).to_be_visible()
            expect(checkbox).to_be_enabled()
            checkbox.uncheck()
        expect(page.locator("#model-hidden-note")).to_contain_text("Board and components are hidden.")
        note_box = page.locator("#model-hidden-note").bounding_box()
        canvas_box = page.locator('.viewer-canvas[data-viewer-canvas="3d"]').bounding_box()
        assert note_box and canvas_box
        assert note_box["width"] < canvas_box["width"] * 0.8
        assert note_box["height"] < canvas_box["height"] * 0.5
        page.locator("#model-show-both").click()
        for name in ("board", "components"):
            expect(page.locator(f'[data-model-layer="{name}"] input')).to_be_checked()
        status = page.locator("#canvas-status")
        expect(status).to_be_visible()
        assert status.evaluate("el => el.scrollWidth <= el.clientWidth")
        page.locator("#layers-trigger").click()
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-3d.png"))

    open_view(page, "Checks")
    exercise_stage_tabs(page)
    exercise_package_stage(page)
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-checks-package.png"))
    exercise_kicad_stage(page)
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-checks-kicad.png"))
    page.get_by_role("tab", name="Files", exact=True).click()
    exercise_files(page)
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-files.png"))
    exercise_tables(page)


def expect_canvas_status_clear_of_tools(page: Page) -> None:
    status_box = page.locator("#canvas-status").bounding_box()
    tools_box = page.locator("#canvas-tools").bounding_box()
    assert status_box and tools_box
    assert (
        status_box["x"] + status_box["width"] <= tools_box["x"]
        or status_box["y"] >= tools_box["y"] + tools_box["height"]
    )


def expect_no_sideways_scroll(page: Page, selector: str) -> None:
    assert page.locator(selector).evaluate("el => el.scrollWidth <= el.clientWidth + 1"), f"{selector} scrolls sideways"
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


def expect_stage(page: Page, name: str) -> None:
    """Only the tab of this stage is selected and in the tab order, and the panel it controls is on display."""
    for stage in CHECKS_STAGES:
        tab = page.locator(f"#checks-stage-{stage}")
        expect(tab).to_have_attribute("aria-selected", "true" if stage == name else "false")
        expect(tab).to_have_attribute("tabindex", "0" if stage == name else "-1")
    panel = page.locator('#checks-panel [role="tabpanel"]')
    expect(panel).to_have_count(1)
    expect(panel).to_be_visible()
    expect(panel).to_have_attribute("aria-labelledby", f"checks-stage-{name}")
    assert panel.get_attribute("id") == page.locator(f"#checks-stage-{name}").get_attribute("aria-controls")


def choose_stage(page: Page, name: str) -> None:
    page.locator(f"#checks-stage-{name}").click()
    expect_stage(page, name)


def exercise_release_decision_visual(page: Page) -> None:
    open_view(page, "Checks")
    if page.locator("#inspector").count():
        close_inspector(page)
    choose_stage(page, "package")
    expect(page.locator("#release-decisions")).to_be_visible()
    item = page.locator('[data-release-item][data-has-visual="true"]').filter(
        has=page.get_by_role("button", name="Decide…", exact=True)
    ).first
    item_id = item.get_attribute("data-release-item")
    item = page.locator(f'[data-release-item="{item_id}"]')
    visual = item.locator("[data-risk-visual]")
    expect(visual).to_be_visible()
    svg_box = visual.locator("svg").bounding_box()
    assert svg_box and svg_box["width"] > 0 and svg_box["height"] > 0
    main_box = item.locator(".release-decision-main").bounding_box()
    visual_box = visual.bounding_box()
    assert main_box and visual_box
    items_box = page.locator("#release-decision-items").bounding_box()
    assert items_box
    viewport = page.viewport_size
    if viewport and viewport["width"] >= 1440:
        assert items_box["width"] >= 880
        assert visual_box["x"] >= main_box["x"] + main_box["width"]
    else:
        assert items_box["width"] < 880
        assert visual_box["y"] >= main_box["y"] + main_box["height"] - 2
    expect_no_sideways_scroll(page, "#package-panel")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    if viewport and viewport["width"] >= 1440:
        try:
            page.set_viewport_size({"width": 1000, "height": 900})
            closed_box = page.locator("#release-decision-items").bounding_box()
            assert closed_box and closed_box["width"] >= 880
            main_box = item.locator(".release-decision-main").bounding_box()
            visual_box = visual.bounding_box()
            assert main_box and visual_box
            assert visual_box["x"] >= main_box["x"] + main_box["width"]
            open_inspector(page)
            docked_box = page.locator("#release-decision-items").bounding_box()
            assert docked_box and docked_box["width"] < 880
            main_box = item.locator(".release-decision-main").bounding_box()
            visual_box = visual.bounding_box()
            assert main_box and visual_box
            assert visual_box["y"] >= main_box["y"] + main_box["height"] - 2
            expect_no_sideways_scroll(page, "#package-panel")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        finally:
            with suppress(Exception):
                page.set_viewport_size(viewport)
                if page.locator("#inspector").count():
                    close_inspector(page)
    item.get_by_role("button", name="Decide…", exact=True).click()
    expect(item.locator("[data-decision-form]")).to_be_visible()
    expect(visual).to_be_visible()
    page.keyboard.press("Escape")
    expect(item.locator("[data-decision-form]")).to_have_count(0)


def exercise_stage_tabs(page: Page) -> None:
    summary = page.locator("#checks-summary")
    expect(summary.get_by_role("tablist", name="Checks stages").get_by_role("tab")).to_have_count(len(CHECKS_STAGES))
    for part, title in zip(CHECKS_STAGES, ("KiCad checks", "Release package"), strict=True):
        expect(summary.locator(f'[data-summary-part="{part}"]').get_by_role("tab")).to_contain_text(title)
    retry = summary.locator("#checks-kicad-retry")
    if retry.count():
        expect(retry).to_have_text("Run checks again")
        expect(summary.locator('[role="tab"] #checks-kicad-retry')).to_have_count(0)
    choose_stage(page, "kicad")
    page.keyboard.press("End")
    expect_stage(page, "package")
    expect(page.locator("#checks-stage-package")).to_be_focused()
    page.keyboard.press("ArrowLeft")
    expect_stage(page, "kicad")
    expect(page.locator("#checks-stage-kicad")).to_be_focused()
    if page.viewport_size and page.viewport_size["width"] < 720:  # The tabs stand one above the other.
        for key, stage in (("ArrowDown", "package"), ("ArrowUp", "kicad")):
            page.keyboard.press(key)
            expect_stage(page, stage)
            expect(page.locator(f"#checks-stage-{stage}")).to_be_focused()
    expect(page.locator("#checks-review-caveat, #checks-mode, [data-checks-mode], #checks-handoff")).to_have_count(0)
    expect_no_sideways_scroll(page, "#checks-panel")


def expect_package_panel(page: Page) -> None:
    """What holds for the release package in every state."""
    expect(page.locator("#checks-panel > #package-panel")).to_be_visible()
    expect(page.locator("#checks-panel .panel .panel")).to_have_count(0)
    expect(page.locator("#package-release, #package-chips")).to_have_count(0)
    expect(page.locator("#package-panel")).not_to_contain_text(REVIEW_ARCHIVE)
    expect(page.locator('[data-summary-part="package"]')).not_to_contain_text("review only", ignore_case=True)
    expect_unique_ids(page)
    expect_no_sideways_scroll(page, "#package-panel")


def exercise_package_stage(page: Page) -> None:
    choose_stage(page, "package")
    expect(page.locator("#package-panel")).not_to_have_attribute("data-package-phase", "locked")
    expect(page.locator("#package-run")).to_be_visible()
    expect(page.locator("#checks-package-status")).to_have_text("Ready to build")
    expect_package_panel(page)
    exercise_package_about(page)
    exercise_package_target(page)


def exercise_package_about(page: Page) -> None:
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


def expect_at_most_one_primary(page: Page) -> None:
    primary = page.locator('#package-panel .btn[data-variant="primary"]')
    assert primary.count() <= 1, f"Expected at most one primary action in the package, found {primary.count()}"


def exercise_package_target(page: Page) -> None:
    """The target editor opens from its change link, closes clean at once and asks before it drops a changed draft."""
    target = page.locator("#package-target")
    change = page.locator("#package-target-change")
    form = page.locator("#package-target-form")
    expect(target).to_be_visible()
    expect(form).to_have_count(0)
    expect_at_most_one_primary(page)
    change.click()
    expect(form).to_be_visible()
    expect(change).to_have_count(0)
    expect_at_most_one_primary(page)
    expect_no_sideways_scroll(page, "#package-panel")
    page.keyboard.press("Escape")
    expect(form).to_have_count(0)
    expect(change).to_be_focused()
    change.click()
    expect(form).to_be_visible()
    page.locator("#package-target-profile").select_option("generic")
    expect(page.locator("#package-target-process")).to_have_count(0)
    page.locator("#package-target-profile").select_option("pcbway")
    page.locator("#package-target-process").select_option("standard")
    page.locator("#package-target-copper-weight").select_option("1")
    page.locator("#package-target-mask-color").select_option("black")
    expect_no_sideways_scroll(page, "#package-panel")
    page.locator("#package-target-profile").select_option("generic")
    expect(page.locator("#package-target-process")).to_have_count(0)
    page.locator("#package-target-profile").select_option("pcbway")
    expect(page.locator("#package-target-process")).to_have_value("standard")
    expect(page.locator("#package-target-copper-weight")).to_have_value("1")
    expect(page.locator("#package-target-mask-color")).to_have_value("black")
    page.locator("#package-target-profile").select_option("oshpark")
    expect(page.locator("#package-target-scope-assembly")).to_be_disabled()
    expect(page.locator("#package-target-scope-hint")).to_be_visible()
    expect(page.locator("#package-target-consequence")).to_be_visible()
    expect_at_most_one_primary(page)
    expect_no_sideways_scroll(page, "#package-panel")
    page.keyboard.press("Escape")
    discard = page.locator("#package-target-discard")
    expect(discard).to_be_visible()
    expect(discard.get_by_role("button", name="Keep editing")).to_be_focused()
    page.keyboard.press("Escape")
    expect(discard).to_have_count(0)
    expect(form).to_be_visible()
    page.locator("#package-target-cancel").click()
    expect(form).to_have_count(0)
    expect(change).to_be_focused()
    expect_package_panel(page)


def choose_rule(page: Page, rule: str) -> None:
    toggle = page.locator("[data-rule-list-toggle] button")
    if toggle.is_visible():
        toggle.click()
    page.locator(f'#checks-rules [data-rule-filter="{rule}"]').click()


def exercise_kicad_stage(page: Page) -> None:
    choose_stage(page, "kicad")
    findings = page.locator("#finding-list .finding")
    expect(findings.first).to_be_visible()
    total = findings.count()
    rule = findings.last.get_attribute("data-finding-code")
    matching = page.locator(f'#finding-list [data-finding-code="{rule}"]').count()
    assert matching < total, "The rule filter needs findings of more than one rule"
    choose_rule(page, rule)
    expect(findings).to_have_count(matching)
    expect(page.locator(f'#finding-list .finding:not([data-finding-code="{rule}"])')).to_have_count(0)
    choose_rule(page, "all")
    expect(findings).to_have_count(total)
    expect_no_sideways_scroll(page, "#checks-panel")


def expect_files_panel(page: Page) -> None:
    """What holds for Files in every state of the package."""
    expect(page.locator("#files-package-card")).to_be_visible()
    expect(page.locator("#files-panel .panel .panel")).to_have_count(0)
    expect(page.locator("#files-panel")).not_to_contain_text(REVIEW_ARCHIVE)
    expect_unique_ids(page)
    expect_no_sideways_scroll(page, "#files-panel")


def exercise_files(page: Page) -> None:
    expect_files_panel(page)
    expect(page.locator("#files-package-card .panel-header .badge")).to_have_text("Ready to build")
    expect(page.locator("#files-build-package")).to_be_enabled()
    expect(page.locator("#files-package-card")).to_have_attribute("data-package-scope", re.compile(r"^(assembly|bare_board)$"))
    expect(page.locator("#files-package-target")).to_be_visible()
    schematic = page.locator('#job-files [data-file-name="schematic.svg"]')
    pcb = page.locator('#job-files [data-file-name="pcb.svg"]')
    for file in (schematic, pcb):
        assert file.get_attribute("data-job-id")
        with page.expect_download() as download:
            file.click()
        assert download.value.suggested_filename == file.get_attribute("data-file-name")
    files_filter = page.locator("#job-files-filter")
    files_filter.fill("pcb.svg")
    expect(pcb).to_be_visible()
    expect(schematic).to_be_hidden()
    files_filter.fill("")
    expect(schematic).to_be_visible()
    open_inspector(page)
    set_fold(page.locator("#project-details"), True)
    expect(page.locator("#project-manufacturing-target")).to_be_visible()
    if page.viewport_size and page.viewport_size["width"] < 720:
        close_inspector(page)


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
    pins = page.locator("#net-details").get_by_role("button", name=re.compile(r"^\S+ LED_A$"))
    expect(pins).to_have_count(2)
    expect(pins.nth(0)).to_have_accessible_name("R1.2 LED_A")
    expect(pins.nth(1)).to_have_accessible_name("D1.2 LED_A")


def exercise_more_signals(page: Page) -> None:
    """Signals that are off share one button. Switched on, one is drawn and keeps a button of its own."""
    signals_off = page.locator('#lab-signal-group button[aria-pressed="false"]')
    more = page.locator("#lab-more-signals")
    expect(more).to_have_text(re.compile(r"^\d+ more signals$"))
    expect(signals_off).to_have_count(0)
    more.press("Enter")
    expect(more).to_have_text("Fewer signals")
    name = signals_off.first.inner_text().strip()
    signal = page.locator("#lab-legend").get_by_role("button", name=name, exact=True)
    signal.press("Enter")
    expect(signal).to_be_focused()
    expect(page.locator(f'#lab-scope [data-lab-trace="{name}"]')).to_have_count(1)
    more.click()
    expect(more).to_have_text(re.compile(r"^\d+ more signals$"))
    expect(signals_off).to_have_count(0)
    expect(signal).to_be_visible()


def exercise_lab(page: Page, label: str) -> None:
    page.goto(URL.replace("led-circuit", "garage-controller"))
    expect(page.get_by_role("combobox", name="Project", exact=True)).to_have_value("garage-controller")
    exercise_release_decision_visual(page)
    expect(page.get_by_role("tab", name="Lab", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Close Lab view")).to_have_count(0)
    page.get_by_role("button", name="Add view").click()
    expect(page.locator("#add-view-menu").get_by_role("button", name="Lab", exact=True)).to_have_count(0)
    page.keyboard.press("Escape")
    desktop = page.viewport_size["width"] >= 1360
    lab_tab = page.locator("#tab-Lab")
    before_box = lab_tab.bounding_box() if desktop else None
    if desktop:
        assert before_box is not None, "#tab-Lab has no box before entering Lab"
    open_view(page, "Lab")
    expect(page.locator("#lab-part-switch .lab-part-button")).to_have_count(2)
    if desktop:
        expect(lab_tab).to_be_visible()
        after_box = lab_tab.bounding_box()
        assert after_box is not None, "#tab-Lab has no box after entering Lab"
        assert abs(after_box["x"] - before_box["x"]) <= 1
    expect(page.locator("#inspector-toggle")).to_be_enabled()
    open_inspector(page)
    expect_view_tabs_layout(page)
    expanded_icon_color = inspector_toggle_icon_color(page)
    status = page.locator("#project-status")
    set_fold(status, True)
    for name in ("checks", "package", "lab", "notes", "files", "components", "nets", "bom"):
        expect(status.locator(f'[data-status-row="{name}"]')).to_be_visible()
    expect(status.locator('[data-status-row="lab"]')).to_have_attribute("aria-current", "true")
    if page.viewport_size["width"] == 390:
        status.locator('[data-status-row="notes"]').click()
        expect(page.locator("#notes-title")).to_be_focused()
        open_view(page, "Lab")
        open_inspector(page)
        status.locator('[data-status-row="bom"]').click()
        expect(page.locator("#inspector")).to_be_hidden()
        expect(page.locator("#design-table-title-bom")).to_be_focused()
        open_view(page, "Lab")
        open_inspector(page)
    page.keyboard.press("i")
    expect(page.locator("#inspector")).to_be_hidden()
    page.keyboard.press("i")
    expect(page.locator("#inspector")).to_be_visible()
    close_inspector(page)
    parts = page.locator("#lab-part-switch")
    expect(page.locator("#view-tabs-actions")).to_have_count(0)
    expect(page.locator("#view-tabs > #lab-part-switch")).to_have_count(1)
    expect(page.locator("#view-tabs > #inspector-toggle")).to_have_count(1)
    expect_view_tabs_layout(page)
    rest_icon_color = inspector_toggle_icon_color(page)
    assert expanded_icon_color != rest_icon_color, (expanded_icon_color, rest_icon_color)
    expect(parts.locator(".tray-chip.lab-part-button")).to_have_count(2)
    expect(page.locator("#lab-panel")).not_to_contain_text(re.compile(r"Revision [a-f0-9]{12}"))
    circuit = parts.get_by_role("button", name=re.compile(r"^Circuit"))
    circuit.click()
    expect(circuit).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#lab-header")).to_have_count(0)
    expect(parts.locator(".lab-part-button .badge[data-variant='count']").first).to_be_visible()
    expect(parts.get_by_role("button", name=re.compile(r"^Firmware(?: \d+ firmware runs?)?$"))).to_have_count(1)
    expect(parts.get_by_role("button", name=re.compile(r"^Circuit(?: \d+ circuit results?)?$"))).to_have_count(1)
    model = page.locator("#lab-about-model")
    if model.count():
        set_fold(model, True)
        ports = model.locator("#lab-ports")
        if ports.count():
            expect(ports.locator("#lab-ports-table [data-port-ref]").first).to_be_visible()
        sources = model.locator("#lab-bench-sources")
        if sources.count():
            expect(sources.locator("[data-bench-source]").first).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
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
    details = page.locator("#lab-run-details")
    toggle = page.locator("#lab-run-details-toggle")
    expect(details).to_be_hidden()
    toggle.press("Enter")
    expect(page.locator("#inspector")).to_be_visible()
    expect(page.locator("#inspector-lab-run")).to_be_visible()
    expect(page.locator("#inspector-lab-run #lab-run-details")).to_be_visible()
    expect(page.locator("#inspector-lab-run > summary")).to_be_focused()
    limitations = page.locator("#lab-limitations")
    limitations.locator("summary").click()
    expect(limitations.get_by_role("listitem")).to_have_text(newest_report(page, "garage-controller")["limitations"])
    close_inspector(page)
    expect(details).to_be_hidden()
    expect(toggle).to_be_focused()
    expect(page.locator("#lab-current-results [data-lab-result].record").first).to_be_visible()
    first_result = page.locator("#lab-result-list [data-lab-result]").first
    expect(first_result).to_have_attribute("aria-current", "true")
    expect(page.locator('[data-check-name="Command pulse width"]')).to_contain_text("2200")
    chart = page.locator("#lab-scope svg[role=group]")
    chart.press("End")
    expect(page.locator("#lab-readout")).to_contain_text("2800 ms")
    expect(page.locator('[data-lab-trace="LOCK LED current"]')).to_have_count(1)
    expect(page.locator('[data-lab-trace="LOCK contact"]')).to_have_count(1)
    exercise_more_signals(page)
    exercise_scope_layout(page)
    exercise_scope_readings(page)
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

    previous_id = first_result.get_attribute("data-lab-result")
    page.locator('[data-lab-field="scenario"] select').select_option("sweep")
    supply.fill("0")
    run.click()
    expect_run_ends(page)
    expect(page.locator("#lab-run-summary")).to_contain_text("Unavailable")
    expect(page.locator("#lab-result-header #lab-limitations-list")).to_be_visible()
    expect(page.locator("details#lab-limitations")).to_have_count(0)
    expect_unique_ids(page)
    toggle.click()
    expect(page.locator("#inspector-lab-run")).to_be_visible()
    expect(details).to_be_visible()
    expect(page.locator("#inspector-lab-run #lab-limitations")).to_have_count(0)
    expect_unique_ids(page)
    close_inspector(page)
    page.locator(f'[data-lab-result="{previous_id}"]').click()
    expect(page.locator("#lab-run-summary")).to_contain_text("Simulated")
    expect(page.locator("#lab-result-header #lab-limitations-list")).to_have_count(0)
    expect(details).to_be_hidden()


def exercise_scope_readings(page: Page) -> None:
    chart = page.locator("#lab-waveforms")
    overlay = page.locator("[data-reading-of]")
    chart.scroll_into_view_if_needed()
    expect(chart.locator("[data-lab-trace][stroke-dasharray]")).to_have_count(0)
    expect(page.locator("#lab-signal-group button [data-signal-mark]").first).to_be_attached()
    if chart.locator('[data-lab-cursor="A"] line').get_attribute("data-pinned") == "true":
        chart.click(position={"x": chart.bounding_box()["width"] / 3, "y": 40})
    chart.hover(position={"x": chart.bounding_box()["width"] / 2, "y": 40})
    expect(overlay).to_be_visible()
    expect(page.locator("[data-lab-reading]").first).to_be_visible()
    expect(chart.locator("[data-lab-trace-end]").first).to_be_hidden()
    expect(page.locator("#lab-reading-time")).not_to_be_empty()
    page.wait_for_function("""() => [...document.querySelectorAll('[data-reading-signal]')].some(value => {
        const row = [...document.querySelectorAll('#lab-cursor-values [data-lab-signal]')]
            .find(item => item.dataset.labSignal === value.dataset.readingSignal);
        const text = value.querySelector('.lab-scope-reading-value')?.textContent;
        return row && text && !text.includes(' to ') && text === row.querySelector('dd')?.textContent;
    })""")
    page.mouse.move(0, 0)
    expect(overlay).to_be_hidden()
    expect(chart.locator("[data-lab-trace-end]").first).to_be_visible()
    if page.viewport_size["width"] == 390:
        open_inspector(page)
    chart.hover(position={"x": chart.bounding_box()["width"] / 2, "y": 40})
    expect(overlay).to_be_visible()
    page.keyboard.press("Escape")
    expect(overlay).to_be_hidden()
    if page.viewport_size["width"] == 390:
        expect(page.locator("#inspector")).to_be_visible()
        close_inspector(page)
    field = page.locator('[data-lab-field="voltage"] input')
    field.focus()
    field.evaluate("""el => {
        window.smokeFieldEscape = false;
        el.addEventListener('keydown', event => {
            if (event.key === 'Escape') window.smokeFieldEscape = true;
        }, {once: true});
    }""")
    chart.hover(position={"x": chart.bounding_box()["width"] / 2, "y": 40})
    expect(overlay).to_be_visible()
    expect(field).to_be_focused()
    page.keyboard.press("Escape")
    assert page.evaluate("window.smokeFieldEscape")
    chart.focus()
    chart.press("ArrowRight")
    expect(page.locator('[data-reading-of="A"]')).to_be_visible()
    exercise_scope_gestures(page)
    exercise_scope_edges(page)
    chart.press("End")


def exercise_scope_gestures(page: Page) -> None:
    chart = page.locator("#lab-waveforms")
    chart.press("Home")
    page.get_by_role("button", name="Less time per division").click()
    chart.scroll_into_view_if_needed()
    box = chart.bounding_box()
    x, y = box["x"] + box["width"] * 0.7, box["y"] + 40
    page.mouse.move(x, y)
    ticks = chart.locator(":scope > text")
    before = ticks.first.text_content()
    page.mouse.wheel(0, 120)
    page.wait_for_function("""() => new Promise(resolve => setTimeout(resolve, 250))""")
    assert ticks.first.text_content() == before
    chart.scroll_into_view_if_needed()
    box = chart.bounding_box()
    x, y = box["x"] + box["width"] * 0.7, box["y"] + 40
    page.mouse.move(x, y)
    page.keyboard.down("Shift")
    page.mouse.wheel(0, 120)
    page.keyboard.up("Shift")
    expect(ticks.first).not_to_have_text(before)
    page.evaluate("""() => {
        window.scopeLabels = [];
        const labels = () => [...document.querySelectorAll('#lab-waveforms [data-lab-lane]')]
            .map(lane => [...lane.querySelectorAll(':scope > text')].map(text => text.textContent).join('|'));
        window.scopeLabels.push(labels());
        window.scopeObserver = new MutationObserver(() => window.scopeLabels.push(labels()));
        window.scopeObserver.observe(document.querySelector('#lab-waveforms'), {subtree: true, childList: true, characterData: true});
    }""")
    page.mouse.move(x, y)
    page.mouse.down()
    for step in range(1, 9):
        page.mouse.move(x - step * 12, y)
        expect(page.locator("[data-reading-of]")).to_be_hidden()
    changes = page.evaluate("""() => {
        window.scopeObserver.disconnect();
        return window.scopeLabels[0].map((_, i) =>
            window.scopeLabels.slice(1).reduce((count, row, n) =>
                count + (row[i] !== window.scopeLabels[n][i] ? 1 : 0), 0));
    }""")
    page.mouse.up()
    assert all(count <= 1 for count in changes), changes
    page.get_by_role("button", name="Whole run").click()


def exercise_scope_edges(page: Page) -> None:
    original = page.viewport_size
    try:
        page.set_viewport_size({"width": 390, "height": 844})
        chart = page.locator("#lab-waveforms")
        page.wait_for_function("""() => {
            const plot = document.querySelector('#lab-scope-plot');
            const wave = document.querySelector('#lab-waveforms');
            return Math.abs(wave.viewBox.baseVal.width - plot.clientWidth) <= 1;
        }""")
        chart.scroll_into_view_if_needed()
        box = chart.bounding_box()
        for fraction in (0.02, 0.98):
            page.mouse.move(box["x"] + box["width"] * fraction, box["y"] + 40)
            expect(page.locator("[data-lab-reading]").first).to_be_visible()
            assert page.evaluate("""() => {
                const plot = document.querySelector('#lab-scope-plot').getBoundingClientRect();
                return document.documentElement.scrollWidth <= innerWidth &&
                    [...document.querySelectorAll('[data-lab-reading]')].every(card => {
                        const rect = card.getBoundingClientRect();
                        return rect.left >= plot.left - 1 && rect.right <= plot.right + 1;
                    });
            }""")
    finally:
        page.set_viewport_size(original)


def exercise_board_reading(page: Page) -> None:
    chart = page.locator("#lab-waveforms")
    if chart.get_attribute("data-zoomed") == "true":
        page.get_by_role("button", name="Whole run").click()
    chart.press("Home")
    chart.scroll_into_view_if_needed()
    cursor = page.locator('[data-lab-cursor="A"]')
    board_time = page.locator("#lab-bench-board #field-time")
    before_cursor = cursor.get_attribute("transform")
    before_time = board_time.input_value()
    box = chart.bounding_box()
    x, y = box["x"] + box["width"] * 0.8, box["y"] + 40
    page.mouse.move(x, y)
    expect(page.locator('[data-reading-of="pointer"]')).to_be_visible()
    assert cursor.get_attribute("transform") == before_cursor
    assert board_time.input_value() == before_time
    page.mouse.click(x, y)
    expect(cursor).not_to_have_attribute("transform", before_cursor)
    before_cursor = cursor.get_attribute("transform")
    before_time = board_time.input_value()
    page.mouse.move(x, y)
    page.mouse.down()
    for step in range(1, 9):
        page.mouse.move(x - box["width"] * 0.6 * step / 8, y)
    expect(cursor).not_to_have_attribute("transform", before_cursor)
    expect(board_time).not_to_have_value(before_time)
    page.mouse.up()
    before_cursor = cursor.get_attribute("transform")
    before_time = board_time.input_value()
    page.mouse.move(box["x"] + box["width"] * 0.6, y)
    expect(page.locator('[data-reading-of="pointer"]')).to_be_visible()
    assert cursor.get_attribute("transform") == before_cursor
    assert board_time.input_value() == before_time


def exercise_calm_lab(page: Page) -> None:
    """Device loading appears only as a whole section that names its devices."""
    loading = page.locator("#lab-device-loading")
    if loading.count():
        expect(page.locator("#lab-device-loading-title")).to_be_visible()
        expect(loading.locator("[data-loading-ref]").first).to_be_attached()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


def exercise_calm_fields(page: Page) -> None:
    """Availability and refinement stay out of Inspect on a run that memory did not limit."""
    open_view(page, "3D View")
    open_inspector(page)
    expect(page.locator("#inspector-visualization")).to_be_visible()
    if page.locator('[data-limited-by="memory"]').count():
        return
    expect(page.locator("#field-availability")).to_have_count(0)
    expect(page.locator("#field-refine")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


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
    expect(board.locator("#lab-field-status")).to_have_text("Fields ready. Calculated, not measured.")
    expect(board.locator(".field-copper")).to_be_visible()


def exercise_bench_special_layouts(page: Page) -> None:
    """Check persisted row sizing and a compact operating-point report in a separate tab."""
    other = page.context.new_page()
    other.set_viewport_size({"width": 1400, "height": 900})
    original_sizes = page.evaluate("localStorage.getItem('trace-panel-sizes')")
    try:
        other.goto(page.url)
        other.evaluate("""() => localStorage.setItem('trace-panel-sizes',
            JSON.stringify({'lab-scope-height-resize': 950}))""")
        other.reload()
        open_view(other, "Lab")
        other.locator("#lab-part-switch").get_by_role("button", name=re.compile(r"^Circuit")).click()
        other.locator("[data-lab-result]").first.click()
        expect_fields(other)
        if other.locator("#inspector").count():
            close_inspector(other)
        board = other.locator("#lab-bench-board")
        places = other.locator("#lab-bench-places")
        handle = other.locator("#lab-scope-height-resize")
        expect(handle).to_be_visible()
        assert other.locator("#lab-scope").bounding_box()["height"] < 950
        for key in ("Home", "End"):
            handle.focus()
            handle.press(key)
            other.wait_for_function("""() => {
                const a = document.querySelector('.viewer-canvas').getBoundingClientRect();
                const b = document.querySelector('.field-board-canvas').getBoundingClientRect();
                return Math.abs(a.height - b.height) <= 2;
            }""")
            board_box, places_box = board.bounding_box(), places.bounding_box()
            print(f"bench row {key}: board={board_box}, places={places_box}")
            assert board_box["y"] + board_box["height"] <= places_box["y"] + 1
            assert other.evaluate("""() => 'lab-scope-height-resize:row' in
                JSON.parse(localStorage.getItem('trace-panel-sizes'))""")
        handle.dblclick()
        assert other.evaluate("""() => !('lab-scope-height-resize:row' in
            JSON.parse(localStorage.getItem('trace-panel-sizes') || '{}'))""")
        other.evaluate("localStorage.removeItem('trace-panel-sizes')")

        def operating_point(route):
            response = route.fetch()
            result = response.json()
            report = result["report"]
            report["axis"], report["x"], report["status"] = "s", [0], "simulated"
            report["traces"] = [{**trace, "values": trace["values"][:1]} for trace in report["traces"][:3]]
            route.fulfill(response=response, json=result)

        other.route(re.compile(r"/api/projects/[^/]+/lab/results/[^/?]+$"), operating_point)
        other.reload()
        open_view(other, "Lab")
        other.locator("#lab-part-switch").get_by_role("button", name=re.compile(r"^Circuit")).click()
        other.locator("[data-lab-result]").first.click()
        expect_fields(other)
        if other.locator("#inspector").count():
            close_inspector(other)
        expect(other.locator("#lab-bench-grid")).to_have_attribute("data-bench-layout", "compact")
        scope_box = other.locator("#lab-scope").bounding_box()
        board_box, places_box = board.bounding_box(), places.bounding_box()
        checks_box = other.locator("#lab-checks").bounding_box()
        print(f"bench compact: board={board_box}, scope={scope_box}, places={places_box}, checks={checks_box}")
        assert scope_box["y"] + scope_box["height"] - 1 <= places_box["y"]
        assert places_box["y"] - (scope_box["y"] + scope_box["height"]) <= 24
        assert places_box["x"] >= board_box["x"] + board_box["width"]
        expect(other.locator("#lab-scope-height-resize")).to_have_count(0)
        board_handle = other.locator("#lab-board-height-resize")
        expect(board_handle).to_be_visible()
        expect(board_handle).to_have_attribute("aria-label", "Resize board height")
        assert checks_box["y"] >= max(board_box["y"] + board_box["height"],
                                       places_box["y"] + places_box["height"]) - 1
    finally:
        other.evaluate("""value => value === null ? localStorage.removeItem('trace-panel-sizes')
            : localStorage.setItem('trace-panel-sizes', value)""", original_sizes)
        other.close()


def exercise_scope_layout(page: Page) -> None:
    """Exercise the same scope nodes across compact and docked layouts."""
    original = page.viewport_size
    assert original
    cursor = page.locator("#lab-cursor-b")
    try:
        page.set_viewport_size({"width": 1400, "height": 900})
        page.wait_for_function("() => window.innerWidth === 1400")
        if page.locator("#inspector").count():
            close_inspector(page)
        scope = page.locator("#lab-scope")
        expect(page.locator("#lab-legend")).to_be_visible()
        page.evaluate("window.smokeScopeLegend = document.querySelector('#lab-legend')")
        channel = page.locator("#lab-channel-grid .lab-channel-name").first
        if channel.count():
            channel.click()
            expect(channel).to_have_attribute("aria-pressed", "false")
            decorations = channel.evaluate("""button => ({
                number: getComputedStyle(button.querySelector('.lab-channel-number')).textDecorationLine,
                label: getComputedStyle(button.querySelector(':scope > span')).textDecorationLine,
            })""")
            print(f"hidden channel decorations: {decorations}")
            assert decorations["number"] == "none"
            assert "line-through" in decorations["label"]
            channel.click()
            expect(channel).to_have_attribute("aria-pressed", "true")
        expect(cursor).to_have_attribute("aria-pressed", "false")
        cursor.click()
        expect(cursor).to_have_attribute("aria-pressed", "true")
        if page.locator("#lab-bench-grid").count():
            page.locator("#lab-bench-grid").evaluate("""grid => {
                for (let parent = grid.parentElement; parent; parent = parent.parentElement) parent.scrollTop = 0;
                window.scrollTo(0, 0);
            }""")
        seen_modes = set()
        for width in (1400, 850, 390, 550, 620, 760, 900):
            page.set_viewport_size({"width": width, "height": 900})
            page.wait_for_function("width => window.innerWidth === width", arg=width)
            if width == 1400 and page.locator("#lab-bench-grid").count():
                page.wait_for_function("""() => document.querySelector('#lab-bench-grid').clientWidth >= 960
                    || document.querySelector('#inspector')""")
                if page.locator("#inspector").count():
                    close_inspector(page)
                page.wait_for_function("() => document.querySelector('#lab-bench-grid').clientWidth >= 960")
            page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
            page.wait_for_function("""() => {
                const stage = document.querySelector('#lab-scope-stage');
                const wave = document.querySelector('#lab-waveforms');
                if (!stage || !wave) return false;
                const style = getComputedStyle(stage);
                const content = stage.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
                return Math.abs(wave.viewBox.baseVal.width - content) <= 4;
            }""")
            geometry = page.evaluate("""() => {
                const rect = selector => {
                    const r = document.querySelector(selector).getBoundingClientRect();
                    return {left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width};
                };
                const stage = document.querySelector('#lab-scope-stage');
                const style = getComputedStyle(stage);
                return {
                    scopeWidth: document.querySelector('#lab-scope').clientWidth,
                    legend: rect('#lab-legend'), stage: rect('#lab-scope-stage'),
                    stageContent: stage.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight),
                    waveWidth: document.querySelector('#lab-waveforms').viewBox.baseVal.width,
                    channels: [...document.querySelectorAll('#lab-channel-grid [data-lab-channel]')].map(el => {
                        const r = el.getBoundingClientRect();
                        return {left: r.left, top: r.top, bottom: r.bottom};
                    }),
                    sameLegend: window.smokeScopeLegend === document.querySelector('#lab-legend'),
                    title: document.querySelector('#lab-bench-board .field-board-title')
                        ? rect('#lab-bench-board .field-board-title') : null,
                    scopeTitle: rect('#lab-scope-header .lab-scope-title-row'),
                    documentWidth: document.documentElement.scrollWidth, viewportWidth: window.innerWidth,
                    controlsWidth: document.querySelector('#lab-scope-controls').clientWidth,
                    controlsScrollWidth: document.querySelector('#lab-scope-controls').scrollWidth,
                };
            }""")
            print(f"scope viewport={width}: {geometry}")
            assert geometry["sameLegend"]
            expect(cursor).to_have_attribute("aria-pressed", "true")
            assert geometry["documentWidth"] <= geometry["viewportWidth"]
            assert geometry["controlsScrollWidth"] <= geometry["controlsWidth"] + 1
            legend, stage = geometry["legend"], geometry["stage"]
            channels = geometry["channels"]
            if geometry["scopeWidth"] >= 760:
                seen_modes.add("wide")
                assert legend["right"] <= stage["left"] + 1
                assert 235 <= legend["width"] <= 245
                assert geometry["waveWidth"] <= geometry["scopeWidth"] - 240
                assert abs(geometry["waveWidth"] - geometry["stageContent"]) <= 4
            else:
                seen_modes.add("narrow")
                assert legend["bottom"] <= stage["top"] + 1
                handle = page.locator("#lab-scope-height-resize")
                if width == 1400 and handle.is_visible():
                    before_legend_h = legend["bottom"] - legend["top"]
                    before_scope_h = scope.bounding_box()["height"]
                    handle.focus()
                    handle.press("End")
                    page.wait_for_function(
                        "height => document.querySelector('#lab-scope').getBoundingClientRect().height > height + 10",
                        arg=before_scope_h,
                    )
                    after_scope_h = scope.bounding_box()["height"]
                    after_legend_h = page.locator("#lab-legend").bounding_box()["height"]
                    print(f"scope resize: {before_scope_h} -> {after_scope_h}; "
                          f"legend: {before_legend_h} -> {after_legend_h}")
                    assert abs(after_legend_h - before_legend_h) <= 2
                    handle.dblclick()
                    page.wait_for_function(
                        "height => Math.abs(document.querySelector('#lab-scope').getBoundingClientRect().height - height) <= 2",
                        arg=before_scope_h,
                    )
                    if page.locator("#lab-bench-grid").count():
                        assert page.evaluate("""() => !('lab-scope-height-resize:row' in
                            JSON.parse(localStorage.getItem('trace-panel-sizes') || '{}'))""")
                if len(channels) >= 2:
                    first, second = channels[:2]
                    if geometry["scopeWidth"] < 500:
                        assert second["top"] >= first["bottom"] - 1
                    else:
                        assert abs(first["top"] - second["top"]) <= 1 and second["left"] > first["left"]
                if width == 1400 and geometry["title"]:
                    assert abs(geometry["scopeTitle"]["bottom"] - geometry["title"]["bottom"]) <= 2
            if width == 1400 and geometry["title"]:
                assert geometry["scopeWidth"] < 760
            if width == 390:
                expect(page.locator("#lab-channel-grid .lab-channel-remove").first).to_be_visible()
            if 500 <= geometry["scopeWidth"] < 600:
                expect(page.locator("#lab-channel-grid .lab-channel-remove").first).to_be_hidden()
        assert seen_modes == {"narrow", "wide"}
        assert scope.is_visible()
    finally:
        if cursor.get_attribute("aria-pressed") == "true":
            cursor.click()
        page.set_viewport_size(original)
        page.evaluate("delete window.smokeScopeLegend")


def exercise_bench_layout(page: Page) -> None:
    """A waveform and its calculated places follow the available results width."""
    original = page.viewport_size
    grid = page.locator("#lab-bench-grid")
    board = page.locator("#lab-bench-board")
    scope = page.locator("#lab-scope")
    places = page.locator("#lab-bench-places")
    expect(grid).to_have_attribute("data-bench-layout", "band")
    try:
        if page.locator("#inspector").count():
            close_inspector(page)
        exercise_scope_layout(page)
        for width in (1400, 2000, 850, 390):
            page.set_viewport_size({"width": width, "height": 900})
            page.wait_for_function(
                """width => {
                    const grid = document.querySelector('#lab-bench-grid');
                    return width < 960 ? grid.clientWidth < 960 :
                        width === 2000 ? grid.clientWidth >= 1360 :
                        grid.clientWidth >= 960 && grid.clientWidth < 1360;
                }""",
                arg=width,
            )
            if width == 2000:
                page.wait_for_function("""() => {
                    const scope = document.querySelector('#lab-scope').getBoundingClientRect();
                    const places = document.querySelector('#lab-bench-places').getBoundingClientRect();
                    return scope.right < places.left;
                }""")
            boxes = [element.bounding_box() for element in (board, scope, places)]
            assert all(boxes), f"Missing bench geometry at {width}: {boxes}"
            board_box, scope_box, places_box = boxes
            print(f"bench {width}: board={board_box}, scope={scope_box}, places={places_box}")
            if width == 2000:
                assert board_box["x"] + board_box["width"] < scope_box["x"]
                assert scope_box["x"] + scope_box["width"] < places_box["x"]
                handle = page.locator("#lab-scope-height-resize")
                before = grid.bounding_box()["height"]
                handle.focus()
                handle.press("ArrowUp")
                page.wait_for_function("""height => {
                    const delta = height - document.querySelector('#lab-bench-grid').getBoundingClientRect().height;
                    return delta >= 4 && delta <= 16;
                }""", arg=before)
                print(f"bench A5 resize: {before} -> {grid.bounding_box()['height']}")
                handle.dblclick()
            elif width == 1400:
                assert board_box["x"] < scope_box["x"]
                assert places_box["y"] >= scope_box["y"] + scope_box["height"] - 1
                left = places.locator(".field-places").bounding_box()
                right = places.locator(".field-connections, #field-validity").first.bounding_box()
                assert left and right and left["x"] < right["x"]
                expect(page.locator("#lab-scope-height-resize")).to_be_visible()
                page.set_viewport_size({"width": width, "height": 800})
                row = places.locator("[data-field-place]").last
                row.scroll_into_view_if_needed()
                board_box, places_box = board.bounding_box(), places.bounding_box()
                assert board_box and places_box
                print(f"bench scrolled: board={board_box}, places={places_box}")
                assert board_box["y"] + board_box["height"] <= places_box["y"] + 1
                assert row.evaluate("""el => {
                    const rect = el.getBoundingClientRect();
                    const hit = document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2);
                    return el.contains(hit);
                }""")
            elif width == 850:
                assert board_box["y"] < places_box["y"] < scope_box["y"]
            else:
                assert board.evaluate("el => getComputedStyle(el).position") == "sticky"
                for handle in ("lab-bench-resize", "lab-board-height-resize", "lab-places-height-resize",
                               "lab-scope-height-resize", "lab-events-stack-resize"):
                    expect(page.locator(f"#{handle}")).to_be_hidden()
        assert grid.evaluate("""el => {
            const ids = [...el.querySelectorAll('#lab-bench-board, #lab-scope, #lab-bench-places')].map(item => item.id);
            return ids.join(',') === 'lab-bench-board,lab-scope,lab-bench-places';
        }""")
        page.set_viewport_size({"width": 1400, "height": 900})
        validity = places.locator("details.field-fold").filter(has_text="Validity and stack")
        summary = validity.locator("summary")
        summary.click()
        expect(validity).to_have_attribute("open", "")
        summary.focus()
        for width in (850, 1400):
            page.set_viewport_size({"width": width, "height": 900})
            page.wait_for_function(
                """width => width < 960
                    ? document.querySelector('#lab-bench-grid').clientWidth < 960
                    : document.querySelector('#lab-bench-grid').clientWidth >= 960""",
                arg=width,
            )
            page.wait_for_function("""width => {
                const places = document.querySelector('#lab-bench-places');
                const scope = document.querySelector('#lab-scope');
                const inPair = !!places.closest('.lab-bench-pair');
                return width < 960 ? inPair && places.getBoundingClientRect().top < scope.getBoundingClientRect().top :
                    !inPair && places.getBoundingClientRect().top >= scope.getBoundingClientRect().bottom - 1;
            }""", arg=width)
            expect(validity).to_have_attribute("open", "")
            assert summary.evaluate("el => document.activeElement === el && el.closest('#lab-bench-places')")
        summary.click()
        exercise_bench_special_layouts(page)
    finally:
        page.set_viewport_size(original)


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
    expect(source).to_contain_text("Current at J2.1")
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


def expect_result_hint(view: Locator) -> None:
    expect(view.locator('[data-board-hint="result"]')).to_be_visible()
    expect(view.locator('[data-board-hint-part="scope"]').first).to_be_visible()
    expect(view.locator('[data-board-hint-part="connection"]').first).to_be_visible()


def exercise_hover_highlights(page: Page) -> None:
    """Hovering rows in Lab Places, Scope and results highlights them on both 2D Traces and 3D model."""
    board = page.locator("#lab-bench-board")
    places_button = page.locator("#field-places button").first
    title = page.locator("#lab-board-title")

    # 2D Traces: Places span hint
    places_button.scroll_into_view_if_needed()
    places_button.hover()
    expect(board.locator('[data-board-hint="span"]')).to_be_visible()
    expect(board.locator('[data-board-hint-end="from"]')).to_be_visible()
    expect(board.locator('[data-board-hint-end="to"]')).to_be_visible()
    title.hover()
    expect(board.locator("[data-board-hint]")).to_have_count(0)

    # 2D Traces: Scope channel chip hint + active flag
    channel = page.locator("#lab-legend [data-lab-channel]").first
    channel.scroll_into_view_if_needed()
    channel.hover()
    expect(board.locator("[data-board-hint]")).to_be_visible()
    expect(board.locator('[data-hint-active="true"]').first).to_be_visible()
    title.hover()
    expect(board.locator("[data-board-hint]")).to_have_count(0)

    # 2D Traces: linked cursor readout row hint
    readout_row = page.locator('#lab-cursor-values .lab-cursor-row[data-board-linked="true"]').first
    readout_row.scroll_into_view_if_needed()
    readout_row.hover()
    expect(board.locator("[data-board-hint]")).to_be_visible()
    title.hover()
    expect(board.locator("[data-board-hint]")).to_have_count(0)

    # 2D Traces: selected result hint in place of the passive flags
    selected_row = page.locator('#lab-result-list [data-lab-result][aria-current="true"]')
    selected_row.hover()
    expect_result_hint(board)
    expect(board.locator('[data-board-hint-part="place"]')).to_be_visible()
    expect(board.locator(".field-flag")).to_have_count(0)
    title.hover()
    expect(board.locator("[data-board-hint]")).to_have_count(0)

    # 3D model: span hint + dark color-scheme on hint SVG overlay
    if page.evaluate("!!document.createElement('canvas').getContext('webgl2')"):
        mode_group = page.locator("#lab-board-mode")
        mode_group.get_by_role("button", name="3D model", exact=True).click()
        expect(board.locator(".viewer-model canvas")).to_be_visible()
        places_button.scroll_into_view_if_needed()
        places_button.hover()
        hint_svg = board.locator(".board-hint-svg")
        expect(hint_svg.locator('[data-board-hint="span"]')).to_be_visible()
        scheme = hint_svg.evaluate("el => getComputedStyle(el).colorScheme")
        assert scheme == "dark", f"Expected dark color-scheme on .board-hint-svg, got {scheme!r}"
        title.hover()
        expect(board.locator("[data-board-hint]")).to_have_count(0)

        # 3D model: selected result hint in place of the passive flags
        selected_row.hover()
        expect_result_hint(hint_svg)
        expect(hint_svg.locator('[data-board-hint-part="place"]')).to_be_visible()
        expect(board.locator(".board-mark-flag:not(.board-mark-hint-hidden)")).to_have_count(0)
        title.hover()
        expect(board.locator("[data-board-hint]")).to_have_count(0)
        mode_group.get_by_role("button", name="Traces", exact=True).click()
        expect(board.locator(".field-copper")).to_be_visible()


def exercise_field_layers(page: Page, tab: str, label: str, desktop: bool = False) -> None:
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
    open_inspector(page)
    visualization = page.locator("#inspector-visualization")
    set_fold(visualization, True)
    for layer, name in (("impedance", "Impedance"), ("magnetic-field", "Magnetic field"), ("voltage-drop", "Voltage drop")):
        visualization.locator(f'[data-field-layer="{layer}"] input').check()
        expect(strip.locator("#field-name")).to_have_text(name)
    if desktop and (tab == "Layout" or page.evaluate("!!document.createElement('canvas').getContext('webgl2')")):
        places_section = page.locator("#inspector-places")
        set_fold(places_section, True)
        place_row = places_section.locator("[data-field-place]").first
        place_row.scroll_into_view_if_needed()
        place_row.hover()
        expect(page.locator(".trace-viewer [data-board-hint]")).to_be_visible()
        page.locator("#inspector").locator(".pane-header").hover()
        expect(page.locator(".trace-viewer [data-board-hint]")).to_have_count(0)
    close_inspector(page)
    page.locator("#field-name").click()
    expect(page.locator("#inspector")).to_be_visible()
    expect(visualization).to_be_visible()
    expect(visualization.locator('[data-field-layer="voltage-drop"] input')).to_be_focused()
    close_inspector(page)
    time_control = strip.locator("#field-time")
    time_control.press("Home")
    start = time_control.get_attribute("aria-valuetext")
    time_control.press("End")
    expect(time_control).not_to_have_attribute("aria-valuetext", start or "")
    if tab == "3D View":
        page.get_by_role("button", name="Layers", exact=True).click()
        for selector in (
            "#layers-simulation-shown", "#layers-quantity", '[data-canvas-layer-mark="flow"]',
            '[data-layer-group="copper"]', '[data-layer-group="model"]', "#view-open-visualization",
        ):
            expect(page.locator(selector)).to_be_visible()
        page.locator("#view-open-visualization").click()
        expect(visualization).to_be_visible()
        expect(visualization.locator('[data-field-layer="voltage-drop"] input')).to_be_focused()
        if page.viewport_size and page.viewport_size["width"] >= 720:
            expect(page.locator("#canvas-layers")).to_be_visible()
            expect_unique_ids(page)
        close_inspector(page)
    expect_unique_ids(page)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-fields-{tab.split()[0].lower()}.png"))


def answer_with(answer: dict, route) -> None:
    route.fulfill(json=answer)


def answer_with_route_finding(route) -> None:
    if route.request.method != "GET":
        route.fallback()
        return
    response = route.fetch()
    project = response.json()
    revision = project["revision"]
    segment = {"from_mm": [1, 1], "to_mm": [4, 1], "layer": "F.Cu", "width_mm": 0.2}
    geometry = {
        "segments": [segment],
        "vias": [{"at_mm": [2, 1], "diameter_mm": 0.6, "drill_mm": 0.3}],
        "pads": [
            {"ref": "U1", "pin": "1", "at_mm": [1, 1], "layer": "F.Cu"},
            {"ref": "C1", "pin": "1", "at_mm": [4, 1], "layer": "F.Cu"},
        ],
    }
    path = {
        "rule_id": "smoke-route", "from_pad": "U1.1", "to_pad": "C1.1", "net": "VDD",
        "status": "fail", "reason": None, "length_mm": 3, "via_count": 1, "layer_changes": 0,
        "layers": ["F.Cu"], "limits": {"max_length_mm": 2, "max_vias": 0}, "geometry": geometry,
        "return_path": {"status": "reported", "target": {"pad": "U1.2"}, "routed_length_mm": 3,
                        "via_count": 1, "layer_changes": 0, "layers": ["F.Cu"], "geometry": geometry},
        "revision": revision,
    }
    finding = {"severity": "error", "code": "routed_path", "message": "Route too long",
               "rule_id": path["rule_id"], "routed_path": path}
    job = next((item for item in project["jobs"] if item["kind"] == "checks" and item["revision"] == revision), None)
    if job is None:
        job = {"id": "smoke-checks", "kind": "checks", "revision": revision, "status": "ready",
               "findings": [], "files": []}
        project["jobs"].insert(0, job)
    job["findings"].append(finding)
    job["routed_paths"] = {"revision": revision, "board_sha256": "0" * 64, "rules": [path]}
    route.fulfill(response=response, json=project)


@contextmanager
def route_finding(page: Page) -> Iterator[None]:
    """The server's led-circuit with an error finding, so its package is locked as well."""
    pattern = re.compile(r"/api/projects/led-circuit(?:\?.*)?$")
    page.route(pattern, answer_with_route_finding)
    try:
        yield
    finally:
        page.unroute(pattern, answer_with_route_finding)


def exercise_locked_package(page: Page, label: str) -> None:
    """An error locks the package. Files then leads to the blockers in Checks, even with Checks closed."""
    with route_finding(page):
        page.goto("about:blank")
        page.goto(URL)
        open_view(page, "Checks")
        expect_stage(page, "kicad")
        kicad_tab = page.locator('[data-summary-part="kicad"]')
        expect(kicad_tab.locator(".checks-summary-badge")).to_have_text("1 error")
        expect(kicad_tab.locator(".checks-summary-badge")).to_have_attribute("data-status", "fail")
        expect(kicad_tab).not_to_contain_text("Clean")
        page.get_by_role("button", name="Close Checks view").click()
        checks_tab = page.locator("#view-tabs").get_by_role("tab", name=re.compile(r"^Checks"))
        expect(checks_tab).to_have_count(0)
        page.get_by_role("tab", name="Files", exact=True).click()
        expect(page.locator("#files-package-card")).to_have_attribute("data-package-card-state", "locked")
        expect(page.locator("#files-package-card .panel-header .badge")).to_have_text("Locked")
        expect(page.locator("#files-package-open-count")).to_have_text("1 blocker")
        expect(page.locator("#files-build-package")).to_have_count(0)
        expect_files_panel(page)
        page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-files-locked.png"))
        page.get_by_role("button", name="Resolve in Checks").click()
        expect(checks_tab).to_have_attribute("aria-selected", "true")
        expect_stage(page, "package")
        expect(page.locator("#package-panel")).to_have_attribute("data-package-phase", "locked")
        expect(page.locator("#checks-package-status")).to_have_text("Locked")
        expect(page.locator("#package-run")).to_have_count(0)
        expect_package_panel(page)
        exercise_package_about(page)
        page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-checks-package-locked.png"))
        page.locator('[data-blocker-group="kicad"] [data-open-stage="kicad"]').click()
        expect_stage(page, "kicad")
        expect(page.locator("#checks-stage-kicad")).to_be_focused()


def require_pin_review(route) -> None:
    """The server's review, with one item that the package requires. It is not the first item of the list."""
    response = route.fetch()
    review = response.json()
    for item in review["items"]:
        is_pin = item["id"] == "pin-review"
        item["required"] = is_pin
        item["project_required"] = is_pin
        item["profile_required"] = None
        if is_pin:
            item["accepts_sources"] = ["project_rule"]
    route.fulfill(response=response, json=review)


def exercise_advisory_review(page: Page) -> None:
    """Legacy required review metadata does not block an automatic package."""
    pattern = re.compile(r"/api/projects/led-circuit/review(?:\?.*)?$")
    page.route(pattern, require_pin_review)
    try:
        page.goto("about:blank")
        page.goto(URL)
        page.get_by_role("tab", name="Files", exact=True).click()
        expect(page.locator("#files-package-card")).to_have_attribute("data-package-card-state", "ready")
        expect(page.locator("#files-build-package")).to_be_enabled()
        expect(page.locator("#files-package-open-count")).to_have_count(0)
        open_view(page, "Checks")
        notes = page.locator("#engineering-notes")
        expect(notes).not_to_have_attribute("open", "")
        notes.locator("summary").click()
        requirement = notes.locator('[data-engineering-note="pin-review"] [data-review-section="requirement"]')
        expect(requirement).to_be_visible()
        expect(requirement).to_contain_text("Project rule")
        expect(requirement).to_contain_text("Not evaluated until the first export")
        expect(page.locator("#checks-stage-review")).to_have_count(0)
    finally:
        page.unroute(pattern, require_pin_review)


def exercise_routed_path(page: Page, desktop: bool) -> None:
    with route_finding(page):
        page.goto("about:blank")
        page.goto(URL)
        open_view(page, "Checks")
        choose_stage(page, "kicad")
        row = page.locator('tr[data-finding-code="routed_path"][data-route-rule="smoke-route"]')
        expect(row).to_be_visible()
        action = row.locator('[data-route-action="show"]')
        expect(action).to_be_visible()
        action.click()
        expect(page.get_by_role("tab", name="Layout", exact=True)).to_have_attribute("aria-selected", "true")
        expect(page.locator('[data-route-highlight="true"]')).to_be_visible()
        expect(page.locator('[data-route-highlight="supply"]')).to_have_count(1)
        expect(page.locator('[data-route-highlight="return"]')).to_have_count(1)
        expect(page.locator('[data-route-endpoint]')).to_have_count(2)
        expect(page.locator('[data-route-endpoint="U1.1"]')).to_be_visible()
        expect(page.locator('[data-route-endpoint="C1.1"]')).to_be_visible()
        expect_unique_ids(page)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        if desktop:
            details = page.locator("#route-details")
            expect(details).to_be_visible()
            expect(details).to_have_attribute("open", "")
            close_inspector(page)
            expect(page.locator("#layout-hint")).to_contain_text("U1.1")
            open_inspector(page)
            details.locator("summary").focus()
            page.keyboard.press("Escape")
            expect(page.locator('[data-route-highlight="true"]')).to_have_count(0)
            expect(page.locator("#inspector-toggle")).to_be_focused()
            open_view(page, "Checks")
            choose_stage(page, "kicad")
            row.locator('[data-route-action="show"]').click()
            page.locator("#route-details").get_by_role("button", name="Back to Checks").click()
            expect_stage(page, "kicad")
            expect(row).to_be_focused()
        else:
            expect(page.locator("#layout-hint")).to_contain_text("U1.1")
            page.locator("#layout-hint").get_by_role("button", name="Details").click()
            page.locator("#route-details").get_by_role("button", name="Back to Checks").click()
            expect_stage(page, "kicad")
            expect(row).to_be_focused()
        expect_unique_ids(page)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def exercise_diagnostic_lab(page: Page) -> None:
    base = r"/api/projects/plane-feed/lab"
    info_pattern = re.compile(base + r"(?:\?.*)?$")
    results_pattern = re.compile(base + r"/results$")
    result_pattern = re.compile(base + r"/results/abcdef$")
    digest = "123456789abcdef"
    settings = {"bench": "diagnostic-smoke", "corner": "nominal"}
    revision = page.request.get(f"{BASE_URL}/api/projects/plane-feed").json()["revision"]
    summary = {
        "id": "abcdef", "revision": revision, "created": "2026-01-01T00:00:00Z", "source": "page",
        "status": "simulated", "engine": "smoke", "axis": "ms", "settings": settings,
        "checks": {"pass": 0, "fail": 0, "unknown": 0}, "check_status": {}, "traces": [], "points": 0,
        "waveform_sha256": None, "purpose": "diagnostic", "diagnostic_suite_digest": digest,
    }
    report = {
        "revision": revision, "purpose": "diagnostic", "diagnostic_suite_digest": digest, "settings": settings,
        "status": "simulated", "engine": "smoke", "axis": "ms", "x": [], "traces": [], "checks": [],
        "limitations": [], "events": [],
        "device_provenance": {
            "U1": {"model": "supervisor", "version": "1", "digest": digest,
                   "mpn": "TLV803EA29DCKR", "footprint": "SOT", "pins": {"1": "VCC"},
                   "source": "packaged", "verified": False},
            "U2": {"model": "efuse_qod", "version": "1", "digest": digest,
                   "mpn": "TPS259535DSGR", "footprint": "WSON-8-1EP",
                   "pins": {"in": "3", "out": "1", "en": "5", "dvdt": "6", "ilim": "7", "qod": "2", "gnd": "8"},
                   "shared_pads": {"in": ["4"], "gnd": ["9"]},
                   "control_pins": {"dvdt": {
                       "pad": "6", "net": "DVDT", "external_parts": ["C_DVDT"],
                       "note": "External parts on DVDT: C_DVDT; transfer law not modeled, uses output_slew_v_per_s.",
                   }},
                   "source": "Built-in behavioral approximation", "verified": False},
        },
        "stress_advisories": [
            {"id": "C3:differential_voltage:nominal", "ref": "C3", "mpn": "GRM155R71E104KE14",
             "kind": "capacitor", "quantity": "differential_voltage", "terminals": ["C3.1", "C3.2"],
             "corner": "nominal", "source": "https://example.com/c3-datasheet", "status": "within_limit",
             "peak": 12.9, "unit": "V", "peak_at_s": 4e-6, "duration_s": 0.0,
             "allowed": 25.0, "allowed_text": "at most 25 V", "margin": 12.1, "omitted_protection": []},
            {"id": "R7:pulse_power:hot", "ref": "R7", "mpn": "ERJ-3GEYJ103V",
             "kind": "resistor", "quantity": "pulse_power", "terminals": ["R7.1", "R7.2"],
             "corner": "hot", "source": "https://example.com/r7-pulse-note", "status": "insufficient_data",
             "peak": 233.0, "unit": "W", "peak_diff_v": 12.59, "peak_current_a": 18.51,
             "duration_s": 2e-6, "energy_j": 4.66e-4,
             "detail": "Trace does not extrapolate beyond published curves.", "omitted_protection": []},
            {"id": "C12:reverse_voltage:hot", "ref": "C12", "mpn": "GRM188R71H104KA93",
             "kind": "capacitor", "quantity": "reverse_voltage", "terminals": ["C12.2", "C12.1"],
             "corner": "hot", "source": "Vendor datasheet table 4", "status": "exceeded",
             "peak": 63.2, "unit": "V", "peak_at_s": 12.4e-6, "duration_s": 3.1e-6,
             "allowed": 50.0, "allowed_text": "at most 50 V", "margin": -13.2,
             "omitted_protection": [{"ref": "D3", "value": "SMAJ15A", "net": "VIN"}]},
        ],
    }

    def answer_info(route) -> None:
        response = route.fetch()
        info = response.json()
        info["benches"] = [{"id": "release-smoke", "corners": ["nominal"]},
                           {"id": "diagnostic-smoke", "purpose": "diagnostic", "corners": ["nominal"]}]
        route.fulfill(response=response, json=info)

    handlers = ((info_pattern, answer_info), (results_pattern, partial(answer_with, {"results": [summary]})),
                (result_pattern, partial(answer_with, {**summary, "report": report})))
    for pattern, handler in handlers:
        page.route(pattern, handler)
    try:
        open_bench(page)
        open_simulation(page)
        selector = page.locator('[data-lab-field="bench"] select')
        expect(selector.locator('optgroup[label="Release"]')).to_have_count(1)
        expect(selector.locator('optgroup[label="Diagnostic"]')).to_have_count(1)
        selector.select_option("diagnostic-smoke")
        expect(page.locator('#lab-bench-purpose[data-bench-purpose="diagnostic"]')).to_contain_text("Diagnostic")
        page.locator('[data-lab-result="abcdef"]').click()
        expect(page.locator('[data-result-purpose="diagnostic"]')).to_be_visible()
        expect(page.locator("#lab-run-purpose")).to_be_visible()
        expect(page.locator('[data-lab-purpose-notice="diagnostic"]')).to_be_visible()
        expect(page.locator("#lab-run-stress")).to_have_text("1 stress limit exceeded")
        expect(page.locator("#lab-run-stress")).to_have_attribute("data-status", "fail")
        expect(page.locator("#lab-stress-advisories")).to_be_visible()
        expect(page.locator("#lab-stress-advisories .panel")).to_have_count(0)
        expect(page.locator("#lab-stress-omitted")).to_contain_text("Left out of these peaks:")
        expect(page.locator("#lab-stress-omitted")).to_contain_text("D3")
        stress_rows = page.locator("#lab-stress-advisories-table tbody tr")
        expect(stress_rows).to_have_count(3)
        expect(stress_rows.nth(0)).to_have_attribute("data-stress-status", "exceeded")
        expect(stress_rows.nth(1)).to_have_attribute("data-stress-status", "insufficient_data")
        expect(stress_rows.nth(1)).to_contain_text("12.59")
        expect(stress_rows.nth(1)).to_contain_text("Trace does not extrapolate")
        expect(stress_rows.nth(2)).to_have_attribute("data-stress-status", "within_limit")
        page.locator("#lab-run-details-toggle").click()
        provenance = page.locator("#inspector-lab-run #lab-device-provenance")
        expect(provenance.locator('[data-device-provenance="U1"]')).to_contain_text("TLV803EA29DCKR")
        expect(provenance.locator('[data-device-pins="U2"] [data-device-pin="in"]')).to_contain_text("pads 3, 4")
        expect(provenance.locator('[data-device-controls="U2"] [data-device-control="dvdt"]')).to_contain_text("pad 6")
        expect_unique_ids(page)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    finally:
        if page.locator("#inspector").is_visible():
            close_inspector(page)
        for pattern, handler in handlers:
            page.unroute(pattern, handler)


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
        status = page.locator("#lab-bench-board #lab-field-status")
        expect(status).to_contain_text(text)
        expect(page.locator("#lab-bench-board .field-copper")).to_have_count(0)
        expect(status.get_by_role("button")).to_have_text([action] if action else [])
        page.unroute(pattern)


def exercise_open_runs(page: Page) -> None:
    """Simulations that go on or ended without a result, and the time limit, from answers in the form the server gives."""
    base = f"{BASE_URL}/api/projects/plane-feed"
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


def exercise_unselected_result_hover(page: Page, selected_row: Locator, hovered_row: Locator) -> None:
    """Hovering a result with a generator highlights it, without choosing it or calculating its fields."""
    board = page.locator("#lab-bench-board")
    title = page.locator("#lab-board-title")
    field_posts: list[str] = []

    def record_field_post(request: Request) -> None:
        if request.method == "POST" and "/fields" in request.url:
            field_posts.append(request.url)

    def expect_hovered_hint(view: Locator) -> None:
        hovered_row.hover()
        expect_result_hint(view)
        expect(view.locator("[data-hint-tag]").filter(has_text="Generator")).to_be_visible()
        expect(selected_row).to_have_attribute("aria-current", "true")
        expect(hovered_row).not_to_have_attribute("aria-current", "true")
        expect(page.locator("#lab-result-generator")).to_have_count(0)

    page.on("request", record_field_post)
    try:
        expect_hovered_hint(board)
        title.hover()
        expect(board.locator("[data-board-hint]")).to_have_count(0)

        if page.evaluate("!!document.createElement('canvas').getContext('webgl2')"):
            mode_group = page.locator("#lab-board-mode")
            mode_group.get_by_role("button", name="3D model", exact=True).click()
            expect(board.locator(".viewer-model canvas")).to_be_visible()
            hint_svg = board.locator(".board-hint-svg")
            expect_hovered_hint(hint_svg)
            scheme = hint_svg.evaluate("el => getComputedStyle(el).colorScheme")
            assert scheme == "dark", f"Expected dark color-scheme on .board-hint-svg, got {scheme!r}"
            title.hover()
            expect(board.locator("[data-board-hint]")).to_have_count(0)
            mode_group.get_by_role("button", name="Traces", exact=True).click()
            expect(board.locator(".field-copper")).to_be_visible()
    finally:
        page.remove_listener("request", record_field_post)
    assert not field_posts, field_posts


def exercise_pick(page: Page) -> None:
    """A simulation chosen in the inspector is the one on display in 3D View, Layout and Lab, and the other way round."""
    newest, earlier = result_ids(page, "plane-feed", 2)
    run = page.locator("#inspector-run")
    simulation = page.locator("#inspector-simulation")
    open_inspector(page)
    run.select_option(earlier)
    expect(run).to_have_value(earlier)
    expect_picture_ready(page)

    page.get_by_role("tab", name="Layout", exact=True).click()
    expect(run).to_have_value(earlier)
    expect(page.locator(".trace-viewer .field-copper")).to_be_visible()
    expect_picture_ready(page)
    page.locator("#field-show-lab").click()

    expect(page.get_by_role("tab", name="Lab", exact=True)).to_have_attribute("aria-selected", "true")
    earlier_row = page.locator(f'#lab-result-list [data-lab-result="{earlier}"]')
    expect(earlier_row).to_have_attribute("aria-current", "true")
    expect(page.locator("#lab-result-generator")).to_have_count(0)
    expect_fields(page)

    newest_row = page.locator(f'#lab-result-list [data-lab-result="{newest}"]')
    exercise_unselected_result_hover(page, earlier_row, newest_row)
    newest_row.click()
    expect(newest_row).to_have_attribute("aria-current", "true")
    expect(page.locator("#lab-result-generator")).to_contain_text("into J2.1")
    page.get_by_role("tab", name="3D View", exact=True).click()
    open_inspector(page)
    expect(run).to_have_value(newest)
    expect_picture_ready(page)

    set_fold(simulation, False)
    expect(run).to_be_hidden()
    close_inspector(page)
    open_inspector(page)
    expect(run).to_be_hidden()
    expect(simulation.locator(".inspector-section-value")).to_contain_text("load-step")
    set_fold(simulation, True)
    expect(run).to_be_visible()


def exercise_fields(context: BrowserContext, label: str, desktop: bool) -> None:
    page = context.new_page()  # The 3D model of the other page is broken on purpose.
    open_bench(page)
    open_simulation(page)
    page.locator('[data-lab-field="bench"] select').select_option("load-step")
    page.locator('[data-lab-field="corner"] select').select_option("nominal")
    run_bench(page)
    expect_fields(page)
    exercise_board_reading(page)
    exercise_bench_layout(page)
    expect(page.locator("#field-places button").first).to_contain_text("V5 from J1.1 to J2.1")
    page.locator("#lab-bench-board #field-time").press("End")
    expect(page.locator("#lab-readout")).to_contain_text("4 µs")
    expect_unique_ids(page)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-fields-lab.png"))
    if desktop:
        exercise_hover_highlights(page)
    exercise_probe_and_trigger(page)
    exercise_generator(page)
    for tab in ("Layout", "3D View"):
        exercise_field_layers(page, tab, label, desktop)
    exercise_calm_fields(page)
    if desktop:
        exercise_pick(page)
    exercise_field_states(page)
    exercise_open_runs(page)
    page.close()


def assert_revision_labels_hide_hashes(page: Page, history: list[str]) -> None:
    selectors = (
        "#revision-picker option", "#project-compare option", "#project-facts",
        "#project-revision-list", "#project-revision-list [aria-label]", "#comparison-summary",
        "#main-view .banner",
    )
    labels = page.locator(", ".join(selectors)).evaluate_all(
        "elements => elements.map(element => `${element.textContent} ${element.getAttribute('aria-label') || ''}`)"
    )
    for revision in history:
        assert all(revision[:12] not in label for label in labels)
    assert "Rev." not in page.locator(".revision-label").evaluate("""element => {
        const copy = element.cloneNode(true)
        copy.querySelector('select').remove()
        return copy.textContent
    }""")


def exercise_revision_picker(page: Page) -> None:
    base = f"{BASE_URL}/api/projects/led-circuit"
    project = page.request.get(base).json()
    history = [project["revision"], *[f"{index:012x}" + "f" * 20 for index in range(1, 15)]]
    project["history"] = history
    project["revision_created_at"] = {item: "2020-01-03T12:34:00Z" for item in history}
    project["revision_created_at"][history[1]] = None
    old, older = history[-2:]
    parts = {history[0]: "HEAD1", old: "OLD1", older: "OLDER1"}
    original_viewport = page.viewport_size

    def intercept(route):
        url = route.request.url
        selected = url.rsplit("/", 1)[-1] if "/revisions/" in url else history[0]
        component = {"ref": parts.get(selected, "HEAD1"), "value": "10k", "footprint": "0603",
                     "x": 1, "y": 2, "rotation": 0, "pins": {}}
        route.fulfill(json={**project, "revision": selected,
                            "design": {**project["design"], "components": [component]},
                            "revision_created_at": {**project["revision_created_at"], selected: "2020-01-03T12:34:00Z"}})

    page.route(re.compile(re.escape(base) + r"(?:/revisions/[^/?]+)?$"), intercept)
    try:
        page.goto(URL, wait_until="domcontentloaded")
        selector = page.locator(".revision-label").get_by_role("combobox", name="Revision")
        expect(selector.locator("option:not([disabled])")).to_have_count(10)
        expect(selector.locator("option").first).to_have_text(re.compile(r"^Rev\. 15 \(.*2020.*\)$"))
        expect(page.locator("#project-facts")).to_contain_text(re.compile(r"Rev\. 15 \(.*2020.*\)"))
        expect(selector.locator("option").nth(1)).to_contain_text("Creation time unavailable")
        if not page.locator("#inspector").is_visible():
            page.locator("#inspector-toggle").click()
        revisions = page.locator("#project-revisions")
        if not revisions.evaluate("(element) => element.open"):
            revisions.locator("summary").click()
        compare = page.locator("#project-compare select")
        expect(compare.locator('option:not([disabled]):not([value=""])')).to_have_count(10)
        expect(selector.locator(f'option[value="{history[0]}"]')).to_have_count(1)
        expect(compare.locator(f'option[value="{history[1]}"]')).to_have_count(1)
        expect(revisions.locator(f'[data-revision="{older}"]')).to_have_count(1)
        expect(revisions.locator(f'[data-compare-revision="{older}"]')).to_have_count(1)
        action = revisions.get_by_role("button", name=re.compile(r"^Compare with Rev\. 1\b"))
        action.click()
        expect(compare).to_have_value(older)
        expect(page.locator("#comparison-summary")).to_contain_text(re.compile(r"Rev\. 1 \(.*2020.*\)"))
        assert_revision_labels_hide_hashes(page, history)
        expect(page.locator("#comparison-summary")).to_contain_text("OLDER1")
        page.locator("#inspector-toggle").focus()
        expect(action).to_have_attribute("aria-pressed", "true")
        assert action.evaluate("(button) => getComputedStyle(button).backgroundColor") != "rgba(0, 0, 0, 0)"
        action.click()
        expect(compare).to_have_value("")
        action.click()
        expect(compare).to_have_value(older)
        revisions.locator(f'[data-revision="{old}"]').click()
        expect(page.get_by_text(re.compile(r"Viewing Rev\. 2 \(.*2020.*\)\."))).to_be_visible()
        assert_revision_labels_hide_hashes(page, history)
        expect(page.locator("#update-renders")).to_have_count(0)
        expect(page.locator(f'#project-revision-list [data-revision="{old}"]')).to_be_focused()
        expect(page.locator("#comparison-summary")).to_contain_text("OLD1")
        expect(page.locator("#comparison-summary")).to_contain_text("OLDER1")
        revisions.get_by_role("button", name=re.compile(r"^Compare with Rev\. 15\b")).click()
        expect(page.locator("#comparison-summary")).to_contain_text("HEAD1")
        revisions.locator(f'[data-revision="{older}"]').click()
        revisions.get_by_role("button", name=re.compile(r"^Compare with Rev\. 2\b")).click()
        expect(page.locator("#comparison-summary")).to_contain_text("OLDER1")
        expect(page.locator("#comparison-summary")).to_contain_text("OLD1")
        revisions.get_by_role("button", name=re.compile(r"^Compare with Rev\. 15\b")).click()
        expect(compare).to_have_value(history[0])
        page.get_by_role("button", name="Return to latest").click()
        expect(compare).to_have_value("")
        expect(page.locator("#comparison-summary")).to_have_count(0)
        expect(page.locator("#revision-picker")).to_be_focused()

        page.set_viewport_size({"width": 720, "height": 900})
        assert page.locator("#revision-picker").bounding_box()["width"] >= 180
        assert page.locator("#app-bar").evaluate("(bar) => bar.scrollWidth <= bar.clientWidth")
        page.set_viewport_size(VIEWPORTS["mobile"])
        page.locator("#menu-trigger").click()
        mobile = page.locator("#mobile-revision").get_by_role("combobox", name="Revision")
        assert "Rev." not in page.locator("#mobile-revision").evaluate("""element => {
            const copy = element.cloneNode(true)
            copy.querySelector('select').remove()
            return copy.textContent
        }""")
        expect(mobile.locator("option:not([disabled])")).to_have_count(10)
        assert mobile.bounding_box()["width"] >= 220
        mobile.select_option(history[1])
        expect(page.locator("#menu-trigger")).to_be_focused()
        expect(page.locator("#app-menu")).to_have_count(0)
        page.get_by_role("button", name="Return to latest").click()
        expect(page.locator("#menu-trigger")).to_be_focused()
    finally:
        page.unroute(re.compile(re.escape(base) + r"(?:/revisions/[^/?]+)?$"), intercept)
        if original_viewport:
            page.set_viewport_size(original_viewport)
        page.goto(URL, wait_until="domcontentloaded")


def exercise_revision_head_advances(page: Page) -> None:
    base = f"{BASE_URL}/api/projects/led-circuit"
    project = page.request.get(base).json()
    old_head = project["revision"]
    viewed = "f" * 32
    new_history = [f"{index:012x}" + "a" * 20 for index in range(11)]
    state = {"advanced": False}
    timestamp = "2020-01-03T12:34:00Z"

    def intercept(route):
        selected = route.request.url.rsplit("/", 1)[-1] if "/revisions/" in route.request.url else (
            new_history[0] if state["advanced"] else old_head
        )
        history = [*new_history, old_head, viewed] if state["advanced"] else [old_head, viewed]
        times = {item: timestamp for item in history[:11]}
        times[selected] = timestamp
        route.fulfill(json={**project, "revision": selected, "history": history, "revision_created_at": times})

    pattern = re.compile(re.escape(base) + r"(?:/revisions/[^/?]+)?$")
    page.route(pattern, intercept)
    try:
        page.goto("about:blank")
        page.goto(URL, wait_until="domcontentloaded")
        selector = page.locator("#revision-picker")
        expect(selector).to_have_value(old_head)
        selector.select_option(viewed)
        expect(page.get_by_role("button", name="Return to latest")).to_be_visible()
        if not page.locator("#inspector").is_visible():
            page.locator("#inspector-toggle").click()
        compare = page.locator("#project-compare select")
        compare.select_option(old_head)
        expect(page.locator("#comparison-summary")).to_be_visible()
        state["advanced"] = True
        page.get_by_role("button", name="Return to latest").click()
        expect(selector).to_have_value(new_history[0])
        expect(compare).to_have_value(old_head)
        expect(compare.locator("option:checked")).to_contain_text("2020")
        expect(selector).to_be_focused()
    finally:
        page.unroute(pattern, intercept)
        page.goto("about:blank")


def exercise_late_response(page: Page) -> None:
    """Hold an A result until after switching to B and running a new A scenario."""
    base = f"{BASE_URL}/api/projects/garage-controller"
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
        expect(page.locator("#lab-panel")).not_to_contain_text(re.compile(r"Revision [a-f0-9]{12}"))
        open_simulation(page)
        if selected == revision:
            expect(run).to_be_enabled()
        else:
            expect(run).to_be_disabled()
    scenario.select_option("lock")
    run.click()
    check = page.locator('[data-check-name="Command pulse width"]')
    expect(check).to_contain_text("2200", timeout=RUN_TIMEOUT_MS)
    newest_result = page.locator("#lab-result-list [data-lab-result]").first
    expect(newest_result).to_contain_text("lock")
    delayed = pending.pop()
    with page.expect_response(lambda res: starts_simulation(res.request)):
        delayed.fulfill(response=delayed.fetch())
    # The answer can come before the run has ended. Its result would be shown when it joins the list.
    expect(newest_result).to_contain_text("door", timeout=RUN_TIMEOUT_MS)
    expect_run_ends(page)
    expect(check).to_contain_text("2200")


def text_page(text: bytes, query: dict) -> dict:
    """A page of the serial output, as the server answers it."""
    after = int(query["after"][0])
    data = text[after:after + int(query["limit"][0])]
    return {"data": base64.b64encode(data).decode(), "next": after + len(data), "more": after + len(data) < len(text), "bytes": len(text)}


class LongRecord:
    """A recording of 1200 s in the answers of the server: a lamp that changes every 60 ms, a relay that changes once, and more text than fits a page."""
    END_NS = 1200 * 10**9
    STEP_NS = 60 * 10**6
    RELAY_NS = 600 * 10**9
    EVENTS_PER_PAGE = 512
    EVENTS_PER_MARK = 4096

    def __init__(self) -> None:
        relay = [{"at_ns": at_ns, "kind": "gpio", "gpio": 25, "level": level} for at_ns, level in ((0, 0), (self.RELAY_NS, 1))]
        lamp = [{"at_ns": at_ns, "kind": "gpio", "gpio": 27, "level": index % 2}
                for index, at_ns in enumerate(range(0, self.END_NS, self.STEP_NS))]
        self.events = sorted(relay + lamp, key=lambda event: event["at_ns"])
        self.times = [event["at_ns"] for event in self.events]
        self.text = b"".join(b"%06d s  status ok\n" % index for index in range(36_000))
        self.is_down = False

    def state(self, count: int) -> list[dict]:
        return list({event["gpio"]: event for event in self.events[:count]}.values())

    def trace(self, query: dict) -> dict:
        is_seek = "from_ns" in query
        start = bisect.bisect_left(self.times, int(query["from_ns"][0])) if is_seek else int(query["after"][0])
        limit = int(query.get("limit", [str(self.EVENTS_PER_PAGE)])[0])
        end = min(len(self.events), start + min(limit, self.EVENTS_PER_PAGE))
        return {"events": self.events[start:end], "next": end, "more": end < len(self.events), **({"state": self.state(start)} if is_seek else {})}

    def marks(self, query: dict) -> dict:
        from_ns, to_ns = int(query["from_ns"][0]), int(query["to_ns"][0])
        marks = [{"seq": seq, "at_ns": self.times[seq - 1], "state": self.state(seq)}
                 for seq in range(self.EVENTS_PER_MARK, len(self.events) + 1, self.EVENTS_PER_MARK)]
        return {"marks": [mark for mark in marks if from_ns <= mark["at_ns"] <= to_ns],
                "events": bisect.bisect_right(self.times, to_ns) - bisect.bisect_left(self.times, from_ns)}

    def serial(self, query: dict) -> dict:
        return text_page(self.text, query)

    def answer(self, part: str, query: dict) -> dict | None:
        """None while a part of the record cannot be read."""
        return None if self.is_down else {"trace": self.trace, "marks": self.marks, "serial": self.serial}[part](query)


class FirmwareFake:
    def __init__(self, page: Page) -> None:
        self.base = f"{BASE_URL}/api/projects/garage-controller/firmware"
        self.capabilities = page.request.get(f"{self.base}/capabilities").json()
        self.capabilities.update(assignments={}, uploads={}, runs=[], times={}, endings={})
        self.capabilities.setdefault("human_io", []).append({
            "ref": "RV1", "kind": "analog", "label": "Dial", "mcu": "U1", "gpio": 34,
            "net": "DIAL", "active": None, "released": None, "pull": None, "via": None,
            "strap": False, "traced": True, "reason": None, "analog_kind": "pot", "default_mv": 1650,
        })
        for number, gpio in enumerate((32, 33, 35, 36, 37, 38, 39), start=2):
            self.capabilities["human_io"].append({
                "ref": f"RV{number}", "kind": "analog", "label": f"Dial {number}", "mcu": "U1", "gpio": gpio,
                "net": f"DIAL{number}", "active": None, "released": None, "pull": None, "via": None,
                "strap": False, "traced": True, "reason": None, "analog_kind": "pot", "default_mv": 1650,
            })
        self.revision = self.capabilities["revision"]
        self.target = next(mcu["target"] for mcu in self.capabilities["mcus"] if mcu["ref"] == "U1")
        self.image = "a" * 64
        self.run = {
            "id": "smoke-live", "revision": self.revision, "ref": "U1", "target": self.target,
            "image": self.image, "kind": "live", "origin": "local", "status": "queued", "checks": [],
            "scenario": {"id": "live", "end_ns": 60000000000, "inputs": [], "feedback": [], "pulls": {"0": 1}},
        }
        self.events = [{"at_ns": 100000000, "kind": "gpio", "gpio": 25, "level": 1},
                       {"at_ns": 200000000, "kind": "input", "gpio": 0, "level": 1},
                       {"at_ns": 300000000, "kind": "analog", "pin": 34, "mv": 1650}]
        self.text = ('serial marker <img src=x onerror="alert(1)"> \x1b]8;;https://example.com\x07link\x1b]8;;\x07'
                     + "\r\nDevice ready\r\nMonitoring inputs\r\n")
        self.long = LongRecord()
        self.polls = 0
        self.session_polls = 0
        self.stopped = False
        self.elapsed_ms = 1200
        self.limit_s = 600
        self.places = 7
        self.open: list[dict] = []
        self.bodies: list[tuple[str, dict]] = []
        self.requests: list[str] = []
        self.injections: list[tuple[int, float]] = []
        self.analog_injections: list[tuple[int, float]] = []
        self.answered: list[float] = []
        self.evidence = page.request.get(
            f"{BASE_URL}/api/projects/garage-controller/lab/firmware?revision={self.revision}"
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

    def listed(self, run: dict, **more) -> dict:
        """A run in the form of the list of open runs."""
        return {
            "id": f"fw-{run['id']}", "revision": run["revision"], "source": "page", "mine": True, "by": None, "stopped_by": None, "state": "running", "ahead": 0,
            "waits_for": None, "created": "2100-01-01T00:00:00Z", "started": "2100-01-01T00:00:00Z", "ended": None, "seconds": 132, "max_seconds": self.limit_s,
            "own_limit": False, "progress": None, "reached": None, "needs_seconds": None, "reason": None, **more,
            "firmware": {"run": run["id"], "ref": run["ref"], "kind": run["kind"], "scenario": run["scenario"]["id"],
                         "end_ns": run["scenario"]["end_ns"], "status": run["status"], "events": 0},
        }

    def runs_route(self, route) -> None:
        """The list of open runs, one of them, Stop and the time limit."""
        request = route.request
        path = urlsplit(request.url).path.partition("/lab/")[2]
        run_id = path.removeprefix("runs/").removesuffix("/stop")
        found = next((run for run in self.open if run["id"] == run_id), None)
        if path == "limit":
            body = request.post_data_json
            self.bodies.append((path, body))
            self.limit_s = max(self.limit_s, body["max_seconds"]) if "run" in body or body.get("raise_only") else body["max_seconds"]
            self.open = [{**run, "max_seconds": max(run["max_seconds"] or 0, self.limit_s)} for run in self.open]
            route.fulfill(json={"max_seconds": self.limit_s})
        elif path == "runs":
            route.fulfill(json={"runs": [], "firmware": self.open, "places": self.places, "max_seconds": self.limit_s, "default_seconds": 600})
        elif not found:
            route.fulfill(status=404, json={"detail": "No such run"})
        elif path.endswith("/stop"):
            self.bodies.append((path, {}))
            self.end(run_id, "stopped", "STOPPED", "Stopped at 412 of 1200 s of chip time, after 2:12. What it recorded until then is kept. It is not a complete run.")
            route.fulfill(json={"run": next(run for run in self.open if run["id"] == run_id)})
        else:
            route.fulfill(json={"run": found})

    def change(self, run_id: str, **more) -> None:
        self.open = [{**run, **more} if run["id"] == run_id else run for run in self.open]

    def end(self, run_id: str, state: str, code: str, text: str) -> None:
        self.change(run_id, state=state, ended="2100-01-01T00:03:00Z", reason={"code": code, "text": text})
        self.open = [{**run, "firmware": {**run["firmware"], "status": "unknown"}} if run["id"] == run_id else run for run in self.open]
        for run in self.capabilities["runs"]:
            if f"fw-{run['id']}" == run_id:
                run.update(status="unknown", checks=[{"kind": "session", "status": "unknown", "detail": state}])
                self.capabilities["endings"][run["id"]] = code

    def start(self, kind: str, scenario: dict) -> dict:
        run = {**self.run, "id": f"smoke-{kind}-{len(self.bodies)}", "kind": kind, "status": "running", "checks": [], "scenario": {**self.run["scenario"], **scenario}}
        self.capabilities["runs"] = [run, *self.capabilities["runs"]]
        self.open = [self.listed(run), *self.open]
        return run

    def keep_long(self) -> dict:
        """The recording that has ended, in the list and as its own answer."""
        run = {**self.run, "id": "smoke-long", "kind": "start", "status": "unknown", "checks": [],
               "scenario": {**self.run["scenario"], "id": "power-on", "end_ns": LongRecord.END_NS}}
        self.capabilities["runs"] = [run, *self.capabilities["runs"]]
        work = self.listed(run, state="done", progress=1, reached={"axis": "s", "value": 1200, "end": 1200})
        work["firmware"]["events"] = len(self.long.events)
        return {**run, "work": work}

    def handle_long(self, route, part: str, query: dict) -> None:
        if part == "trace" and "limit" in query:
            try:
                valid_limit = int(query["limit"][0]) >= 1
            except ValueError:
                valid_limit = False
            if not valid_limit:
                route.fulfill(status=422, json={"detail": "limit must be at least 1"})
                return
        answer = self.long_run if not part else self.long.answer(part, query)
        route.fulfill(json=answer) if answer else route.fulfill(status=503, json={"detail": "Not now"})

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
        elif path in ("/start", "/run") and method == "POST":
            body = request.post_data_json
            self.bodies.append((path, body))
            kind = "start" if path == "/start" else body.get("kind", "qualification")
            scenario = {"id": "power-on", "end_ns": body["end_ns"]} if kind == "start" else self.capabilities["scenarios"]["U1"][body["scenario_id"]]["scenario"]
            route.fulfill(json=self.start(kind, scenario))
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
            body = request.post_data_json
            expected_keys = {"expected", "run_id", "gpio", "mv" if "mv" in body else "level"}
            valid_pins = [part["gpio"] for part in self.capabilities["human_io"] if part["gpio"] is not None]
            if (set(body) != expected_keys or body["expected"] != self.revision
                    or body["run_id"] != self.run["id"] or body["gpio"] not in valid_pins
                    or body["gpio"] < 0
                    or ("level" in body and body["level"] not in (0, 1))
                    or ("mv" in body and not 0 <= body["mv"] <= 3300)):
                route.fulfill(status=422, json={"detail": "invalid injection"})
                return
            if "mv" in body:
                self.analog_injections.append((body["mv"], time.monotonic()))
            else:
                self.injections.append((body["level"], time.monotonic()))
                if body["level"] == 0:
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
                            "elapsed_ms": self.elapsed_ms if phase in ("on", "off") else None, "limit_ms": self.limit_s * 1000,
                            "stopping": False, "ended": None, "reason": None},
                "events": sent_events, "next": event_after + len(sent_events), "more": False,
                "serial": {"data": base64.b64encode(serial).decode(), "next": serial_after + len(serial),
                           "bytes": len(data) if phase in ("on", "off") else 0, "truncated": False},
                "serial_allowed": True, "injectable": [0] if phase == "on" else [],
                "injectable_analog": [part["gpio"] for part in self.capabilities.get("human_io", [])
                                      if part.get("kind") == "analog" and part.get("gpio") is not None] if phase == "on" else [],
            })
        elif path.startswith("/runs/smoke-long"):
            self.handle_long(route, path.removeprefix("/runs/smoke-long").strip("/"), parse_qs(urlsplit(request.url).query))
        elif path.endswith("/trace"):
            route.fulfill(json={"events": self.events, "next": len(self.events), "more": False})
        elif path.endswith("/serial"):
            query, text = parse_qs(urlsplit(request.url).query), self.text.encode()
            route.fulfill(json=text_page(text, query) if "after" in query else {"text": self.text, "bytes": len(text), "truncated": False})
        elif path == f"/runs/{self.run['id']}":
            route.fulfill(json=self.run)
        elif found := next((run for run in self.capabilities["runs"] if path == f"/runs/{run['id']}"), None):
            route.fulfill(json={**found, "work": next((run for run in self.open if run["id"] == f"fw-{found['id']}"), None)})
        else:
            route.fallback()


def exercise_firmware_layout(page: Page) -> None:
    """Check the routed live run across container breakpoints without remounting serial."""
    viewport = page.viewport_size
    inspector_open = page.locator("#inspector").count() > 0
    if inspector_open:
        close_inspector(page)
    page.evaluate("window.smokeSerialNode = document.querySelector('#firmware-serial')")
    for width in (1093, 1800, 1040, 390):
        page.set_viewport_size({"width": width, "height": 844})
        page.wait_for_timeout(200)
        columns = page.locator("#firmware-run-columns")
        expect(columns).to_have_attribute("data-run-layout", "row-bento")
        assert page.evaluate("window.smokeSerialNode === document.querySelector('#firmware-serial')")
        io = page.locator("#lab-io").bounding_box()
        serial = page.locator("#firmware-serial").bounding_box()
        pins = page.locator("#firmware-gpio-lanes").bounding_box()
        assert io and serial and pins
        detail = page.locator("#firmware-run-detail").bounding_box()
        assert detail
        print(f"firmware layout viewport={width} detail={detail['width']:.1f} io={io} serial={serial} pins={pins}")
        if detail["width"] >= 1360:
            assert io["x"] + io["width"] < serial["x"]
            assert serial["x"] + serial["width"] < pins["x"]
        elif detail["width"] >= 720:
            assert io["width"] >= 334
            assert io["x"] + io["width"] < serial["x"]
            assert pins["y"] >= max(io["y"] + io["height"], serial["y"] + serial["height"]) - 1
        else:
            assert io["y"] < serial["y"] < pins["y"]
            assert page.locator("#lab-panel").evaluate("el => el.scrollWidth <= el.clientWidth")
            for handle in ("#lab-io-resize", "#lab-run-columns-resize"):
                expect(page.locator(handle)).to_be_hidden()
    page.set_viewport_size({"width": 900, "height": 844})
    detail = page.locator("#firmware-run-detail")
    expect(detail).to_be_visible()
    detail_width = detail.bounding_box()["width"]
    page.set_viewport_size({"width": round(900 + 809 - detail_width), "height": 844})
    page.wait_for_timeout(200)
    io = page.locator("#lab-io").bounding_box()
    serial = page.locator("#firmware-serial").bounding_box()
    pins = page.locator("#firmware-gpio-lanes").bounding_box()
    columns = page.locator("#firmware-run-columns").bounding_box()
    tiles = page.locator("#lab-io [data-io-ref]")
    assert io and serial and pins and columns
    print(f"firmware layout detail={detail.bounding_box()['width']:.1f} io={io} serial={serial} pins={pins}")
    assert abs(detail.bounding_box()["width"] - 809) <= 1
    assert io["width"] >= 334
    assert tiles.count() >= 5
    tile_xs = [tiles.nth(index).bounding_box()["x"] for index in range(5)]
    assert max(tile_xs) - min(tile_xs) > 1
    assert pins["y"] >= max(io["y"] + io["height"], serial["y"] + serial["height"]) - 1
    assert abs(pins["x"] - columns["x"]) <= 1 and abs(pins["width"] - columns["width"]) <= 1
    assert viewport
    page.set_viewport_size(viewport)
    if inspector_open:
        open_inspector(page)


def exercise_stm32_firmware(page: Page, fake: FirmwareFake) -> None:
    saved_capabilities = deepcopy(fake.capabilities)
    saved_open, saved_run, saved_events = fake.open, fake.run, fake.events
    saved_lab = page.evaluate("localStorage.getItem('trace-lab:garage-controller')")
    target = "stm32f411ceu6"
    flash_base = 0x08000000
    elf = (
        struct.pack("<16sHHIIIIIHHHHHH", b"\x7fELF\x01\x01\x01", 2, 40, 1, 0, 52, 0, 0, 52, 32, 1, 0, 0, 0)
        + struct.pack("<IIIIIIII", 1, 84, flash_base, flash_base, 10, 10, 5, 4)
        + struct.pack("<IIH", 0x20020000, 0x08000009, 0xE7FE)
    )
    fake.capabilities.update(
        mcus=[{"ref": "U1", "mpn": "STM32F411CEU6", "target": target, "pins": {"5": "15", "16": "18"}, "issues": []}],
        assignments={}, runs=[], human_io=[], scenarios={}, times={}, endings={},
    )
    fake.capabilities.setdefault("flash", {})[target] = 524288
    fake.capabilities.setdefault("profiles", {})[target] = {
        "available": True, "live": False, "interactive": False,
        "upload": {"mode": "single", "family": "STM32F4", "roles": ["elf", "raw"],
                   "accept": ".elf,.bin,application/octet-stream", "max_flash_bytes": 524288,
                   "max_transfer_bytes": 4194304, "flash_base": flash_base,
                   "sram_base": 0x20000000, "sram_bytes": 131072},
    }
    fake.open = []

    def register(route) -> None:
        body = route.request.post_data_json
        assert body["ref"] == "U1" and base64.b64decode(body["flash_b64"]) == elf
        fake.requests.append("/register")
        fake.capabilities["assignments"]["U1"] = {"target": target, "image": fake.image}
        route.fulfill(json={"revision": fake.revision, "ref": "U1", "target": target, "image": fake.image})

    page.route(f"{fake.base}/register", register)
    page.evaluate("localStorage.removeItem('trace-lab:garage-controller')")
    page.reload(wait_until="domcontentloaded")
    open_view(page, "Lab")
    device = page.locator('[data-mcu-ref="U1"]')
    expect(device).to_contain_text("No live mode. Use a scripted scenario.")
    expect(device.locator("[data-power-button]")).to_have_count(0)
    expect(device).to_contain_text("No firmware for this revision. Upload one .elf file or raw .bin flash image.")
    device.get_by_role("button", name="Upload firmware").click()
    upload = device.locator('[data-upload-for="U1"]')
    expect(upload.get_by_role("button", name="Choose file", exact=True)).to_be_visible()
    picker = upload.locator('input[type="file"]')
    assert not picker.evaluate("el => el.multiple")
    picker.set_input_files({"name": "bad-" + "longfilename" * 15 + ".bin",
                            "mimeType": "application/octet-stream", "buffer": b"bad"})
    problem = upload.locator(".lab-upload-problem")
    expect(problem).to_contain_text("does not look like")
    assert problem.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert upload.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert page.locator("#lab-panel").evaluate("el => el.scrollWidth <= el.clientWidth")
    picker.set_input_files({"name": "firmware.elf", "mimeType": "application/octet-stream", "buffer": elf})
    row = upload.locator('[data-upload-role="elf"]')
    expect(row.locator(".lab-upload-type")).to_have_text("ELF file")
    expect(upload.locator("select")).to_have_count(0)
    upload.get_by_role("button", name="Upload", exact=True).click()
    expect(device.locator("[data-record-button]")).to_be_focused()
    assert fake.requests.count("/register") == 1

    fake.events = [{"at_ns": 0, "kind": "gpio", "gpio": gpio, "level": 1} for gpio in (5, 16)]
    fake.run = {**fake.run, "id": "smoke-stm32", "target": target, "kind": "qualification",
                "status": "pass", "scenario": {**fake.run["scenario"], "id": "stm32-scenario"}}
    fake.capabilities["runs"] = [fake.run]
    page.reload(wait_until="domcontentloaded")
    open_view(page, "Lab")
    entry = page.locator('[data-firmware-run="smoke-stm32"]')
    toggle = page.locator("[data-run-list-toggle] button")
    if toggle.is_visible():
        toggle.click()
    entry.click()
    lanes = page.locator("#firmware-gpio-lanes")
    expect(lanes.locator('[data-firmware-gpio="5-gpio"]')).to_contain_text("PA5")
    expect(lanes.locator('[data-firmware-gpio="16-gpio"]')).to_contain_text("PB0")
    page.unroute(f"{fake.base}/register", register)
    fake.capabilities = saved_capabilities
    fake.open, fake.run, fake.events = saved_open, saved_run, saved_events
    page.evaluate("""value => {
        if (value === null) localStorage.removeItem('trace-lab:garage-controller');
        else localStorage.setItem('trace-lab:garage-controller', value);
    }""", saved_lab)
    page.reload(wait_until="domcontentloaded")
    open_view(page, "Lab")


def exercise_firmware(page: Page, label: str) -> None:
    fake = FirmwareFake(page)
    page.route(f"{fake.base}/**", fake.handle)
    page.route(LAB_RUN_ROUTES, fake.runs_route)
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
    if page.viewport_size and page.viewport_size["width"] >= 960:
        idle = page.locator("#lab-firmware-idle")
        expect(page.locator("#lab-firmware-instrument")).to_have_attribute("data-idle", "true")
        assert idle.bounding_box()["height"] >= page.locator("#lab-firmware-bench").bounding_box()["height"] - 2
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
    page.locator("#lab-panel").evaluate("""el => {
        window.smokePowerStates = [];
        new MutationObserver(() => {
            const status = el.querySelector('[data-power-for="U1"] [data-power-status]');
            if (status) window.smokePowerStates.push(status.textContent);
        }).observe(el, {childList: true, subtree: true, characterData: true});
    }""")
    page.locator("#lab-firmware-evidence > summary").click()
    power.click()
    expect(bar.locator("[data-power-status]")).to_have_text("On")
    expect(power).to_be_focused()
    expect(page.locator('[data-firmware-workbench][data-live="true"]')).to_have_count(1)
    exercise_firmware_layout(page)
    expect(page.locator("#lab-firmware-evidence")).to_have_count(0)
    expect(page.locator("#firmware-run-list")).to_have_count(0)
    states = page.evaluate("window.smokePowerStates")
    assert list(dict.fromkeys(state for state in states if state in ("Waiting to start…", "Starting…", "On"))) == [
        "Waiting to start…", "Starting…", "On"
    ], states
    assert fake.requests.count("/live") == 1
    expect(bar).to_contain_text(re.compile(r"0:0[1-9] of 10:00"))
    expect(page.locator('[data-io-ref="K1"]')).to_have_attribute("data-io-state", "on")
    page.locator("#lab-panel").evaluate("el => { el.scrollTop = 400 }")
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    position = page.evaluate("""() => {
        const panel = document.querySelector('#lab-panel'), bar = document.querySelector('[data-power-for="U1"]');
        return {scroll: panel.scrollTop, panel: panel.getBoundingClientRect().top, bar: bar.getBoundingClientRect().top};
    }""")
    assert position["scroll"] > 0 and abs(position["panel"] - position["bar"]) < 2, position
    other = {**fake.run, "id": "smoke-concurrent", "kind": "start"}
    fake.capabilities["runs"].append(other)
    fake.open = [fake.listed(other)]
    other_entry = page.locator('#lab-open-runs [data-run-kind="own"]')
    expect(other_entry).to_be_visible(timeout=10000)
    other_entry.scroll_into_view_if_needed()
    assert other_entry.bounding_box()["y"] >= bar.bounding_box()["y"] + bar.bounding_box()["height"] - 2
    fake.open = []
    fake.capabilities["runs"].remove(other)
    serial = page.locator("#firmware-serial")
    expect(serial).to_contain_text("serial marker")
    expect(serial).to_contain_text("<img src=x")
    serial.scroll_into_view_if_needed()
    expect(serial.locator("[data-serial-layer] .xterm-rows")).to_contain_text("serial marker")
    expect(serial.locator("img, a")).to_have_count(0)
    open_inspector(page)
    terminal = page.get_by_role("log", name="Serial output")
    terminal.focus()
    expect(terminal).to_be_focused()
    page.keyboard.press("i")
    expect(page.locator("#inspector")).to_be_visible()
    close_inspector(page)
    expect(page.locator('[data-firmware-gpio="25-gpio"]')).to_contain_text("K1")
    expect(page.locator('[data-firmware-gpio="25-gpio"]')).to_contain_text("Closed")
    analog = page.locator('[data-io-ref="RV1"]')
    analog.get_by_role("button", name="100%").click()
    page.wait_for_timeout(250)
    assert any(mv == 3300 for mv, _ in fake.analog_injections), fake.analog_injections
    analog.locator("input[type=range]").fill("1000")
    page.wait_for_timeout(250)
    assert any(mv == 1000 for mv, _ in fake.analog_injections), fake.analog_injections
    expect(page.locator('[data-firmware-gpio="34-analog"]')).to_be_visible()
    boot = page.locator('button[data-io-control="press"][aria-label="Press BOOT"]')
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
    restart = page.locator('button[data-io-control="restart"]')
    restart.focus()
    expect(restart).to_be_focused()
    with page.expect_response(lambda response: response.url == f"{fake.base}/live" and response.request.method == "POST"):
        restart.press("Enter")  # WebKit takes the focus from every button on a mouse click.
    expect(bar.locator("[data-power-status]")).to_have_text("On")
    expect(restart).to_be_focused()
    assert fake.requests.count("/live") == 2
    assert fake.requests.count("/stop") == 1
    power.click()
    expect(power).to_be_focused()
    expect(page.locator("#lab-firmware-evidence")).to_have_count(1)
    expect(page.locator("#firmware-run-list")).to_have_count(1)
    expect(device.get_by_text("Scenarios", exact=True)).to_be_visible()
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
    exercise_firmware_runs(page, fake, label)
    exercise_long_record(page, fake, label)
    exercise_firmware_handoff(page, fake)
    exercise_firmware_lost_start(page, fake)
    exercise_firmware_absent_device(page, fake)
    exercise_firmware_older_server(page, fake)
    exercise_stm32_firmware(page, fake)
    page.unroute(f"{fake.base}/**", fake.handle)
    page.unroute(LAB_RUN_ROUTES, fake.runs_route)
    page.unroute(evidence_url, fake.evidence_route)


def expect_announced(page: Page, text: str) -> None:
    page.wait_for_function("text => window.smokeAnnounced.includes(text)", arg=text)


def exercise_firmware_handoff(page: Page, fake: FirmwareFake) -> None:
    """A run has its entry or its row all the time, whatever the lists do."""
    fake.open, fake.capabilities["runs"] = [], []
    page.reload(wait_until="domcontentloaded")
    open_view(page, "Lab")
    seconds = page.locator("#lab-record-seconds-U1")
    entry = page.locator("#lab-open-runs [data-lab-run]")
    unanswered = []
    page.route(LAB_RUN_ROUTES, lambda route: unanswered.append(route))
    starts = len([path for path, _ in fake.bodies if path == "/start"])
    seconds.fill("1000")
    seconds.press("Enter")
    expect(entry).to_contain_text("Waiting to start")
    seconds.press("Enter")
    expect(entry.locator(".lab-open-run-open")).to_be_focused()
    assert len([path for path, _ in fake.bodies if path == "/start"]) == starts + 1
    page.unroute(LAB_RUN_ROUTES)
    page.route(LAB_RUN_ROUTES, fake.runs_route)
    for route in unanswered:
        route.fallback()
    expect(entry).to_contain_text("Emulating…")

    # A hundred newer runs have pushed it out of the other lists, and these do not answer when it ends.
    run_id = (entry.get_attribute("data-lab-run") or "").removeprefix("fw-")
    recording = fake.capabilities["runs"].pop()
    fake.capabilities["runs"] = [{**recording, "id": f"smoke-newer-{index}", "status": "unknown", "kind": "experiment"} for index in range(100)]
    row = page.locator(f'.lab-run-row[data-firmware-run="{run_id}"]')
    expect(page.locator(".lab-run-row")).to_have_count(100)
    ended = {**recording, "status": "unknown"}
    page.route(f"{fake.base}/runs/{run_id}", lambda route: route.fulfill(json={**ended, "work": fake.open[0]}))
    page.route(f"{fake.base}/capabilities**", lambda route: None)
    entry.get_by_role("button", name="Stop Recorded start, 1000 s").press("Enter")
    expect(row).to_contain_text("Stopped")
    expect(entry).to_have_count(0)
    toggle = page.locator("[data-run-list-toggle] button")
    expect(toggle if toggle.is_visible() else row).to_be_focused()
    expect(page.locator("#firmware-run-title")).to_have_text("Recorded start, 1000 s")
    page.unroute(f"{fake.base}/capabilities**")
    page.reload(wait_until="domcontentloaded")
    open_view(page, "Lab")
    expect(row).to_contain_text("Stopped")
    page.unroute(f"{fake.base}/runs/{run_id}")

    # What was chosen after a start stays on display when the start is answered.
    held = []
    page.route(f"{fake.base}/start", lambda route: held.append(route))
    seconds.fill("2000")
    seconds.press("Enter")
    if toggle.is_visible():
        toggle.click()
    row.click()
    title = page.locator("#firmware-run-title")
    expect(title).to_have_text("Recorded start, 1000 s")
    held[0].fallback()
    expect(entry).to_contain_text("Recorded start, 2000 s")
    expect(title).to_have_text("Recorded start, 1000 s")
    page.unroute(f"{fake.base}/start")


def exercise_firmware_lost_start(page: Page, fake: FirmwareFake) -> None:
    """A start whose answer is lost is looked for, and only repeated once it is certain that nothing started."""
    fake.open, fake.capabilities["runs"] = [], []
    page.reload(wait_until="domcontentloaded")
    open_view(page, "Lab")
    seconds = page.locator("#lab-record-seconds-U1")
    refusal = page.locator('[data-record-for="U1"]')
    record = page.locator("[data-record-button]")
    entry = page.locator("#lab-open-runs [data-lab-run]")
    title = page.locator("#firmware-run-title")
    checking = "The server gave no answer. Checking whether the run started…"
    lost = "Connection lost. Try again."
    expect(seconds).to_be_visible()  # The first answers must get through before others are withheld.

    def lose_answer(reaches_server: bool, **more):
        def handler(route) -> None:
            body = route.request.post_data_json
            fake.bodies.append(("/start", body))
            if reaches_server:
                run = fake.start("start", {"id": "power-on", "end_ns": body["end_ns"]})
                fake.change(f"fw-{run['id']}", **more)
            route.abort()
        return handler

    def starts() -> list[int]:
        return [body["end_ns"] // 10**9 for path, body in fake.bodies if path == "/start"]

    before = len(starts())
    unanswered = []
    page.route(LAB_RUN_ROUTES, lambda route: unanswered.append(route))
    page.route(f"{fake.base}/capabilities**", lambda route: unanswered.append(route))
    page.route(f"{fake.base}/start", lose_answer(True))
    seconds.fill("1300")
    seconds.press("Enter")
    expect(refusal).to_contain_text(checking)
    expect(record).to_have_attribute("aria-disabled", "true")
    seconds.press("Enter")
    seconds.press("Enter")
    page.unroute(LAB_RUN_ROUTES)
    page.route(LAB_RUN_ROUTES, fake.runs_route)
    page.unroute(f"{fake.base}/capabilities**")
    for route in unanswered:
        route.fallback()
    expect(title).to_have_text("Recorded start, 1300 s")
    expect(entry).to_have_count(1)
    expect(refusal).not_to_contain_text(checking)
    expect(record).to_have_attribute("aria-disabled", "false")
    seconds.press("Enter")
    expect(entry.locator(".lab-open-run-open")).to_be_focused()
    assert starts()[before:] == [1300]
    page.unroute(f"{fake.base}/start")

    # The same run of somebody else is not the one that was asked for here.
    page.route(f"{fake.base}/start", lose_answer(True, mine=False, by="Maria Weber"))
    seconds.fill("1400")
    seconds.press("Enter")
    expect(refusal).to_contain_text(lost)
    expect(record).to_have_attribute("aria-disabled", "false")
    expect(title).to_have_text("Recorded start, 1300 s")
    page.unroute(f"{fake.base}/start")

    page.route(f"{fake.base}/start", lose_answer(False))
    seconds.fill("1500")
    seconds.press("Enter")
    expect(refusal).to_contain_text(checking)
    expect(refusal).to_contain_text(lost)
    page.unroute(f"{fake.base}/start")
    seconds.press("Enter")
    expect(title).to_have_text("Recorded start, 1500 s")
    expect(refusal).not_to_contain_text(lost)
    assert starts()[before:] == [1300, 1400, 1500, 1500]
    expect_unique_ids(page)


def exercise_firmware_absent_device(page: Page, fake: FirmwareFake) -> None:
    """A live view goes on when a new revision renames its device, and is switched off in its entry."""
    fake.open, fake.capabilities["runs"] = [], []
    page.reload(wait_until="domcontentloaded")
    open_view(page, "Lab")
    bar = page.locator('[data-power-for="U1"]')
    bar.locator("[data-power-button]").press("Enter")
    expect(bar.locator("[data-power-status]")).to_have_text("On")
    fake.open = [fake.listed(fake.run)]
    entry = page.locator('#lab-open-runs [data-run-kind="live"]')
    expect(entry).to_have_count(0)

    present = {name: fake.capabilities[name] for name in ("mcus", "devices", "assignments")}
    fake.capabilities.update(mcus=[{**mcu, "ref": "U9"} if mcu["ref"] == "U1" else mcu for mcu in present["mcus"]], devices=["U9"],
                             assignments={"U9": present["assignments"]["U1"]})
    page.reload(wait_until="domcontentloaded")
    open_view(page, "Lab")
    expect(page.locator('[data-power-for="U9"]')).to_contain_text("Another device of this project is on.")
    expect(entry).to_contain_text("Power-on session")
    expect(entry).to_contain_text("U1")
    off = entry.get_by_role("button", name="Power off Power-on session, U1")
    page.route(f"{fake.base}/stop", lambda route: route.abort())
    off.press("Enter")
    expect(entry.get_by_role("alert")).to_be_visible()
    page.unroute(f"{fake.base}/stop")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    off.press("Enter")
    expect(entry.get_by_role("alert")).to_have_count(0)
    expect(entry).to_contain_text("Switching off")
    expect(off).to_have_attribute("aria-disabled", "true")
    expect(off).to_be_focused()
    fake.open = []
    expect(entry).to_have_count(0)
    row = page.locator(f'.lab-run-row[data-firmware-run="{fake.run["id"]}"]')
    toggle = page.locator("[data-run-list-toggle] button")
    expect(toggle if toggle.is_visible() else row).to_be_focused()
    expect(page.locator('[data-power-for="U9"]')).not_to_contain_text("Another device of this project is on.")
    expect_unique_ids(page)
    fake.capabilities.update(present)


def exercise_firmware_older_server(page: Page, fake: FirmwareFake) -> None:
    """A server that takes no chip time gets none, and the page offers none."""
    limits = fake.capabilities.pop("limits")
    page.reload(wait_until="domcontentloaded")
    open_view(page, "Lab")
    record = page.locator('[data-record-for="U1"]')
    expect(record).to_contain_text("for 10 s of the chip's own time")
    expect(record.locator("input")).to_have_count(0)
    asked = []
    page.route(f"{fake.base}/start", lambda route: (asked.append(route.request.post_data_json), route.fulfill(status=409, json={"detail": "Not now"})))
    record.get_by_role("button", name="Record").press("Enter")
    expect(record.get_by_role("alert")).to_be_visible()
    assert asked == [{"expected": fake.revision, "ref": "U1"}]
    page.unroute(f"{fake.base}/start")
    fake.capabilities["limits"] = limits


def refuse_start(route) -> None:
    route.fulfill(status=409, json={"detail": "No", "code": "too-many-runs"})


def expect_refusal_in_view(pressed: Locator, reason: Locator) -> None:
    """Also with the pressed control at the lower edge, where the reason below it would be out of view."""
    pressed.focus()
    pressed.evaluate("element => element.scrollIntoView({block: 'end'})")
    pressed.press("Enter")
    expect(reason).to_contain_text("as many open runs")
    expect(reason).to_be_in_viewport(ratio=1)
    expect(pressed).to_be_focused()


def exercise_firmware_runs(page: Page, fake: FirmwareFake, label: str) -> None:
    """A long recording from its start to its end, beside the list, the limit and the other part of Lab."""
    page.locator("#lab-run-announce").evaluate("""element => {
        window.smokeAnnounced = [];
        new MutationObserver(() => window.smokeAnnounced.push(element.textContent.trim())).observe(element, {childList: true, subtree: true, characterData: true});
    }""")
    parts = page.locator("#lab-part-switch")
    seconds = page.locator("#lab-record-seconds-U1")
    note = page.locator("#lab-record-note-U1")
    expect(note).to_contain_text("for 10 s of the chip's own time")
    seconds.fill("ten")
    seconds.press("Enter")
    expect(note).to_have_text("Enter a number of seconds, at least 0.001.")
    expect(seconds).to_be_focused()
    seconds.fill("1200")
    expect(note).to_contain_text("for 1200 s (20 minutes) of the chip's own time")
    seconds.press("Enter")
    entry = page.locator('#lab-open-runs [data-lab-run][data-run-kind="own"]')
    expect(entry).to_be_in_viewport(ratio=1)
    expect(entry).to_contain_text("Emulating…")
    run_id = entry.get_attribute("data-lab-run") or ""
    name = entry.get_by_role("button", name="Recorded start, 1200 s", exact=True)
    expect(name).to_have_attribute("aria-current", "true")
    expect(page.locator(f'[data-firmware-run="{run_id.removeprefix("fw-")}"]')).to_have_count(1)
    expect_announced(page, "Recorded start, 1200 s, is being emulated.")

    starts = [body for path, body in fake.bodies if path == "/start"]
    assert starts == [{"expected": fake.revision, "ref": "U1", "end_ns": 1200 * 10**9}], starts
    seconds.press("Enter")
    expect(name).to_be_focused()
    expect_announced(page, "Recorded start, 1200 s, is already open.")
    assert len([path for path, _ in fake.bodies if path == "/start"]) == 1

    fake.change(run_id, state="waiting", started=None, waits_for="emulator", ahead=1)
    expect(entry).to_contain_text("Waiting for a free emulator")
    expect(entry).to_contain_text("1 run goes first")
    fake.places = 1
    expect(entry).to_contain_text("docs/hosting.md says how to add emulators.")
    fake.places = 7
    fake.change(run_id, waits_for="turn")
    expect(entry).to_contain_text("Waiting for its turn")
    reached = {"progress": 0.34, "reached": {"axis": "s", "value": 412, "end": 1200}}
    fake.change(run_id, started="2100-01-01T00:00:00Z", **reached)
    expect(entry).to_contain_text("Paused")
    expect(entry).to_contain_text("Chip time 412 of 1200 s")

    fake.change(run_id, state="running", waits_for=None, needs_seconds=1430)
    entry.get_by_role("button", name="Allow 30 minutes").press("Enter")
    expect(entry).to_contain_text("About 25 minutes in all.")
    expect(entry.get_by_role("button", name="Stop Recorded start, 1200 s")).to_be_focused()
    expect(page.locator("#lab-limit")).to_contain_text("Time limit: 30 minutes")
    assert fake.bodies[-1] == ("limit", {"max_seconds": 1800, "run": run_id}), fake.bodies
    expect_unique_ids(page)
    detail = page.locator("#firmware-run-detail")
    expect(detail.locator("#firmware-serial")).to_contain_text("serial marker")
    expect(detail.get_by_role("alert")).to_have_count(0)
    expect(detail).not_to_contain_text("could not be loaded")
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-firmware-run.png"))

    parts.get_by_role("button", name=re.compile(r"^Circuit")).click()
    expect(page.locator("#lab-limit")).to_have_count(0)  # A built-in circuit keeps its own limit.
    expect(page.locator("#lab-open-runs")).to_have_count(0)
    expect_unique_ids(page)
    parts.get_by_role("button", name=re.compile(r"^Firmware")).click()
    expect(page.locator("#lab-limit")).to_have_count(1)
    expect(entry).to_have_count(1)
    expect_unique_ids(page)

    # A run that is too old for the other lists is found after a reload.
    listed, fake.capabilities["runs"] = fake.capabilities["runs"], []
    page.reload(wait_until="domcontentloaded")
    open_view(page, "Lab")
    expect(name).to_have_attribute("aria-current", "true")
    expect(page.locator("#firmware-run-title")).to_have_text("Recorded start, 1200 s")
    fake.capabilities["runs"] = listed

    entry.get_by_role("button", name="Stop Recorded start, 1200 s").press("Enter")
    expect(entry).to_have_count(0)
    toggle = page.locator("[data-run-list-toggle] button")
    row = page.locator(f'.lab-run-row[data-firmware-run="{run_id.removeprefix("fw-")}"]')
    expect(toggle if toggle.is_visible() else row).to_be_focused()
    expect(row).to_contain_text("Stopped")
    summary = page.locator("#firmware-run-summary")
    expect(summary).to_contain_text("Stopped at 412 of 1200 s of chip time, after 2:12.")
    again = summary.get_by_role("button", name="Run again")
    page.route(f"{fake.base}/start", refuse_start)
    expect_refusal_in_view(again, summary.locator(".lab-run-refusal"))
    expect_refusal_in_view(seconds, note)
    page.unroute(f"{fake.base}/start", refuse_start)
    again.press("Enter")
    expect(entry).to_have_count(1)
    expect(name).to_be_focused()
    assert [body["end_ns"] for path, body in fake.bodies if path == "/start"] == [1200 * 10**9] * 2
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def exercise_long_record(page: Page, fake: FirmwareFake, label: str) -> None:
    """A record with too many events and too much text to load at once, by keyboard."""
    fake.long_run = fake.keep_long()
    page.reload(wait_until="domcontentloaded")
    open_view(page, "Lab")
    row = page.locator('.lab-run-row[data-firmware-run="smoke-long"]')
    expect(row).to_have_count(1)
    toggle = page.locator("[data-run-list-toggle] button")
    if toggle.is_visible():
        toggle.click()
    row.click()
    pins = page.locator("#firmware-gpio-lanes")
    lamp = pins.locator('[data-firmware-gpio="27-gpio"]')
    relay = pins.locator('[data-firmware-gpio="25-gpio"]')
    slider = pins.get_by_role("slider", name="Replay time")
    part = pins.get_by_role("combobox", name="Show")
    expect(slider).to_have_attribute("aria-valuetext", "1200.00 s of 1200.00 s")
    expect(relay.locator(".lab-pin-value")).to_have_text("Closed")
    expect(lamp.locator(".lab-pin-busy")).to_have_count(1)
    expect(pins).to_contain_text("Filled: changes too fast to draw at this width. Choose a shorter part under Show.")
    slider.press("Home")
    expect(slider).to_have_attribute("aria-valuetext", "0.00 s of 1200.00 s")
    expect(relay.locator(".lab-pin-value")).to_have_text("Open")
    for _ in range(5):
        slider.press("PageUp")
    expect(slider).to_have_attribute("aria-valuetext", "600.00 s of 1200.00 s")
    expect(relay.locator(".lab-pin-value")).to_have_text("Closed")
    slider.press("ArrowLeft")
    expect(relay.locator(".lab-pin-value")).to_have_text("Open")

    fake.long.is_down = True
    part.select_option("10 s")
    expect(pins.get_by_role("alert")).to_contain_text("This part of the record could not be loaded.")
    fake.long.is_down = False
    pins.get_by_role("button", name="Retry").press("Enter")
    expect(pins.get_by_role("alert")).to_have_count(0)
    part.select_option("1 s")
    expect(pins.locator(".lab-pin-ticks:visible")).to_contain_text("588 s")
    expect(lamp.locator("path").first).to_be_visible()
    expect(pins.locator(".lab-pin-busy")).to_have_count(0)
    pins.get_by_role("button", name="Next event").press("Enter")
    expect(slider).to_have_attribute("aria-valuetext", "588.06 s of 1200.00 s")
    slider.press("End")
    expect(pins.locator(".lab-pin-ticks:visible")).to_contain_text("1200 s")
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-firmware-long.png"))

    serial = page.locator("#firmware-serial")
    number = page.locator("#firmware-serial-part")
    expect(number).to_have_value("3")
    expect(serial).to_contain_text("035999 s  status ok")
    expect(serial.get_by_role("button", name="Later")).to_have_attribute("aria-disabled", "true")
    number.fill("1")
    number.press("Enter")
    expect(serial).to_contain_text("000000 s  status ok")
    number.fill("99")
    number.press("Enter")
    expect(number).to_have_value("3")
    fake.long.is_down = True
    serial.get_by_role("button", name="Earlier").press("Enter")
    expect(serial.get_by_role("alert")).to_contain_text("Part 2 could not be loaded.")
    expect(number).to_have_value("3")
    expect(serial).to_contain_text("035999 s  status ok")
    fake.long.is_down = False
    serial.get_by_role("button", name="Retry").press("Enter")
    expect(number).to_have_value("2")
    expect(serial).not_to_contain_text("035999 s  status ok")
    expect(serial.get_by_role("alert")).to_have_count(0)
    expect_unique_ids(page)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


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


def open_app_menu_by_keyboard(page: Page) -> None:
    page.get_by_role("button", name="Open menu").press("Enter")
    # The menu focuses its first item a frame after it opens; pressing earlier would act on that item.
    expect(page.locator("#app-menu button").first).to_be_focused()


def exercise_system_notes(page: Page, label: str) -> None:
    open_app_menu_by_keyboard(page)
    expect(page.locator("#app-menu .menu-label")).to_have_text(["Project", "Connection", "Agents", "Appearance"])
    page.locator("#app-menu").get_by_role("button", name="System notes…").press("Enter")
    panel = page.locator("#system-notes-page")
    expect(panel.locator(".page-title")).to_be_focused()
    expect(page.locator("#system-notes-page-title")).to_have_text("System notes")
    expect(page.locator("#system-notes-title")).to_have_text("Parts and preferences")
    expect(page.locator("#system-notes-empty")).to_contain_text("No system notes yet")
    expect(page.locator("#system-notes-topics [data-guide-topic]").first).to_be_visible()
    expect(page.locator("#system-notes-empty [data-prompt]")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    assert panel.evaluate("el => el.scrollWidth <= el.clientWidth")
    page.screenshot(path=str(SCREENSHOTS / f"smoke-{label}-system-notes.png"))
    page.locator("#system-notes-outline").press("Enter")
    field = page.locator("#system-notes-text")
    expect(field).to_be_focused()
    draft = "## Parts on hand\n- Diodes: 1N4148"
    field.fill(draft)
    panel.get_by_role("button", name="Close", exact=True).press("Enter")
    open_app_menu_by_keyboard(page)
    page.locator("#app-menu").get_by_role("button", name="System notes…").press("Enter")
    expect(panel).to_be_visible()
    expect(panel.locator(".page-title")).to_be_focused()
    expect(field).to_be_visible()
    expect(field).to_have_value(draft)
    field.press("Escape")
    discard = page.get_by_role("button", name="Discard changes")
    expect(discard).to_be_visible()
    discard.focus()
    expect(discard).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("#system-notes-outline")).to_be_focused()
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    expect(page.locator("#menu-trigger")).to_be_focused()


def exercise_onboarding(page: Page, label: str) -> None:
    page.goto(URL, wait_until="domcontentloaded")
    expect(page.get_by_role("combobox", name="Project", exact=True)).to_have_value("led-circuit")
    page.get_by_role("button", name="Open menu").click()
    page.locator("#app-menu").get_by_role("button", name="Connect AI harness…").click()
    panel = page.locator("#onboarding-panel")
    expect(panel).to_be_visible()
    expect(page.locator("#onboarding-title")).to_be_focused()
    for selector in ("#canvas-tools", "#canvas-layers", "#drawers", "#inspector"):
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
    projects_url = f"{BASE_URL}/api/projects"
    seeded_projects = [item for item in page.request.get(projects_url).json() if item["name"] == "led-circuit"]
    state = {"empty": True}
    fresh = page.context.new_page()
    try:
        fresh.route(projects_url, lambda route: route.fulfill(json=[] if state["empty"] else seeded_projects))
        fresh.goto(f"{BASE_URL}/", wait_until="domcontentloaded")
        expect(fresh.locator("#onboarding-panel")).to_be_visible()
        expect(fresh.locator("#onboarding-listening")).to_be_visible()
        expect(fresh.locator("#onboarding-close")).to_have_count(0)
        for selector in ("#canvas-tools", "#canvas-layers", "#drawers", "#inspector"):
            expect(fresh.locator(selector)).to_have_count(0)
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


BROWSER_ENGINES = ("chromium", "webkit")


def requested_browsers() -> tuple[tuple[str, ...], bool]:
    """Engines to run, and whether each one must launch.

    Unset TRACE_SMOKE_BROWSERS runs every engine and skips one that cannot launch.
    When set, it names the engines to run (comma-separated), and each must launch.
    """
    raw = os.environ.get("TRACE_SMOKE_BROWSERS")
    if raw is None:
        return BROWSER_ENGINES, False
    names = tuple(name.strip() for name in raw.split(",") if name.strip())
    if not names or not set(names) <= set(BROWSER_ENGINES):
        raise SystemExit(f"TRACE_SMOKE_BROWSERS must name only {', '.join(BROWSER_ENGINES)}; got {raw!r}")
    return names, True


def main() -> None:
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    tested = []
    browsers, required = requested_browsers()
    with sync_playwright() as playwright:
        for browser_name in browsers:
            try:
                executable = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH") if browser_name == "chromium" else None
                browser = getattr(playwright, browser_name).launch(executable_path=executable)
            except Error as error:
                if required:
                    raise SystemExit(f"FAIL {browser_name}: required browser could not launch: {error}")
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
                            exercise_render_controls(page)
                            exercise_onboarding(page, label)
                            exercise_system_notes(page, label)
                            exercise_empty_onboarding(page, label)
                            exercise_workspace(page, label)
                            if viewport_name == "desktop":
                                exercise_saved_layers(page)
                            exercise_model_fallback(page)
                            exercise_locked_package(page, label)
                            exercise_advisory_review(page)
                            exercise_routed_path(page, viewport_name == "desktop")
                            exercise_diagnostic_lab(page)
                            exercise_lab(page, label)
                            exercise_calm_lab(page)
                            exercise_firmware(page, label)
                            exercise_fields(context, label, viewport_name == "desktop")
                            if viewport_name == "desktop":
                                revision_page = context.new_page()
                                try:
                                    exercise_revision_picker(revision_page)
                                    exercise_revision_head_advances(revision_page)
                                finally:
                                    revision_page.close()
                                expect(page).to_have_url(re.compile(r"#/projects/garage-controller/?$"))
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
