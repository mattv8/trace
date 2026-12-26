"""Who may do what with firmware runs, and whose storage they fill."""

import json
import threading

import psycopg
import pytest
from fastapi.testclient import TestClient
from firmware_lab_fakes import (
    NAME,
    SECOND,
    Project,
    design_with_firmware,
    pin_events,
    use_worker,
)
from lab_run_fakes import until

from tracecad.api import create_app
from tracecad.firmware import owners
from tracecad.identity import accounting
from tracecad.identity import projects as project_identity
from tracecad.identity.auth import bootstrap
from tracecad.store import Store

PASSPHRASE = "synthetic test passphrase"
MEMBERS = ("editor", "viewer")


class Team:
    """An owner with two projects, an editor and a viewer of the first one, and a stranger."""

    def __init__(self, db: str, root):
        self.db, self.store = db, Store(root)
        self.app = create_app(self.store, None, identity_db=db)
        self.people = {role: TestClient(self.app, base_url="http://localhost", headers={"X-Trace-Request": "1"})
                       for role in ("owner", *MEMBERS, "stranger")}
        bootstrap(db, "owner@example.org", PASSPHRASE, "Owner")
        self._sign_in("owner")
        for role in (*MEMBERS, "stranger"):
            invite = self["owner"].post("/api/admin/invitations", json={"email": f"{role}@example.org"}).json()
            assert self[role].post("/api/auth/accept", json={"token": invite["token"], "password": PASSPHRASE,
                                                             "display_name": role.title()}).is_success
            self._sign_in(role)
        revision = self._save({**design_with_firmware()})
        self._save({**design_with_firmware(), "name": "hidden-board"})
        for role in MEMBERS:
            assert self["owner"].post(f"/api/projects/{NAME}/members", json={"email": f"{role}@example.org", "role": role}).is_success
        self.project = Project(self.store, self["owner"], revision, "hosted")

    def __getitem__(self, role: str) -> TestClient:
        return self.people[role]

    def _sign_in(self, role: str) -> None:
        assert self[role].post("/api/auth/login", json={"email": f"{role}@example.org", "password": PASSPHRASE}).is_success

    def _save(self, design: dict) -> str:
        return self["owner"].post("/api/snapshots", json={"design": design, "expected": None}).json()["revision"]

    def id_of(self, role: str) -> str:
        with psycopg.connect(self.db) as conn:
            return conn.execute("SELECT id FROM users WHERE email = %s", (f"{role}@example.org",)).fetchone()[0]

    def list_of(self, role: str) -> list[str] | None:
        path = owners._folder(self.store.root) / f"{self.id_of(role)}.json"
        return json.loads(path.read_text()) if path.exists() else None

    def hand_over(self, role: str = "editor"):
        return self["owner"].post(f"/api/projects/{NAME}/transfer", json={"user_id": self.id_of(role)})


@pytest.fixture
def team(identity_db, tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    use_worker(monkeypatch)
    return Team(identity_db, tmp_path)


def test_who_may_see_start_stop_and_limit_firmware_runs(team):
    project = team.project
    project.prepare()
    run = project.post("start", end_ns=1200 * SECOND)["id"]
    project.work(run, events=pin_events(5), serial=b"ready\n")
    for role in MEMBERS:
        for seen in (project.seen(run, team[role]), project.listed(team[role])[0]):
            assert (seen["mine"], seen["by"], seen["state"]) == (False, "Owner", "running")
        base = f"{project.firmware}/runs/{run}"
        for path in ("", "/trace", "/trace?from_ns=5", "/marks"):
            assert team[role].get(base + path).status_code == 200
            assert team["stranger"].get(base + path).status_code == 404
        for path in ("/serial", "/serial?after=0"):
            assert team[role].get(base + path).status_code == (200 if role == "editor" else 403)
            assert team["stranger"].get(base + path).status_code == 404
    writes = (lambda client: project.ask("start", client), lambda client: project.ask("run", client, scenario_id="long-soak", kind="experiment"),
              lambda client: client.post(f"{project.firmware}/stop", json={"run_id": run}),
              lambda client: client.post(f"{project.lab}/runs/fw-{run}/stop"),
              lambda client: client.post(f"{project.lab}/limit", json={"max_seconds": 900, "run": f"fw-{run}"}))
    for role, status in (("viewer", 403), ("stranger", 404)):
        assert [write(team[role]).status_code for write in writes] == [status] * len(writes)
    for path in ("runs", f"runs/fw-{run}"):
        assert team["stranger"].get(f"{project.lab}/{path}").status_code == 404
    assert project.seen(run)["state"] == "running" and project.seen(run)["max_seconds"] == 600.0
    assert team["editor"].post(f"{project.lab}/limit", json={"max_seconds": 900, "run": f"fw-{run}"}).json() == {"max_seconds": 900.0}

    def worker():
        until(lambda: project.ledger.exchange(run)["stop_by"])
        project.end(run, "STOPPED")

    thread = threading.Thread(target=worker)
    thread.start()
    stopped = team["editor"].post(f"{project.lab}/runs/fw-{run}/stop").json()["run"]
    thread.join()
    assert (stopped["state"], stopped["stopped_by"], stopped["by"]) == ("stopped", None, "Owner"), "the editor stopped it themselves"
    assert project.seen(run)["stopped_by"] == "Editor"
    assert team.id_of("owner") not in json.dumps(stopped)


def test_each_admission_writes_the_list_of_the_owner(team):
    """Of the owner of the project, whoever asks."""
    project, both = team.project, sorted([NAME, "hidden-board"])
    for step in (project.prepare, lambda: project.post("scenario", team["editor"], scenario={"id": "other", "end_ns": 5}),
                 lambda: project.post("start", team["editor"])):
        for path in owners._folder(team.store.root).glob("*"):
            path.unlink()
        step()
        assert team.list_of("owner") == both and team.list_of("editor") is None
        assert owners.projects_with(team.store.root, NAME) == tuple(both)


def test_a_server_that_starts_writes_the_lists_of_all_owners(team):
    root = team.store.root
    assert not owners.is_ready(root)
    owners.write(root, team.id_of("stranger"), [NAME])  # The server died between a change of owner and the lists.
    with TestClient(team.app, base_url="http://localhost"):
        until(lambda: owners.is_ready(root))
    assert (team.list_of("owner"), team.list_of("stranger")) == (sorted([NAME, "hidden-board"]), [])


def test_a_server_without_accounts_says_so(tmp_path):
    store = Store(tmp_path)
    owners.write(store.root, "a" * 32, [NAME])
    with TestClient(create_app(store, "token"), base_url="http://localhost"):
        assert owners.is_ready(store.root) and owners.projects_with(store.root, NAME) is None


def test_the_newest_list_that_names_a_project_counts(tmp_path):
    import os

    owners.write(tmp_path, "old", ["a", "b"])
    owners.write(tmp_path, "new", ["b", "c"])
    folder = owners._folder(tmp_path)
    os.utime(folder / "old.json", (1, 1))
    (folder / "torn.json").write_text('["b"')
    assert owners.projects_with(tmp_path, "b") == ("b", "c")
    assert owners.projects_with(tmp_path, "a") == ("a", "b")
    assert owners.projects_with(tmp_path, "z") is None
    os.utime(folder / "new.json", (0, 0))
    assert owners.projects_with(tmp_path, "b") == ("a", "b")


def test_a_scenario_that_is_too_long_to_qualify_leaves_nothing_in_the_books(team):
    team.project.prepare()
    assert team.project.ask("run", scenario_id="long-soak").json()["code"] == "too-long-to-qualify"
    with psycopg.connect(team.db) as conn:
        assert conn.execute("SELECT count(*) FROM job_usage").fetchone()[0] == 0


def test_no_answer_names_the_other_projects_of_the_owner(team):
    project = team.project
    project.prepare()
    run = project.post("start")["id"]
    paths = [f"{project.lab}/runs", f"{project.lab}/runs/fw-{run}", f"{project.firmware}/capabilities", f"{project.firmware}/history",
             f"{project.firmware}/runs/{run}", f"/api/projects/{NAME}", "/api/projects"]
    for path in paths:
        response = team["editor"].get(path)
        assert response.status_code == 200 and "hidden-board" not in response.text, path
    assert not [path for path in (team.store.root / "projects").rglob("*") if path.name == "owners"]


def test_storage_follows_a_project_that_changes_hands_while_a_run_grows(team):
    """Without another admission and without a new start of the server."""
    project, root = team.project, team.store.root
    project.prepare()
    run = project.post("start", end_ns=1200 * SECOND)["id"]
    project.work(run, events=pin_events(100))
    assert owners.projects_with(root, NAME) == tuple(sorted([NAME, "hidden-board"]))
    assert team.hand_over().status_code == 200
    assert owners.projects_with(root, NAME) == (NAME,)
    assert (team.list_of("owner"), team.list_of("editor")) == (["hidden-board"], [NAME])
    project.ledger.record(run, [], b"it goes on\n")
    assert project.seen(run)["state"] == "running"


def test_a_change_of_owner_that_fails_leaves_the_lists(team, monkeypatch):
    team.project.prepare()
    before = team.list_of("owner")
    assert team.hand_over("stranger").status_code == 400

    def fails(*_args, **_kwargs):
        raise RuntimeError("no audit")

    monkeypatch.setattr(project_identity, "audit", fails)
    assert team.hand_over().status_code == 409
    assert (team.list_of("owner"), team.list_of("editor")) == (before, None)


def test_a_change_of_owner_counts_even_if_the_lists_cannot_be_written(team, monkeypatch):
    team.project.prepare()

    def full(*_args):
        raise OSError("No space left on device")

    monkeypatch.setattr(owners, "write", full)
    assert team.hand_over().status_code == 200
    monkeypatch.undo()
    accounting.write_all_owner_lists(team.db, team.store)
    assert (team.list_of("owner"), team.list_of("editor")) == (["hidden-board"], [NAME])


def test_an_adopted_project_is_in_the_list_of_its_new_owner(team):
    team.store.save({**design_with_firmware(), "name": "found"}, None)
    project_identity.adopt(team.db, team.store, "found", "editor@example.org")
    assert team.list_of("editor") == ["found"]


def test_a_list_waits_for_the_lock_on_its_owner(team):
    """Two changes at once: the list that is written last is the one of the newest state."""
    owner = team.id_of("owner")
    with psycopg.connect(team.db) as conn:
        accounting.lock_firmware(conn, owner)
        thread = threading.Thread(target=accounting.write_owner_lists, args=(team.db, team.store.root, [owner]))
        thread.start()
        thread.join(0.5)
        assert thread.is_alive() and team.list_of("owner") is None
        conn.execute("UPDATE projects SET slug = 'renamed' WHERE slug = 'hidden-board'")
    thread.join(10)
    assert team.list_of("owner") == sorted([NAME, "renamed"])


def test_four_open_runs_per_member_and_no_more(team):
    project = team.project
    project.prepare()
    long, *_ = [project.post("start", end_ns=1200 * SECOND)["id"], project.post("live"), project.post("run", scenario_id="functional"),
                project.post("start")]
    response = project.ask("start")
    assert (response.status_code, response.json()["code"]) == (409, "too-many-runs")
    project.post("start", team["editor"])
    team["owner"].post(f"{project.lab}/runs/fw-{long}/stop")
    project.post("start")
