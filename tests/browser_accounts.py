"""Opt-in accounts smoke test against a disposable PostgreSQL schema.

Run: uv run --with playwright==1.66.0 python tests/browser_accounts.py
Requires TRACE_TEST_DATABASE_URL and a built apps/web/dist.
For SMTP recovery, set TRACE_TEST_SMTP=1 and add --with aiosmtpd==1.4.6.
"""

import base64
import hashlib
import json
import os
import queue
import re
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from email import policy
from email.parser import BytesParser
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

import psycopg
from playwright.sync_api import APIResponse, Page, Route, expect, sync_playwright
from psycopg import sql
from psycopg.conninfo import make_conninfo

from tracecad.cli import example
from tracecad.firmware.qualification import circuit_digest, digest
from tracecad.firmware.service import ledger_for
from tracecad.identity.auth import bootstrap
from tracecad.identity.db import migrate
from tracecad.identity.projects import adopt
from tracecad.store import Store

ROOT = Path(__file__).resolve().parents[1]
ADMIN = "admin@example.test"
MEMBER = "viewer@example.test"
PASSWORD = "synthetic smoke password"
NEW_PASSWORD = "another synthetic smoke password"
PROJECT = "led-circuit"
OTHER_PROJECT = "other-circuit"
LONG_PROJECT = "m" * 64
# Playwright and uvicorn both drop an idle connection after 5 s. A request at that moment can meet a connection that the server is closing (ECONNRESET),
# so here the server keeps it longer.
SERVE = """
from functools import partial
import uvicorn
from tracecad.cli import main
uvicorn.run = partial(uvicorn.run, timeout_keep_alive=75)
main()
"""


@contextmanager
def smtp_relay(home: str) -> Iterator[tuple[dict[str, str], queue.Queue[bytes]]]:
    from aiosmtpd.controller import Controller

    messages: queue.Queue[bytes] = queue.Queue()

    class Handler:
        async def handle_DATA(self, server, session, envelope):
            assert envelope.rcpt_tos in ([MEMBER], [ADMIN])
            messages.put(envelope.content)
            return "250 OK"

    cert = Path(home) / "smtp-cert.pem"
    key = Path(home) / "smtp-key.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-keyout", str(key), "-out", str(cert), "-subj", "/CN=localhost",
         "-addext", "subjectAltName=IP:127.0.0.1"],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    controller = Controller(
        Handler(), hostname="127.0.0.1", port=port, tls_context=context, require_starttls=True,
    )
    controller.start()
    try:
        yield {
            "TRACE_SMTP_HOST": "127.0.0.1",
            "TRACE_SMTP_PORT": str(port),
            "TRACE_SMTP_SECURITY": "starttls",
            "TRACE_SMTP_FROM": "smoke@example.test",
            "SSL_CERT_FILE": str(cert),
        }, messages
    finally:
        controller.stop()


def menu(page: Page, item: str) -> None:
    page.get_by_role("button", name="Open menu").click()
    page.locator("#app-menu").get_by_role("button", name=item, exact=True).click()


def sign_in(page: Page, email: str, password: str = PASSWORD) -> None:
    page.get_by_label("Email", exact=True).fill(email)
    page.get_by_label("Password", exact=True).fill(password)
    page.locator("#account-form").get_by_role("button", name="Sign in").click()


def expect_project_home(page: Page) -> None:
    expect(page.locator("#project-home")).to_be_visible()
    expect(page.get_by_role("combobox", name="Project")).to_have_count(0)
    expect(page.locator("#view-tabs")).to_have_count(0)
    assert page.evaluate("location.hash") == "#/projects"


def open_home_project(page: Page, name: str) -> None:
    page.locator("#project-home").get_by_role("link", name=name, exact=True).click()
    expect(page.get_by_role("combobox", name="Project")).to_have_value(name)


def consent_client(page: Page, url: str, name: str) -> str:
    redirect = f"{url}/"
    client = page.request.post(f"{url}/register", data={
        "client_name": name, "redirect_uris": [redirect],
    }).json()
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    parameters = {
        "response_type": "code", "client_id": client["client_id"], "redirect_uri": redirect,
        "code_challenge": challenge, "code_challenge_method": "S256", "state": "browser",
        "resource": f"{url}/mcp",
    }
    page.goto(f"{url}/authorize?{urlencode(parameters)}")
    expect(page.get_by_role("button", name="Continue with GitHub")).to_have_count(0)
    form = page.locator("#account-form")
    heading = page.get_by_role("heading", name=f"Allow {name} to use your Trace account?")
    expect(form.or_(heading)).to_be_visible()
    if form.is_visible():
        sign_in(page, ADMIN)
    expect(heading).to_be_visible()
    with page.expect_response(lambda r: r.url == f"{url}/authorize" and r.request.method == "POST") as decision:
        page.get_by_role("button", name="Allow", exact=True).click()
    assert decision.value.status == 303, (decision.value.status, decision.value.request.headers.get("origin"))
    location = decision.value.headers["location"]
    assert location.startswith(redirect + "?")
    params = parse_qs(urlsplit(location).query)
    assert params["state"] == ["browser"]
    response = page.request.post(f"{url}/token", form={
        "client_id": client["client_id"], "redirect_uri": redirect,
        "grant_type": "authorization_code", "code_verifier": verifier, "code": params["code"][0],
        "resource": f"{url}/mcp",
    })
    assert response.ok and response.json()["access_token"]
    return response.json()["access_token"]


def authorize_client(page: Page, url: str) -> None:
    consent_client(page, url, "Trace smoke")
    page.goto(url)
    expect(page.locator("#project-home")).to_be_visible()
    menu(page, "Account…")
    grant = page.locator("#account-grants").get_by_text("Trace smoke", exact=True)
    expect(grant).to_be_visible()
    expect(page.locator("#account-panel .page-title")).to_be_focused()
    trigger = page.locator("#account-grants").get_by_role("button", name="Disconnect Trace smoke", exact=True)
    trigger.click()
    page.keyboard.press("Escape")
    expect(trigger).to_be_focused()
    trigger.click()
    page.locator("#account-grants").get_by_role("button", name="Confirm disconnect Trace smoke").click()
    expect(grant).to_have_count(0)


def agent_note_result(url: str, token: str, tool: str = "project_note", **arguments) -> dict:
    request = Request(
        f"{url}/mcp",
        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": tool, "arguments": ({"name": PROJECT, **arguments} if tool == "project_note" else arguments),
        }}).encode(),
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream",
                 "Content-Type": "application/json"},
    )
    with urlopen(request) as response:
        return json.load(response)["result"]


def agent_note(url: str, token: str, **arguments) -> dict:
    result = agent_note_result(url, token, **arguments)
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


def check_fit(page: Page, selector: str) -> None:
    for width in (390, 1280):
        page.set_viewport_size({"width": width, "height": 800})
        for scheme in ("light", "dark"):
            page.emulate_media(color_scheme=scheme)
            page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
            overflow = page.evaluate("""() => ({
                scroll: document.documentElement.scrollWidth,
                client: document.documentElement.clientWidth,
                elements: [...document.querySelectorAll('*')]
                    .filter(element => element.getBoundingClientRect().right > document.documentElement.clientWidth)
                    .slice(0, 12).map(element => [element.tagName, element.id, element.className,
                        Math.round(element.getBoundingClientRect().right)])
            })""")
            assert overflow["scroll"] <= overflow["client"], (width, scheme, overflow)
            assert page.locator(selector).evaluate("element => element.scrollWidth <= element.clientWidth")


def check_close_uncovered(page: Page, selector: str) -> None:
    page.set_viewport_size({"width": 390, "height": 800})
    close = page.locator(selector).get_by_role("button", name="Close", exact=True)
    expect(close).to_be_visible()
    assert close.evaluate("""button => {
        const box = button.getBoundingClientRect()
        return box.left >= 0 && box.right <= innerWidth && box.top >= 0 && box.bottom <= innerHeight
            && document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2) === button
    }""")


def exercise_password_and_escape(page: Page, url: str) -> None:
    menu(page, "Account…")
    expect(page.locator("#account-panel .page-title")).to_be_focused()
    check_fit(page, "#main-view .page:visible")
    page.locator("#account-password").get_by_role("button", name="Change password").click()
    form = page.locator("#account-password-form")
    expect(form.get_by_label("Current password")).to_be_focused()
    form.get_by_label("Current password").fill("wrong password")
    form.get_by_label("New password").fill(NEW_PASSWORD)
    form.get_by_role("button", name="Change password").click()
    expect(page.locator("#account-password-error-field")).to_contain_text("Current password is incorrect")
    expect(form).to_be_visible()
    expect(form.get_by_label("Current password")).to_have_value("wrong password")
    expect(form.get_by_label("New password")).to_have_value(NEW_PASSWORD)
    assert page.request.get(f"{url}/api/projects").ok
    page.keyboard.press("Escape")
    expect(page.locator("#account-panel")).to_be_visible()
    page.locator("#account-panel .page-title").focus()
    page.keyboard.press("Escape")
    expect(page.locator("#account-panel")).to_have_count(0)
    expect(page.locator("#menu-trigger")).to_be_focused()


def exercise_admin_views(page: Page) -> None:
    requests: list[str] = []
    audits: list[str] = []
    page.on("request", lambda request: requests.append(request.url) if "/api/admin/usage" in request.url else None)
    page.on("request", lambda request: audits.append(request.url) if "/api/admin/audit" in request.url else None)
    menu(page, "Administration…")
    expect(page.locator("#admin-panel .page-title")).to_be_focused()
    expect(page.locator("#admin-users [data-user-id]").first).to_be_visible()
    assert not requests
    check_close_uncovered(page, "#admin-panel")
    check_fit(page, "#main-view .page:visible")
    page.locator("#admin-views").get_by_role("button", name="Usage").click()
    expect(page.locator("#admin-usage-table")).to_be_visible()
    assert requests
    check_fit(page, "#main-view .page:visible")
    page.locator("#admin-views").get_by_role("button", name="Activity").click()
    rows = page.locator("#admin-audit-table [data-audit-id]")
    expect(rows).to_have_count(25)
    assert len(audits) == 1 and "before=" not in audits[0]
    more = page.get_by_role("button", name="Show older")
    for count in (50, 75, 100):
        more.click()
        expect(rows).to_have_count(count)
        assert len(audits) == 1
    with page.expect_response(lambda response: "/api/admin/audit" in response.url and "before=" in response.url):
        more.click()
    expect(rows).to_have_count(125)
    assert len(audits) == 2 and "before=" in audits[1]
    check_fit(page, "#main-view .page:visible")
    filters = page.locator("#admin-audit-filters")
    with page.expect_response(lambda response: "/api/admin/audit?" in response.url) as response:
        filters.get_by_role("button", name="Projects").click()
    assert "category=projects" in response.value.url
    expect(page.locator("#admin-audit-table [data-audit-id]").first).to_be_visible()
    adopted = page.locator("#admin-audit-table [data-audit-id]").filter(has=page.locator('strong[title="project.adopt"]'))
    expect(adopted.first.locator('[data-label="Actor"]')).to_have_text("Command line")
    assert all(
        action.startswith("project.")
        for action in page.locator("#admin-audit-table [data-audit-id] strong").evaluate_all(
            "elements => elements.map(element => element.title)"
        )
    )
    with page.expect_response(lambda response: "/api/admin/audit?" in response.url) as response:
        filters.get_by_label("Failures only").check()
    assert "failures=true" in response.value.url
    expect(page.get_by_text("No matching activity.")).to_be_visible()
    filters.get_by_label("Failures only").uncheck()
    expect(page.locator("#admin-audit-table [data-audit-id]").first).to_be_visible()
    exercise_activity_race(page)
    exercise_activity_retry(page)
    page.locator("#admin-views").get_by_role("button", name="Members").click()


def exercise_activity_retry(page: Page) -> None:
    pattern = "**/api/admin/audit?*"
    page.route(pattern, lambda route: route.fulfill(
        status=500, content_type="application/json", json={"detail": "Synthetic audit failure"},
    ), times=2)
    page.locator("#admin-audit-filters").get_by_role("button", name="Access").click()
    error = page.locator("#admin-audit-error")
    expect(error).to_be_visible()
    retry = error.get_by_role("button", name="Retry")
    expect(retry).to_have_attribute("aria-disabled", "false")
    with page.expect_response(lambda response: "/api/admin/audit?" in response.url and response.status == 500):
        retry.click()
    expect(error).to_be_visible()
    expect(retry).to_be_focused()
    expect(retry).to_have_attribute("aria-disabled", "false")
    retry.click()
    expect(error).to_have_count(0)
    expect(page.locator("#admin-audit :focus")).to_have_count(1)
    assert page.evaluate("document.activeElement !== document.body")


def exercise_activity_race(page: Page) -> None:
    held: list[tuple[Route, object]] = []

    def delay_first(route: Route) -> None:
        if "category=sign-ins" in route.request.url:
            held.append((route, route.fetch()))
        else:
            route.continue_()

    page.route("**/api/admin/audit?*", delay_first)
    try:
        filters = page.locator("#admin-audit-filters")
        filters.get_by_role("button", name="Sign-ins").click()
        expect(page.get_by_text("Loading activity…")).to_be_visible()
        deadline = time.monotonic() + 5
        while not held and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        assert len(held) == 1
        with page.expect_response(lambda response: "category=jobs" in response.url):
            filters.get_by_role("button", name="Jobs").click()
        rows = page.locator("#admin-audit-table [data-audit-id] strong")
        expect(rows.first).to_have_attribute("title", "job.submit")
        route, response = held.pop()
        with page.expect_response(lambda result: "category=sign-ins" in result.url) as released:
            route.fulfill(response=response)
        assert released.value.finished() is None
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        expect(page.get_by_role("button", name="Jobs", exact=True)).to_have_attribute("aria-pressed", "true")
        expect(rows.first).to_have_attribute("title", "job.submit")
        assert all(action == "job.submit" for action in rows.evaluate_all(
            "elements => elements.map(element => element.title)"
        ))
    finally:
        page.unroute("**/api/admin/audit?*", delay_first)


def exercise_invitation_filter(page: Page) -> None:
    email = "revoked@example.test"
    page.locator("#admin-invite-form").get_by_label("Email").fill(email)
    page.get_by_role("button", name="Create invitation").click()
    banner = page.locator('[data-secret-for="invite"]')
    expect(banner).to_be_visible()
    banner.get_by_role("button", name="Copy invitation link").focus()
    page.keyboard.press("Escape")
    expect(banner).to_be_visible()
    expect(page.locator("#admin-panel")).to_be_visible()
    banner.get_by_role("button", name="Dismiss").click()
    expect(page.locator("#admin-invite-form").get_by_label("Email")).to_be_focused()
    row = page.locator("#admin-invitation-table [data-invitation-id]").filter(has_text=email)
    row.get_by_role("button", name=f"Revoke {email}", exact=True).click()
    row.get_by_role("button", name=f"Confirm revoke {email}").click()
    expect(row).to_have_count(0)
    page.locator("#admin-invitation-filter").get_by_role("button", name="All").click()
    expect(row).to_contain_text("Revoked")
    row.get_by_role("button", name=f"Invite again {email}").click()
    expect(banner).to_be_visible()
    banner.get_by_role("button", name="Dismiss").click()
    page.locator("#admin-invitation-filter").get_by_role("button", name="Pending").click()


def exercise_archive(admin: Page, member: Page, url: str) -> None:
    archive = admin.locator("#share-archive")
    archive.get_by_role("button", name=f"Archive project {PROJECT}", exact=True).click()
    archive.get_by_role("button", name=f"Confirm archive {PROJECT}").click()
    screen = admin.locator("#share-archived-state")
    expect(screen.locator(".page-title")).to_be_focused()
    expect(admin.get_by_role("combobox", name="Project")).to_have_count(0)
    assert admin.evaluate("location.hash") == "#/projects"
    check_fit(admin, "#main-view .page:visible")
    admin.wait_for_timeout(6500)
    expect(screen).to_be_visible()
    assert member.request.get(f"{url}/api/projects/{PROJECT}").status == 404
    screen.get_by_role("button", name="Restore").click()
    expect(admin.get_by_role("combobox", name="Project")).to_have_value(PROJECT)
    assert member.request.get(f"{url}/api/projects/{PROJECT}").status == 200

    menu(admin, "Share project…")
    archive.get_by_role("button", name=f"Archive project {PROJECT}", exact=True).click()
    archive.get_by_role("button", name=f"Confirm archive {PROJECT}").click()
    expect(screen).to_be_visible()
    admin.locator("#brand-home").click()
    expect(screen).to_have_count(0)
    expect_project_home(admin)
    expect(admin.locator("#project-home .page-title")).to_be_focused()
    open_home_project(admin, OTHER_PROJECT)
    menu(admin, "Account…")
    expect(admin.locator("#account-panel .page-title")).to_be_focused()
    admin.locator("#account-archived [data-archived-project]").filter(has_text=PROJECT).get_by_role("button", name="Restore").click()
    expect(admin.locator("#account-archived [data-archived-project]").filter(has_text=PROJECT)).to_have_count(0)
    expect(admin.locator("#account-panel")).to_be_visible()
    expect(admin.get_by_role("combobox", name="Project")).to_have_value(OTHER_PROJECT)
    expect(admin.locator("#account-archived [role=status]")).to_have_text(f"{PROJECT} is back in your projects.")
    assert member.request.get(f"{url}/api/projects/{PROJECT}").status == 200
    admin.locator("#account-panel").get_by_role("button", name="Close").click()
    admin.get_by_role("combobox", name="Project").select_option(PROJECT)
    menu(admin, "Share project…")
    archive.get_by_role("button", name=f"Archive project {PROJECT}", exact=True).click()
    archive.get_by_role("button", name=f"Confirm archive {PROJECT}").click()
    screen.get_by_role("button", name="Close").click()
    expect_project_home(admin)
    expect(admin.locator(f'#project-home [data-project-card="{PROJECT}"]')).to_have_count(0)
    expect(admin.locator("#main-view")).not_to_contain_text("That project doesn't exist or you no longer have access.")
    menu(admin, "Account…")
    admin.locator("#account-archived [data-archived-project]").filter(has_text=PROJECT).get_by_role("button", name=f"Restore {PROJECT}").click()
    expect(admin.locator("#account-archived [data-archived-project]").filter(has_text=PROJECT)).to_have_count(0)
    expect(admin.locator("#account-panel")).to_be_visible()
    expect(admin.get_by_role("combobox", name="Project")).to_have_count(0)
    assert admin.evaluate("location.hash") == "#/projects"
    expect(admin.locator("#account-archived [role=status]")).to_have_text(f"{PROJECT} is back in your projects.")
    assert member.request.get(f"{url}/api/projects/{PROJECT}").status == 200
    admin.locator("#account-panel").get_by_role("button", name="Close").click()
    expect_project_home(admin)
    open_home_project(admin, PROJECT)
    menu(admin, "Share project…")


@contextmanager
def hold_post(page: Page, url: str) -> Iterator[list[tuple[Route, APIResponse]]]:
    held: list[tuple[Route, APIResponse]] = []

    def intercept(route: Route) -> None:
        if route.request.method == "POST":
            response = route.fetch()
            assert response.ok
            held.append((route, response))
        else:
            route.continue_()

    page.route(url, intercept)
    try:
        yield held
    finally:
        for route, response in held:
            route.fulfill(response=response)
        page.unroute(url, intercept)


@contextmanager
def hold_one_get(page: Page, url: str) -> Iterator[list[tuple[Route, APIResponse]]]:
    held: list[tuple[Route, APIResponse]] = []
    captured = False

    def intercept(route: Route) -> None:
        nonlocal captured
        if route.request.method == "GET" and not captured:
            captured = True
            held.append((route, route.fetch()))
        else:
            route.continue_()

    page.route(url, intercept)
    try:
        yield held
    finally:
        for route, response in held:
            route.fulfill(response=response)
        page.unroute(url, intercept)


def await_held(page: Page, held: list[tuple[Route, APIResponse]]) -> None:
    deadline = time.monotonic() + 10
    while not held and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    assert len(held) == 1


def release_held(held: list[tuple[Route, APIResponse]]) -> None:
    route, response = held.pop()
    route.fulfill(response=response)


def confirm_archive(page: Page, name: str) -> None:
    archive = page.locator("#share-archive")
    archive.get_by_role("button", name=f"Archive project {name}", exact=True).click()
    archive.get_by_role("button", name=f"Confirm archive {name}", exact=True).click()


def exercise_archive_races(page: Page, url: str) -> None:
    picker = page.get_by_role("combobox", name="Project")
    screen = page.locator("#share-archived-state")
    archive_url = f"{url}/api/projects/{PROJECT}/archive"
    restore_url = f"{url}/api/projects/{PROJECT}/unarchive"
    project_url = f"{url}/api/projects/{PROJECT}"
    pending_project: list[Route] = []
    page.route(project_url, pending_project.append)
    try:
        with hold_post(page, archive_url) as held:
            confirm_archive(page, PROJECT)
            await_held(page, held)
            picker.select_option(OTHER_PROJECT)
            with page.expect_response(lambda response: response.url == f"{url}/api/projects"
                                      and response.request.method == "GET"):
                release_held(held)
            expect(picker.locator(f'option[value="{PROJECT}"]')).to_have_count(0)
            expect(screen).to_have_count(0)
            expect(picker).to_have_value(OTHER_PROJECT)
    finally:
        for route in pending_project:
            route.continue_()
        page.unroute(project_url, pending_project.append)
    menu(page, "Account…")
    page.locator("#account-archived").get_by_role("button", name=f"Restore {PROJECT}").click()
    expect(page.locator("#account-archived [data-archived-project]").filter(has_text=PROJECT)).to_have_count(0)
    page.locator("#account-panel").get_by_role("button", name="Close").click()
    expect(picker.locator(f'option[value="{PROJECT}"]')).to_have_count(1, timeout=15000)
    picker.select_option(PROJECT)
    menu(page, "Share project…")

    confirm_archive(page, PROJECT)
    expect(screen).to_be_visible()
    expect(picker).to_have_count(0)
    with hold_post(page, restore_url) as held:
        screen.get_by_role("button", name="Restore").click()
        await_held(page, held)
        page.locator("#brand-home").click()
        expect_project_home(page)
        expect(page.locator(f'#project-home [data-project-card="{PROJECT}"]')).to_have_count(0)
        open_home_project(page, OTHER_PROJECT)
        expected_hash = page.evaluate("location.hash")
        assert expected_hash == f"#/projects/{OTHER_PROJECT}"
        release_held(held)
        expect(picker.locator(f'option[value="{PROJECT}"]')).to_have_count(1)
        expect(picker).to_have_value(OTHER_PROJECT)
        assert page.evaluate("location.hash") == expected_hash
    picker.select_option(PROJECT)
    menu(page, "Share project…")
    poll_404: list[str] = []
    page.on("response", lambda response: poll_404.append(response.url)
            if response.url == f"{url}/api/projects/{PROJECT}" and response.status == 404 else None)
    with hold_post(page, archive_url) as held:
        confirm_archive(page, PROJECT)
        await_held(page, held)
        expect(page.locator("#share-panel")).to_have_count(0, timeout=15000)
        assert poll_404
        expect_project_home(page)
        expect(page.locator("#main-view")).to_contain_text("That project doesn't exist or you no longer have access.")
        release_held(held)
        expect(screen).to_be_visible()
        expect(screen.locator(".page-title")).to_be_focused()
    screen.get_by_role("button", name="Restore").click()
    expect(picker).to_have_value(PROJECT)
    menu(page, "Share project…")
    exercise_stale_list_restore(page, url)
    exercise_hash_lookup_archive(page, url)


def exercise_stale_list_restore(page: Page, url: str) -> None:
    confirm_archive(page, PROJECT)
    screen = page.locator("#share-archived-state")
    expect(screen).to_be_visible()
    with hold_one_get(page, f"{url}/api/projects") as held:
        await_held(page, held)
        assert PROJECT not in [item["name"] for item in held[0][1].json()]
        screen.get_by_role("button", name="Restore").click()
        expect(page.get_by_role("combobox", name="Project")).to_have_value(PROJECT)
        with page.expect_response(lambda response: response.url == f"{url}/api/projects") as released:
            release_held(held)
        assert released.value.finished() is None
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        expect(page.get_by_role("combobox", name="Project")).to_have_value(PROJECT)
        assert page.evaluate("location.hash") == f"#/projects/{PROJECT}"
        expect(page.locator("#main-view")).not_to_contain_text("That project doesn't exist or you no longer have access.")
    menu(page, "Share project…")


def exercise_hash_lookup_archive(page: Page, url: str) -> None:
    page.locator("#share-panel").get_by_role("button", name="Close").click()
    projects_url = f"{url}/api/projects"

    def omit_other(route: Route) -> None:
        response = route.fetch()
        route.fulfill(response=response, json=[item for item in response.json() if item["name"] != OTHER_PROJECT])

    page.route(projects_url, omit_other, times=1)
    page.reload()
    picker = page.get_by_role("combobox", name="Project")
    expect(picker).to_have_value(PROJECT)
    expect(picker.locator(f'option[value="{OTHER_PROJECT}"]')).to_have_count(0)
    menu(page, "Share project…")
    with hold_post(page, f"{url}/api/projects/{PROJECT}/archive") as archived:
        confirm_archive(page, PROJECT)
        await_held(page, archived)
        with hold_one_get(page, projects_url) as lookup:
            page.evaluate("(name) => { location.hash = '/projects/' + name }", OTHER_PROJECT)
            await_held(page, lookup)
            assert OTHER_PROJECT in [item["name"] for item in lookup[0][1].json()]
            release_held(archived)
            with page.expect_response(lambda response: response.url == projects_url) as released:
                release_held(lookup)
            assert released.value.finished() is None
            expect(picker).to_have_value(OTHER_PROJECT)
            assert page.evaluate("location.hash") == f"#/projects/{OTHER_PROJECT}"
            expect(page.locator("#share-archived-state")).to_have_count(0)
    menu(page, "Account…")
    page.locator("#account-archived").get_by_role("button", name=f"Restore {PROJECT}").click()
    expect(page.locator("#account-archived [data-archived-project]").filter(has_text=PROJECT)).to_have_count(0)
    page.locator("#account-panel").get_by_role("button", name="Close").click()
    expect(picker.locator(f'option[value="{PROJECT}"]')).to_have_count(1)
    picker.select_option(PROJECT)
    menu(page, "Share project…")


def exercise_long_project(page: Page, url: str) -> None:
    page.locator("#share-panel").get_by_role("button", name="Close").click()
    picker = page.get_by_role("combobox", name="Project")
    picker.select_option(LONG_PROJECT)
    with hold_one_get(page, f"{url}/api/projects/{LONG_PROJECT}/sharing") as sharing:
        menu(page, "Share project…")
        await_held(page, sharing)
        check_close_uncovered(page, "#share-panel")
        check_fit(page, "#main-view .page:visible")
        release_held(sharing)
    expect(page.locator("#share-members")).to_be_visible()
    check_fit(page, "#main-view .page:visible")
    confirm_archive(page, LONG_PROJECT)
    expect(page.locator("#share-archived-state")).to_be_visible()
    check_close_uncovered(page, "#share-archived-state")
    check_fit(page, "#main-view .page:visible")
    page.locator("#share-archived-state").get_by_role("button", name="Restore").click()
    expect(picker).to_have_value(LONG_PROJECT)
    picker.select_option(PROJECT)
    menu(page, "Share project…")


def exercise_reset_expiration(member: Page, url: str) -> None:
    browser = member.context.browser
    assert browser is not None
    context = browser.new_context(service_workers="block")
    try:
        page = context.new_page()
        page.set_viewport_size({"width": 390, "height": 800})
        now = int(time.time())
        page.route(f"{url}/api/auth/reset-status", lambda route: route.fulfill(
            status=200, content_type="application/json",
            json={"status": "active", "server_time": now, "expires_at": now + 8},
        ))
        page.route(f"{url}/api/auth/reset", lambda route: route.fulfill(
            status=400, content_type="application/json", json={"detail": "Synthetic reset error"},
        ))
        page.goto(f"{url}/#/reset/synthetic-expiration")
        timer = page.get_by_role("timer")
        expect(timer).to_be_visible()
        expect(timer).to_contain_text(re.compile(r"\b\d{2,}:[0-5]\d\b"))
        page.evaluate("""() => new Promise(resolve => {
            window.addEventListener('hashchange', () => requestAnimationFrame(() => requestAnimationFrame(resolve)), { once: true })
            window.location.hash = '/reset/synthetic-expiration/'
        })""")
        expect(timer).to_be_visible()
        expect(timer).to_contain_text(re.compile(r"\b\d{2,}:[0-5]\d\b"))
        password = page.get_by_label("New password")
        expect(password).to_be_visible()
        password.fill(NEW_PASSWORD)
        page.get_by_role("button", name="Reset password").click()
        error = page.get_by_role("alert").filter(has_text="Synthetic reset error")
        expect(error).to_be_visible()
        new_link = page.get_by_role("button", name="Request a new link")
        expect(new_link).to_be_visible(timeout=15000)
        expect(error).to_have_count(0)
        expect(page.get_by_label("New password")).to_have_count(0)
        expect(page.get_by_role("button", name="Reset password")).to_have_count(0)
        heading = page.get_by_role("heading", name="Reset link expired")
        expect(heading).to_be_focused()
        expect(heading).to_have_attribute("aria-describedby", "account-reset-expired")
        expect(page.locator("#account-reset-expired")).to_be_visible()
        for color_scheme in ("light", "dark"):
            page.emulate_media(color_scheme=color_scheme)
            assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
        new_link.click()
        expect(page.locator("#account-forgot-form")).to_be_visible()
        assert page.evaluate("window.location.hash") == ""
    finally:
        context.close()


def exercise_signed_in_reset_request(admin: Page, url: str) -> None:
    page = admin.context.new_page()
    try:
        now = int(time.time())
        page.route(f"{url}/api/auth/reset-status", lambda route: route.fulfill(
            status=200, content_type="application/json",
            json={"status": "invalid", "server_time": now, "expires_at": None},
        ))
        page.goto(f"{url}/#/reset/synthetic-invalid")
        page.get_by_role("button", name="Request a new link").click()
        expect(page.locator("#account-forgot-form")).to_be_visible()
        assert page.evaluate("window.location.hash") == ""
    finally:
        page.close()


def redeem_email(member: Page, url: str, html: str, reset_link: str) -> None:
    browser = member.context.browser
    assert browser is not None
    context = browser.new_context(service_workers="block")
    blocked_requests: list[str] = []
    navigating = False
    trace_origin = urlsplit(url)

    def route_request(route: Route) -> None:
        request = route.request
        target = urlsplit(request.url)
        if navigating and (target.scheme, target.netloc) == (trace_origin.scheme, trace_origin.netloc):
            route.continue_()
        else:
            blocked_requests.append("blocked")
            route.abort()

    context.route("**/*", route_request)
    try:
        page = context.new_page()
        page.set_content(html, wait_until="networkidle")
        cta = page.get_by_role("link", name="Reset password", exact=True)
        expect(cta).to_be_visible()
        assert cta.get_attribute("href") == reset_link
        fallback = page.locator('[data-email="link-fallback"] a')
        expect(fallback).to_have_count(1)
        expect(fallback).to_be_visible()
        assert fallback.get_attribute("href") == reset_link
        assert fallback.inner_text() == reset_link
        assert all(href == reset_link for href in page.locator("a[href]").evaluate_all(
            "links => links.map(link => link.getAttribute('href'))"
        ))
        for width in (360, 1280):
            page.set_viewport_size({"width": width, "height": 800})
            page.wait_for_load_state("networkidle")
            expect(cta).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
            assert not blocked_requests
        navigating = True
        cta.click()
        expect(page.get_by_role("heading", name="Reset password")).to_be_visible()
        timer = page.get_by_role("timer")
        expect(timer).to_be_visible()
        expect(timer).to_contain_text(re.compile(r"\b\d{2,}:[0-5]\d\b"))
        page.get_by_label("New password").fill(NEW_PASSWORD)
        page.get_by_role("button", name="Reset password").click()
        expect(page.get_by_role("heading", name="Sign in")).to_be_visible()
        sign_in(page, MEMBER, NEW_PASSWORD)
        expect(page.locator("#app-bar")).to_be_visible()
        assert not blocked_requests
    finally:
        context.close()


def exercise_github(admin: Page, applicant: Page, url: str) -> None:
    def authorize(page: Page, code: str) -> None:
        def redirect(route: Route) -> None:
            params = parse_qs(urlsplit(route.request.url).query)
            assert params["client_id"] == ["synthetic-client"]
            assert params["redirect_uri"] == [f"{url}/api/auth/github/callback"]
            route.fulfill(status=302, headers={
                "Location": f"{params['redirect_uri'][0]}?{urlencode({'state': params['state'][0], 'code': code})}",
            })

        page.route("https://github.com/login/oauth/authorize?*", redirect)

    authorize(applicant, "applicant")
    applicant.goto(url)
    applicant.get_by_role("button", name="Continue with GitHub").click()
    expect(applicant.locator("#account-github-result")).to_have_attribute("role", "status")
    assert applicant.request.get(f"{url}/api/auth/me").json()["user"] is None

    admin.goto(url)
    admin.get_by_role("button", name="Use email and password").click()
    expect(admin.get_by_label("Email", exact=True)).to_be_focused()
    sign_in(admin, ADMIN)
    expect_project_home(admin)
    menu(admin, "Administration…")
    request = admin.locator("#admin-github-request-list [data-request-id]").filter(has_text="@octo")
    expect(request).to_contain_text("octo@example.org")
    expect(request).to_contain_text("123")
    request.get_by_role("button", name="Approve as member octo").click()
    request.get_by_role("button", name="Confirm approval octo").click()
    expect(request).to_have_count(0)

    applicant.get_by_role("button", name="Back to sign in").click()
    applicant.get_by_role("button", name="Continue with GitHub").click()
    expect(applicant.locator("#app-bar")).to_be_visible()
    user = applicant.request.get(f"{url}/api/auth/me").json()["user"]
    assert user["email"] == "octo@example.org" and user["site_role"] == "member"
    assert user["github_login"] == "octo" and user["has_password"] is False

    authorize(admin, "admin")
    admin.locator("#admin-panel").get_by_role("button", name="Close").click()
    menu(admin, "Account…")
    methods = admin.locator("#account-signin-methods")
    methods.get_by_role("button", name="Link GitHub account").click()
    form = admin.locator("#account-signin-method-form")
    form.get_by_label("Current password").fill(PASSWORD)
    form.get_by_role("button", name="Link GitHub account").click()
    expect(methods).to_contain_text("@admin-octo")
    assert admin.request.get(f"{url}/api/auth/me").json()["user"]["github_login"] == "admin-octo"
    methods.get_by_role("button", name="Switch to GitHub only").click()
    form.get_by_role("button", name="Verify GitHub account").click()
    expect(form.get_by_label("Current password")).to_be_visible()
    form.get_by_label("Current password").fill(PASSWORD)
    with admin.expect_response(lambda response: response.url == f"{url}/api/auth/github/remove-password") as removal:
        form.get_by_role("button", name="Switch to GitHub only").click()
    assert removal.value.status == 409
    assert removal.value.json()["detail"] == "A password administrator is required"
    expect(methods.get_by_role("alert")).to_be_visible()
    assert admin.request.get(f"{url}/api/auth/me").json()["user"]["has_password"] is True


def run_github_browser(home: str, env: dict[str, str], playwright) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    secret = Path(home) / "synthetic-github-secret"
    secret.write_text("synthetic-secret")
    github_env = {**env, "TRACE_PUBLIC_URL": url, "TRACE_GITHUB_CLIENT_ID": "synthetic-client",
                  "TRACE_GITHUB_CLIENT_SECRET_FILE": str(secret)}
    script = """
from tracecad.identity import github
from tracecad.cli import main
identities = {
    'applicant': github.Identity('123', 'octo', 'octo@example.org'),
    'admin': github.Identity('456', 'admin-octo', 'admin-octo@example.org'),
}
github.exchange = lambda code, verifier: identities[code]
main()
"""
    with subprocess.Popen(
        [sys.executable, "-c", script, "serve", "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT, env=github_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ) as server:
        try:
            for _ in range(100):
                if server.poll() is not None:
                    raise RuntimeError("GitHub accounts server exited before becoming ready")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                        break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("GitHub accounts server did not become ready")
            browser = playwright.chromium.launch(
                executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
            )
            try:
                admin = browser.new_context()
                applicant = browser.new_context()
                try:
                    exercise_github(admin.new_page(), applicant.new_page(), url)
                finally:
                    admin.close()
                    applicant.close()
            finally:
                browser.close()
        finally:
            server.terminate()
            server.wait(timeout=10)


def check_agent_setup(page: Page, label: str) -> None:
    for client in ("opencode", "claude-code", "codex", "cursor", "claude-desktop", "continue", "cline", "chatgpt"):
        page.locator(f'#onboarding-clients [data-client="{client}"]').click()
        expect(page.locator("#onboarding-guide")).to_have_attribute("data-agent", client)
        expect(page.locator("#onboarding-sign-in-steps")).to_be_visible()
        expect(page.locator("#onboarding-config-snippet")).not_to_be_visible()
        expect(page.locator("#onboarding-token-config")).to_have_count(0)
        expect(page.locator("[data-transport]")).to_have_count(0)
        if client == "cline":
            expect(page.locator("#onboarding-sign-in-steps")).to_contain_text("Authenticate")
        if client == "continue":
            original_viewport = page.viewport_size
            page.set_viewport_size({"width": 390, "height": 800})
            snippet = page.locator("#onboarding-sign-in-steps pre").first
            assert len(snippet.inner_text().splitlines()) == 4
            assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
            page.set_viewport_size(original_viewport)
    screenshots = os.environ.get("TRACE_SMOKE_SCREENSHOTS")
    if screenshots:
        page.screenshot(path=str(Path(screenshots) / f"accounts-{label}.png"))


def exercise_harness_menu(page: Page) -> None:
    for close in (lambda: page.locator("#onboarding-close").click(), lambda: page.keyboard.press("Escape")):
        menu(page, "Connect AI harness…")
        expect(page.locator("#onboarding-title")).to_be_focused()
        check_agent_setup(page, "harness-menu")
        close()
        expect(page.locator("#onboarding-panel")).to_have_count(0)
        expect(page.locator("#menu-trigger")).to_be_focused()


def check_share_email(page: Page, messages: queue.Queue[bytes], url: str, project: str) -> None:
    message = BytesParser(policy=policy.default).parsebytes(messages.get(timeout=10))
    link = f"{url}/#/projects/{project}"
    plain = message.get_body(preferencelist=("plain",))
    html = message.get_body(preferencelist=("html",))
    assert plain is not None and link in plain.get_content()
    assert html is not None
    blocked: list[str] = []
    browser = page.context.browser
    assert browser is not None
    context = browser.new_context(service_workers="block")
    context.route("**/*", lambda route: (blocked.append(route.request.url), route.abort()))
    try:
        email = context.new_page()
        email.set_content(html.get_content(), wait_until="networkidle")
        expect(email.get_by_role("link", name="Open project")).to_have_attribute("href", link)
        assert not blocked
    finally:
        context.close()


def exercise_general_access(admin: Page, member: Page) -> None:
    trigger = admin.locator("#share-trigger")
    expect(trigger).to_have_attribute("aria-label", "Share project, Private")
    lock = trigger.locator("svg").inner_html()
    trigger.click()
    expect(trigger).to_have_attribute("aria-pressed", "true")
    expect(admin.locator("#share-panel .page-title")).to_be_focused()
    check_close_uncovered(admin, "#share-panel")
    check_fit(admin, "#main-view .page:visible")
    admin.locator("#share-panel").get_by_role("button", name="Close").click()
    expect(trigger).to_have_attribute("aria-pressed", "false")
    expect(trigger).to_be_focused()
    trigger.click()
    admin.keyboard.press("Escape")
    expect(trigger).to_be_focused()
    expect(trigger).to_have_attribute("aria-pressed", "false")
    trigger.click()
    levels = admin.locator("#share-access-level")
    levels.locator('[data-access-level="viewer"]').click()
    expect(trigger).to_have_attribute("aria-label", "Share project, All Trace members can view")
    team = trigger.locator("svg").inner_html()
    assert team != lock
    levels.locator('[data-access-level="editor"]').click()
    confirm = admin.locator("#share-access-confirm")
    expect(confirm).to_be_visible()
    confirm.get_by_role("button", name="Allow editing", exact=True).click()
    expect(trigger).to_have_attribute("aria-label", "Share project, All Trace members can edit")
    assert trigger.locator("svg").inner_html() == team
    member.reload()
    expect_project_home(member)
    filters = member.locator("#project-filter")
    for label in ("All", "Mine", "Shared with me", "All members"):
        filters.get_by_role("button", name=re.compile(rf"^{re.escape(label)}(?:\s+\d+)?$")).click()
        expect(filters.get_by_role("button", name=re.compile(rf"^{re.escape(label)}(?:\s+\d+)?$"))).to_have_attribute("aria-pressed", "true")
        check_fit(member, "#project-home")
    card = member.locator(f'[data-project-card="{PROJECT}"]')
    expect(card.locator("[data-project-owner]")).to_be_visible()
    expect(card.locator("[data-project-access]")).to_be_visible()
    levels.locator('[data-access-level="private"]').click()
    expect(trigger).to_have_attribute("aria-label", "Share project, Private")
    assert trigger.locator("svg").inner_html() == lock


def exercise_transfer_and_leave(admin: Page, member: Page, messages: queue.Queue[bytes] | None, url: str) -> None:
    admin.locator("#share-panel").get_by_role("button", name="Close").click()
    admin.get_by_role("combobox", name="Project").select_option(OTHER_PROJECT)
    admin.locator("#share-trigger").click()
    form = admin.locator("#share-form")
    form.locator("#share-member-picker").fill(MEMBER)
    if messages is not None:
        form.locator("#share-notify").uncheck()
    form.get_by_role("button", name="Save access").click()
    expect(admin.locator("#share-members .record").filter(has_text=MEMBER)).to_be_visible()
    transfer = admin.locator("#share-transfer")
    transfer.locator("#share-transfer-open").click()
    transfer.get_by_role("button", name="Transfer to Smoke Viewer", exact=True).click()
    expect(transfer.locator("#share-transfer-select")).to_be_disabled()
    expect(transfer.get_by_role("button", name="Cancel", exact=True)).to_have_count(1)
    admin.keyboard.press("Escape")
    expect(transfer.get_by_role("button", name=f"Confirm transfer {MEMBER}")).to_have_count(0)
    expect(admin.locator("#share-panel")).to_be_visible()
    admin.keyboard.press("Escape")
    expect(admin.locator("#share-panel")).to_have_count(0)
    expect(admin.locator("#share-trigger")).to_be_focused()
    admin.locator("#share-trigger").click()
    transfer.locator("#share-transfer-open").click()
    transfer.get_by_role("button", name="Transfer to Smoke Viewer", exact=True).click()
    transfer.get_by_role("button", name=f"Confirm transfer {MEMBER}").click()
    expect(admin.locator("#share-transfer")).to_have_count(0)
    expect(admin.locator("#share-panel")).to_contain_text("You can edit")
    if messages is not None:
        check_share_email(admin, messages, url, OTHER_PROJECT)
    member.goto(f"{url}/#/projects/{OTHER_PROJECT}")
    expect(member.get_by_role("combobox", name="Project")).to_have_value(OTHER_PROJECT)
    member.locator("#share-trigger").click()
    transfer = member.locator("#share-transfer")
    transfer.locator("#share-transfer-open").click()
    transfer.get_by_role("button", name="Transfer to Smoke Admin", exact=True).click()
    transfer.get_by_role("button", name=f"Confirm transfer {ADMIN}").click()
    expect(member.locator("#share-transfer")).to_have_count(0)
    expect(member.locator("#share-panel")).to_contain_text("You can edit")
    expect(admin.locator("#share-transfer")).to_be_visible(timeout=15000)
    expect(admin.locator("#share-panel")).to_contain_text("Owned by you.")
    if messages is not None:
        check_share_email(member, messages, url, OTHER_PROJECT)
    expect(member.locator("#share-access-level")).to_have_count(0)
    expect(member.locator("#share-access-summary")).to_contain_text("Only the people listed below can open this project.")
    expect(member.locator("#share-copy-link")).to_be_visible()
    member.get_by_role("button", name=f"Leave {OTHER_PROJECT}", exact=True).click()
    member.get_by_role("button", name=f"Confirm leave {OTHER_PROJECT}").click()
    expect_project_home(member)
    expect(member.locator('#project-home [role="status"]')).to_have_text(f"You left {OTHER_PROJECT}.")
    admin.locator("#share-panel").get_by_role("button", name="Close").click()
    admin.get_by_role("combobox", name="Project").select_option(PROJECT)
    admin.locator("#share-trigger").click()


def exercise_note_conflict_discard(admin: Page, agent, url: str, note: dict, token: str) -> dict:
    note_id = note["id"]
    agent.locator(f"#note-edit-{note_id}").click()
    field = admin.locator(f"#note-text-{note_id}")
    field.fill("Keep my draft")
    updated = agent_note(url, token, text="Their new version", id=note_id, version=note["version"])
    expect(admin.get_by_text("Their version:")).to_be_visible(timeout=15000)
    admin.get_by_role("button", name="Keep theirs").click()
    expect(admin.get_by_text("Discard this note? Your text will be lost.")).to_be_visible()
    admin.get_by_role("button", name="Keep writing").click()
    expect(field).to_be_focused()
    expect(field).to_have_value("Keep my draft")
    admin.get_by_role("button", name="Keep theirs").click()
    admin.get_by_role("button", name="Discard", exact=True).click()
    expect(agent).to_contain_text("Their new version")
    return updated


def exercise_note_action_focus(admin: Page, agent, note_id: str, base: str) -> None:
    edit = agent.locator(f"#note-edit-{note_id}")
    remove = agent.locator(f"#note-remove-{note_id}")
    edit.click()
    admin.get_by_role("button", name="Cancel", exact=True).click()
    expect(edit).to_be_focused()
    remove.click()
    agent.get_by_role("button", name="Cancel", exact=True).click()
    expect(remove).to_be_focused()
    remove.click()
    path = f"{base}/notes/{note_id}*"
    def fail_delete(route):
        if route.request.method == "DELETE":
            route.fulfill(status=500, json={"detail": "Removal failed"})
        else:
            route.continue_()

    admin.route(path, fail_delete, times=1)
    agent.get_by_role("button", name="Remove note", exact=True).click()
    expect(remove).to_be_focused()
    expect(agent).to_contain_text("Couldn't remove the note.")
    edit.click()
    expect(agent).not_to_contain_text("Couldn't remove the note.")
    original_viewport = admin.viewport_size
    for width in (1440, 390):
        admin.set_viewport_size({"width": width, "height": 900})
        form = agent.locator(f"#note-form-{note_id}")
        assert form.evaluate("""el => {
            const record = el.closest('[data-note-id]'), style = getComputedStyle(record);
            const inner = record.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
            return Math.abs(el.getBoundingClientRect().width - inner) < 2;
        }""")
        assert admin.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
        assert admin.locator("#notes-panel").evaluate("el => el.scrollWidth <= el.clientWidth")
    admin.set_viewport_size(original_viewport)
    admin.get_by_role("button", name="Cancel", exact=True).click()
    expect(edit).to_be_focused()


def exercise_hidden_save_focus(admin: Page, base: str) -> None:
    admin.locator("#notes-add").click()
    admin.locator("#notes-new").fill("Saved after leaving Notes")
    with hold_post(admin, f"{base}/notes") as held:
        admin.get_by_role("button", name="Save note").click()
        await_held(admin, held)
        tab = admin.get_by_role("tab", name="Schematic", exact=True)
        tab.click()
        tab.focus()
        release_held(held)
        saved = admin.locator("[data-note-id]").filter(has_text="Saved after leaving Notes")
        expect(saved).to_have_count(1)
        expect(tab).to_be_focused()
    admin.get_by_role("tab", name=re.compile(r"^Notes")).click()
    expect(saved).to_be_visible()
    note_id = saved.get_attribute("data-note-id")
    assert admin.request.delete(f"{base}/notes/{note_id}?version=1", headers={"X-Trace-Request": "1"}).ok
    expect(saved).to_have_count(0, timeout=15000)


def exercise_notes_touch(admin: Page, url: str, note_id: str) -> None:
    browser = admin.context.browser
    assert browser is not None
    context = browser.new_context(
        storage_state=admin.context.storage_state(),
        viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True,
    )
    try:
        page = context.new_page()
        with hold_one_get(page, f"{url}/api/projects/{PROJECT}") as held:
            page.goto(f"{url}/#/projects/{PROJECT}")
            page.get_by_role("tab", name=re.compile(r"^Notes")).click()
            await_held(page, held)
            expect(page.locator("#tab-Notes")).to_have_attribute("aria-selected", "true")
            expect(page.locator("#tab-Notes .badge")).to_have_count(0)
        close = page.get_by_role("button", name="Close Notes view")
        expect(close).to_be_in_viewport()
        expect(page.locator("#tab-Notes .badge")).to_be_visible()
        visibility = close.evaluate("""el => {
            const r = el.getBoundingClientRect();
            const points = [[r.left + 4, r.top + 4], [r.right - 4, r.top + 4],
                [r.left + 4, r.bottom - 4], [r.right - 4, r.bottom - 4]];
            const hits = points.map(([x, y]) => {
                const hit = document.elementFromPoint(x, y);
                return {inside: hit === el || el.contains(hit), id: hit?.id, tag: hit?.tagName};
            });
            return {left: r.left, right: r.right, width: r.width, viewport: innerWidth, hits};
        }""")
        assert visibility["width"] > 0 and visibility["left"] >= 0 and visibility["right"] <= visibility["viewport"], visibility
        assert all(hit["inside"] for hit in visibility["hits"]), visibility
        for action in ("edit", "remove"):
            button = page.locator(f"#note-{action}-{note_id}")
            expect(button).to_be_visible()
            assert button.evaluate("el => el.getBoundingClientRect().height >= 44")
    finally:
        context.close()


def expect_project_loading(admin: Page) -> None:
    expect(admin.get_by_text("Loading project…")).to_be_visible()
    expect(admin.locator("#notes-view")).to_be_hidden()


def exercise_revision_drafts(admin: Page, url: str) -> None:
    base = f"{url}/api/projects/{OTHER_PROJECT}"
    first_base = f"{url}/api/projects/{PROJECT}"
    first_note = admin.request.post(
        f"{first_base}/notes", data={"text": "First project note"}, headers={"X-Trace-Request": "1"}
    )
    assert first_note.ok
    project = admin.request.get(base).json()
    old = project["revision"]
    design = project["design"]
    design["notes"] = [*design.get("notes", []), "Revision for notes browser checks"]
    response = admin.request.post(
        f"{url}/api/snapshots", data={"design": design, "expected": old}, headers={"X-Trace-Request": "1"}
    )
    assert response.ok
    latest = response.json()["revision"]
    assert latest != old
    admin.get_by_role("combobox", name="Project").select_option(OTHER_PROJECT)
    admin.get_by_role("tab", name=re.compile(r"^Notes")).click()
    expect(admin.locator("#notes-empty")).to_contain_text("No notes yet")
    note = admin.request.post(f"{base}/notes", data={"text": "Other project note"}, headers={"X-Trace-Request": "1"})
    assert note.ok
    note_id = note.json()["id"]
    expect(admin.locator(f"#note-{note_id}")).to_be_visible(timeout=15000)
    admin.locator("#notes-add").click()
    admin.locator("#notes-new").fill("Revision draft")
    expect(admin.locator("#notes-composer")).not_to_contain_text("older revision")
    revision = admin.get_by_role("combobox", name="Revision")
    notes_gets: list[str] = []
    def count_notes_get(request):
        if request.method == "GET" and request.url == f"{base}/notes":
            notes_gets.append(request.url)

    admin.on("request", count_notes_get)
    with hold_one_get(admin, f"{base}/revisions/{old}") as held:
        revision.select_option(old)
        await_held(admin, held)
        expect(admin.locator("#notes-new")).to_be_visible()
        expect(admin.get_by_text("Loading project…")).to_have_count(0)
    expect(admin.locator("#notes-new")).to_have_value("Revision draft")
    expect(admin.locator("#notes-composer")).to_contain_text(f"This note is saved with the latest one, {latest[:12]}.")
    admin.get_by_role("tab", name="Schematic", exact=True).click()
    with hold_one_get(admin, base) as held:
        revision.select_option(latest)
        await_held(admin, held)
        admin.get_by_role("tab", name=re.compile(r"^Notes")).click()
        expect_project_loading(admin)
    expect(admin.locator("#notes-new")).to_be_visible()
    expect(admin.locator("#notes-new")).to_have_value("Revision draft")
    revision.select_option(old)
    admin.locator(f"#note-{note_id}").get_by_role("button", name=f"View revision {latest[:12]}").click()
    expect(revision).to_have_value(latest)
    expect(admin.locator("#notes-view")).to_be_visible()
    expect(admin.locator("#notes-new")).to_have_value("Revision draft")
    admin.remove_listener("request", count_notes_get)
    assert not notes_gets
    with hold_one_get(admin, first_base) as held:
        admin.get_by_role("combobox", name="Project").select_option(PROJECT)
        await_held(admin, held)
        expect_project_loading(admin)
    expect(admin.locator("#notes-panel")).to_be_visible()
    expect(admin.locator("#notes-new")).to_have_count(0)
    expect(admin.locator("#notes-panel")).to_contain_text("First project note")
    expect(admin.locator("#notes-panel")).not_to_contain_text("Other project note")
    admin.get_by_role("combobox", name="Project").select_option(OTHER_PROJECT)
    expect(admin.locator(f"#note-{note_id}")).to_contain_text("Other project note")
    expect(admin.locator("#notes-new")).to_have_count(0)
    assert admin.request.delete(f"{base}/notes/{note_id}?version=1", headers={"X-Trace-Request": "1"}).ok
    assert admin.request.delete(
        f'{first_base}/notes/{first_note.json()["id"]}?version=1', headers={"X-Trace-Request": "1"}
    ).ok
    admin.get_by_role("combobox", name="Project").select_option(PROJECT)
    expect(admin.locator("#notes-panel")).not_to_contain_text("Other project note")


def exercise_system_notes(admin: Page, member: Page, url: str) -> None:
    base = f"{url}/api/projects/{PROJECT}"
    viewport = admin.viewport_size
    revision = admin.request.get(base).json()["revision"]
    project_notes = admin.request.get(f"{base}/notes").json()
    consent_page = admin.context.new_page()
    try:
        token = consent_client(consent_page, url, "System notes agent")
    finally:
        consent_page.close()

    admin.get_by_role("button", name="Open menu").click()
    expect(admin.locator("#menu-account")).to_contain_text("Administration…")
    expect(admin.locator("#menu-project")).to_contain_text("Share project…")
    admin.locator("#app-menu").get_by_role("button", name="System notes…", exact=True).click()
    panel = admin.locator("#system-notes-page")
    expect(panel.locator(".page-title")).to_be_focused()
    expect(admin.locator("#system-notes-empty")).to_contain_text("No system notes yet")
    expect(admin.locator("#system-notes-empty [data-guide-topic]").first).to_be_visible()
    expect(admin.locator("#system-notes-setup-prompt")).to_have_count(1)
    check_fit(admin, "#main-view .page:visible")
    check_close_uncovered(admin, "#system-notes-page")
    admin.set_viewport_size(viewport)
    outline = admin.locator("#system-notes-outline")
    outline.click()
    field = admin.locator("#system-notes-text")
    expect(field).to_be_focused()
    assert field.evaluate("el => el.selectionStart === el.value.indexOf('\\n') + 1 && el.selectionEnd === el.selectionStart")
    field.press("Escape")
    expect(outline).to_be_focused()

    first = "## Parts on hand\n- Diodes: 1N4148, 1N5819"
    outline.click()
    field.fill(first)
    admin.get_by_role("button", name="Save", exact=True).click()
    edit = admin.locator("#system-notes-edit")
    expect(edit).to_be_focused()
    expect(admin.locator("#system-notes-body").get_by_role("heading", name="Parts on hand")).to_be_visible()
    expect(admin.locator("#system-notes-saved")).to_contain_text("Saved just now by you")
    second = first + "\n- Connectors: USB-C"
    edit.click()
    field.fill(second)
    field.press("ControlOrMeta+Enter")
    expect(edit).to_be_focused()

    draft = second + "\n- Boards: ENIG"
    edit.click()
    field.fill(draft)
    panel.get_by_role("button", name="Close", exact=True).click()
    menu(admin, "Account…")
    admin.locator("#account-panel").get_by_role("button", name="Close").click()
    menu(admin, "System notes…")
    # The panel moves the focus to its title a frame after it opens. Escape has to reach the text field.
    expect(panel.locator(".page-title")).to_be_focused()
    expect(field).to_have_value(draft)
    expect(admin.locator("#system-notes-status")).to_contain_text("unsaved")
    field.press("Escape")
    admin.get_by_role("button", name="Keep editing").click()
    expect(field).to_be_focused()
    field.press("Escape")
    admin.get_by_role("button", name="Discard changes").click()

    result = agent_note_result(url, token, tool="system_notes")
    assert not result.get("isError"), result
    current = json.loads(result["content"][0]["text"])
    agent_line = "- Resistors: 10k"
    result = agent_note_result(url, token, tool="system_notes_save", version=current["version"],
                               edits=[{"find": second, "replace": second + "\n" + agent_line}])
    assert not result.get("isError"), result
    expect(admin.locator("#system-notes-body")).to_contain_text("Resistors: 10k", timeout=15000)
    expect(admin.locator("#system-notes-saved")).to_contain_text("System notes agent")
    expect(admin.locator("#system-notes-version-list")).to_contain_text("System notes agent")
    assert admin.request.get(base).json()["revision"] == revision
    assert admin.request.get(f"{base}/notes").json() == project_notes

    edit.click()
    field.fill(draft)
    current = admin.request.get(f"{url}/api/system-notes").json()
    conflict_line = "- Capacitors: ceramic"
    result = agent_note_result(url, token, tool="system_notes_save", version=current["version"],
                               edits=[{"find": agent_line, "replace": agent_line + "\n" + conflict_line}])
    assert not result.get("isError"), result
    conflict = admin.locator("#system-notes-conflict")
    expect(conflict.get_by_role("alert")).to_have_text(
        "System notes agent saved a new version while you were editing.", timeout=15000,
    )
    expect(conflict.locator('[data-diff-section="Parts on hand"] [data-diff-line="added"]')).to_have_count(1)
    expect(conflict).to_contain_text("Capacitors: ceramic")
    expect(field).to_have_value(draft)
    admin.locator("#system-notes-show-theirs").focus()
    admin.keyboard.press("Tab")
    expect(admin.get_by_role("button", name="Replace with mine")).to_be_focused()
    admin.keyboard.press("Tab")
    expect(admin.get_by_role("button", name="Keep theirs")).to_be_focused()
    admin.keyboard.press("Tab")
    expect(admin.get_by_role("button", name="Copy my text")).to_be_focused()
    admin.keyboard.press("Tab")
    expect(field).to_be_focused()
    admin.get_by_role("button", name="Keep theirs").click()
    expect(admin.locator("#system-notes-discard")).to_be_visible()
    admin.get_by_role("button", name="Keep editing").click()
    admin.get_by_role("button", name="Replace with mine").click()
    expect(edit).to_be_focused()
    saved = admin.request.get(f"{url}/api/system-notes").json()
    assert saved["text"] == draft

    earlier = admin.locator("#system-notes-version-2")
    with hold_one_get(admin, f"{url}/api/system-notes/versions/2") as held:
        earlier.click()
        expect(admin.locator("#system-notes-viewing")).to_be_focused()
        await_held(admin, held)
        release_held(held)
    expect(admin.locator('#system-notes-version-list [aria-current="true"]')).to_contain_text("Viewing")
    expect(admin.locator("#system-notes-version-diff [data-diff-line]").first).to_be_visible()
    row = admin.locator('#system-notes-version-list [data-version="2"]')
    clock = row.locator("time").evaluate("""el => {
        const d = new Date(el.dateTime)
        return new Intl.DateTimeFormat(undefined, {hour: 'numeric', minute: '2-digit'}).format(d)
    }""")
    expect(row.locator("time")).to_contain_text(clock)
    expect(admin.locator("#system-notes-viewing")).to_contain_text(f"{clock} by you")
    panel.locator(".page-title").focus()
    admin.keyboard.press("Escape")
    expect(earlier).to_be_focused()
    expect(panel).to_be_visible()
    admin.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    menu(admin, "System notes…")
    earlier.click()
    admin.get_by_role("button", name="Use this version").click()
    expect(admin.locator("#system-notes-title")).to_be_focused()
    expect(admin.locator("#system-notes-viewing")).to_have_count(0)
    expect(admin.locator("#system-notes-body")).to_contain_text("USB-C")
    restored = admin.request.get(f"{url}/api/system-notes").json()
    assert restored["version"] == saved["version"] + 1 and restored["text"] == second
    stale = agent_note_result(url, token, tool="system_notes_save", version=current["version"], text=first)
    assert stale.get("isError") and "The system notes changed since you read them." in str(stale), stale
    assert admin.request.get(f"{url}/api/system-notes").json() == restored

    edit.click()
    field.fill(draft)
    person_text = second + "\n- Capacitors: film"
    response = admin.request.post(f"{url}/api/system-notes", headers={"X-Trace-Request": "1"},
                                  data={"text": person_text, "version": restored["version"]})
    assert response.ok
    expect(conflict.get_by_role("alert")).to_have_text(
        "A newer version was saved in another window while you were editing.", timeout=15000,
    )
    admin.get_by_role("button", name="Keep theirs").click()
    admin.get_by_role("button", name="Discard changes").click()

    menu(member, "System notes…")
    expect(member.locator("#system-notes-empty")).to_contain_text("No system notes yet")
    expect(member.locator("#system-notes-page")).not_to_contain_text("USB-C")
    assert member.request.get(f"{url}/api/system-notes").json()["text"] == ""
    member.locator("#system-notes-page").get_by_role("button", name="Close").click()
    panel.get_by_role("button", name="Close").click()


def exercise_system_notes_account_switch(admin: Page, member: Page, url: str) -> None:
    notes_url = f"{url}/api/system-notes"
    admin_notes = admin.request.get(notes_url).json()
    member_notes = member.request.get(notes_url).json()
    while member_notes["version"] < admin_notes["version"]:
        text = "## Parts on hand\n- Connectors: JST" if member_notes["version"] % 2 else "## Parts on hand\n- Diodes: Schottky"
        response = member.request.post(notes_url, headers={"X-Trace-Request": "1"},
                                       data={"text": text, "version": member_notes["version"]})
        assert response.ok
        member_notes = response.json()
    assert member_notes["version"] == admin_notes["version"]
    assert member_notes["text"] != admin_notes["text"]

    browser = admin.context.browser
    assert browser is not None
    context = browser.new_context()
    try:
        first = context.new_page()
        first.goto(url)
        sign_in(first, ADMIN)
        expect(first.locator("#project-home")).to_be_visible()
        menu(first, "System notes…")
        first.locator("#system-notes-edit").click()
        first.locator("#system-notes-text").fill(admin_notes["text"] + "\n- Boards: private draft")
        second = context.new_page()
        second.goto(url)
        expect(second.locator("#project-home")).to_be_visible()
        with (
            second.expect_response(lambda response: response.url == f"{url}/api/auth/me"),
            second.expect_response(lambda response: response.url == f"{url}/api/auth/logout"),
        ):
            menu(second, "Sign out")
        expect(second.get_by_role("heading", name="Sign in")).to_be_visible()
        sign_in(second, MEMBER)
        expect(second.locator("#project-home")).to_be_visible()
        with first.expect_response(
            lambda response: response.url == notes_url and response.status == 401, timeout=15000,
        ):
            first.bring_to_front()
        expect(first.locator("#project-home")).to_be_visible()
        expect(first.locator("#system-notes-text")).to_have_count(0)
        expect(first.locator("body")).not_to_contain_text("private draft")
        menu(first, "System notes…")
        expect(first.locator("#system-notes-body")).to_contain_text(member_notes["text"].split("\n")[-1][2:])
        assert second.request.get(notes_url).json() == member_notes
    finally:
        context.close()


def exercise_project_notes(admin: Page, member: Page, url: str) -> None:
    base = f"{url}/api/projects/{PROJECT}"
    admin.get_by_role("tab", name=re.compile(r"^Notes")).click()
    expect(admin.locator("#notes-empty")).to_contain_text("No notes yet")
    revision = admin.request.get(base).json()["revision"]
    admin.locator("#notes-add").click()
    admin.locator("#notes-new").fill("A **person** note")
    admin.get_by_role("button", name="Save note").click()
    person = admin.locator("[data-note-id]").first
    expect(person).to_contain_text("You")
    expect(person).to_contain_text(revision[:12])
    expect(person).to_be_focused()
    person_id = person.get_attribute("data-note-id")
    person = admin.locator(f"#note-{person_id}")
    expect(admin.locator("#tab-Notes")).to_contain_text("1", timeout=15000)
    assert admin.request.get(base).json()["revision"] == revision

    consent_page = admin.context.new_page()
    token = consent_client(consent_page, url, "Notes smoke agent")
    consent_page.close()
    admin.get_by_role("tab", name="Schematic", exact=True).click()
    focus = admin.get_by_role("tab", name="Schematic", exact=True)
    focus.focus()
    long_note = "\n".join(f"Agent line {number}" for number in range(20))
    note = agent_note(url, token, text=long_note)
    agent = admin.locator(f'#note-{note["id"]}')
    expect(admin.locator("#tab-Notes")).to_contain_text("2", timeout=15000)
    expect(agent).to_have_count(1)
    expect(agent).to_be_hidden()
    expect(focus).to_be_focused()
    admin.get_by_role("tab", name=re.compile(r"^Notes")).click()
    expect(agent).to_contain_text("Notes smoke agent")
    expect(agent).to_contain_text("Agent")
    expect(agent.get_by_role("button", name="Show more")).to_be_visible()
    forbidden = agent_note_result(url, token, text="forbidden", id=person_id, version=1)
    assert forbidden["isError"] and "Agents can't change notes that people wrote" in str(forbidden)

    member.get_by_role("tab", name=re.compile(r"^Notes")).click()
    expect(member.locator("#notes-read-only")).to_contain_text("Viewers cannot add or change notes.")
    expect(member.locator("[data-note-id]")).to_have_count(2)
    expect(member.locator("#notes-add")).to_have_count(0)
    expect(member.locator('[id^="note-edit-"], [id^="note-remove-"]')).to_have_count(0)

    agent.locator(f'#note-edit-{note["id"]}').click()
    admin.locator(f'#note-text-{note["id"]}').fill("My replacement")
    agent_note(url, token, text="Their replacement", id=note["id"], version=1)
    expect(admin.get_by_text("Their version:")).to_be_visible(timeout=15000)
    expect(admin.get_by_text("Their replacement")).to_be_visible()
    admin.get_by_role("button", name="Replace with mine").click()
    expect(agent).to_contain_text("My replacement")
    expect(agent).to_contain_text("Edited")
    expect(agent).to_contain_text("by you")
    updated = admin.request.get(f"{base}/notes").json()["notes"][0]
    updated = exercise_note_conflict_discard(admin, agent, url, updated, token)
    exercise_note_action_focus(admin, agent, updated["id"], base)
    exercise_hidden_save_focus(admin, base)

    original_viewport = admin.viewport_size
    admin.set_viewport_size({"width": 390, "height": 800})
    admin.locator(f'#note-edit-{note["id"]}').click()
    admin.locator(f'#note-text-{note["id"]}').fill(
        "\n".join(f"Line {number}" for number in range(16)) + "\n" + "x" * 400 + " https://example.com/" + "y" * 400
    )
    admin.get_by_role("button", name="Save", exact=True).click()
    expect(agent).to_be_focused()
    show_more = agent.get_by_role("button", name="Show more")
    expect(show_more).to_be_visible()
    expect(person.get_by_role("button", name="Show more")).to_have_count(0)
    show_more.click()
    expect(agent.get_by_role("button", name="Show less")).to_be_visible()
    assert admin.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    assert admin.locator("#notes-panel").evaluate("el => el.scrollWidth <= el.clientWidth")
    admin.set_viewport_size({"width": 1440, "height": 900})
    agent.get_by_role("button", name="Show less").click()
    expect(agent.get_by_role("button", name="Show more")).to_be_visible()
    expect(person.get_by_role("button", name="Show more")).to_have_count(0)
    exercise_notes_touch(admin, url, note["id"])
    admin.set_viewport_size(original_viewport)
    for note, next_focus in ((agent, person), (person, admin.locator("#notes-add"))):
        note.get_by_role("button", name=re.compile(r"^Remove note by")).click()
        expect(note.get_by_text("Remove this note for everyone, including agents?")).to_be_visible()
        expect(note.locator(".record-actions")).to_contain_text("Remove this note for everyone, including agents?")
        expect(note.get_by_role("button", name=re.compile(r"^Edit note by"))).to_have_count(0)
        note.get_by_role("button", name="Remove note", exact=True).click()
        expect(next_focus).to_be_focused()
    expect(admin.locator("#notes-empty")).to_contain_text("No notes yet")
    expect(admin.locator("#notes-add")).to_be_focused()
    menu(admin, "Administration…")
    admin.locator("#admin-views").get_by_role("button", name="Activity").click()
    expect(admin.locator("#admin-audit-table")).to_contain_text("Removed project note")
    admin.locator("#admin-panel").get_by_role("button", name="Close").click()


def exercise_release_decisions(admin: Page, store: Store) -> None:
    """A firmware override retains the failure and its attributed withdrawal."""
    admin.get_by_role("combobox", name="Project").select_option(OTHER_PROJECT)
    expect(admin.get_by_role("combobox", name="Project")).to_have_value(OTHER_PROJECT)
    admin.get_by_role("tab", name="Files", exact=True).click()
    expect(admin.locator("#files-package-card")).to_have_attribute("data-package-card-state", "ready")
    expect(admin.locator("#files-build-package")).to_be_enabled()

    project = store.inspect(OTHER_PROJECT)
    revision, design = project["revision"], project["design"]
    ledger = ledger_for(store, OTHER_PROJECT)
    ledger.assign(revision, "U1", "esp32-mini-1-n4", "a" * 64)
    ledger.save_scenario(revision, "U1", {"id": "functional", "end_ns": 100, "checks": [{"kind": "level"}]})
    run = ledger.enqueue(revision, digest(design), "U1", "functional", "qualification", "local",
                         circuit_sha256=circuit_digest(design))
    ledger.claim("local")
    ledger.finish(run["id"], "fail", [{"status": "fail"}], "test engine")
    admin.reload()
    expect(admin.locator("#files-package-card")).to_have_attribute("data-package-card-state", "locked")
    admin.locator("#files-open-checks").click()
    admin.locator("#checks-stage-package").click()
    item = admin.locator('[data-release-item^="firmware:"]')
    expect(item).to_contain_text("Original result: Failed firmware qualification")
    item.get_by_role("button", name="Override…").click()
    expect(item.get_by_role("button", name="Save decision")).to_be_disabled()
    item.get_by_label("Reason").fill("Investigated smoke failure")
    item.get_by_role("button", name="Save decision").click()
    expect(item).to_contain_text("Investigated smoke failure")
    expect(item).to_contain_text("Smoke Admin")
    expect(item).to_contain_text("Original result: Failed firmware qualification")
    expect(admin.locator("#package-run")).to_be_visible()
    item.get_by_role("button", name="Withdraw decision").click()
    item.get_by_role("button", name="Confirm withdrawal").click()
    expect(item).to_contain_text("Decision: Not recorded")
    history = admin.locator("#release-decision-history")
    history.locator("summary").click()
    expect(history).to_contain_text("Withdrawn by Smoke Admin")
    expect(history).to_contain_text("Investigated smoke failure")
    admin.get_by_role("combobox", name="Project").select_option(PROJECT)
    expect(admin.get_by_role("combobox", name="Project")).to_have_value(PROJECT)
    admin.get_by_role("tab", name="Schematic", exact=True).click()


def exercise(admin: Page, member: Page, url: str, messages: queue.Queue[bytes] | None, store: Store) -> None:
    authorize_client(admin, url)
    admin.goto(url)
    expect_project_home(admin)
    exercise_password_and_escape(admin, url)
    exercise_admin_views(admin)
    exercise_invitation_filter(admin)
    admin.locator("#admin-invite-form").get_by_label("Email").fill(MEMBER)
    admin.get_by_role("button", name="Create invitation").click()
    secret = admin.locator("#admin-panel .secret-value")
    expect(secret).to_be_visible()
    invitation = secret.inner_text()
    assert invitation.startswith(f"{url}/#/invite/")
    admin.locator("#admin-panel .account-secret").get_by_role("button", name="Dismiss").click()

    member.goto(url)
    member.evaluate("(link) => { window.location.hash = new URL(link).hash }", invitation)
    expect(member.get_by_role("heading", name="Accept invitation")).to_be_visible()
    member.get_by_label("Display name").fill("Smoke Viewer")
    member.get_by_label("New password").fill(PASSWORD)
    member.get_by_role("button", name="Accept invitation").click()
    expect(member.get_by_role("heading", name="Sign in")).to_be_visible()
    sign_in(member, MEMBER)
    expect(member.locator("#app-bar")).to_be_visible()
    assert member.request.get(f"{url}/api/projects").json() == []
    expect(member.get_by_role("heading", name="Welcome to Trace")).to_be_visible()
    expect(member.locator("#onboarding-first-board")).to_be_visible()
    check_agent_setup(member, "first-login")

    admin.reload()
    menu(admin, "Administration…")
    admin.get_by_role("button", name=f"Create reset link for {MEMBER}").click()
    reset = admin.locator('[data-secret-for="reset"]')
    expect(reset.locator(".secret-value")).to_be_visible()
    reset.get_by_role("button", name="Copy reset link").focus()
    admin.keyboard.press("Escape")
    expect(reset).to_be_visible()
    expect(admin.locator("#admin-panel")).to_be_visible()
    reset.get_by_role("button", name="Dismiss").click()
    expect(admin.get_by_role("button", name=f"Create reset link for {MEMBER}")).to_be_focused()
    admin.locator("#admin-panel").get_by_role("button", name="Close").click()
    admin.locator("#project-home").get_by_role("link", name=PROJECT, exact=True).click()
    expect(admin.get_by_role("combobox", name="Project")).to_have_value(PROJECT)
    exercise_release_decisions(admin, store)
    exercise_harness_menu(admin)
    exercise_general_access(admin, member)
    picker = admin.locator("#share-member-picker")
    picker.fill("Smoke")
    options = admin.locator("#share-member-options")
    expect(options.locator("[data-member-option]").filter(has_text="Smoke Viewer")).to_be_visible()
    expect(admin.get_by_role("combobox", name="Name or email", exact=True)).to_have_attribute("id", "share-member-picker")
    admin.keyboard.press("Escape")
    expect(options).to_have_count(0)
    expect(picker).to_be_focused()
    expect(admin.locator("#share-panel")).to_be_visible()
    picker.fill("Smoke Viewer")
    options.locator("[data-member-option]").filter(has_text="Smoke Viewer").click()
    expect(admin.locator("#share-picked")).to_have_text(MEMBER)
    expect(admin.get_by_role("combobox", name="Name or email", exact=True)).to_have_attribute("id", "share-member-picker")
    admin.locator("#share-form").get_by_label("Role").select_option("viewer")
    admin.get_by_role("button", name="Save access").click()
    row = admin.locator("#share-members .record").filter(has_text=MEMBER)
    expect(row).to_contain_text("Viewer")
    if messages is not None:
        check_share_email(admin, messages, url, PROJECT)
    exercise_transfer_and_leave(admin, member, messages, url)
    if messages is not None:
        assert messages.empty()
    member.reload()
    member.locator("#project-home").get_by_role("link", name=PROJECT, exact=True).click()
    expect(member.get_by_role("combobox", name="Project")).to_have_value(PROJECT)
    expect(member.locator("#update-renders")).to_be_disabled()
    response = member.request.get(f"{url}/api/projects/{PROJECT}")
    assert response.status == 200
    admin.locator("#share-panel").get_by_role("button", name="Close").click()
    exercise_system_notes(admin, member, url)
    exercise_system_notes_account_switch(admin, member, url)
    exercise_project_notes(admin, member, url)
    exercise_revision_drafts(admin, url)
    admin.locator("#share-trigger").click()
    exercise_archive(admin, member, url)
    exercise_long_project(admin, url)
    exercise_archive_races(admin, url)
    row = admin.locator("#share-members .record").filter(has_text=MEMBER)

    member.goto(f"{url}/#/projects/{PROJECT}")
    expect(member.get_by_role("combobox", name="Project")).to_have_value(PROJECT)
    # Hold the open project's request, so that the project list reports the lost access first.
    project_url = f"{url}/api/projects/{PROJECT}"
    held: list[Route] = []
    member.route(project_url, held.append)
    deadline = time.monotonic() + 15
    while not held and time.monotonic() < deadline:
        member.wait_for_timeout(50)
    assert held
    row.get_by_role("button", name=f"Remove {MEMBER}", exact=True).click()
    row.get_by_role("button", name=f"Confirm remove {MEMBER}").click()
    expect(row).to_have_count(0)
    expect(admin.locator("#share-members-title")).to_be_focused()
    menu(admin, "Account…")
    menu(admin, "All projects")
    expect(admin.locator(f'[data-project-card="{PROJECT}"] a')).to_be_focused()
    assert member.request.get(f"{url}/api/projects/{PROJECT}").status == 404
    expect(member.locator("#onboarding-panel")).to_be_visible(timeout=15000)

    menu(member, "Account…")
    panels = member.locator("#account-panel section[id]").evaluate_all(
        "els => els.map(el => el.id).filter(id => "
        "['account-grants', 'account-sessions', 'account-signin-methods', 'account-password', 'account-archived'].includes(id))"
    )
    assert panels == ["account-grants", "account-sessions", "account-password", "account-archived"]
    member.get_by_role("button", name="Change password").click()
    current_password = member.get_by_label("Current password")
    current_password.fill("smoke password draft")
    with member.expect_response(project_url) as lost_project:
        for route in held:
            route.continue_()
        member.unroute(project_url)
    assert lost_project.value.status == 404
    # Catch a delayed account-page close after the project request fails.
    member.wait_for_timeout(500)
    expect(member.locator("#account-panel")).to_be_visible()
    expect(current_password).to_have_value("smoke password draft")
    member.locator("#account-password-form").get_by_role("button", name="Cancel").click()
    member.locator("#account-panel").get_by_role("button", name="Close").click()
    expect(member.locator("#main-view")).to_contain_text("That project doesn't exist or you no longer have access.")
    menu(member, "Sign out")
    expect(member.get_by_role("heading", name="Sign in")).to_be_visible()
    email = member.get_by_label("Email", exact=True)
    expect(email).to_have_value("")
    forgot = member.get_by_role("button", name="Forgot password?")
    if messages is None:
        expect(forgot).to_have_count(0)
        return
    exercise_reset_expiration(member, url)
    exercise_signed_in_reset_request(admin, url)
    email.fill(MEMBER)
    original_viewport = member.viewport_size
    assert original_viewport is not None
    try:
        member.set_viewport_size({"width": 360, "height": original_viewport["height"]})
        forgot.click()
        expect(member.locator("#account-title")).to_be_focused()
        expect(email).to_have_value(MEMBER)
        assert member.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
        member.get_by_role("button", name="Back to sign in").click()
        expect(member.locator("#account-title")).to_be_focused()
        expect(email).to_have_value(MEMBER)
        forgot.click()
        expect(member.locator("#account-title")).to_be_focused()
        expect(email).to_have_value(MEMBER)
        recovery_url = f"{url}/api/auth/forgot-password"
        member.route(recovery_url, lambda route: route.fulfill(
            status=503, content_type="application/json", body='{"detail":"Recovery unavailable"}',
        ))
        try:
            email.press("Enter")
            expect(member.get_by_role("alert")).to_contain_text("Recovery unavailable")
            expect(email).to_have_value(MEMBER)
        finally:
            member.unroute(recovery_url)
        email.press("Enter")
        status = member.locator("#account-recovery-sent")
        expect(status).to_be_visible()
        expect(status).to_have_attribute("role", "status")
        expect(status).to_contain_text(MEMBER)
        expect(member.locator("#account-title")).to_be_focused()
        assert member.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    finally:
        member.set_viewport_size(original_viewport)
    message = BytesParser(policy=policy.default).parsebytes(messages.get(timeout=10))
    body = message.get_body(preferencelist=("plain",))
    assert body is not None
    links = re.findall(re.escape(url) + r"/#/reset/[^\s<>]+", body.get_content())
    assert len(links) == 1
    html = message.get_body(preferencelist=("html",))
    assert html is not None
    redeem_email(member, url, html.get_content(), links[0])
    assert messages.empty()


def main() -> None:
    dsn = os.environ.get("TRACE_TEST_DATABASE_URL")
    if not dsn:
        raise SystemExit("Set TRACE_TEST_DATABASE_URL to a disposable PostgreSQL database")
    if not (ROOT / "apps/web/dist/index.html").is_file():
        raise SystemExit("Build the web app before running this smoke test")
    schema = f"trace_test_{uuid4().hex}"
    with psycopg.connect(dsn, autocommit=True) as connection:
        identifier = sql.Identifier(schema)
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(identifier))
        try:
            isolated = make_conninfo(dsn, options=f"-csearch_path={schema}")
            migrate(isolated)
            bootstrap(isolated, ADMIN, PASSWORD, "Smoke Admin")
            with psycopg.connect(isolated) as seed:
                for index in range(125):
                    seed.execute(
                        """INSERT INTO audit_events (id, action, source, outcome, created_at)
                           VALUES (%s, 'job.submit', 'web', 'success', 1)""",
                        (f"browser-seed-{index:03}",),
                    )
            with tempfile.TemporaryDirectory(prefix="trace-accounts-smoke-") as home, ExitStack() as stack:
                smtp_env, messages = ({}, None)
                if os.environ.get("TRACE_TEST_SMTP") == "1":
                    smtp_env, messages = stack.enter_context(smtp_relay(home))
                store = Store(Path(home))
                store.save(example(PROJECT), None)
                adopt(isolated, store, PROJECT, ADMIN)
                other = example(PROJECT)
                other["name"] = OTHER_PROJECT
                other["width"] = 30
                other["project_footprints"] = {"part": {
                    "source": "Synthetic 2-pin fixture, drawing 1",
                    "courtyard": {"x": -1.5, "y": -1.5, "width": 5.5, "height": 3.0},
                    "outline": {"x": -0.5, "y": -0.8, "width": 3.5, "height": 1.6},
                    "pads": [{"number": number, "x": x, "y": 0, "width": 1.0, "height": 1.0, "shape": "rect"}
                             for number, x in (("1", 0), ("2", 2.5))],
                }}
                for index, component in enumerate(other["components"]):
                    component["footprint"] = "Project:part"
                    component["x"] = 4 + index * 8
                    component["y"] = 7.5
                other["evidence"] = [
                    *(row for row in other.get("evidence", []) if row.get("id") != "built-board"),
                    {"id": "footprint-part", "category": "decision", "text": "Matched pad centres",
                     "status": "resolved", "source": "Synthetic drawing 1"},
                    {"id": "built-board", "category": "measurement", "text": "Measure assembled output",
                     "status": "open", "disposition": {"needs": "built-board", "responsible": "Test operator",
                                                         "action": "Measure output", "limit": "2.4 to 2.6 V"}},
                ]
                store.save(other, None)
                adopt(isolated, store, OTHER_PROJECT, ADMIN)
                long_project = example(PROJECT)
                long_project["name"] = LONG_PROJECT
                store.save(long_project, None)
                adopt(isolated, store, LONG_PROJECT, ADMIN)
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    port = sock.getsockname()[1]
                url = f"http://127.0.0.1:{port}"
                env = {**os.environ, "TRACE_HOME": home, "TRACE_IDENTITY_DB": isolated, "TRACE_PUBLIC_URL": url}
                env.pop("TRACE_TOKEN", None)
                env.pop("TRACE_TOKEN_FILE", None)
                env.pop("TRACE_IDENTITY_DB_FILE", None)
                env.pop("TRACE_GITHUB_CLIENT_ID", None)
                env.pop("TRACE_GITHUB_CLIENT_SECRET_FILE", None)
                for name in tuple(env):
                    if name.startswith("TRACE_SMTP_"):
                        env.pop(name)
                env.update(smtp_env)
                with subprocess.Popen(
                    [sys.executable, "-c", SERVE, "serve", "--host", "127.0.0.1", "--port", str(port)],
                    cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                ) as server:
                    try:
                        for _ in range(100):
                            if server.poll() is not None:
                                raise RuntimeError("Accounts server exited before becoming ready")
                            try:
                                with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                                    break
                            except OSError:
                                time.sleep(0.1)
                        else:
                            raise RuntimeError("Accounts server did not become ready")
                        with sync_playwright() as playwright:
                            browser = playwright.chromium.launch(
                                executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
                            )
                            try:
                                admin = browser.new_context()
                                member = browser.new_context()
                                try:
                                    exercise(admin.new_page(), member.new_page(), url, messages, store)
                                finally:
                                    admin.close()
                                    member.close()
                            finally:
                                browser.close()
                            run_github_browser(home, env, playwright)
                        print("PASS accounts browser smoke")
                    finally:
                        server.terminate()
                        server.wait(timeout=10)
        finally:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(identifier))


if __name__ == "__main__":
    main()
