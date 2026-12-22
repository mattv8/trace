"""Opt-in accounts smoke test against a disposable PostgreSQL schema.

Run: uv run --with playwright==1.66.0 python tests/browser_accounts.py
Requires TRACE_TEST_DATABASE_URL and a built apps/web/dist.
"""

import base64
import hashlib
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

import psycopg
from playwright.sync_api import Page, expect, sync_playwright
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
PROJECT = "led-circuit"


def menu(page: Page, item: str) -> None:
    page.get_by_role("button", name="Open menu").click()
    page.locator("#app-menu").get_by_role("button", name=item, exact=True).click()


def sign_in(page: Page, email: str) -> None:
    page.get_by_label("Email", exact=True).fill(email)
    page.get_by_label("Password", exact=True).fill(PASSWORD)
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
    expect(page.get_by_role("heading", name="Allow Trace smoke to use Trace?")).to_be_visible()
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
    menu(page, "Account…")
    grant = page.locator("#account-grants").get_by_text("Trace smoke", exact=True)
    expect(grant).to_be_visible()
    page.locator("#account-grants").get_by_role("button", name="Revoke").click()
    page.locator("#account-grants").get_by_role("button", name="Confirm revoke").click()
    expect(grant).to_have_count(0)


def exercise(admin: Page, member: Page, url: str) -> None:
    authorize_client(admin, url)
    admin.goto(url)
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

    admin.locator("#admin-panel").get_by_role("button", name="Close").click()
    menu(admin, "Share project…")
    admin.locator("#share-form").get_by_label("Email").fill(MEMBER)
    admin.locator("#share-form").get_by_label("Role").select_option("viewer")
    admin.get_by_role("button", name="Save access").click()
    row = admin.locator("#share-members tr").filter(has_text=MEMBER)
    expect(row).to_contain_text("Viewer")
    member.reload()
    expect(member.get_by_role("combobox", name="Project")).to_have_value(PROJECT)
    expect(member.locator("#update-renders")).to_be_disabled()
    response = member.request.get(f"{url}/api/projects/{PROJECT}")
    assert response.status == 200

    row.get_by_role("button", name="Remove", exact=True).click()
    row.get_by_role("button", name="Confirm remove").click()
    expect(row).to_have_count(0)
    assert member.request.get(f"{url}/api/projects/{PROJECT}").status == 404
    expect(member.locator("#onboarding-panel")).to_be_visible(timeout=15000)

    menu(member, "Account…")
    member.get_by_label("Token name").fill("smoke token")
    member.get_by_role("button", name="Create token").click()
    expect(member.locator("#account-tokens .account-secret")).to_be_visible()
    expect(member.locator("#account-tokens [data-token-id]").filter(has_text="smoke token")).to_be_visible()
    member.locator("#account-tokens .account-secret").get_by_role("button", name="Dismiss").click()
    menu(member, "Sign out")
    expect(member.get_by_role("heading", name="Sign in")).to_be_visible()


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
            with tempfile.TemporaryDirectory(prefix="trace-accounts-smoke-") as home:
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
                                    exercise(admin.new_page(), member.new_page(), url)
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
