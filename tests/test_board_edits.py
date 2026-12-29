import json

import anyio
import pytest
import sexpdata
from mcp.server.fastmcp.exceptions import ToolError

from tracecad.firmware.qualification import circuit_digest
from tracecad.jobs import Jobs
from tracecad.mcp_server import create_server
from tracecad.store import Store


def call(server, tool, **arguments):
    result = anyio.run(server.call_tool, tool, arguments)
    return result[1] if isinstance(result, tuple) else json.loads(result[0].text)


@pytest.fixture
def board(tmp_path, monkeypatch):
    lib = tmp_path / "Test.pretty"
    lib.mkdir()
    (lib / "Point.kicad_mod").write_text(
        '(footprint "Point" (layer "F.Cu") (property "Reference" "P") (property "Value" "Pin") '
        '(fp_text user "1" (at 0 -2) (layer "F.SilkS")) '
        '(fp_text user "2" (at 1 -2) (layer "F.SilkS")) '
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))')
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path))
    store = Store(tmp_path)
    point = {"ref": "J1", "value": "Pin", "footprint": "Test:Point", "x": 5, "y": 5, "pins": {"1": "SIGNAL"}}
    head = store.save({"name": "sensor", "width": 30, "height": 20, "layers": 4, "autoroute": True,
                       "components": [point, dict(point, ref="J2", x=15)]}, None)
    args = {"name": "sensor", "expected": head["revision"]}
    native = (store.source("sensor", head["revision"]) / "board.kicad_pcb").read_text()
    assert "(segment " in native
    return store, create_server(store, hosted=True), args, native


def moved(text):
    root = sexpdata.loads(text)
    for node in root:
        if isinstance(node, list) and str(node[0]) in {"footprint", "segment"}:
            for prop in node:
                if isinstance(prop, list) and str(prop[0]) in {"at", "start", "end"} and prop[1] > 14:
                    prop[1] += 2
    return sexpdata.dumps(root)


def test_import_changes_only_placement_and_connected_copper(board, monkeypatch):
    store, server, args, native = board
    job = call(server, "pcb_edit_check", **args, board=moved(native))
    assert job["changes"]["moved"] == ["J2"]
    assert job["changes"]["nets"] == ["SIGNAL"]
    assert Jobs(store).candidates("sensor", args["expected"])[0]["changes"]["nets"] == ["SIGNAL"]
    assert store.inspect("sensor")["revision"] == args["expected"]
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *_: {"status": "ready", "findings": []})
    assert Jobs(store).run_once()
    saved = call(server, "pcb_route_apply", **args, id=job["id"])
    assert saved["design"]["components"][1]["x"] == 17
    assert saved["design"]["routing"]["segments"]
    with pytest.raises(ToolError, match="revision conflict"):
        call(server, "pcb_edit_check", **args, board=native)


@pytest.mark.parametrize("before,after", [
    ('"SIGNAL"', '"RENAMED"'), ("(width 0.2)", "(width 0.25)"),
    ("(size 1 1)", "(size 2 1)"), ("(segment ", "(arc "),
    ('(layer "F.SilkS")', '(layer "F.Cu")'),
])
def test_rejects_unrepresentable_edits_before_queueing(board, before, after):
    store, server, args, native = board
    assert before in native
    result = call(server, "pcb_edit_check", **args, board=native.replace(before, after))
    assert result["status"] == "rejected" and result["findings"]
    assert not Jobs(store).is_pending()
    assert store.inspect("sensor")["revision"] == args["expected"]


def test_artwork_repair_and_fit_share_one_unpublished_candidate(board, monkeypatch):
    store, server, args, _ = board
    marks = call(server, "pcb_artwork", name="sensor", ref="J1")
    edit = {"ref": "J1", "source": marks["source"], "mark": marks["marks"][0]["mark"], "at": [0, -3]}
    box = {"origin": [0, 0, 0], "rotation": 0, "thickness": 1.6, "walls": [], "parts": []}
    job = call(server, "pcb_edit_check", **args, artwork=[edit], nets=["SIGNAL"], enclosure=box)
    assert job["status"] == "queued"
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *_: {"status": "ready", "findings": []})
    assert Jobs(store).run_once()
    original = store.inspect("sensor")["design"]
    saved = call(server, "pcb_route_apply", **args, id=job["id"])
    assert saved["design"]["artwork"] == [edit]
    assert call(server, "pcb_fit", name="sensor")["status"] == "unknown"
    assert circuit_digest(original) == circuit_digest({**original, "artwork": [edit], "enclosure": box})


def test_enclosure_collision_survives_native_check_without_changing_native_verdict(board, monkeypatch):
    store, server, args, _ = board
    enclosure = {"origin": [0, 0, 0], "rotation": 0, "thickness": 1.6,
                 "walls": [{"id": "case", "min": [5, 4, 0], "max": [7, 6, 3]}],
                 "parts": [{"id": "jack", "ref": "J1", "kind": "component", "min": [-1, -1, 0], "max": [1, 1, 2]}]}
    job = call(server, "pcb_edit_check", **args, enclosure=enclosure)
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *_: {"status": "ready", "findings": []})
    assert Jobs(store).run_once()
    result = call(server, "job_status", name="sensor", id=job["id"])
    assert result["status"] == "ready"
    finding = next(f for f in result["generation_findings"] if f["code"] == "enclosure_interference")
    assert finding["depth_mm"] == 1
    assert finding in Jobs(store).candidates("sensor", args["expected"])[0]["findings"]


def test_artwork_follows_placement_but_not_replacement_or_removal(board, monkeypatch, tmp_path):
    store, server, args, _ = board
    edits = []
    for ref in ("J1", "J2"):
        marks = call(server, "pcb_artwork", name="sensor", ref=ref)
        edits.append({"ref": ref, "source": marks["source"], "mark": marks["marks"][0]["mark"], "at": [0, -3]})
    job = call(server, "pcb_edit_check", **args, artwork=edits)
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *_: {"status": "ready", "findings": []})
    assert Jobs(store).run_once()
    saved = call(server, "pcb_route_apply", **args, id=job["id"])
    part = saved["design"]["components"][0]
    moved_part = call(server, "schematic_apply", name="sensor", expected=saved["revision"],
                      upsert=[dict(part, x=6)], remove=[])
    assert moved_part["design"]["artwork"] == edits
    removed = call(server, "schematic_apply", name="sensor", expected=moved_part["revision"], upsert=[], remove=["J2"])
    assert removed["design"]["artwork"] == edits[:1]
    (tmp_path / "Test.pretty/Other.kicad_mod").write_text((tmp_path / "Test.pretty/Point.kicad_mod").read_text())
    replaced = call(server, "schematic_apply", name="sensor", expected=removed["revision"],
                    upsert=[dict(part, footprint="Test:Other")], remove=[])
    assert not replaced["design"].get("artwork")


def test_checked_fit_after_placement_preserves_the_actual_autoroute(board, monkeypatch):
    store, server, args, native = board
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *_: {"status": "ready", "findings": []})
    first = call(server, "pcb_edit_check", **args, board=moved(native))
    assert Jobs(store).run_once()
    saved = call(server, "pcb_route_apply", **args, id=first["id"])
    moved_part = call(server, "pcb_place", name="sensor", expected=saved["revision"], ref="J2", x=13, y=5, rotation=0)
    args["expected"] = moved_part["revision"]
    actual = (store.source("sensor", args["expected"]) / "board.kicad_pcb").read_bytes()
    assert any(f["code"] == "routing_stale" for f in moved_part["findings"])
    fit = call(server, "pcb_edit_check", **args, enclosure={"origin": [0, 0, 0], "rotation": 0, "thickness": 1.6})
    assert fit["status"] == "queued", fit
    assert Jobs(store).run_once()
    applied = call(server, "pcb_route_apply", **args, id=fit["id"])
    assert (store.source("sensor", applied["revision"]) / "board.kicad_pcb").read_bytes() == actual


def test_repair_refuses_changed_pads_even_when_the_track_still_fits(board, tmp_path):
    store, server, args, _ = board
    path = tmp_path / "Test.pretty/Point.kicad_mod"
    path.write_text(path.read_text().replace("size 1 1", "size 1.1 1.1"))
    proposal = call(server, "pcb_edit_check", **args, nets=["SIGNAL"])
    assert proposal["status"] == "rejected"
    assert "geometry" in proposal["findings"][0]["message"]
    assert not Jobs(store).is_pending()


def test_artwork_rejects_unrelated_library_mark_drift(board, tmp_path):
    store, server, args, _ = board
    path = tmp_path / "Test.pretty/Point.kicad_mod"
    (path.parent / "Other.kicad_mod").write_text(path.read_text())
    design = store.inspect("sensor")["design"]
    design["components"][1]["footprint"] = "Test:Other"
    args["expected"] = store.save(design, args["expected"])["revision"]
    path.write_text(path.read_text().replace('(at 1 -2)', '(at 2 -2)'))
    marks = call(server, "pcb_artwork", name="sensor", ref="J1")
    edit = {"ref": "J1", "source": marks["source"], "mark": marks["marks"][0]["mark"], "at": [0, -3]}
    result = call(server, "pcb_edit_check", **args, artwork=[edit])
    assert result["status"] == "rejected"
    assert not Jobs(store).is_pending()


def test_clear_artwork_rejects_changed_library_and_accepts_original(board, tmp_path, monkeypatch):
    store, server, args, _ = board
    path = tmp_path / "Test.pretty/Point.kicad_mod"
    (path.parent / "Other.kicad_mod").write_text(path.read_text())
    design = store.inspect("sensor")["design"]
    design["components"][1]["footprint"] = "Test:Other"
    args["expected"] = store.save(design, args["expected"])["revision"]
    marks = call(server, "pcb_artwork", name="sensor", ref="J1")
    edit = {"ref": "J1", "source": marks["source"], "mark": marks["marks"][0]["mark"], "at": [0, -3]}
    job = call(server, "pcb_edit_check", **args, artwork=[edit])
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *_: {"status": "ready", "findings": []})
    assert Jobs(store).run_once()
    saved = call(server, "pcb_route_apply", **args, id=job["id"])
    args["expected"] = saved["revision"]
    original = path.read_text()
    path.write_text(original.replace('(at 0 -2)', '(at 0 -4)'))
    result = call(server, "pcb_edit_check", **args, artwork=[])
    assert result["status"] == "rejected"
    assert not Jobs(store).is_pending()
    path.write_text(original)
    result = call(server, "pcb_edit_check", **args, artwork=[])
    assert result["status"] == "queued"


def test_supplied_repair_cannot_drop_existing_unselected_net(board):
    store, server, args, _ = board
    design = store.inspect("sensor")["design"]
    design["components"] += [dict(part, ref=f"U{n}", y=10, pins={"1": "USB_D+"})
                             for n, part in enumerate(design["components"], 1)]
    args["expected"] = store.save(design, args["expected"])["revision"]
    wrong = {"segments": [["USB_D+", 5, 10, 15, 10, "B.Cu"]], "vias": []}
    result = call(server, "pcb_edit_check", **args, nets=["SIGNAL"], routing=wrong)
    assert result["status"] == "rejected"
    assert not Jobs(store).is_pending()


@pytest.mark.parametrize("checked", [False, True])
@pytest.mark.parametrize("geometry_changed", [False, True])
def test_only_changed_project_geometry_retires_fit_boxes(tmp_path, monkeypatch, checked, geometry_changed):
    from test_project_footprint_board import design

    data = design()
    data["enclosure"] = {"origin": [0, 0, 0], "rotation": 0, "thickness": 1.6, "walls": [],
                         "parts": [{"id": "body", "ref": "R1", "kind": "component",
                                    "min": [-1, -1, 0], "max": [1, 1, 2]}]}
    store = Store(tmp_path)
    server = create_server(store, hosted=True)
    revision = store.save(data, None)["revision"]
    args = {"name": data["name"], "expected": revision}
    definitions = data["project_footprints"]
    definitions["part"]["pads"][0]["drill"] = None
    if geometry_changed:
        definitions["part"]["outline"]["width"] = 3
    if checked:
        job = call(server, "pcb_route_check", **args, upsert=[], remove=[], project_footprints=definitions)
        assert job["status"] == "queued", job.get("findings")
        monkeypatch.setattr("tracecad.jobs.run_job", lambda *_: {"status": "ready", "findings": []})
        assert Jobs(store).run_once()
        saved = call(server, "pcb_route_apply", **args, id=job["id"])
    else:
        saved = call(server, "pcb_footprints", **args, definitions=definitions)
    assert saved["design"]["enclosure"]["parts"] == ([] if geometry_changed else data["enclosure"]["parts"])
    if geometry_changed:
        assert call(server, "pcb_fit", name=data["name"])["status"] == "unknown"


def test_repair_uses_project_pad_and_drill_geometry(tmp_path, monkeypatch):
    from test_project_footprint_board import design

    data = design()
    data.update(layers=4, autoroute=False)
    point = data["components"][0]
    data["components"].extend([dict(point, ref="R2", x=15),
                               dict(point, ref="J1", x=10, pins={"1": ""})])
    data["project_footprints"]["part"]["pads"][0]["drill"] = 0.6
    store = Store(tmp_path)
    project = store.save(data, None)
    server = create_server(store, hosted=True)
    args = {"name": data["name"], "expected": project["revision"]}
    job = call(server, "pcb_edit_check", **args, nets=["N"])
    assert job["status"] == "queued", job.get("findings")
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *_: {"status": "ready", "findings": []})
    assert Jobs(store).run_once()
    saved = call(server, "pcb_route_apply", **args, id=job["id"])
    segments = saved["design"]["routing"]["segments"]
    assert any(y != 5 for _, _, y, _, _, _ in segments)
    assert saved["design"]["project_footprints"] == data["project_footprints"]


@pytest.mark.kicad("KICAD10_FOOTPRINT_DIR")
def test_native_repair_above_300_pads_preserves_the_usb_pair(tmp_path):
    store = Store(tmp_path)
    server = create_server(store, hosted=True)
    point = {"value": "Header", "footprint": "Connector_PinHeader_2.54mm:PinHeader_1x01_P2.54mm_Vertical"}
    components = [dict(point, ref=f"J{2 * i + j + 1}", x=x, y=4 + 4 * i, pins={"1": net})
                  for i, net in enumerate(("TEMP_COLD", "USB_D+", "USB_D-", "GND")) for j, x in enumerate((6, 36))]
    components.extend({"ref": f"R{i + 1}", "value": "1k", "footprint": "Resistor_SMD:R_0402_1005Metric",
                       "x": 3 + 3.6 * (i % 15), "y": 20 + 3 * (i // 15), "pins": {"1": "", "2": ""}}
                      for i in range(150))
    base = store.save({"name": "repair", "layers": 4, "width": 58, "height": 52, "autoroute": True,
                       "constraints": {"assembly_references_only": True}, "components": components}, None)
    assert any(f["code"] == "route_limit" for f in base["findings"])
    args = {"name": "repair", "expected": base["revision"]}
    pair = [["USB_D+", 6, 8, 36, 8, "F.Cu"], ["USB_D-", 6, 12, 36, 12, "F.Cu"]]
    job = call(server, "pcb_edit_check", **args, nets=["TEMP_COLD"], routing={"segments": pair, "vias": []})
    assert job["status"] == "queued", job.get("findings", [])[:3]
    assert Jobs(store).run_once()
    checked = Jobs(store).get("repair", job["id"])
    assert checked["status"] == "ready", checked["findings"][:3]
    saved = call(server, "pcb_route_apply", **args, id=job["id"])
    segments = saved["design"]["routing"]["segments"]
    assert segments[:2] == pair
    assert {s[0] for s in segments[2:]} == {"TEMP_COLD"}
