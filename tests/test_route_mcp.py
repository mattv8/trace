import json

import anyio
import pytest
from mcp.server.fastmcp.exceptions import ToolError

from tracecad.cli import example
from tracecad.jobs import Jobs
from tracecad.mcp_server import create_server
from tracecad.store import Store


def call(server, tool, **arguments):
    result = anyio.run(server.call_tool, tool, arguments)
    return result[1] if isinstance(result, tuple) else json.loads(result[0].text)


@pytest.fixture
def board(tmp_path, monkeypatch):
    library = tmp_path / "X.pretty"
    library.mkdir()
    (library / "Y.kicad_mod").write_text(
        '(footprint "Y" (layer "F.Cu") '
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))'
    )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path))
    store = Store(tmp_path)
    pad = {"ref": "J1", "value": "Test", "footprint": "X:Y", "x": 5, "y": 5, "pins": {"1": "A"}}
    head = store.save({"name": "test", "width": 20, "height": 20, "layers": 4,
                       "components": [pad]}, None)
    request = {"name": "test", "expected": head["revision"], "upsert": [dict(pad, ref="J2", x=10)],
               "remove": [], "routing": {"segments": [["A", 5, 5, 10, 5, "F.Cu"]], "vias": []}}
    return store, create_server(store, hosted=True), request


def test_invalid_copper_never_queues_an_autoroute(board):
    store, server, request = board
    request["routing"]["segments"][0][0] = "UNKNOWN"
    rejected = call(server, "pcb_route_check", **request)
    assert rejected["status"] == "rejected"
    assert any(f["code"] == "invalid_routing" for f in rejected["findings"])
    assert store.inspect("test")["jobs"] == []
    assert store.inspect("test")["history"] == [request["expected"]]


def test_outline_and_constraints_are_checked_with_component_edits(board, monkeypatch):
    store, server, request = board
    request["upsert"].append(dict(request["upsert"][0], ref="J3", x=15, pins={"1": "GND"}))
    request.update(width=30, height=25, keepouts=[{"x": 20, "y": 15, "width": 2, "height": 2}],
                   plane_cutouts=[{"x": 23, "y": 15, "width": 2, "height": 2}])
    job = call(server, "pcb_route_check", **request)
    assert "id" in job, [f for f in job["findings"] if f["severity"] == "error"]
    assert store.inspect("test")["history"] == [request["expected"]]
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args, **kwargs: {"status": "ready", "findings": []})
    assert Jobs(store).run_once()
    saved = call(server, "pcb_route_apply", name="test", expected=request["expected"], id=job["id"])
    assert (saved["design"]["width"], saved["design"]["height"]) == (30, 25)
    assert saved["design"]["constraints"]["keepouts"] == request["keepouts"]
    assert saved["design"]["constraints"]["plane_cutouts"] == request["plane_cutouts"]
    assert saved["design"]["components"][1]["ref"] == "J2"
    request.update(expected=saved["revision"], upsert=[], keepouts=[])
    del request["plane_cutouts"]
    job = call(server, "pcb_route_check", **request)
    assert Jobs(store).run_once()
    updated = call(server, "pcb_route_apply", name="test", expected=saved["revision"], id=job["id"])
    assert updated["design"]["constraints"]["keepouts"] == []
    assert updated["design"]["constraints"]["plane_cutouts"] == saved["design"]["constraints"]["plane_cutouts"]


def test_checked_project_footprint_replacement_and_clear(board, monkeypatch):
    from test_project_footprint_board import design

    store, server, request = board
    definitions = design()["project_footprints"]
    request["project_footprints"] = definitions
    request["upsert"][0]["footprint"] = "Project:part"
    job = call(server, "pcb_route_check", **request)
    assert job["status"] == "queued", job
    assert store.inspect("test")["history"] == [request["expected"]]
    with pytest.raises(ToolError):
        call(server, "pcb_route_apply", name="test", expected=request["expected"], id=job["id"])
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args, **kwargs: {"status": "ready", "findings": []})
    assert Jobs(store).run_once()
    saved = call(server, "pcb_route_apply", name="test", expected=request["expected"], id=job["id"])
    assert saved["design"]["project_footprints"] == definitions
    assert saved["design"]["components"][1]["footprint"] == "Project:part"
    base = {"name": "test", "expected": saved["revision"], "upsert": [], "remove": [],
            "routing": request["routing"]}
    kept = call(server, "pcb_route_check", **base)
    assert Jobs(store).run_once()
    saved = call(server, "pcb_route_apply", name="test", expected=saved["revision"], id=kept["id"])
    assert saved["design"]["project_footprints"] == definitions
    base.update(expected=saved["revision"], upsert=[dict(request["upsert"][0], footprint="X:Y")],
                project_footprints={})
    cleared = call(server, "pcb_route_check", **base)
    assert Jobs(store).run_once()
    saved = call(server, "pcb_route_apply", name="test", expected=saved["revision"], id=cleared["id"])
    assert not saved["design"].get("project_footprints")


def test_checked_project_footprint_invalid_never_publishes(board):
    store, server, request = board
    request["project_footprints"] = {"part": {"source": "incomplete"}}
    rejected = call(server, "pcb_route_check", **request)
    assert rejected["status"] == "rejected"
    assert any(f["severity"] == "error" for f in rejected["findings"])
    assert store.inspect("test")["history"] == [request["expected"]]
    assert store.inspect("test")["jobs"] == []


def test_saved_copper_requires_resubmission_after_resize(board, monkeypatch):
    store, server, request = board
    job = call(server, "pcb_route_check", **request)
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args, **kwargs: {"status": "ready", "findings": []})
    assert Jobs(store).run_once()
    saved = call(server, "pcb_route_apply", name="test", expected=request["expected"], id=job["id"])
    rejected = call(server, "pcb_route_check", name="test", expected=saved["revision"],
                    upsert=[], remove=[], width=30)
    assert rejected["status"] == "rejected"
    assert any(f["code"] == "routing_stale" and "resubmit" in f["message"].lower()
               for f in rejected["findings"])
    assert store.inspect("test")["history"] == saved["history"]


@pytest.mark.parametrize("layers", [2, 4])
def test_unrouted_outline_candidate_waits_for_native_checks(board, monkeypatch, layers):
    store, server, _ = board
    original = store.inspect("test")
    if layers == 2:
        design = {**original["design"], "layers": 2}
        original = store.save(design, original["revision"])
    job = call(server, "pcb_route_check", name="test", expected=original["revision"],
               upsert=[], remove=[], width=30, keepouts=[], plane_cutouts=[])
    with pytest.raises(ToolError):
        call(server, "pcb_route_apply", name="test", expected=original["revision"], id=job["id"])
    assert store.inspect("test")["history"] == original["history"]
    monkeypatch.setattr("tracecad.jobs.run_job",
                        lambda *args, **kwargs: {"status": "failed", "findings": []})
    assert Jobs(store).run_once()
    with pytest.raises(ToolError):
        call(server, "pcb_route_apply", name="test", expected=original["revision"], id=job["id"])
    assert store.inspect("test")["history"] == original["history"]


@pytest.mark.parametrize("layers", [2, 4])
def test_non_explicit_outline_edit_publishes_exactly_the_checked_sources(board, monkeypatch, layers):
    store, server, _ = board
    prior = store.inspect("test")
    head = store.save({**prior["design"], "layers": layers}, prior["revision"])["revision"]
    job = call(server, "pcb_route_check", name="test", expected=head, upsert=[], remove=[], width=32)
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args: {"status": "ready", "findings": []})
    assert Jobs(store).run_once()
    result = call(server, "pcb_route_apply", name="test", expected=head, id=job["id"])
    assert result["design"]["width"] == 32
    assert result["design"]["layers"] == layers
    saved = store.source("test", result["revision"])
    checked = store.job_dir("test", job["id"]) / "candidate"
    assert (saved / "board.kicad_pcb").read_bytes() == (checked / "board.kicad_pcb").read_bytes()


def test_multiple_invalid_copper_problems_are_returned_without_a_job(board):
    store, server, request = board
    request["routing"]["segments"] = [["UNKNOWN", 5, 5, 10, 5, "F.Cu"],
                                      ["A", 5, 5, 5, 5, "F.Cu"]]
    rejected = call(server, "pcb_route_check", **request)
    assert rejected["status"] == "rejected"
    assert any("Segment 0" in f["message"] for f in rejected["findings"])
    assert any("Segment 1" in f["message"] for f in rejected["findings"])
    assert store.inspect("test")["jobs"] == []


def test_only_checked_copper_can_replace_the_expected_head(board, monkeypatch):
    store, server, request = board
    job = call(server, "pcb_route_check", **request)
    apply = {"name": "test", "expected": request["expected"], "id": job["id"]}
    with pytest.raises(ToolError):
        call(server, "pcb_route_apply", **apply)
    assert store.inspect("test")["history"] == [request["expected"]]
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args, **kwargs: {"status": "ready", "findings": []})
    assert Jobs(store).run_once()
    assert store.inspect("test")["history"] == [request["expected"]]
    assert store.inspect("test")["jobs"] == []
    saved = call(server, "pcb_route_apply", **apply)
    assert saved["history"] == [saved["revision"], request["expected"]]
    assert saved["design"]["components"][1]["ref"] == "J2"
    assert saved["design"]["routing"]["segments"] == request["routing"]["segments"]
    with pytest.raises(ToolError, match="revision conflict"):
        call(server, "pcb_route_apply", **apply)
    with pytest.raises(ToolError, match="revision conflict"):
        call(server, "pcb_route_check", **request)
    assert store.inspect("test")["history"] == saved["history"]


def test_mixed_widths_round_trip_through_candidate_and_native_board(board, monkeypatch):
    store, server, request = board
    request["routing"] = {"segments": [["A", 5, 5, 9, 5, "F.Cu", 0.8],
                                       ["A", 9, 5, 10, 5, "F.Cu", 0.2]], "vias": []}
    candidate = call(server, "pcb_route_check", **request)
    assert candidate["status"] != "rejected"
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args, **kwargs: {"status": "ready", "findings": []})
    assert Jobs(store).run_once()
    saved = call(server, "pcb_route_apply", name="test", expected=request["expected"], id=candidate["id"])
    copper = call(server, "pcb_geometry", name="test", revision=saved["revision"], include_copper=True)["copper"]
    assert {track["width_mm"] for track in copper["tracks"]} == {0.2, 0.8}
    assert saved["design"]["routing"]["segments"] == request["routing"]["segments"]
    updated = {**request["routing"], "segments": [list(segment) for segment in request["routing"]["segments"]]}
    updated["segments"][0][-1] = 0.6
    next_job = call(server, "pcb_route_check", name="test", expected=saved["revision"], upsert=[], remove=[],
                    routing=updated)
    assert Jobs(store).run_once()
    changed = call(server, "pcb_route_apply", name="test", expected=saved["revision"], id=next_job["id"])
    new_copper = call(server, "pcb_geometry", name="test", revision=changed["revision"], include_copper=True)["copper"]
    assert new_copper["board_sha256"] != copper["board_sha256"]
    assert {track["width_mm"] for track in new_copper["tracks"]} == {0.2, 0.6}
    assert call(server, "pcb_geometry", name="test", revision=saved["revision"], include_copper=True)["copper"] == copper


def test_wide_track_clearance_reports_index_and_width(board):
    _, server, request = board
    request["routing"]["segments"] = [["A", 5, 5, 10, 5, "F.Cu", 10.0]]
    rejected = call(server, "pcb_route_check", **request)
    assert rejected["status"] == "rejected"
    assert any(item.get("segment_index") == 0 and item.get("width_mm") == 10.0
               for item in rejected["findings"])


@pytest.mark.parametrize("width", [0.19, 10.01, float("nan"), True])
def test_invalid_numeric_width_is_rejected_before_publication(board, width):
    store, server, request = board
    request["routing"]["segments"][0].append(width)
    rejected = call(server, "pcb_route_check", **request)
    assert rejected["status"] == "rejected"
    assert store.inspect("test")["revision"] == request["expected"]
    assert store.inspect("test")["jobs"] == []


@pytest.mark.parametrize("reviewed", [True, False])
def test_checked_board_edit_keeps_project_footprint_review_open(tmp_path, monkeypatch, reviewed):
    from test_project_footprint_board import design

    store = Store(tmp_path)
    data = design()
    if reviewed:
        data["evidence"] = [{"id": "footprint-part", "category": "decision", "text": "Matched",
                             "source": "Maker drawing, p.1", "status": "resolved"}]
    prior = store.save(data, None)
    server = create_server(store)
    target = {"name": prior["name"], "expected": prior["revision"]}
    job = call(server, "pcb_route_check", **target, upsert=[], remove=[], width=32)
    assert job["status"] == "queued", job["findings"]
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args: {"status": "ready", "findings": []})
    assert Jobs(store).run_once()
    saved = call(server, "pcb_route_apply", **target, id=job["id"])
    assert saved["design"]["width"] == 32
    assert any(f["code"] == "footprint_review" for f in saved["findings"])
    if reviewed:
        assert saved["design"]["evidence"][0]["status"] == "open"


def test_failed_measurement_blocks_manufacturing_but_allows_a_checked_repair(board, monkeypatch):
    from tracecad.fabrication import _finding_reasons

    store, server, request = board
    failure = {"id": "startup", "category": "measurement", "status": "resolved",
               "text": "Too high", "source": "Scope 1", "result": "fail"}
    before = store.inspect("test")
    failed = store.save({**before["design"], "evidence": [failure]}, before["revision"])
    request.update(expected=failed["revision"], width=30)
    job = call(server, "pcb_route_check", **request)
    assert job["status"] == "queued"
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args: {"status": "ready", "findings": []})
    assert Jobs(store).run_once()
    saved = call(server, "pcb_route_apply", name="test", expected=failed["revision"], id=job["id"])
    assert saved["design"]["evidence"] == [failure]
    assert any("failed_measurement" in reason for reason in _finding_reasons(saved["findings"], set()))


def test_changed_footprint_after_native_check_blocks_publication(board, monkeypatch, tmp_path):
    store, server, request = board
    job = call(server, "pcb_route_check", **request)
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args, **kwargs: {"status": "ready", "findings": []})
    assert Jobs(store).run_once()
    footprint = tmp_path / "X.pretty" / "Y.kicad_mod"
    footprint.write_text(footprint.read_text().replace("size 1 1", "size 2 2"))
    with pytest.raises(ToolError, match="changed"):
        call(server, "pcb_route_apply", name="test", expected=request["expected"], id=job["id"])
    assert store.inspect("test")["history"] == [request["expected"]]


@pytest.mark.kicad("KICAD10_FOOTPRINT_DIR")
def test_native_incremental_connection_preserves_existing_vias(tmp_path):
    store = Store(tmp_path)
    server = create_server(store, hosted=True)
    point = {"ref": "J1", "value": "Header", "footprint": "Connector_PinHeader_2.54mm:PinHeader_1x01_P2.54mm_Vertical",
             "x": 5, "y": 5, "pins": {"1": "SIGNAL"}}
    ground = dict(point, ref="J4", y=12, pins={"1": "GND"})
    base = store.save({"name": "incremental", "width": 30, "height": 20, "layers": 4,
                       "components": [point, dict(point, ref="J2", x=15), ground, dict(ground, ref="J5", x=15)]}, None)
    routing = {"segments": [["SIGNAL", 5, 5, 8, 5, "F.Cu"], ["SIGNAL", 8, 5, 12, 5, "B.Cu"],
                            ["SIGNAL", 12, 5, 15, 5, "F.Cu"]],
               "vias": [["SIGNAL", 8, 5], ["SIGNAL", 12, 5]]}

    def publish(head, upsert, **edits):
        project = {"name": "incremental", "expected": head["revision"]}
        job = call(server, "pcb_route_check", **project, upsert=upsert, remove=[], routing=routing, **edits)
        assert Jobs(store).run_once(), job
        result = call(server, "job_status", name="incremental", id=job["id"])
        assert result["status"] == "ready", result["findings"][:5]
        return call(server, "pcb_route_apply", **project, id=job["id"])

    clean = publish(base, [])
    routing["segments"].append(["SIGNAL", 15, 5, 20, 5, "F.Cu"])
    saved = publish(clean, [dict(point, ref="J3", x=20)], width=35, height=25,
                    keepouts=[{"x": 27, "y": 18, "width": 2, "height": 2}],
                    plane_cutouts=[{"x": 23, "y": 18, "width": 2, "height": 2}])
    assert saved["history"][1:] == clean["history"]
    assert saved["design"]["width"] == 35
    assert len(saved["design"]["constraints"]["plane_cutouts"]) == 1
    assert saved["design"]["routing"]["vias"] == clean["design"]["routing"]["vias"]
    assert saved["design"]["routing"]["segments"][:-1] == clean["design"]["routing"]["segments"]
    assert saved["design"]["components"][-1]["ref"] == "J3"


@pytest.mark.kicad("KICAD10_FOOTPRINT_DIR")
def test_native_checks_gate_publication_of_explicit_tracks_and_vias(tmp_path):
    store = Store(tmp_path)
    server = create_server(store, hosted=True)
    head = store.save(example("garage-controller"), None)
    name, revision = head["name"], head["revision"]
    routing = head["design"]["routing"]
    request = {"name": name, "expected": revision, "upsert": [], "remove": []}
    disconnected = {**routing, "vias": []}
    invalid = call(server, "pcb_route_check", **request, routing=disconnected)
    assert Jobs(store).run_once(), invalid
    result = call(server, "job_status", name=name, id=invalid["id"])
    assert any(f["code"] == "unconnected_items" for f in result["findings"]), result["findings"][:5]
    with pytest.raises(ToolError):
        call(server, "pcb_route_apply", name=name, expected=revision, id=invalid["id"])
    assert store.inspect(name)["history"] == [revision]

    valid = call(server, "pcb_route_check", **request, routing=routing)
    assert Jobs(store).run_once(), valid
    result = call(server, "job_status", name=name, id=valid["id"])
    assert result["status"] == "ready", result["findings"][:5]
    saved = call(server, "pcb_route_apply", name=name, expected=revision, id=valid["id"])
    assert saved["design"]["routing"]["segments"] == routing["segments"]
    assert saved["design"]["routing"]["vias"] == routing["vias"]
    assert saved["history"] == [saved["revision"], revision]
    before = store.source(name, revision) / "board.kicad_pcb"
    after = store.source(name, saved["revision"]) / "board.kicad_pcb"
    assert after.read_bytes() == before.read_bytes()
