"""Opt-in accounts smoke test against a disposable PostgreSQL schema.

Run: uv run --with playwright==1.66.0 python tests/browser_accounts.py
Requires TRACE_TEST_DATABASE_URL and a built apps/web/dist.
For SMTP recovery, set TRACE_TEST_SMTP=1 and add --with aiosmtpd==1.4.6.
"""

import base64
import hashlib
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
from uuid import uuid4

import psycopg
from playwright.sync_api import Page, Route, expect, sync_playwright
from psycopg import sql
from psycopg.conninfo import make_conninfo

from tracecad.cli import example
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


@contextmanager
def smtp_relay(home: str) -> Iterator[tuple[dict[str, str], queue.Queue[bytes]]]:
    from aiosmtpd.controller import Controller

    messages: queue.Queue[bytes] = queue.Queue()

    class Handler:
        async def handle_DATA(self, server, session, envelope):
            assert envelope.rcpt_tos == [MEMBER]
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


def authorize_client(page: Page, url: str) -> None:
    redirect = f"{url}/"
    client = page.request.post(f"{url}/register", data={
        "client_name": "Trace smoke", "redirect_uris": [redirect],
    }).json()
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    parameters = {
        "response_type": "code", "client_id": client["client_id"], "redirect_uri": redirect,
        "code_challenge": challenge, "code_challenge_method": "S256", "state": "browser",
        "resource": f"{url}/mcp",
    }
    page.goto(f"{url}/authorize?{urlencode(parameters)}")
    sign_in(page, ADMIN)
    expect(page.get_by_role("heading", name="Allow Trace smoke to use your Trace account?")).to_be_visible()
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
    page.goto(url)
    expect(page.locator("#project-home")).to_be_visible()
    menu(page, "Account…")
    grant = page.locator("#account-grants").get_by_text("Trace smoke", exact=True)
    expect(grant).to_be_visible()
    page.locator("#account-grants").get_by_role("button", name="Revoke").click()
    page.locator("#account-grants").get_by_role("button", name="Confirm revoke").click()
    expect(grant).to_have_count(0)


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


def check_agent_setup(page: Page, label: str) -> None:
    for client in ("opencode", "chatgpt"):
        page.locator(f'#onboarding-clients [data-client="{client}"]').click()
        expect(page.locator("#onboarding-guide")).to_have_attribute("data-agent", client)
        expect(page.locator("#onboarding-sign-in-steps")).to_be_visible()
        expect(page.locator("#onboarding-config-snippet")).not_to_be_visible()
        expect(page.locator("[data-transport]")).to_have_count(0)
    page.locator('#onboarding-clients [data-client="opencode"]').click()
    token_config = page.locator("#onboarding-token-config")
    expect(token_config).not_to_have_attribute("open", "")
    token_config.locator("summary").first.click()
    expect(page.locator("#onboarding-config-snippet")).to_contain_text("TRACE_MCP_TOKEN")
    token_config.locator("summary").first.click()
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


def exercise(admin: Page, member: Page, url: str, messages: queue.Queue[bytes] | None) -> None:
    authorize_client(admin, url)
    admin.goto(url)
    expect(admin.locator("#project-home")).to_be_visible()
    menu(admin, "Administration…")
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

    admin.locator("#admin-panel").get_by_role("button", name="Close").click()
    admin.locator("#project-home").get_by_role("link", name=PROJECT, exact=True).click()
    expect(admin.get_by_role("combobox", name="Project")).to_have_value(PROJECT)
    exercise_harness_menu(admin)
    menu(admin, "Share project…")
    admin.locator("#share-form").get_by_label("Email").fill(MEMBER)
    admin.locator("#share-form").get_by_label("Role").select_option("viewer")
    admin.get_by_role("button", name="Save access").click()
    row = admin.locator("#share-members tr").filter(has_text=MEMBER)
    expect(row).to_contain_text("Viewer")
    member.reload()
    member.locator("#project-home").get_by_role("link", name=PROJECT, exact=True).click()
    expect(member.get_by_role("combobox", name="Project")).to_have_value(PROJECT)
    expect(member.locator("#update-renders")).to_be_disabled()
    response = member.request.get(f"{url}/api/projects/{PROJECT}")
    assert response.status == 200

    # Hold the open project's request, so that the project list reports the lost access first.
    project_url = f"{url}/api/projects/{PROJECT}"
    held: list[Route] = []
    member.route(project_url, held.append)
    row.get_by_role("button", name="Remove", exact=True).click()
    row.get_by_role("button", name="Confirm remove").click()
    expect(row).to_have_count(0)
    menu(admin, "Account…")
    menu(admin, "All projects")
    expect(admin.locator(f'[data-project-card="{PROJECT}"] a')).to_be_focused()
    assert member.request.get(f"{url}/api/projects/{PROJECT}").status == 404
    expect(member.locator("#onboarding-panel")).to_be_visible(timeout=15000)

    menu(member, "Account…")
    token_name = member.get_by_label("Token name")
    token_name.fill("smoke token")
    with member.expect_response(project_url) as lost_project:
        for route in held:
            route.continue_()
        member.unroute(project_url)
    assert lost_project.value.status == 404
    member.wait_for_timeout(500)
    expect(member.locator("#account-panel")).to_be_visible()
    expect(token_name).to_have_value("smoke token")
    member.get_by_role("button", name="Create token").click()
    expect(member.locator("#account-tokens .account-secret")).to_be_visible()
    expect(member.locator("#account-tokens [data-token-id]").filter(has_text="smoke token")).to_be_visible()
    member.locator("#account-tokens .account-secret").get_by_role("button", name="Dismiss").click()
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
            with tempfile.TemporaryDirectory(prefix="trace-accounts-smoke-") as home, ExitStack() as stack:
                smtp_env, messages = ({}, None)
                if os.environ.get("TRACE_TEST_SMTP") == "1":
                    smtp_env, messages = stack.enter_context(smtp_relay(home))
                store = Store(Path(home))
                store.save(example(PROJECT), None)
                adopt(isolated, store, PROJECT, ADMIN)
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    port = sock.getsockname()[1]
                url = f"http://127.0.0.1:{port}"
                env = {**os.environ, "TRACE_HOME": home, "TRACE_IDENTITY_DB": isolated, "TRACE_PUBLIC_URL": url}
                env.pop("TRACE_TOKEN", None)
                env.pop("TRACE_TOKEN_FILE", None)
                env.pop("TRACE_IDENTITY_DB_FILE", None)
                for name in tuple(env):
                    if name.startswith("TRACE_SMTP_"):
                        env.pop(name)
                env.update(smtp_env)
                with subprocess.Popen(
                    [sys.executable, "-c", "from tracecad.cli import main; main()", "serve", "--host", "127.0.0.1", "--port", str(port)],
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
                                    exercise(admin.new_page(), member.new_page(), url, messages)
                                finally:
                                    admin.close()
                                    member.close()
                            finally:
                                browser.close()
                        print("PASS accounts browser smoke")
                    finally:
                        server.terminate()
                        server.wait(timeout=10)
        finally:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(identifier))


if __name__ == "__main__":
    main()
