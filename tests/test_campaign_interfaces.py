import json
import threading
import time

import anyio
import pytest
from mcp.server.fastmcp.exceptions import ToolError

from tracecad.mcp_server import create_server
from tracecad.store import Store


def call(server, tool, **arguments):
    answer = anyio.run(server.call_tool, tool, arguments)
    return answer[1] if isinstance(answer, tuple) else json.loads(answer[0].text)


def test_batch_tools_discovery_and_validation(tmp_path):
    server = create_server(Store(tmp_path), hosted=True)
    tools = {tool.name: tool for tool in anyio.run(server.list_tools)}
    assert "simulation_campaign_batch" in tools
    assert set(tools["simulation_campaign_status"].inputSchema["properties"]) == {
        "name", "id", "details", "offset", "limit", "filter"
    }
    status_schema = tools["simulation_campaign_status"].inputSchema["properties"]
    assert status_schema["limit"]["maximum"] == 32
    assert status_schema["offset"]["minimum"] == 0
    assert tools["simulation_campaign_batch"].inputSchema["properties"]["action"]["enum"] == ["start", "stop", "resume"]
    with pytest.raises(ToolError):
        call(server, "simulation_campaign_batch", name="demo", action="start", request_id="bad key")
    for arguments in (
        {"action": "start", "request_id": "ok", "revision": "a" * 32,
         "cases": [{"bench": "same"}, {"bench": "same"}]},
        {"action": "stop", "batch_id": "batch-" + "a" * 32, "request_id": "unexpected"},
        {"action": "other"},
    ):
        with pytest.raises(ToolError):
            call(server, "simulation_campaign_batch", name="demo", **arguments)


def batch_project(tmp_path, monkeypatch):
    from tracecad.sim import matrix
    monkeypatch.setattr(matrix, "solver_build", lambda: "fake")
    monkeypatch.setattr(matrix, "matrix_identity", lambda *args, **kwargs: {"fixture": "stable"})
    store = Store(tmp_path)
    project = store.save({"name": "demo", "width": 20, "height": 20, "layers": 2,
                          "components": [{"ref": "R1", "value": "1k", "footprint": "Test:Point",
                                          "x": 4, "y": 5, "pins": {"1": "OUT", "2": "GND"}}],
                          "simulation_spec": {"version": 1, "ground": "GND",
                                              "bindings": {"R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}},
                                              "testbenches": [{"id": "saved", "analysis": "op"}]}}, None)
    return store, project["revision"]


def wait_batch(server, batch_id, states):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        result = call(server, "simulation_campaign_status", name="demo", id=batch_id)
        if result["state"] in states:
            return result
        time.sleep(0.05)
    pytest.fail(f"batch did not reach {states}: {result}")


def test_batch_background_replay_and_paging(tmp_path, monkeypatch):
    from tracecad.sim import service

    store, revision = batch_project(tmp_path, monkeypatch)
    entered, release = threading.Event(), threading.Event()

    def solve(design, settings, allowance):
        entered.set()
        assert release.wait(10)
        return {"status": "simulated", "checks": [{"name": "rail", "status": "fail"}], "settings": settings}

    monkeypatch.setattr(service, "run", solve)
    server = create_server(store, hosted=True)
    args = {"name": "demo", "action": "start", "request_id": "one", "revision": revision}
    started = call(server, "simulation_campaign_batch", **args)
    try:
        assert entered.wait(10)
        assert call(server, "simulation_campaign_batch", **args)["id"] == started["id"]
        with pytest.raises(ToolError):
            call(server, "simulation_campaign_batch", **{**args, "cases": [{"bench": "saved"}]})
    finally:
        release.set()
    result = wait_batch(server, started["id"], {"done", "interrupted", "stale"})
    assert result["state"] == "done" and result["failed"] == 1
    assert result["next_step"] and "owner" not in result
    page = call(server, "simulation_campaign_status", name="demo", id=started["id"], details=True, filter="fail")
    assert len(page["cases"]) == 1
    assert page["cases"][0]["run_id"] and "waveform_available" in page["cases"][0]
    assert page["cases"][0]["result_id"] is not None
    assert page["cases"][0]["waveform_available"] is False
    assert call(server, "simulation_campaign_status", name="demo", id=started["id"], details=True,
                offset=1, limit=1, filter="fail")["cases"] == []
    assert call(server, "simulation_campaign_status", name="demo")["batches"][0]["id"] == started["id"]


def test_batch_reruns_completed_campaigns_without_changing_them(tmp_path, monkeypatch):
    from tracecad import lab_results
    from tracecad.sim import service

    store, revision = batch_project(tmp_path, monkeypatch)
    monkeypatch.setattr(service, "run", lambda design, settings, allowance: {
        "status": "simulated", "checks": [{"name": "rail", "status": "pass"}], "settings": settings})
    server = create_server(store, hosted=True)
    original = []
    for bench in ("extra-a", "extra-b"):
        campaign = call(server, "simulation_campaign_create", name="demo", revision=revision,
                        extra_benches=[{"id": bench, "analysis": "op"}])
        original.append(call(server, "simulation_campaign_run", name="demo", id=campaign["id"]))
    assert all(campaign["status"] == "pass" for campaign in original)
    args = {"name": "demo", "action": "start", "campaign_ids": [item["id"] for item in original]}
    first = call(server, "simulation_campaign_batch", request_id="rerun-1", **args)
    done = wait_batch(server, first["id"], {"done", "interrupted", "stale"})
    assert done["state"] == "done" and done["passed"] == 4
    queries = []
    read_rows = lab_results.read_rows

    def counted(path, statement, values=(), timeout=1):
        queries.append((statement, values))
        return read_rows(path, statement, values, timeout)

    monkeypatch.setattr(lab_results, "read_rows", counted)
    page = call(server, "simulation_campaign_status", name="demo", id=first["id"], details=True)
    assert len(page["cases"]) == 4
    assert len(queries) == 1 and len(queries[0][1]) == 4
    second = call(server, "simulation_campaign_batch", request_id="rerun-2", **args)
    assert second["id"] != first["id"]
    assert wait_batch(server, second["id"], {"done", "interrupted", "stale"})["state"] == "done"
    for campaign in original:
        assert call(server, "simulation_campaign_status", name="demo", id=campaign["id"]) == campaign


def test_expired_batch_replay_remains_a_receipt(tmp_path, monkeypatch):
    from tracecad.sim import batch_ledger, service

    store, revision = batch_project(tmp_path, monkeypatch)
    monkeypatch.setattr(batch_ledger, "MAX_CLOSED", 1)
    monkeypatch.setattr(service, "run", lambda design, settings, allowance: {
        "status": "simulated", "checks": [{"name": "rail", "status": "pass"}], "settings": settings})
    server = create_server(store, hosted=True)
    args = {"name": "demo", "action": "start", "revision": revision}
    first = call(server, "simulation_campaign_batch", request_id="first", **args)
    assert wait_batch(server, first["id"], {"done", "interrupted", "stale"})["state"] == "done"
    second = call(server, "simulation_campaign_batch", request_id="second", **args)
    assert wait_batch(server, second["id"], {"done", "interrupted", "stale"})["state"] == "done"
    receipt = call(server, "simulation_campaign_batch", request_id="first", **args)
    assert receipt["id"] == first["id"] and receipt["state"] == "expired"
    assert "new" in receipt["next_step"].lower()
    with pytest.raises(ToolError, match="conflict"):
        call(server, "simulation_campaign_batch", request_id="first", cases=[{"bench": "saved"}], **args)
    with pytest.raises(ToolError, match="expired"):
        call(server, "simulation_campaign_status", name="demo", id=first["id"], details=True)


def test_waveform_availability_reads_summary_and_tolerates_eviction(tmp_path, monkeypatch):
    from tracecad import lab_results

    store, revision = batch_project(tmp_path, monkeypatch)
    report = {"status": "simulated", "x": [0, 1], "traces": [{"name": "v(out)", "values": [1, 2]}]}
    result_id = lab_results.remember(store, "demo", revision, "agent", json.dumps(report))
    empty = lab_results.remember(store, "demo", revision, "agent", json.dumps({"status": "blocked"}))
    calls = []
    authorizations = []
    read_rows = lab_results.read_rows
    evidence_dir = store.evidence_dir

    def evidence(name):
        authorizations.append(name)
        return evidence_dir(name)

    def counted(path, statement, values=(), timeout=1):
        calls.append((statement, values))
        return read_rows(path, statement, values, timeout)

    monkeypatch.setattr(lab_results, "read_rows", counted)
    monkeypatch.setattr(store, "evidence_dir", evidence)
    assert lab_results.waveform_ids(store, "demo", [result_id, empty, "missing"]) == {result_id}
    assert len(calls) == 1 and len(calls[0][1]) == 3
    assert authorizations == ["demo"]
    assert "report" not in calls[0][0].lower()
    assert lab_results.waveform_ids(store, "demo", []) == set()
    assert len(calls) == 1
    with pytest.raises(ValueError):
        lab_results.waveform_ids(store, "demo", ["x"] * 33)


def test_batch_status_rejects_bad_ids_and_pages_before_opening_ledger(monkeypatch):
    from tracecad.sim import batch_ledger, batch_tools

    def unexpected(*args, **kwargs):
        pytest.fail("invalid status request opened a ledger")

    monkeypatch.setattr(batch_ledger, "ledger", unexpected)
    for options in ({"id": "batch-invalid"}, {"id": "not-a-campaign"},
                    {"id": "batch-" + "a" * 32, "offset": 1},
                    {"details": True}, {"id": "batch-" + "a" * 32, "details": True, "limit": 33}):
        with pytest.raises(ValueError):
            batch_tools.status(None, "demo", **options)


def test_batch_stop_and_resume(tmp_path, monkeypatch):
    from tracecad.sim import service

    store, revision = batch_project(tmp_path, monkeypatch)
    entered, release = threading.Event(), threading.Event()

    def solve(design, settings, allowance):
        entered.set()
        assert release.wait(10)
        return {"status": "simulated", "checks": [{"name": "rail", "status": "pass"}], "settings": settings}

    monkeypatch.setattr(service, "run", solve)
    server = create_server(store, hosted=True)
    started = call(server, "simulation_campaign_batch", name="demo", action="start", request_id="stop", revision=revision)
    try:
        assert entered.wait(10)
        call(server, "simulation_campaign_batch", name="demo", action="stop", batch_id=started["id"])
    finally:
        release.set()
    stopped = wait_batch(server, started["id"], {"stopped", "interrupted", "done"})
    assert stopped["state"] == "stopped"
    call(server, "simulation_campaign_batch", name="demo", action="resume", batch_id=started["id"])
    assert wait_batch(server, started["id"], {"done", "interrupted", "stale"})["state"] == "done"


def test_batch_hosted_effective_permissions(identity_db, tmp_path, monkeypatch):
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.db import connect, now
    from tracecad.identity.scoped_store import ScopedStore
    from tracecad.lab_runs import runs_of
    from tracecad.sim import service

    source, _ = batch_project(tmp_path / "source", monkeypatch)
    design = source.inspect("demo")["design"]
    design["simulation_spec"]["testbenches"].append({"id": "second", "analysis": "op"})
    stamp = now()
    with connect(identity_db, write=True) as conn:
        for user in ("owner", "editor"):
            conn.execute("""INSERT INTO users (id,email,email_normalized,display_name,password_hash,
                         site_role,status,created_at,updated_at)
                         VALUES (%s,%s,%s,%s,'hash','member','active',%s,%s)""",
                         (user, f"{user}@example.com", f"{user}@example.com", user, stamp, stamp))
        conn.execute("INSERT INTO oauth_clients VALUES ('client','Client','[]',%s)", (stamp,))
        conn.execute("INSERT INTO oauth_grants VALUES ('grant','editor','client','https://localhost/mcp','mcp',%s,NULL)",
                     (stamp,))
    store = ScopedStore(Store(tmp_path / "hosted"))
    with bind(Principal(identity_db, "owner", "member", "web")):
        revision = store.save(design, None)["revision"]
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE projects SET general_access='viewer' WHERE slug='demo'")
    principal = Principal(identity_db, "editor", "member", "mcp", grant_id="grant")
    server = create_server(store, hosted=True)
    with bind(principal):
        assert call(server, "simulation_campaign_status", name="demo")["batches"] == []
        with pytest.raises(ToolError, match="insufficient project permissions"):
            call(server, "simulation_campaign_batch", name="demo", action="start",
                 request_id="viewer", revision=revision)
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE projects SET general_access='editor' WHERE slug='demo'")
    entered, release = threading.Event(), threading.Event()

    def solve(design, settings, allowance):
        entered.set()
        assert release.wait(10)
        return {"status": "simulated", "checks": [{"name": "rail", "status": "pass"}], "settings": settings}

    monkeypatch.setattr(service, "run", solve)
    runs_of(store).places = 1
    with bind(principal):
        started = call(server, "simulation_campaign_batch", name="demo", action="start",
                       request_id="editor", revision=revision)
        try:
            assert entered.wait(10)
            with connect(identity_db, write=True) as conn:
                conn.execute("UPDATE projects SET general_access='viewer' WHERE slug='demo'")
            assert call(server, "simulation_campaign_status", name="demo", id=started["id"])["id"] == started["id"]
            for action in ("stop", "resume"):
                with pytest.raises(ToolError, match="insufficient project permissions"):
                    call(server, "simulation_campaign_batch", name="demo", action=action, batch_id=started["id"])
            with connect(identity_db, write=True) as conn:
                conn.execute("UPDATE projects SET general_access='editor' WHERE slug='demo'")
                conn.execute("UPDATE oauth_grants SET revoked_at=%s WHERE id='grant'", (now(),))
        finally:
            release.set()
        result = wait_batch(server, started["id"], {"interrupted", "done", "stale"})
        assert result["state"] == "interrupted" and result["remaining"] >= 1


def test_campaign_actual_scheduler_reopens_missing_cases(tmp_path, monkeypatch):
    from tracecad.sim import matrix, service

    monkeypatch.setattr(matrix, "solver_build", lambda: "fake")
    store = Store(tmp_path)
    bench = {"id": "saved", "analysis": "op"}
    project = store.save({"name": "demo", "width": 20, "height": 20, "layers": 2,
                          "components": [{"ref": "R1", "value": "1k", "footprint": "Test:Point",
                                          "x": 4, "y": 5, "pins": {"1": "OUT", "2": "GND"}}],
                          "simulation_spec": {"version": 1, "ground": "GND",
                                              "bindings": {"R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}},
                                              "testbenches": [bench]}}, None)

    def solve(design, settings, allowance):
        assert design["simulation_spec"]["bindings"]["R1"]["digest"]
        status = "fail" if settings["bench"] == "extra31" else "pass"
        return {"status": "simulated", "checks": [{"name": "rail", "status": status}], "settings": settings}

    monkeypatch.setattr(service, "run", solve)
    server = create_server(store, hosted=True)
    saved = call(server, "simulation_campaign_create", name="demo", revision=project["revision"],
                 extra_benches=[dict(bench, id=f"extra{i}") for i in range(32)])
    args = {"id": saved["id"], "name": "demo"}
    first = call(server, "simulation_campaign_run", **args)
    assert first["completed"] == 32 and first["status"] == "incomplete"
    assert first["cases"][-1]["status"] == "missing"
    second = call(server, "simulation_campaign_run", **args)
    assert second["status"] == "fail"
    assert second["cases"][-1]["checks"][0]["status"] == "fail"
    assert store.inspect("demo")["revision"] == project["revision"]
    assert call(server, "simulation_campaign_status", **args) == second
    with pytest.raises(Exception, match="limit"):
        call(server, "simulation_campaign_run", limit=33, **args)
