"""The hosted Lab hands runs to another process, never to a thread in web."""

import asyncio
import fcntl
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from lab_run_fakes import until

from tracecad import cli, lab, lab_results, lab_runs
from tracecad.api import create_app
from tracecad.lab_runs import rows
from tracecad.lab_runs.running import Runs
from tracecad.mcp_server import create_server
from tracecad.store import Store

URL = "/api/projects/amplifier/lab"


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path)
    store.revision = store.save(cli.example("amplifier"), None)["revision"]
    return store


def request(store, **values):
    return {"id": "a" * 32, "revision": store.revision, "settings": {"bench": "operating-point"}, **values}


def web(store):
    return TestClient(create_app(store, None, sim_worker=True), base_url="http://localhost")


@contextmanager
def offline(store, command=None):
    from tracecad.lab_runs.worker import available

    pythonpath = os.pathsep.join(filter(None, (str(Path(__file__).resolve().parents[1]), os.environ.get("PYTHONPATH"))))
    process = subprocess.Popen(command or [sys.executable, "-c", "from tracecad.cli import main; main()", "sim-worker"],
                               env={"PATH": os.environ["PATH"], "TRACE_HOME": str(store.root),
                                    "PYTHONPATH": pythonpath})
    try:
        until(lambda: available(store) or process.poll() is not None)
        assert process.poll() is None
        yield process
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(10)


def test_missing_worker_never_runs_in_web(store):
    with web(store) as client:
        assert client.get("/api/health/ready").status_code == 200
        assert client.post(URL, json=request(store)).status_code == 503
        assert client.get(f"{URL}/runs").json()["runs"] == []
        assert not lab_results.ids(store, "amplifier")


def test_invalid_settings_still_name_the_field_and_leave_no_failed_run(store):
    revision = store.save(cli.example("led-circuit"), None)["revision"]
    path = "/api/projects/led-circuit/lab"
    with offline(store), web(store) as client:
        result = client.post(path, json={"revision": revision, "settings": {"voltage": 99}})
        assert result.status_code == 400 and "voltage" in result.json()["detail"]
        assert client.get(path + "/runs").json()["runs"] == []


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_offline_result_and_idempotent_http(store, monkeypatch):
    with offline(store), web(store) as client:
        monkeypatch.setattr(lab, "_analyze", lambda *_a, **_kw: pytest.fail("web computed a result"))
        response = client.post(URL, json=request(store))
        assert response.status_code == 200
        assert response.json()["traces"][0]["values"][-1] == pytest.approx(3, abs=0.02)
        assert client.post(URL, json=request(store)).status_code == 202
        assert client.post(URL, json=request(store, max_seconds=10)).status_code == 409
        assert len(lab_results.ids(store, "amplifier")) == 1


def test_waiting_survives_web_restart_and_can_stop_without_worker(store):
    from tracecad.lab_runs.worker import serving

    with serving(store), web(store) as client:
        response = client.post(f"{URL}?wait=0", json=request(store))
        assert response.status_code == 202
        run = response.json()["run"]
        assert run["state"] == "waiting"
    lab_runs.runs_of(store).release()
    lab_runs._runs.pop(lab_runs._root(store))
    with web(store) as restarted:
        path = f"{URL}/runs/{run['id']}"
        assert restarted.get(path).json()["run"]["state"] == "waiting"
        assert restarted.post(f"{path}/stop").json()["run"]["state"] == "stopped"
        assert restarted.post(URL, json=request(store)).status_code == 202


def test_recover_unstarted_but_never_replay_started(store):
    from tracecad.lab_runs.worker import serving

    with serving(store), web(store) as client:
        for letter in "ab":
            assert client.post(f"{URL}?wait=0", json=request(store, id=letter * 32)).status_code == 202
    owner = rows.Owner(store)
    try:
        for letter in "ab":
            assert rows.reserve(store, "amplifier", letter * 32, owner.id)
        assert rows.begin(store, "amplifier", "b" * 32, owner.id, time.time())
        rows.write(store, "amplifier", "b" * 32, owner.id, {"state": "waiting"})  # Paused, not queued.
    finally:
        owner.release()
    reader = Runs(store)
    assert reader.find("amplifier", "a" * 32)["owner"] == rows.QUEUE
    assert reader.find("amplifier", "b" * 32)["state"] == "interrupted"
    reader.release()


def test_worker_retries_recovery_after_startup_with_busy_project(store, monkeypatch):
    from tracecad.lab_runs import worker

    with worker.serving(store), web(store) as client:
        assert client.post(f"{URL}?wait=0", json=request(store)).status_code == 202
    dead = rows.Owner(store)
    assert rows.reserve(store, "amplifier", "a" * 32, dead.id)
    dead.release()
    runs = Runs(store)
    runs.offline = True
    with monkeypatch.context() as blocked:
        def locked(*_):
            raise sqlite3.OperationalError("database is locked")

        blocked.setattr(rows, "read", locked)
        assert runs.owner
    inbox = worker._Inbox(runs)
    for _ in range(2):
        inbox.step()
    # No web client or other reader has visited the run since startup.
    assert rows.read(store, "amplifier")[0]["owner"] == runs.owner
    until(lambda: not runs.is_working)
    runs.release()


def test_temporary_contention_does_not_invalidate_the_order(store, monkeypatch):
    from tracecad.lab_runs import orders, worker

    with worker.serving(store), web(store) as client:
        assert client.post(f"{URL}?wait=0", json=request(store)).status_code == 202
    runs = Runs(store)
    runs.offline = True
    inbox = worker._Inbox(runs)

    def busy(*_):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as locked:
        locked.setattr(orders, "decode", busy)
        for _ in range(5):
            inbox.step()
            assert rows.read(store, "amplifier")[0]["state"] == "waiting"
    inbox.step()
    until(lambda: not runs.is_working)
    assert rows.read(store, "amplifier")[0]["state"] == "done"
    runs.release()


def test_queued_limit_and_expiry(store, monkeypatch):
    from tracecad.lab_runs.worker import serving

    with serving(store), web(store) as client:
        monkeypatch.setattr(rows, "MAX_WAITING", 1)
        assert client.post(f"{URL}?wait=0", json=request(store)).status_code == 202
        assert client.post(f"{URL}?wait=0", json=request(store, id="b" * 32)).status_code == 409
        with rows.existing(store, "amplifier") as db:
            db.execute("UPDATE runs SET created=created-86401")
        assert client.get(f"{URL}/runs").json()["runs"][0]["state"] == "interrupted"


def test_only_one_worker_may_schedule_a_store(store):
    from tracecad.lab_runs.worker import available, serving

    with serving(store):
        with pytest.raises(BlockingIOError), serving(store):
            pytest.fail("two workers scheduled the same store")
        assert available(store)
    assert not available(store)


def test_worker_restart_does_not_race_concurrent_availability_probes(store):
    from tracecad.lab_runs import worker

    with worker.serving(store):
        assert worker.available(store)

    with worker._lock(store).open() as probe:
        fcntl.flock(probe, fcntl.LOCK_SH | fcntl.LOCK_NB)
        with worker.serving(store):
            assert worker.available(store)
    assert not worker.available(store)


def test_web_restart_keeps_solver_and_worker_death_releases_only_unstarted_orders(store):
    # A barrier in the solver makes the crash point independent of CPU speed or ngspice availability.
    program = """
import os
from pathlib import Path
from tracecad import lab
from tracecad.lab_runs import worker
from tracecad.sim import host
from tracecad.store import Store
from lab_run_fakes import Solver

solver = Solver()
lab._analyze = lambda design, settings, stimulus, allowance, *args, **kw: solver(allowance)
host.solver_lanes = lambda: 1
worker.work(Store(Path(os.environ["TRACE_HOME"])))
"""
    first, second = ("a" * 32, "b" * 32)
    with offline(store, [sys.executable, "-c",
                         f"import sys; sys.path.insert(0, {str(Path(__file__).resolve().parent)!r})\n" + program]) as process:
        with web(store) as client:
            for run_id in (first, second):
                assert client.post(f"{URL}?wait=0", json=request(store, id=run_id)).status_code == 202
                until(lambda current=run_id: lab_runs.runs_of(store).find("amplifier", current)["owner"] != rows.QUEUE)
            until(lambda: lab_runs.runs_of(store).find("amplifier", first)["started"])
        lab_runs.runs_of(store).release()
        lab_runs._runs.pop(lab_runs._root(store))
        with web(store) as client:
            def states():
                return {run["id"]: run["state"] for run in client.get(f"{URL}/runs").json()["runs"]}

            assert states() == {first: "running", second: "waiting"}
            assert client.post(f"{URL}/limit", json={"run": first, "max_seconds": 1200}).is_success
            process.kill()
            process.wait(10)
            assert states() == {first: "interrupted", second: "waiting"}
            with offline(store):
                until(lambda: client.get(f"{URL}/runs/{second}").json()["run"]["state"] == "done")
                assert client.get(f"{URL}/runs/{first}").json()["run"]["state"] == "interrupted"


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_hosted_agent_calls_use_worker_reports_and_campaign_ledger(store, monkeypatch):
    from tracecad import simulation

    design = {"name": "divider", "width": 30, "height": 30, "layers": 2,
              "components": [{"ref": f"R{i}", "value": "1000", "footprint": "Test:Point", "x": i * 10, "y": 10,
                              "pins": {"1": a, "2": b}} for i, a, b in [(1, "IN", "MID"), (2, "MID", "GND")]]}
    store.save(design, None)
    server = create_server(store, hosted=True)

    def call(tool, **arguments):
        response = asyncio.run(server.call_tool(tool, {"name": "amplifier", **arguments}))
        return response[1] if isinstance(response, tuple) else json.loads(response[0].text)

    with offline(store), web(store):
        monkeypatch.setattr(simulation, "analyze", lambda *_: pytest.fail("passive solve ran in web"))
        monkeypatch.setattr(lab, "_analyze", lambda *_a, **_kw: pytest.fail("Lab solve ran in web"))
        passive = call("simulation_run", name="divider", settings={"mode": "op", "supply": "IN", "output": "MID", "voltage": 4})
        assert passive == {"status": "simulated", "mode": "op", "points": [{"x": 0.0, "voltage_v": 2.0}]}
        assert not lab_results.ids(store, "divider")
        settings = {"bench": "operating-point"}
        submitted = call("simulation_submit", settings=settings)
        assert submitted["lab_result"] in lab_results.ids(store, "amplifier")
        assert call("simulation_result", id=submitted["id"]) == submitted
        campaign = call("simulation_campaign_create", revision=store.revision, extra_benches=[])
        result = call("simulation_campaign_run", id=campaign["id"], limit=1)
        assert result["completed"] == 1
        assert call("simulation_campaign_status", id=campaign["id"]) == result


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_field_metadata_never_executes_ngspice_in_split_web(store, monkeypatch):
    from tracecad import field_store
    from tracecad.sim.backends import ngspice

    version = ngspice._version(shutil.which("ngspice"))
    field_store._solver.cache_clear()
    monkeypatch.setattr(ngspice, "_version", lambda *_: pytest.fail("web started ngspice"))
    monkeypatch.setattr(field_store, "with_states", lambda *_: field_store._field_methods())
    with offline(store), web(store) as client:
        assert client.get(URL + "/results").json()["results"].endswith(f"ngspice-{version}")


def test_startup_field_handoff_uses_worker_version_before_any_request(store, monkeypatch):
    from tracecad import field_store
    from tracecad.lab_runs import worker
    from tracecad.lab_runs.run import Run

    with worker.serving(store):
        version = worker.solver_version(store)
    old = Runs(store)
    order = lab.order(store, "amplifier", lab.Run(revision=store.revision, settings={}))
    run = Run(order, None, 600, started=1, state="running")
    run.result = lab_results.remember(store, "amplifier", store.revision, "page", '{"status":"simulated"}')
    rows.insert(store, "amplifier", {**old.row(run), "on_server": rows.OFFLINE})
    old.release()
    seen = []
    monkeypatch.setattr(field_store, "_solver", lambda: "local-probe")
    monkeypatch.setattr(field_store, "follow", lambda *_: seen.append(field_store._field_methods()))
    with web(store):
        until(lambda: seen)
        assert seen[0].endswith(f"ngspice-{version}")


def test_version_survives_failed_republication_on_restart(store, monkeypatch):
    from tracecad import field_store
    from tracecad.lab_runs import worker

    monkeypatch.setattr(field_store, "_solver", lambda: "45.2")
    with worker.serving(store):
        assert worker.solver_version(store) == "45.2"
    monkeypatch.setattr(field_store, "_solver", lambda: "47")
    with monkeypatch.context() as patch:
        def full(*_):
            raise OSError("disk full")

        patch.setattr(os, "replace", full)
        with pytest.raises(OSError), worker.serving(store):
            pytest.fail("publication did not fail")
    assert worker.solver_version(store) == "45.2"
    assert not worker.available(store)
    with worker.serving(store):
        assert worker.solver_version(store) == "47"


def test_web_reconciles_a_result_that_finished_while_down(store, identity_db, monkeypatch):
    from tracecad.identity.auth import bootstrap
    from tracecad.identity.db import connect
    from tracecad.lab_runs import receipts
    from tracecad.lab_runs.worker import serving

    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    login = {"email": "owner@example.test", "password": "synthetic passphrase"}
    bootstrap(identity_db, *login.values(), "Owner")
    with connect(identity_db, write=True) as db:
        db.execute("INSERT INTO projects (id,slug,owner_id,state,created_at,updated_at) "
                   "SELECT 'project','amplifier',id,'active',1,1 FROM users")

    def hosted():
        return TestClient(create_app(store, None, identity_db=identity_db, sim_worker=True),
                          base_url="http://localhost", headers={"X-Trace-Request": "1"})

    with serving(store), hosted() as client:
        assert client.post("/api/auth/login", json=login).is_success
        assert client.post(f"{URL}?wait=0", json=request(store)).status_code == 202
    path = rows.folder(store, "amplifier") / "runs.sqlite3"
    assert identity_db.encode() not in path.read_bytes()
    lab_runs.runs_of(store).release()
    lab_runs._runs.pop(lab_runs._root(store))
    with offline(store):
        until(lambda: receipts.pending(store, "amplifier"))
        with hosted():
            until(lambda: not receipts.pending(store, "amplifier"))
    with connect(identity_db) as db:
        jobs = db.execute("SELECT status FROM job_usage").fetchall()
        actual = rows.read(store, "amplifier")[0]
        assert actual["state"] == "done"
        report = lab_results.get_summary(store, "amplifier", actual["result"])
        assert jobs == [{"status": "ready" if report["status"] == "simulated" else "failed"}]
        events = db.execute("SELECT action FROM audit_events WHERE action LIKE 'simulation.%' ORDER BY action").fetchall()
        assert events == [{"action": "simulation.finish"}, {"action": "simulation.start"}]
