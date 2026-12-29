import json

import anyio
import pytest

from tracecad.mcp_server import create_server
from tracecad.store import Store


def call(server, tool, **arguments):
    answer = anyio.run(server.call_tool, tool, arguments)
    return answer[1] if isinstance(answer, tuple) else json.loads(answer[0].text)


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
