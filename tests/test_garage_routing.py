import copy
import json
import os
import re

import pytest
import sexpdata
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

from tracecad.cli import example
from tracecad.jobs import Jobs
from tracecad.pcb import _prepare
from tracecad.qualification import GARAGE_UNUSED_PADS, garage_layout_matches
from tracecad.sim.parity import board_parity
from tracecad.store import Store
from tracecad.worker import _schematic_wire_counts, run_job

pytestmark = pytest.mark.skipif(
    not os.getenv("KICAD_CLI") or not os.getenv("KICAD10_FOOTPRINT_DIR"),
    reason="requires native KiCad and footprint libraries",
)

GARAGE_FOOTPRINTS = 62
CONTACT_NETS = ["DOOR_A", "DOOR_B", "LIGHT_A", "LIGHT_B", "LOCK_A", "LOCK_B"]


@pytest.mark.parametrize("name", ["garage-controller", "led-circuit"])
def test_native_schematic_renders_all_wires(tmp_path, name):
    store = Store(tmp_path / "store")
    project = store.save(example(name), None)
    source = store.source(project["name"], project["revision"])
    out = tmp_path / "preview"
    result = run_job(source, out, "preview")
    assert not [f for f in result["findings"] if f["code"] == "schematic_render"], result["findings"]
    total, drawn = _schematic_wire_counts(source / "board.kicad_sch", out / "schematic.svg")
    assert total > 0 and drawn == total, (total, drawn)


def test_native_garage_generates_fully_routed_board_without_violations(tmp_path):
    store = Store(tmp_path / "store")
    project = store.save(example("garage-controller"), None)

    generation_errors = [f for f in project["findings"] if f.get("severity") == "error"]
    assert not generation_errors, generation_errors
    assert not any(f["code"] == "routing_stale" for f in project["findings"])

    source = store.source(project["name"], project["revision"])
    board = (source / "board.kicad_pcb").read_text()
    assert board.count("(footprint ") == GARAGE_FOOTPRINTS
    for net in CONTACT_NETS:
        assert re.search(rf'\(net \d+ "{net}"\)', board), net

    jobs = Jobs(store)
    queued = jobs.submit(project["name"], project["revision"], "checks")
    assert jobs.run_once()
    key = project["name"], queued["id"]
    result = jobs.get(*key)
    assert not any(f["code"] == "schematic_render" for f in result["findings"])
    saved = sexpdata.loads(jobs.file(*key, "board.kicad_pcb").read_text())
    zones = [part for part in saved if isinstance(part, list) and part and str(part[0]) == "zone"]
    ground = [zone for zone in zones if [sexpdata.Symbol("net"), "GND"] in zone
              and [sexpdata.Symbol("layer"), "In1.Cu"] in zone]
    assert len(ground) == 1
    fill = next(part for part in ground[0] if isinstance(part, list) and part and str(part[0]) == "fill")
    assert [sexpdata.Symbol("island_removal_mode"), 0] in fill
    regions = [part for part in ground[0] if isinstance(part, list) and part and str(part[0]) == "filled_polygon"]
    assert len(regions) == 1
    assert [sexpdata.Symbol("layer"), "In1.Cu"] in regions[0]
    design = example("garage-controller")
    cutouts = design["constraints"]["plane_cutouts"]
    areas = [box(c["x"], c["y"], c["x"] + c["width"], c["y"] + c["height"]) for c in cutouts]
    area = unary_union(areas)
    pts = next(p for p in regions[0] if isinstance(p, list) and p and str(p[0]) == "pts")
    copper = Polygon([(float(p[1]), float(p[2])) for p in pts[1:]])
    assert all(copper.intersection(cutout).area < 1e-8 for cutout in areas)
    plane_boundary = area.boundary.difference(box(0, 0, design["width"], design["height"]).boundary)
    segments = [LineString([(s[1], s[2]), (s[3], s[4])]) for s in design["routing"]["segments"]
                if s[0] in CONTACT_NETS]
    assert segments
    for segment in segments:
        assert area.covers(segment) and segment.distance(plane_boundary) >= 0.5
    contacts = [c for c in design["components"] if c["ref"] in {"K1", "K2", "K3", "J2"}]
    centers = []
    for component in contacts:
        _, pads, geometry = _prepare(component)
        centers.extend(Point(center) for pad, (_, center, _) in zip(pads, geometry)
                       if str(pad[1]) in ({"3", "4"} if component["ref"].startswith("K") else set(component["pins"])))
    assert len(centers) == 12
    for center in centers:
        assert area.covers(center) and center.distance(plane_boundary) >= 0.5
    assert result["status"] == "ready", [
        f for f in result["findings"] if f.get("severity") == "error"
    ][:20]

    drc = json.loads(jobs.file(*key, "drc.json").read_text())
    erc = json.loads(jobs.file(*key, "erc.json").read_text())
    assert not drc["unconnected_items"], drc["unconnected_items"][:10]
    assert not drc["violations"], drc["violations"][:10]
    assert not drc["schematic_parity"], drc["schematic_parity"][:10]
    assert not [v for sheet in erc["sheets"] for v in sheet["violations"]]


def copper(board):
    """Every track and via of a board file with its net by name: Trace writes net numbers, KiCad saves names."""
    root = sexpdata.loads(board.read_text())
    names = {part[1]: part[2] for part in root if isinstance(part, list) and len(part) == 3 and str(part[0]) == "net"}
    found = []
    for part in root:
        if isinstance(part, list) and part and str(part[0]) in {"segment", "via"}:
            fields = {str(item[0]): item[1:] for item in part if isinstance(item, list) and item}
            net = fields["net"][0]
            found.append((str(part[0]), *fields.get("start", fields.get("at")), *fields.get("end", ()),
                          *fields.get("layer", fields.get("layers")), names.get(net, net)))
    return sorted(found)


def test_native_garage_keeps_its_routing_when_every_unused_pad_becomes_a_no_connect(tmp_path):
    store = Store(tmp_path / "store")
    routed = store.save(example("garage-controller"), None)
    marked = copy.deepcopy(routed["design"])
    for component in marked["components"]:
        _, pads, _ = _prepare(component)
        for pad in pads:
            if str(pad[1]):
                component["pins"].setdefault(str(pad[1]), "")
    unused = {(c["ref"], pin) for c in marked["components"] for pin, net in c["pins"].items() if net == ""}
    originally_empty = {(c["ref"], pin) for c in routed["design"]["components"] for pin, net in c["pins"].items() if net == ""}
    assert unused - originally_empty == GARAGE_UNUSED_PADS
    assert {("J1", "MP"), ("J2", "MP"), ("J3", "A8"), ("U1", "4"), ("U4", "1"), ("U5", "4")} <= unused

    project = store.save(marked, routed["revision"])

    assert not [f for f in project["findings"] if f.get("severity") == "error"]
    assert not any(f["code"] == "routing_stale" for f in project["findings"])
    assert project["design"]["routing"]["fingerprint"] != routed["design"]["routing"]["fingerprint"]
    assert garage_layout_matches(project["design"])
    source = store.source(project["name"], project["revision"])
    board = source / "board.kicad_pcb"
    assert copper(board) == copper(store.source(routed["name"], routed["revision"]) / "board.kicad_pcb")
    for ref in ("J1", "J2"):
        assert f'"unconnected-({ref}-PadMP)"' in board.read_text() and f'"unconnected-({ref}-PadMP)_1"' in board.read_text()

    jobs = Jobs(store)
    queued = jobs.submit(project["name"], project["revision"], "checks")
    assert jobs.run_once()
    key = project["name"], queued["id"]
    assert not [f for f in jobs.get(*key)["findings"] if f.get("severity") == "error"]
    drc = json.loads(jobs.file(*key, "drc.json").read_text())
    erc = json.loads(jobs.file(*key, "erc.json").read_text())
    assert not drc["unconnected_items"], drc["unconnected_items"][:10]
    assert not drc["violations"], drc["violations"][:10]
    assert not drc["schematic_parity"], drc["schematic_parity"][:10]
    assert not [v for sheet in erc["sheets"] for v in sheet["violations"]]
    assert board_parity(project["design"], jobs.file(*key, "board.kicad_pcb")) == []
    assert copper(jobs.file(*key, "board.kicad_pcb")) == copper(board)
