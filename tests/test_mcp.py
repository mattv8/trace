import json
import sys
import types

import anyio
import pytest

from tracecad.store import Store


@pytest.fixture
def server(tmp_path, monkeypatch):
    def generate(design, destination):
        (destination / "design.json").write_text(json.dumps(design))
        for name in ("board.kicad_pro", "board.kicad_sch", "board.kicad_pcb"):
            (destination / name).write_text(name)
        return []

    monkeypatch.setitem(sys.modules, "tracecad.engine", types.SimpleNamespace(generate=generate))
    from tracecad.mcp_server import create_server

    return create_server(Store(tmp_path))


def call(server, tool_name, **arguments):
    async def invoke():
        result = await server.call_tool(tool_name, arguments)
        if isinstance(result, tuple):
            structured = result[1]
            return structured.get("result", structured)
        if isinstance(result, dict):
            return result
        return json.loads(result[0].text)
    return anyio.run(invoke)


def test_project_and_schematic_cas(server):
    design = {"name": "test", "components": [{"ref": "R1", "pins": {"1": "GND"}}]}
    created = call(server, "project_create", design=design)
    revision = created["revision"]
    assert call(server, "project_snapshot", name="test") == revision
    changed = call(server, "schematic_apply", name="test", expected=revision,
                   upsert=[{"ref": "R1", "pins": {"2": "VCC"}}], remove=[])
    assert changed["design"]["components"] == [{"ref": "R1", "pins": {"2": "VCC"}}]
    assert "VCC" in call(server, "project_diff", name="test", before=revision, after=changed["revision"])
    with pytest.raises(Exception, match="conflict"):
        call(server, "pcb_route", name="test", expected=revision)
    restored = call(server, "project_restore", name="test", revision=revision, expected=changed["revision"])
    assert restored["design"] == design


def test_tools_jobs_and_catalog(server):
    result = call(server, "project_create", design={"name": "demo", "components": []})
    job = call(server, "schematic_validate", name="demo", revision=result["revision"])
    assert job["kind"] == "checks"
    assert call(server, "job_status", name="demo", id=job["id"])["status"] == "queued"
    assert call(server, "component_inspect", mpn="AQY212S")["mpn"] == "AQY212S"
    assert call(server, "preview_open", name="demo") == "http://127.0.0.1:8300/#/projects/demo"


def test_failed_layout_job_guides_agent_without_modifying_evidence(server, monkeypatch):
    from tracecad.jobs import Jobs

    report = {"kind": "checks", "revision": "original", "status": "failed",
              "findings": [{"severity": "error", "code": "unconnected_items",
                            "message": "Missing connection between items"}]}
    monkeypatch.setattr(Jobs, "get", lambda *_: report)
    result = call(server, "job_status", name="demo", id="job")
    assert "pcb_validate" in result["next_step"]
    assert "job_status" in result["next_step"]
    assert "next_step" not in report
    assert result["findings"] == report["findings"]
    report.update(status="ready", findings=[])
    assert call(server, "job_status", name="demo", id="job") == report


def test_edit_trace_and_notes(server, monkeypatch):
    initial = call(server, "project_create", design={
        "name": "demo", "components": [
            {"ref": "R1", "pins": {"1": "GND", "2": "VCC"}},
            {"ref": "R2", "pins": {"1": "GND", "2": ""}},
        ],
    })
    revision = initial["revision"]
    assert call(server, "project_list")[0]["revision"] == revision
    assert call(server, "project_inspect", name="demo")["revision"] == revision
    assert call(server, "schematic_read", name="demo")["name"] == "demo"
    assert call(server, "pcb_read", name="demo")["name"] == "demo"
    assert call(server, "schematic_trace_net", name="demo", net="") == []
    assert call(server, "schematic_trace_net", name="demo", net="GND") == [
        {"ref": "R1", "pin": "1"}, {"ref": "R2", "pin": "1"},
    ]
    changed = call(server, "schematic_apply", name="demo", expected=revision, upsert=[], remove=["R2"])
    placed = call(server, "pcb_place", name="demo", expected=changed["revision"], ref="R1", x=1, y=2, rotation=90)
    assert placed["design"]["components"][0]["rotation"] == 90
    routed = call(server, "pcb_route", name="demo", expected=placed["revision"])
    assert routed["design"]["autoroute"] is True
    recorded = call(server, "project_record", name="demo", expected=routed["revision"], note="Selected R1")
    assert recorded["design"]["notes"] == ["Selected R1"]
    with pytest.raises(Exception, match="unknown reference"):
        call(server, "schematic_apply", name="demo", expected=recorded["revision"], upsert=[], remove=["R2"])
    with pytest.raises(Exception, match="unknown component"):
        call(server, "pcb_place", name="demo", expected=recorded["revision"], ref="R2", x=1, y=2, rotation=0)
    monkeypatch.setenv("TRACE_URL", "https://example.test/trace/")
    assert call(server, "preview_open", name="demo") == "https://example.test/trace/#/projects/demo"


def test_jobs_and_component_evidence(server):
    project = call(server, "project_create", design={"name": "demo", "components": []})
    revision = project["revision"]
    for tool, kind in (("pcb_validate", "checks"), ("preview_generate", "preview"), ("manufacturing_export", "manufacturing")):
        assert call(server, tool, name="demo", revision=revision)["kind"] == kind
    assert call(server, "component_search", query="AQY212S")[0]["mpn"] == "AQY212S"
    assert call(server, "component_verify", mpn="AQY212S")["verified"] is False
    with pytest.raises(Exception, match="not found"):
        call(server, "component_inspect", mpn="not-a-part")
    assert isinstance(call(server, "simulation_run", name="demo"), dict)
