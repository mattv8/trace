"""Lab runs over HTTP, through agents' tools and on the command line."""

import asyncio
import dataclasses
import json
import os
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import psycopg
import pytest
from anyio import to_thread
from fastapi.testclient import TestClient
from lab_run_fakes import NAME, REPORT, Solver, runs_with, saved_project, until
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp.exceptions import ToolError

from tracecad import cli, field_store, lab, lab_results, lab_runs
from tracecad.api import create_app
from tracecad.identity import accounting
from tracecad.lab_runs import answers, rows, running
from tracecad.lab_runs import run as run_module
from tracecad.lab_runs.run import Order
from tracecad.mcp_server import create_server
from tracecad.store import Store

URL = f"/api/projects/{NAME}/lab"
UNKNOWN = "9" * 32


@pytest.fixture
def store(tmp_path):
    return saved_project(tmp_path)


@pytest.fixture
def solver(monkeypatch):
    """Every run that a request starts is this one's, with an allowance as for a bench of the design."""
    solver = Solver()

    def order(store_, name, request, *_, source="agent", kind="lab", **__):
        project = store_.inspect(name, request.revision)
        return Order(name=name, revision=project["revision"], settings=request.settings, design=project["design"], work=solver,
                     source=source, kind=kind, max_seconds=request.max_seconds, id=request.id)

    monkeypatch.setattr(lab, "order", order)
    yield solver
    solver.finish()


@pytest.fixture
def client(store):
    return TestClient(create_app(store, None), base_url="http://localhost")


def body(store, **values) -> dict:
    return {"revision": store.revision, "settings": {"bench": "b"}, **values}


# HTTP

def test_a_run_that_ends_in_time_is_answered_with_its_report_alone(client, store, solver):
    solver.finish()
    answer = client.post(URL, json=body(store))
    assert (answer.status_code, answer.json()) == (200, {**REPORT, "revision": store.revision})
    until(lambda: not (Path(store.root) / "projects" / NAME / "lab-runs").exists())
    assert client.get(f"{URL}/runs").json() == {"runs": [], "firmware": [], "places": 0, "max_seconds": 600.0, "default_seconds": 600.0}


def test_a_run_that_takes_longer_is_followed_and_stopped(client, store, solver):
    began = time.monotonic()
    answer = client.post(f"{URL}?wait=0.3", json=body(store, id="a" * 32, max_seconds=1200))
    assert 0.3 <= time.monotonic() - began < 1.5
    assert answer.status_code == 202 and set(answer.json()) == {"run"}
    run = answer.json()["run"]
    example = json.loads(RUN_KEYS)
    assert set(run) == set(example)
    assert (run["id"], run["state"], run["source"], run["mine"], run["own_limit"], run["max_seconds"]) == (
        "a" * 32, "running", "page", True, True, 1200.0)
    assert client.get(f"{URL}/runs").json()["runs"][0]["id"] == run["id"]
    again = client.post(URL, json=body(store, id="a" * 32, max_seconds=1200))
    assert (again.status_code, again.json()["run"]["id"]) == (202, run["id"]), "it starts nothing and waits for nothing"
    other = client.post(URL, json=body(store, id="a" * 32))
    assert (other.status_code, other.json()["detail"]) == (409, "id: another simulation has this id already")
    began = time.monotonic()
    stopped = client.post(f"{URL}/runs/{run['id']}/stop")
    assert stopped.status_code == 200 and stopped.json()["run"]["state"] == "stopped"
    assert time.monotonic() - began < 1
    assert client.get(f"{URL}/runs/{run['id']}").json() == {"run": stopped.json()["run"]}


RUN_KEYS = """{"id": 0, "revision": 0, "settings": 0, "profile": 0, "source": 0, "mine": 0, "by": 0, "stopped_by": 0, "state": 0,
 "ahead": 0, "created": 0, "started": 0, "ended": 0, "seconds": 0, "max_seconds": 0, "own_limit": 0, "progress": 0, "reached": 0,
 "needs_seconds": 0, "result": 0, "report_until": 0, "reason": 0}"""


def test_a_run_that_ends_later_is_done_and_names_its_result(client, store, solver):
    run = client.post(f"{URL}?wait=0", json=body(store)).json()["run"]
    solver.finish()
    done = until(lambda: (seen := client.get(f"{URL}/runs/{run['id']}").json()["run"])["state"] == "done" and seen)
    assert client.get(f"{URL}/results/{done['result']}").json()["report"]["status"] == "simulated"
    assert client.get(f"{URL}/results").json()["results"][0]["run_seconds"] >= 0


def test_a_report_that_is_not_stored_comes_with_its_run(client, store, solver, monkeypatch):
    monkeypatch.setattr(lab_results, "MAX_REPORT", 50)
    run = client.post(f"{URL}?wait=0", json=body(store)).json()["run"]
    solver.finish()
    seen = until(lambda: (seen := client.get(f"{URL}/runs/{run['id']}").json())["run"]["state"] == "done" and seen)
    assert seen["report"] == {**REPORT, "revision": store.revision}
    assert seen["run"]["reason"]["code"] == "NOT_STORED" and seen["run"]["report_until"].endswith("Z")


@pytest.mark.parametrize(("more", "detail"), [
    *(({"max_seconds": wrong}, "max_seconds: must be a number of seconds, at least 10") for wrong in (9.9, 0, "600", True)),
    ({"id": "A" * 32}, "id: String should match pattern"), ({"revision": 3}, "revision: "), ({"more": 1}, "more: "),
])
def test_what_is_wrong_with_a_request_is_named(client, store, solver, more, detail):
    answer = client.post(URL, json=body(store, **more))
    assert answer.status_code == 400 and answer.json()["detail"].startswith(detail)
    assert not solver.has_begun.is_set()


@pytest.mark.parametrize("wrong", ["9.9", "0", '"600"', "NaN", "null", "true"])
def test_impossible_limits_are_named(client, wrong):
    answer = client.post(f"{URL}/limit", content=f'{{"max_seconds": {wrong}}}')
    assert (answer.status_code, answer.json()["detail"]) == (400, "max_seconds: must be a number of seconds, at least 10")


def test_the_limit_of_the_project_and_of_a_run(client, store, solver):
    run = client.post(f"{URL}?wait=0", json=body(store)).json()["run"]
    assert client.post(f"{URL}/limit", json={"max_seconds": 1e300}).json() == {"max_seconds": 1e300}
    assert client.get(f"{URL}/runs/{run['id']}").json()["run"]["max_seconds"] == 1e300
    assert client.post(f"{URL}/limit", json={"max_seconds": 20}).json() == {"max_seconds": 20.0}
    assert client.get(f"{URL}/runs").json()["max_seconds"] == 20.0
    assert client.post(f"{URL}/limit", json={"max_seconds": 1800, "run": run["id"]}).json() == {"max_seconds": 1800.0}
    assert client.post(f"{URL}/limit", json={"max_seconds": 1800, "run": UNKNOWN}).status_code == 404
    assert client.post(f"{URL}/limit", json={"seconds": 1800}).status_code == 400


def test_a_limit_that_may_only_rise(client, store, solver):
    def limit(**asked):
        answer = client.post(f"{URL}/limit", json=asked)
        return answer.status_code, answer.json().get("max_seconds")

    run = client.post(f"{URL}?wait=0", json=body(store)).json()["run"]
    assert limit(max_seconds=20, raise_only=True) == (200, 600.0), "the default counts as the present number"
    assert limit(max_seconds=30) == (200, 30.0)
    assert limit(max_seconds=20, raise_only=True) == (200, 30.0)
    assert limit(max_seconds=1200, raise_only=True) == (200, 1200.0)
    assert client.get(f"{URL}/runs/{run['id']}").json()["run"]["max_seconds"] == 1200.0
    assert limit(max_seconds=20, raise_only="true")[0] == 400


def test_a_busy_database_gets_a_plain_answer(client, store, solver, monkeypatch):
    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *arguments, timeout=5, **options: connect(*arguments, timeout=min(timeout, 0.1), **options))
    own = client.post(f"{URL}?wait=0", json=body(store)).json()["run"]["id"]
    foreign = {**rows.read(store, NAME)[0], "id": "f" * 32, "owner": "0" * 32}
    rows.insert(store, NAME, foreign)
    holder = connect(rows.folder(store, NAME) / "runs.sqlite3", isolation_level=None)
    holder.execute("BEGIN EXCLUSIVE")
    began = time.monotonic()
    busy = {"detail": "The database of this project is busy. Try again in a moment."}
    for answer in (client.get(f"{URL}/runs/{foreign['id']}"), client.post(f"{URL}/runs/{foreign['id']}/stop"), client.get(f"{URL}/runs"),
                   client.post(f"{URL}/limit", json={"max_seconds": 20})):
        assert (answer.status_code, answer.json()) == (503, busy)
    assert client.get(f"{URL}/runs/{own}").json()["run"]["state"] == "running"
    assert client.post(f"{URL}/runs/{own}/stop").json()["run"]["state"] == "stopped"
    assert client.get(f"{URL}/runs/{own}").json()["run"]["state"] == "stopped"
    assert time.monotonic() - began < 3
    holder.execute("ROLLBACK")
    holder.close()


def test_a_look_that_hangs_ends_in_time_and_the_last_known_state_holds(store, solver, monkeypatch):
    monkeypatch.setattr(answers, "LAST_LOOK_SECONDS", 0.1)
    runs = runs_with(store)
    run = runs.start(lab.order(store, NAME, lab.Run(revision=store.revision, settings={"bench": "b"})))
    seen = runs.find(NAME, run.id)
    release, looks = threading.Event(), []

    def hangs(*_):
        looks.append(1)
        if len(looks) > 1:
            release.wait(10)
        return seen

    monkeypatch.setattr(answers, "found", hangs)
    began = time.monotonic()
    assert asyncio.run(answers.when_changed(store, NAME, run.id, answers.deadline(0.3))) == seen
    assert time.monotonic() - began < 2 and len(looks) == 2
    with pytest.raises(answers.Unavailable):
        asyncio.run(answers.look(hangs, within=0.1))
    release.set()
    runs.stop(NAME, run.id)


def test_looks_that_were_given_up_keep_their_places_until_they_end():
    release, lock, at_work = threading.Event(), threading.Lock(), []

    def hangs():
        with lock:
            at_work.append(1)
        release.wait(20)
        raise sqlite3.OperationalError("database is locked")

    async def ask():
        for _ in range(3):
            given = await asyncio.gather(*(answers.look(hangs, within=0.1) for _ in range(4)), return_exceptions=True)
            assert [type(each) for each in given] == [answers.Unavailable] * 4
        assert len(at_work) == 4
        release.set()
        assert await answers.look(lambda: "answer", within=10) == "answer"
        while answers._LOOKS:
            await asyncio.sleep(0.01)
        assert len(at_work) == 4, "one that was given up before it began never begins"

    asyncio.run(ask())


def test_unknown_runs_and_projects_are_not_found(client):
    for path in (f"{URL}/runs/{UNKNOWN}", f"{URL}/runs/xyz", "/api/projects/nothing/lab/runs"):
        assert client.get(path).status_code == 404
    assert client.post(f"{URL}/runs/{UNKNOWN}/stop").status_code == 404
    assert client.post("/api/projects/nothing/lab/limit", json={"max_seconds": 60}).status_code == 404


def test_wrong_settings_are_a_400_that_names_the_field_and_leave_nothing(client, store):
    answer = client.post(URL, json=body(store, settings={"voltage": 99}))
    assert (answer.status_code, answer.json()["detail"]) == (400, "voltage: Input should be less than or equal to 12")
    assert client.get(f"{URL}/runs").json()["runs"] == []


def test_the_twenty_first_waiting_run_is_refused_with_its_text(client, store, solver):
    runs_with(store)
    for _ in range(21):
        assert client.post(f"{URL}?wait=0", json=body(store)).status_code == 202
    answer = client.post(f"{URL}?wait=0", json=body(store))
    assert (answer.status_code, answer.json()["detail"]) == (
        409, "20 simulations of this project are waiting already. Stop some of them, or start this one later.")
    for run in client.get(f"{URL}/runs").json()["runs"]:
        lab_runs.runs_of(store).stop(NAME, run["id"])


def test_token_mode_asks_for_the_token(store):
    client = TestClient(create_app(store, "secret"), base_url="http://localhost")
    for call in (client.get(f"{URL}/runs"), client.get(f"{URL}/runs/{UNKNOWN}"), client.post(f"{URL}/runs/{UNKNOWN}/stop"),
                 client.post(f"{URL}/limit", json={"max_seconds": 60}), client.post(f"{URL}/results/{'0' * 64}/fields/stop")):
        assert call.status_code == 401
    client.headers["Authorization"] = "Bearer secret"
    assert client.get(f"{URL}/runs").status_code == 200


def test_fields_are_stopped_through_their_store(client, monkeypatch):
    asked = []
    monkeypatch.setattr(field_store, "stop", lambda _store, name, result, by: asked.append((name, result, by)) or {"state": "none"})
    assert client.post(f"{URL}/results/{'a' * 64}/fields/stop").json() == {"state": "none"}
    assert asked == [(NAME, "a" * 64, None)]
    assert client.post(f"{URL}/results/xyz/fields/stop").status_code == 404


def test_field_data_can_be_asked_for_by_its_id(client, monkeypatch):
    def data(_store, _name, _result, data_id):
        if data_id not in (None, "present"):
            raise FileNotFoundError
        return b"fields"

    monkeypatch.setattr(field_store, "data", data)
    url = f"{URL}/results/{'a' * 64}/fields/data"
    assert [client.get(url + query).status_code for query in ("", "?data_id=present", "?data_id=earlier")] == [200, 200, 404]


def test_forty_waiting_requests_and_forty_waiting_agents_hold_nobody_up(store, solver, monkeypatch):
    shared = []
    run_sync = to_thread.run_sync

    async def watched(function, *arguments, limiter=None, **options):
        if limiter is None:
            shared.append(function)
        return await run_sync(function, *arguments, limiter=limiter, **options)

    monkeypatch.setattr(to_thread, "run_sync", watched)
    runs = runs_with(store, places=2)
    app = create_app(store, None)
    server = create_server(store)

    async def together():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://localhost", timeout=60) as client:
            first = (await client.post(f"{URL}?wait=0", json=body(store))).json()["run"]["id"]
            asked = [asyncio.create_task(client.post(f"{URL}?wait=4", json=body(store))) for _ in range(20)]
            asked += [asyncio.create_task(server.call_tool("lab_run_status", {"name": NAME, "run_id": first, "wait_s": 4})) for _ in range(60)]
            await asyncio.sleep(1)
            assert shared == [], "no wait takes a thread of the pool that serves everybody"
            slowest = 0.0
            for _ in range(20):
                for path in ("/api/health/ready", f"/api/projects/{NAME}"):
                    began = time.monotonic()
                    assert (await client.get(path)).status_code == 200
                    slowest = max(slowest, time.monotonic() - began)
                await asyncio.sleep(0.05)
            assert not any(task.done() for task in asked)
            answers_ = await asyncio.gather(*asked)
            assert {answer.status_code for answer in answers_[:20]} == {202}
            return slowest

    try:
        # 200 ms host-speed thresholds flake on shared CI runners; 1.5 s still catches
        # any 4 s thread-pool starvation alongside the shared-pool and task-active checks.
        assert asyncio.run(together()) < 1.5
    finally:
        for row in runs.listed(NAME):
            runs.stop(NAME, row["id"])


# Members

@pytest.fixture
def people(identity_db, tmp_path, monkeypatch):
    from tracecad.identity.auth import bootstrap

    earlier = set(threading.enumerate())  # A thread of another test may go on for its emptied books.
    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    password = "synthetic test passphrase"
    bootstrap(identity_db, "owner@example.org", password, "Owner")
    store = Store(tmp_path / "hosted")
    app = create_app(store, None, identity_db=identity_db)
    clients = {role: TestClient(app, base_url="http://localhost", headers={"X-Trace-Request": "1"})
               for role in ("owner", "editor", "viewer", "stranger")}
    owner = clients["owner"]
    assert owner.post("/api/auth/login", json={"email": "owner@example.org", "password": password}).is_success
    for role in ("editor", "viewer", "stranger"):
        email = f"{role}@example.org"
        invite = owner.post("/api/admin/invitations", json={"email": email}).json()
        assert clients[role].post("/api/auth/accept", json={
            "token": invite["token"], "password": password, "display_name": role.title()}).is_success
        assert clients[role].post("/api/auth/login", json={"email": email, "password": password}).is_success
    store.revision = owner.post("/api/snapshots", json={"design": cli.example(NAME), "expected": None}).json()["revision"]
    for role in ("editor", "viewer"):
        assert owner.post(f"/api/projects/{NAME}/members", json={"email": f"{role}@example.org", "role": role}).is_success
    clients["store"], clients["db"] = store, identity_db
    yield clients
    until(lambda: not lab_runs.runs_of(store).is_working)
    until(lambda: not any(thread.name == "lab-usage" for thread in set(threading.enumerate()) - earlier))  # The books are emptied next.


def usage_rows(db) -> list[dict]:
    from tracecad.identity.db import connect

    with connect(db) as conn:
        return conn.execute("SELECT * FROM job_usage ORDER BY submitted_at, id").fetchall()


def test_who_may_see_start_stop_and_limit(people, solver):
    store, owner, editor, viewer, stranger = (people[key] for key in ("store", "owner", "editor", "viewer", "stranger"))
    run = owner.post(f"{URL}?wait=0", json=body(store)).json()["run"]
    assert (run["mine"], run["by"]) == (True, None)
    for reader in (editor, viewer):
        seen = reader.get(f"{URL}/runs/{run['id']}").json()["run"]
        assert (seen["mine"], seen["by"]) == (False, "Owner")
        assert reader.get(f"{URL}/runs").json()["runs"][0]["by"] == "Owner"
    writes = ((URL, body(store)), (f"{URL}/runs/{run['id']}/stop", {}), (f"{URL}/limit", {"max_seconds": 60}),
              (f"{URL}/results/{'a' * 64}/fields/stop", {}))
    for person, status in ((viewer, 403), (stranger, 404)):
        assert [person.post(path, json=content).status_code for path, content in writes] == [status] * 4
    for path in (f"{URL}/runs", f"{URL}/runs/{run['id']}"):
        assert stranger.get(path).status_code == 404
    assert solver.ticks and owner.get(f"{URL}/runs").json()["max_seconds"] == 600.0
    stopped = editor.post(f"{URL}/runs/{run['id']}/stop").json()["run"]
    assert (stopped["state"], stopped["stopped_by"], stopped["by"]) == ("stopped", None, "Owner"), "the editor stopped it themselves"
    assert owner.get(f"{URL}/runs/{run['id']}").json()["run"]["stopped_by"] == "Editor"
    assert "user" not in json.dumps(stopped)


def test_a_viewer_gets_no_answer_for_an_id_that_was_theirs(people, solver):
    store, owner, editor, db = people["store"], people["owner"], people["editor"], people["db"]
    asked = f"{URL}?wait=0", body(store, id="a" * 32)
    assert editor.post(asked[0], json=asked[1]).status_code == editor.post(asked[0], json=asked[1]).status_code == 202
    with psycopg.connect(db) as conn:
        conn.execute("UPDATE project_members SET role = 'viewer' WHERE user_id = (SELECT id FROM users WHERE display_name = 'Editor')")
    assert editor.post(asked[0], json=asked[1]).status_code == 403
    owner.post(f"{URL}/runs/{'a' * 32}/stop")


@pytest.mark.parametrize(("status", "booked"), [("simulated", "ready"), ("unavailable", "failed")])
def test_the_books_of_a_run_that_a_new_server_settles(people, status, booked):
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.db import connect

    store, db = people["store"], people["db"]
    result = lab_results.remember(store, NAME, store.revision, "page", json.dumps({"status": status}))
    with connect(db) as conn:
        user = conn.execute("SELECT id FROM users WHERE display_name = 'Owner'").fetchone()["id"]
    with bind(Principal(db=db, user_id=user, site_role="admin", source="web")):
        usage = accounting.open_usage(NAME, "lab")
        lost = accounting.open_usage(NAME, "lab")
    run = run_module.Run(Order(NAME, store.revision, {"bench": "b"}, {}, Solver()), None, 600.0)
    rows.insert(store, NAME, {**running.Runs(store).row(run), "owner": "0" * 32, "home": "0" * 32, "state": "running", "result": result, "usage": usage.job_id})
    lab_runs._runs.clear()
    with TestClient(create_app(store, None, identity_db=db), base_url="http://localhost"):
        until(lambda: all(row["status"] != "running" for row in usage_rows(db)))
        assert {row["job_id"]: row["status"] for row in usage_rows(db)} == {usage.job_id: booked, lost.job_id: "failed"}


def test_two_runs_of_one_member_leave_two_closed_rows(people, solver):
    store, owner, db = people["store"], people["owner"], people["db"]
    runs = runs_with(store, places=2)
    runs.serve(db)
    first, second = (owner.post(f"{URL}?wait=0", json=body(store)).json()["run"]["id"] for _ in range(2))
    assert [row["status"] for row in usage_rows(db)] == ["running", "running"]
    until(lambda: runs.state_of(NAME, second) == "running")
    with psycopg.connect(db) as conn:
        held = conn.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid() "
                            "AND query LIKE '%job_usage%'").fetchone()[0]
    assert held == 0, "nothing of a run stays open in the account database"
    time.sleep(1.2)
    assert owner.post(f"{URL}/runs/{first}/stop").is_success
    solver.finish()
    closed = until(lambda: (rows := usage_rows(db)) and all(row["finished_at"] for row in rows) and rows)
    assert sorted(row["status"] for row in closed) == ["failed", "ready"]
    assert all(1100 < row["duration_ms"] < 4000 for row in closed)


def test_an_outage_of_the_account_database_costs_no_result(people, solver, monkeypatch):
    store, owner, db = people["store"], people["owner"], people["db"]
    monkeypatch.setattr(running, "USAGE_AGAIN_SECONDS", (0.1,) * 50)
    run = owner.post(f"{URL}?wait=0", json=body(store)).json()["run"]["id"]
    with monkeypatch.context() as patch:
        def away(*_, **__):
            raise psycopg.OperationalError("connection refused")

        patch.setattr(accounting, "connect", away)
        solver.finish()
        until(lambda: lab_results.list_results(store, NAME))
        until(lambda: lab_runs.runs_of(store).find(NAME, run)["state"] == "done")
        time.sleep(0.2)
    assert until(lambda: usage_rows(db)[0]["status"] == "ready")
    assert owner.get(f"{URL}/runs/{run}").json()["run"]["result"]


def test_a_member_who_leaves_still_gets_the_result(people, solver):
    store, owner, editor = people["store"], people["owner"], people["editor"]
    editor.post(f"{URL}?wait=0", json=body(store))
    assert editor.post(f"/api/projects/{NAME}/leave").is_success
    assert editor.get(f"{URL}/runs").status_code == 404
    solver.finish()
    until(lambda: owner.get(f"{URL}/results").json()["results"])


def test_the_books_of_a_killed_server_are_closed_at_the_next_start(people):
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.db import connect

    store, db = people["store"], people["db"]
    with connect(db) as conn:
        user = conn.execute("SELECT id FROM users WHERE display_name = 'Owner'").fetchone()["id"]
    with bind(Principal(db=db, user_id=user, site_role="admin", source="web")):
        accounting.open_usage(NAME, "lab")
    lab_runs._runs.clear()
    with TestClient(create_app(store, None, identity_db=db), base_url="http://localhost"):
        assert until(lambda: usage_rows(db)[0]["status"] == "failed")


# Agents

def call(server, tool, **arguments):
    result = asyncio.run(server.call_tool(tool, {"name": NAME, **arguments}))
    if isinstance(result, tuple):
        return result[1].get("result", result[1]) if set(result[1]) == {"result"} else result[1]
    return json.loads(result[0].text)


@pytest.mark.parametrize("hosted", [False, True])
@pytest.mark.parametrize("tool", ["lab_run", "simulation_run", "simulation_submit"])
def test_an_agent_follows_a_long_run_to_its_answer(store, solver, monkeypatch, tool, hosted):
    monkeypatch.setattr(answers, "MAX_WAIT_SECONDS", 0.3)
    server = create_server(store, hosted=hosted)
    solver.report = {**REPORT, "status": "simulated", "traces": [{"name": "OUT", "values": [1.0]}], "waveform_sha256": "c" * 64}
    arguments = {"settings": {"bench": "b"}, "max_seconds": 1200}
    started = call(server, tool, **arguments, **({"revision": store.revision} if tool == "lab_run" else {}))
    assert started["status"] == "running" and "lab_run_status(name, run_id)" in started["next_step"]
    run = started["run"]
    assert (run["state"], run["source"], run["max_seconds"], run["own_limit"]) == ("running", "agent", 1200.0, True)
    assert call(server, "lab_run_status")["runs"][0]["id"] == run["id"]
    solver.share = 0.42
    until(lambda: call(server, "lab_run_status", run_id=run["id"], wait_s=0)["run"]["progress"] == 0.42)
    solver.finish()
    done = until(lambda: (seen := call(server, "lab_run_status", run_id=run["id"], wait_s=20))["run"]["state"] == "done" and seen)
    answer = done["answer"]
    assert answer["traces"] == ["OUT"], "a summary"
    if tool == "lab_run":
        assert answer["id"] == done["run"]["result"]
        full = call(server, "lab_run_status", run_id=run["id"], report=True)["answer"]
        assert full == {**solver.report, "revision": store.revision}
    else:
        assert call(server, "simulation_result", id=answer["id"]) == answer
        assert call(server, "simulation_compare", before=answer["id"], after=answer["id"])["same_waveform"]
        if tool == "simulation_submit":
            assert answer["lab_result"] == done["run"]["result"] in lab_results.ids(store, NAME)


def test_an_agent_gets_a_short_run_as_before(store, solver):
    solver.finish()
    server = create_server(store)
    assert call(server, "lab_run", revision=store.revision, settings={"bench": "b"}) == {**REPORT, "revision": store.revision}
    submitted = call(server, "simulation_submit", settings={"bench": "b"})
    assert set(submitted) >= {"id", "status", "revision", "settings", "lab_result"}
    assert submitted["lab_result"] in lab_results.ids(store, NAME)


def test_an_agent_stops_a_run_and_changes_the_limit(store, solver, monkeypatch):
    monkeypatch.setattr(answers, "MAX_WAIT_SECONDS", 0.2)
    server = create_server(store)
    run = call(server, "lab_run", revision=store.revision, settings={"bench": "b"})["run"]
    assert call(server, "lab_limit", max_seconds=1800, run_id=run["id"]) == {"max_seconds": 1800.0}
    assert call(server, "lab_run_status")["max_seconds"] == call(server, "lab_inspect")["max_seconds"] == 1800.0
    assert call(server, "lab_run_status", run_id=run["id"], wait_s=0)["run"]["max_seconds"] == 1800.0
    assert call(server, "lab_run_stop", run_id=run["id"])["run"]["state"] == "stopped"
    with pytest.raises(Exception, match="max_seconds: must be a number of seconds, at least 10"):
        call(server, "lab_limit", max_seconds=1)
    with pytest.raises(Exception, match=UNKNOWN):
        call(server, "lab_run_status", run_id=UNKNOWN)


@pytest.mark.parametrize("hosted", [False, True])
def test_an_agent_cannot_give_a_limit_as_text(store, solver, hosted):
    server = create_server(store, hosted=hosted)
    for tool in ("lab_limit", "lab_run", "simulation_run", "simulation_submit"):
        needed = {"revision": store.revision, "settings": {"bench": "b"}} if tool != "lab_limit" else {}
        with pytest.raises(ToolError, match="max_seconds"):
            asyncio.run(server.call_tool(tool, {"name": NAME, "max_seconds": "70", **needed}))
    assert lab_runs.limit(store, NAME) == 600.0 and not solver.has_begun.is_set()
    asyncio.run(server.call_tool("lab_limit", {"name": NAME, "max_seconds": 70}))
    assert lab_runs.limit(store, NAME) == 70.0


def test_an_agent_that_waits_hears_a_change_at_once(store, solver):
    runs = runs_with(store)
    run = runs.start(lab.order(store, NAME, lab.Run(revision=store.revision, settings={})))
    threading.Timer(0.5, solver.finish).start()
    began = time.monotonic()
    seen = call(create_server(store), "lab_run_status", run_id=run.id, wait_s=20)
    assert seen["run"]["state"] == "done" and time.monotonic() - began < 2


def test_an_agent_that_ends_at_the_limit_is_told_what_to_do(store, solver, monkeypatch):
    server = create_server(store)
    runs = runs_with(store)
    solver.share = 0.42
    monkeypatch.setattr(run_module.Clock, "seconds", lambda _self: 601.0)
    answer = call(server, "lab_run", revision=store.revision, settings={"bench": "b"})
    assert answer["status"] == "limit" and answer["run"]["reason"]["text"].endswith("Start it again with max_seconds=1800.")
    assert runs.listed(NAME)[0]["state"] == "limit"


def test_private_models_are_not_even_mentioned_to_hosted_agents(store, solver, client):
    order = lab.order
    run = lab_runs.runs_of(store).start(dataclasses.replace(order(store, NAME, lab.Run(revision=store.revision, settings={})),
                                                                     is_private=True))
    hosted, local = create_server(store, hosted=True), create_server(store)
    assert call(hosted, "lab_run_status")["runs"] == [] == client.get(f"{URL}/runs").json()["runs"]
    for tool in ("lab_run_status", "lab_run_stop"):
        with pytest.raises(Exception, match=run.id):
            call(hosted, tool, run_id=run.id)
    with pytest.raises(Exception, match=run.id):
        call(hosted, "lab_limit", max_seconds=60, run_id=run.id)
    for path in (client.get(f"{URL}/runs/{run.id}"), client.post(f"{URL}/runs/{run.id}/stop"),
                 client.post(f"{URL}/limit", json={"max_seconds": 60, "run": run.id})):
        assert path.status_code == 404
    solver.finish()
    run.finished.result(5)
    assert call(local, "lab_run_status", run_id=run.id, report=True)["answer"] == {**REPORT, "revision": store.revision}


def test_no_tool_runs_on_the_event_loop(store, monkeypatch):
    from tracecad.sim import tools

    compiler_threads = []

    def compile_design(*_, **__):
        compiler_threads.append(threading.get_ident())
        return {"status": "compiled"}

    monkeypatch.setattr(tools, "compile_design", compile_design)
    server = create_server(store)

    async def compile_off_loop():
        loop_thread_id = threading.get_ident()
        result = await asyncio.wait_for(
            server.call_tool("simulation_compile", {"name": NAME, "settings": {"bench": "b"}}), timeout=5)
        reply = result[1] if isinstance(result, tuple) else json.loads(result[0].text)
        assert reply.get("result", reply)["status"] == "compiled"
        assert len(compiler_threads) == 1
        assert compiler_threads[0] != loop_thread_id

    asyncio.run(compile_off_loop())


# The command line

def test_the_command_line_runs_lists_and_limits(store, monkeypatch, capsys):
    def main(*arguments):
        monkeypatch.setenv("TRACE_HOME", str(store.root))
        monkeypatch.setattr(sys, "argv", ["tracecad", "lab", NAME, *arguments])
        cli.main()
        return json.loads(capsys.readouterr().out)

    assert main("--limit", "1200") == {"max_seconds": 1200.0}
    assert main("--runs") == {"runs": [], "firmware": [], "places": 0, "max_seconds": 1200.0, "default_seconds": 600.0}
    assert main("--settings", "{}")["revision"] == store.revision
    assert not list((Path(store.root) / "locks").glob("lab-*"))
    for wrong in (("--limit", "5"), ("--stop", UNKNOWN), ("--max-seconds", "60"), ("--settings", "{}", "--max-seconds", "5")):
        with pytest.raises(SystemExit) as end:
            main(*wrong)
        assert end.value.code == 2


@pytest.fixture
def stop_run(store, monkeypatch, capsys):
    def main(run_id) -> tuple[int, str, str]:
        monkeypatch.setenv("TRACE_HOME", str(store.root))
        monkeypatch.setattr(sys, "argv", ["tracecad", "lab", NAME, "--stop", run_id])
        code = 0
        try:
            cli.main()
        except SystemExit as end:
            code = end.code
        return code, *capsys.readouterr()

    return main


def test_the_command_line_stops_a_run(store, solver, stop_run):
    runs = runs_with(store)
    run = runs.start(lab.order(store, NAME, lab.Run(revision=store.revision, settings={"bench": "b"})))
    runs.keep_row(run)
    for _ in range(2):  # The second one finds it ended.
        code, output, errors = stop_run(run.id)
        assert (code, errors) == (0, "") and json.loads(output)["run"]["state"] == "stopped"


def test_stopping_a_run_fails_if_it_goes_on(store, solver, stop_run, monkeypatch):
    monkeypatch.setattr(answers, "STOP_WAIT_SECONDS", 0.1)
    runs = runs_with(store)
    run = runs.start(lab.order(store, NAME, lab.Run(revision=store.revision, settings={"bench": "b"})))
    runs.keep_row(run)
    with monkeypatch.context() as patch:
        patch.setattr(runs, "stop", lambda *_: None)
        code, output, errors = stop_run(run.id)
        assert code == 1 and json.loads(output)["run"]["state"] == "running" and errors == "It has not stopped yet.\n"

        def busy(*_):
            raise sqlite3.OperationalError("database is locked")

        patch.setattr(runs, "stop", busy)
        assert stop_run(run.id) == (1, "", "The database of this project is busy. Try again in a moment.\n")
    runs.stop(NAME, run.id)


@pytest.mark.parametrize(("signum", "from_page"), [(signal.SIGINT, False), (signal.SIGTERM, False), (None, True)])
def test_the_command_line_ends_its_solver_and_says_why(store, tmp_path, signum, from_page):
    script = tmp_path / "waits.py"
    script.write_text(COMMAND_WITH_A_LONG_RUN)
    process = subprocess.Popen([sys.executable, str(script), "lab", NAME, "--settings", '{"bench": "b"}'], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True,
                               env={**os.environ, "TRACE_HOME": str(store.root), "PYTHONPATH": str(Path(__file__).parent)},
                               preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))  # noqa: PLW1509
    try:
        here = runs_with(store)
        run = until(lambda: here.listed(NAME))[0]
        assert run["source"] == "cli" and run["state"] == "running"
        if from_page:
            here.stop(NAME, run["id"])
        else:
            process.send_signal(signum)
        output, errors = process.communicate(timeout=10)
        assert process.returncode == 1 and output == ""
        assert re.fullmatch(r"Stopped at 4.2 of 10 ms, after 0:0\d. There is no result.", errors.splitlines()[-1]), errors
        assert here.find(NAME, run["id"])["state"] == "stopped"
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
        else:
            process.communicate()


def test_a_built_in_circuit_leaves_no_solver_behind_when_the_command_line_is_ended(tmp_path):
    """Its solver would go on for up to 40 s: this one always sleeps, and each time the circuit starts the next one."""
    store = Store(tmp_path / "home")
    store.save(cli.example("garage-controller"), None)
    solver = tmp_path / "ngspice"
    started = tmp_path / "started"
    solver.write_text(f"#!/bin/sh\necho $$ >> {started}\nexec sleep 30\n")
    solver.chmod(0o755)
    process = subprocess.Popen([sys.executable, "-c", "from tracecad.cli import main; main()", "lab", "garage-controller", "--settings", "{}"],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                               env={**os.environ, "TRACE_HOME": str(store.root), "PATH": f"{tmp_path}:{os.environ['PATH']}"},
                               preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))  # noqa: PLW1509
    try:
        until(started.exists)
        began = time.monotonic()
        process.send_signal(signal.SIGINT)
        _, errors = process.communicate(timeout=20)
        assert time.monotonic() - began < 4
        assert process.returncode == 1 and errors.splitlines()[-1].startswith("Stopped after")
        alive = subprocess.run(["ps", "-o", "pid=", "-p", ",".join(started.read_text().split())], capture_output=True, text=True, check=False).stdout
        assert alive.split() == []
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
        if started.exists():
            for pid in started.read_text().split():
                try:
                    os.kill(int(pid), signal.SIGKILL)
                except ProcessLookupError:
                    pass
        process.communicate()


@pytest.fixture
def programs(store, tmp_path):
    """The command line, a local agent and the server on one store, each with its own runs that never end by themselves."""
    script = tmp_path / "waits.py"
    script.write_text(COMMAND_WITH_A_LONG_RUN)
    environment = {**os.environ, "TRACE_HOME": str(store.root), "PYTHONPATH": str(Path(__file__).parent)}
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = subprocess.Popen([sys.executable, str(script), "serve", "--port", str(port)], env=environment,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    agent = StdioServerParameters(command=sys.executable, args=[str(script), "mcp"], env=environment)
    yield script, environment, f"http://127.0.0.1:{port}", agent
    server.kill()
    server.wait()


def test_each_program_stops_the_runs_of_the_others(store, programs):
    script, environment, origin, agent = programs

    async def each_to_each():
        async with (httpx.AsyncClient(base_url=origin, timeout=30) as page, stdio_client(agent) as streams,
                    ClientSession(*streams) as session):
            await session.initialize()

            async def tool(name, **arguments):
                answer = await session.call_tool(name, {"name": NAME, **arguments})
                assert not answer.isError, answer.content
                return answer.structuredContent.get("result", answer.structuredContent)

            async def listed():
                return {run["id"]: run for run in (await page.get(f"{URL}/runs")).json()["runs"] if run["state"] in ("waiting", "running")}

            async def new_run(start):
                before = set(await listed())
                await start()
                while not (new := set(await listed()) - before):
                    await asyncio.sleep(0.05)
                return new.pop()

            async def by_page():
                await page.post(f"{URL}?wait=0", json=body(store))

            async def by_agent():
                asyncio.get_running_loop().call_soon(asyncio.ensure_future, tool("lab_run", revision=store.revision, settings={"bench": "b"}))

            async def by_command():
                await asyncio.create_subprocess_exec(sys.executable, str(script), "lab", NAME, "--settings", '{"bench": "b"}', env=environment,
                                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            async def page_stops(run):
                await page.post(f"{URL}/runs/{run}/stop")

            async def agent_stops(run):
                await tool("lab_run_stop", run_id=run)

            async def command_stops(run):
                process = await asyncio.create_subprocess_exec(sys.executable, str(script), "lab", NAME, "--stop", run, env=environment,
                                                               stdout=subprocess.DEVNULL)
                await process.wait()

            async with asyncio.timeout(20):
                while True:
                    try:
                        await page.get("/api/health/ready")
                        break
                    except httpx.TransportError:
                        await asyncio.sleep(0.1)
            took = {}
            for start in (by_page, by_agent, by_command):
                for stop in (page_stops, agent_stops, command_stops):
                    run = await new_run(start)
                    began = time.monotonic()
                    asked = asyncio.ensure_future(stop(run))
                    while run in await listed():
                        await asyncio.sleep(0.05)
                    took[start.__name__, stop.__name__] = time.monotonic() - began
                    await asked
                    assert (await page.get(f"{URL}/runs/{run}")).json()["run"]["state"] == "stopped"
            return took

    async def bounded():
        async with asyncio.timeout(60):
            return await each_to_each()

    took = asyncio.run(bounded())
    starting_python = 1.5  # Of `tracecad lab --stop`, which is a new program each time.
    assert all(seconds < 3 + (starting_python if stop == "command_stops" else 0) for (_, stop), seconds in took.items()), took


COMMAND_WITH_A_LONG_RUN = """
from lab_run_fakes import Solver
from tracecad import cli, lab
from tracecad.lab_runs.run import Order
solver = Solver()
solver.share = 0.42
lab.order = lambda store, name, request, *_, source="agent", **__: Order(name=name, revision=request.revision, settings=request.settings,
    design={"simulation_spec": {"testbenches": []}}, work=solver, source=source)
cli.main()
"""
