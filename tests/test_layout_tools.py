import json

import anyio
import pytest
from mcp.server.fastmcp.exceptions import ToolError

from tracecad.jobs import Jobs
from tracecad.mcp_server import create_server
from tracecad.store import Store


def call(server, tool, **arguments):
    result = anyio.run(server.call_tool, tool, arguments)
    return result[1] if isinstance(result, tuple) else json.loads(result[0].text)


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    library = tmp_path / "X.pretty"
    library.mkdir()
    (library / "Y.kicad_mod").write_text(
        '(footprint "Y" (layer "F.Cu") '
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))'
    )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path))
    store = Store(tmp_path)
    server = create_server(store)
    part = {"ref": "J1", "value": "Test", "footprint": "X:Y", "x": 5, "y": 5, "pins": {"1": "A"}}
    design = {"name": "test", "width": 20, "height": 20, "layers": 4,
              "components": [part, dict(part, ref="J2", x=10)]}
    return server, store, design


def test_resizing_keeps_components_and_history(workspace):
    server, store, design = workspace
    original = call(server, "project_create", design=design)
    revision = original["revision"]
    saved = call(server, "pcb_board", name="test", expected=revision, width=30, height=25)
    assert saved["design"]["components"] == original["design"]["components"]
    assert saved["design"]["width"] == 30
    assert saved["history"] == [saved["revision"], revision]
    assert store.inspect("test", revision)["design"] == original["design"]
    with pytest.raises(ToolError, match="conflict"):
        call(server, "pcb_board", name="test", expected=revision, width=40)
    with pytest.raises(ToolError):
        call(server, "pcb_board", name="test", expected=saved["revision"])
    design = saved["design"]
    design["autoroute"] = True
    design["routing"] = {"fingerprint": "0" * 64, "segments": [], "vias": []}
    routed = store.save(design, saved["revision"])
    with pytest.raises(ToolError, match="own copper"):
        call(server, "pcb_board", name="test", expected=routed["revision"], layers=2)


def test_an_agent_can_route_without_probing(workspace):
    server, _, design = workspace
    rules = call(server, "pcb_capabilities")
    assert rules["pending_jobs"] == {"limit": 8, "per": "project"}
    edits = rules["checked_edits"]
    assert edits["tool"] == "pcb_edit_check"
    assert edits["repair"]["max_pads"] > rules["automatic_router"]["max_pads"]
    assert edits["repair"]["max_selected_pads"] < edits["repair"]["max_pads"]
    assert edits["apply"] == "pcb_route_apply"
    assert call(server, "footprint_geometry", footprints=["X:Y"])["footprints"][0]["usable"]
    for footprints in ([], ["X:Y"] * 33):
        with pytest.raises(ToolError):
            call(server, "footprint_geometry", footprints=footprints)
    saved = call(server, "project_create", design=design)
    geometry = call(server, "pcb_geometry", name="test", refs=["J1", "J2"])
    assert geometry["revision"] == saved["revision"]
    pads = [(component["pads"][0]["x"], component["pads"][0]["y"]) for component in geometry["components"]]
    result = call(server, "pcb_route_check", name="test", expected=saved["revision"], upsert=[], remove=[],
                  routing={"segments": [["A", *pads[0], *pads[1], "F.Cu"]], "vias": []})
    assert result["status"] != "rejected"


def test_copper_readback_is_bound_to_the_generated_revision(workspace):
    import hashlib

    server, store, design = workspace
    design["autoroute"] = True
    saved = call(server, "project_create", design=design)
    revision = saved["revision"]
    assert "copper" not in call(server, "pcb_geometry", name="test")
    result = call(server, "pcb_geometry", name="test", revision=revision, include_copper=True)
    assert result["revision"] == revision
    data = (store.source("test", revision) / "board.kicad_pcb").read_bytes()
    assert result["copper"]["board_sha256"] == hashlib.sha256(data).hexdigest()
    assert result["copper"]["tracks"]
    assert all(track["width_mm"] > 0 for track in result["copper"]["tracks"])


def test_copper_readback_includes_generated_vias(workspace, monkeypatch):
    from tracecad import layout_geometry

    server, store, design = workspace
    revision = call(server, "project_create", design=design)["revision"]
    routing = {"segments": [["A", 5, 5, 6.5, 5, "F.Cu"], ["A", 6.5, 5, 8.5, 5, "B.Cu"],
                            ["A", 8.5, 5, 10, 5, "F.Cu"]],
               "vias": [["A", 6.5, 5], ["A", 8.5, 5]]}
    candidate = call(server, "pcb_route_check", name="test", expected=revision, upsert=[], remove=[], routing=routing)
    assert candidate["status"] != "rejected"
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args, **kwargs: {"status": "ready", "findings": []})
    assert Jobs(store).run_once()
    saved = call(server, "pcb_route_apply", name="test", expected=revision, id=candidate["id"])
    result = call(server, "pcb_geometry", name="test", revision=saved["revision"], include_copper=True)
    assert result["copper"] == json.loads(json.dumps(
        layout_geometry.copper(store.source("test", saved["revision"]) / "board.kicad_pcb")
    ))
    vias = result["copper"]["vias"]
    assert len(vias) == 2
    assert {tuple(via["at_mm"]) for via in vias} == {(6.5, 5.0), (8.5, 5.0)}
    assert all(via["id"] and via["net"] == "A" and via["diameter_mm"] > via["drill_mm"] > 0 for via in vias)


def test_export_includes_revision_and_refuses_two_layers(workspace):
    server, _, design = workspace
    saved = call(server, "project_create", design=design)
    exported = call(server, "pcb_route_export", name="test")
    assert exported["revision"] == saved["revision"]
    assert exported["format"] == "specctra-dsn"
    assert "(pcb " in exported["dsn"]
    changed = call(server, "pcb_board", name="test", expected=saved["revision"], layers=2)
    with pytest.raises(ToolError):
        call(server, "pcb_route_export", name="test", revision=changed["revision"])


@pytest.mark.parametrize("field", ["width", "height"])
@pytest.mark.parametrize("value", [True, "30", -1, 0, 2001, float("nan"), float("inf")])
def test_invalid_board_dimensions_do_not_move_head(workspace, field, value):
    server, store, design = workspace
    revision = call(server, "project_create", design=design)["revision"]
    with pytest.raises(ToolError):
        call(server, "pcb_board", name="test", expected=revision, **{field: value})
    assert store.inspect("test")["revision"] == revision


def test_duplicate_footprints_are_returned_once_in_request_order(workspace, monkeypatch):
    from tracecad import layout_geometry

    server, _, _ = workspace
    original = layout_geometry.footprint
    seen = []

    def count(identifier):
        seen.append(identifier)
        return original(identifier)

    monkeypatch.setattr(layout_geometry, "footprint", count)
    requested = ["X:Y", "X:missing", "X:Y"] + ["X:missing"] * 29
    result = call(server, "footprint_geometry", footprints=requested)
    assert [item["footprint"] for item in result["footprints"]] == ["X:Y", "X:missing"]
    assert seen == ["X:Y", "X:missing"]


def test_footprint_symlink_outside_library_is_refused(workspace, tmp_path):
    server, _, _ = workspace
    outside = tmp_path.parent / (tmp_path.name + "-outside.kicad_mod")
    outside.write_text((tmp_path / "X.pretty" / "Y.kicad_mod").read_text())
    (tmp_path / "X.pretty" / "Outside.kicad_mod").symlink_to(outside)
    result = call(server, "footprint_geometry", footprints=["X:Outside"])["footprints"][0]
    assert result == {"footprint": "X:Outside", "usable": False, "reason": "Footprint path escapes library root"}


def test_resize_marks_checked_copper_stale_and_keeps_history(workspace, monkeypatch):
    server, store, design = workspace
    revision = call(server, "project_create", design=design)["revision"]
    routing = {"segments": [["A", 5, 5, 10, 5, "F.Cu"]], "vias": []}
    candidate = call(server, "pcb_route_check", name="test", expected=revision, upsert=[], remove=[], routing=routing)
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args, **kwargs: {"status": "ready", "findings": []})
    assert Jobs(store).run_once()
    routed = call(server, "pcb_route_apply", name="test", expected=revision, id=candidate["id"])
    with pytest.raises(ToolError, match="own copper"):
        call(server, "pcb_board", name="test", expected=routed["revision"], layers=2)
    assert store.inspect("test")["revision"] == routed["revision"]
    resized = call(server, "pcb_board", name="test", expected=routed["revision"], width=30)
    assert any(item["code"] == "routing_stale" for item in resized["findings"])
    old_copper = call(server, "pcb_geometry", name="test", revision=routed["revision"], include_copper=True)["copper"]
    new_copper = call(server, "pcb_geometry", name="test", revision=resized["revision"], include_copper=True)["copper"]
    assert old_copper["tracks"]
    assert new_copper["board_sha256"] != old_copper["board_sha256"]
    assert new_copper["tracks"] != old_copper["tracks"]
    assert store.inspect("test", routed["revision"])["design"]["routing"]["segments"] == routing["segments"]
    with pytest.raises(ToolError, match="own copper"):
        call(server, "pcb_board", name="test", expected=resized["revision"], layers=2)
    assert store.inspect("test")["revision"] == resized["revision"]
