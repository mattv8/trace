from contextlib import contextmanager

import pytest
from starlette.requests import Request

from tracecad.identity import snapshot_tickets

USER, REVISION = "a" * 32, "b" * 32
PATH = f"/api/projects/demo/revisions/{REVISION}/snapshot"


def request(ticket, path=PATH, method="GET"):
    return Request({"type": "http", "method": method, "path": path, "query_string": b"", "scheme": "https",
                    "server": ("trace.example", 443), "headers": [(b"x-trace-ticket", ticket.encode("latin-1"))]})


@pytest.fixture
def accounts(monkeypatch):
    active = {USER: {"site_role": "member"}}

    class Connection:
        def execute(self, _query, parameters):
            self.row = active.get(parameters[0])
            return self

        def fetchone(self):
            return self.row

    @contextmanager
    def connect(_dsn):
        yield Connection()

    monkeypatch.setattr(snapshot_tickets, "connect", connect)
    return active


def test_a_ticket_opens_its_own_download_as_the_account_it_was_issued_to(accounts):
    principal = snapshot_tickets.authenticate("dsn", request(snapshot_tickets.issue(USER, "demo", REVISION)))
    assert (principal.user_id, principal.site_role, principal.source, principal.session_id) == (USER, "member", "mcp", None)


@pytest.mark.parametrize("path, method", [
    (PATH.replace("demo", "other"), "GET"), (PATH.replace("b" * 32, "c" * 32), "GET"), (PATH, "POST"), (PATH + "/", "GET"),
    ("/api/projects/demo", "GET"), ("/mcp", "GET"),
])
def test_a_ticket_opens_nothing_else(accounts, path, method):
    ticket = snapshot_tickets.issue(USER, "demo", REVISION)
    assert snapshot_tickets.authenticate("dsn", request(ticket, path, method)) is None


def test_changed_expired_and_restarted_tickets_are_refused(accounts, monkeypatch):
    ticket = snapshot_tickets.issue(USER, "demo", REVISION)
    user, expires, signature = ticket.split(".")
    later = f"{user}.{int(expires) + 1}.{signature}"
    for changed in ("", "x", later, f"{'d' * 32}.{expires}.{signature}", ticket[:-1] + "é", f"{user}.²²²².{signature}"):
        assert snapshot_tickets.authenticate("dsn", request(changed)) is None
    with monkeypatch.context() as patch:
        patch.setattr(snapshot_tickets, "now", lambda: int(expires))
        assert snapshot_tickets.authenticate("dsn", request(ticket)) is None
    with monkeypatch.context() as patch:
        patch.setattr(snapshot_tickets, "_KEY", b"another start")
        assert snapshot_tickets.authenticate("dsn", request(ticket)) is None
    assert snapshot_tickets.authenticate("dsn", request(ticket))


def test_a_suspended_account_loses_its_tickets(accounts):
    ticket = snapshot_tickets.issue(USER, "demo", REVISION)
    accounts.clear()
    assert snapshot_tickets.authenticate("dsn", request(ticket)) is None
