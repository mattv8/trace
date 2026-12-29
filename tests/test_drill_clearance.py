import json
import os
import subprocess

import pytest
from shapely.geometry import LineString, Point, box

from tracecad import pcb, routed
from tracecad.engine import generate
from tracecad.multilayer import _Router, route_multilayer
from tracecad.routing import route_nets

LOCATOR = '(pad "" np_thru_hole circle (at 0 0) (size 0.65 0.65) (drill 0.65) (layers "*.Cu" "*.Mask"))'
SLOT = '(pad "" np_thru_hole oval (at 0 0 30) (size 1.8 0.6) (drill oval 1.8 0.6 (offset 0.4 0)) (layers "*.Mask"))'
PLATED = '(pad "2" thru_hole circle (at 0 0) (size 1.5 1.5) (drill 0.65) (layers "*.Cu" "*.Mask"))'


@pytest.fixture
def connector(tmp_path, monkeypatch):
    library = tmp_path / "Test.pretty"
    library.mkdir()
    footprint = library / "Connector.kicad_mod"
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path))

    def install(drill_pad=LOCATOR, rotation=0, pins=None):
        footprint.write_text(f'''(footprint "Connector" (layer "F.Cu")
           (property "Reference" "REF**" (at -2 -1) (layer "F.SilkS"))
           (pad "1" smd rect (at -2 0) (size 0.8 0.8) (layers "F.Cu" "F.Mask"))
           {drill_pad})''')
        return {"ref": "J1", "value": "Connector", "footprint": "Test:Connector",
                "x": 6, "y": 5, "rotation": rotation, "pins": pins or {"1": "SIG"}}

    return install


def explicit_via(part, position):
    return routed.validate({"segments": [], "vias": [["SIG", *position]]},
                           pcb.place_part(part).pads, [], 14, 12)[2]


@pytest.mark.parametrize(("position", "actual"), [((6.6, 5.625), 0.2413), ((6.6, 5.65), None)])
def test_explicit_via_at_alignment_hole_limit(connector, position, actual):
    findings = explicit_via(connector(), position)
    if actual is None:
        assert not findings
    else:
        assert len(findings) == 1
        finding = findings[0]
        assert finding["code"] == "invalid_routing"
        assert all(value in finding["message"] for value in ("J1", "via", "hole clearance"))
        assert finding["gap_mm"] == actual
        assert finding["clearance_mm"] == 0.25


@pytest.mark.parametrize(("x", "blocked"), [(6.848, True), (6.856, False)])
@pytest.mark.kicad
def test_trace_and_native_drc_agree_at_round_alignment_hole(tmp_path, connector, x, blocked):
    part = connector()
    position = (x, 5.2)
    via = f'(via (at {x} 5.2) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1))'
    assert bool(native_hole_findings(tmp_path, part, via)) is blocked
    assert bool(explicit_via(part, position)) is blocked


@pytest.mark.parametrize(("start", "blocked"), [((6.5612, 4.676), True), ((6.5646, 4.674), False)])
@pytest.mark.kicad
def test_trace_and_native_drc_agree_at_rotated_slot(tmp_path, connector, start, blocked):
    part = connector(SLOT, rotation=90)
    # Perpendicular to the slot's axis, 0.248/0.252 mm from its wall to the track edge.
    x, y = start
    segment = f'(segment (start {x} {y}) (end 8 4) (width 0.2) (layer "F.Cu") (net 1))'
    assert bool(native_hole_findings(tmp_path, part, segment)) is blocked
    routing = {"segments": [["SIG", x, y, 8, 4, "F.Cu"]], "vias": []}
    assert bool(routed.validate(routing, pcb.place_part(part).pads, [], 14, 12)[2]) is blocked


def native_hole_findings(directory, part, copper):
    generate({"name": "clearance", "width": 14, "height": 12, "layers": 4, "components": [part]}, directory)
    board = directory / "board.kicad_pcb"
    # Load the candidate into KiCad independently: Trace refuses to write the failing route.
    board.write_text(board.read_text().rstrip()[:-1] + copper + ')\n')
    report = directory / "drc.json"
    subprocess.run([os.environ["KICAD_CLI"], "pcb", "drc", "--format", "json",
                    "-o", str(report), str(board)], check=True, capture_output=True, text=True)
    return [item for item in json.loads(report.read_text())["violations"] if item["type"] == "hole_clearance"]


def test_rotated_offset_oval_slot_not_treated_as_copper(connector):
    part = connector(SLOT, rotation=90)
    # The oval's major axis is 60 degrees on the board. KiCad's drill offset
    # displaces the copper relative to the hole, not the hole from its pad anchor.
    assert explicit_via(part, (6.727, 4.58))
    assert not explicit_via(part, (6.745, 4.57))


def test_trace_can_connect_to_its_own_plated_hole(connector):
    pads = pcb.place_part(connector(PLATED, pins={"1": "SIG", "2": "SIG"})).pads
    routing = {"segments": [["SIG", 4, 5, 6, 5, "F.Cu"]], "vias": []}
    assert not routed.validate(routing, pads, [], 14, 12)[2]


def test_explicit_segment_checks_drill_clearance_on_an_inner_layer(connector):
    pads = pcb.place_part(connector()).pads
    routing = {"segments": [["SIG", 4, 5.67, 8, 5.67, "In2.Cu"]], "vias": []}
    findings = routed.validate(routing, pads, [], 14, 12)[2]
    assert len(findings) == 1
    assert all(text in findings[0]["message"] for text in ("J1", "track", "In2.Cu"))
    assert findings[0]["gap_mm"] == 0.245
    assert findings[0]["clearance_mm"] == 0.25
    routing["segments"] = [["SIG", 4, 5.68, 8, 5.68, "In2.Cu"]]
    assert not routed.validate(routing, pads, [], 14, 12)[2]


def test_automatic_routes_detour_from_the_hole_even_without_a_copper_pad(connector):
    pads = pcb.place_part(connector(LOCATOR.replace("(at 0 0)", "(at 0 0.03)"))).pads
    other = {**pads[0], "center": (8, 5.66), "shape": box(7.6, 5.26, 8.4, 6.06)}
    pads[0] = {**pads[0], "center": (4, 5.66), "shape": box(3.6, 5.26, 4.4, 6.06)}
    pads.append(other)
    hole = Point(6, 5.03)
    segments, findings = route_nets(pads, [], 14, 12)
    assert not findings and segments
    assert all(LineString([start, end]).distance(hole) >= 0.7 for _, start, end in segments)
    segments, vias, findings = route_multilayer(pads, [], 14, 12)
    assert not findings and segments
    assert all(LineString([start, end]).distance(hole) >= 0.675 for _, start, end, _, _ in segments)
    assert all(Point(x, y).distance(hole) >= 0.875 for _, x, y in vias)


def test_grid_router_reserves_hole_clearance_for_via_copper(connector):
    pads = pcb.place_part(connector()).pads
    router = _Router(pads, [], 14, 12)
    assert not router._via_ok("SIG", 68, 53)  # 0.854 mm from the center, less than 0.875 mm.
    assert router._via_ok("SIG", 69, 53)


def test_drill_geometry_changes_current_stamp_but_legacy_stamp_still_binds(tmp_path, connector):
    part = connector()
    pads = pcb.place_part(part).pads
    before = routed.fingerprint(pads, [], 14, 12)
    legacy = routed.fingerprint([{k: v for k, v in pad.items() if k != "hole"} for pad in pads], [], 14, 12)
    assert routed.Fingerprints(pads, [], 14, 12).naming((), legacy=True) == legacy
    changed = connector(LOCATOR.replace("(drill 0.65)", "(drill 0.60)"))
    assert routed.fingerprint(pcb.place_part(changed).pads, [], 14, 12) != before

    part = connector()
    routing = {"fingerprint": legacy, "segments": [], "vias": [["SIG", 6.9, 5.2]]}
    design = {"width": 14, "height": 12, "layers": 4, "components": [part], "autoroute": True, "routing": routing}
    path = tmp_path / "legacy.kicad_pcb"
    findings = pcb.generate_pcb(design, path)
    assert not any(finding["code"].startswith(("routing", "invalid")) for finding in findings)
    assert "(via " in path.read_text()
    routing["vias"] = [["SIG", 6.84, 5.2]]
    findings = pcb.generate_pcb(design, path)
    assert any(finding["code"] == "invalid_routing" and "hole clearance" in finding["message"] for finding in findings)
    assert "(via " not in path.read_text()


def test_strict_candidate_preserves_supplied_legacy_fingerprint(tmp_path, connector):
    from tracecad.engine import generate_route_candidate

    part = connector()
    pads = pcb.place_part(part).pads
    legacy = routed.Fingerprints(pads, [], 14, 12).naming((), legacy=True)
    routing = {"fingerprint": legacy, "segments": [], "vias": [["SIG", 6.9, 5.2]]}
    design = {"name": "clearance", "width": 14, "height": 12, "layers": 4, "components": [part]}
    findings = generate_route_candidate(design, routing, tmp_path)
    assert not any(finding["severity"] == "error" for finding in findings), findings
    assert json.loads((tmp_path / "design.json").read_text())["routing"] == routing
    assert "(via " in (tmp_path / "board.kicad_pcb").read_text()


def test_offset_plated_pad_clearance_uses_its_shifted_copper(connector):
    pad = '(pad "2" thru_hole rect (at 0 0) (size 1 1) (drill 0.6 (offset 0.4 0)) (layers "*.Cu" "*.Mask"))'
    part = connector(pad, pins={"1": "SIG", "2": "OTHER"})
    assert explicit_via(part, (7.2, 5))
    assert not explicit_via(part, (7.41, 5))


@pytest.mark.parametrize("use_router", [False, True])
def test_same_net_via_clears_plated_land_but_not_its_drill(connector, use_router):
    pad = ('(pad "2" thru_hole rect (at 0 0) (size 1 1) (drill 0.6 (offset 0.4 0)) '
           '(layers "*.Cu" "*.Mask"))')
    # Keep the second terminal far enough away to isolate the via from its copper.
    part = connector(pad, pins={"1": "OTHER", "2": "SIG"})
    part["x"] = 6.01
    if use_router:
        router = _Router(pcb.place_part(part).pads, [], 14, 12)
        assert not router._via_ok("SIG", 54, 50)
        assert router._via_ok("SIG", 52, 50)
    else:
        findings = explicit_via(part, (5.4, 5))
        assert len(findings) == 1
        assert all(text in findings[0]["message"] for text in ("via", "J1.2", "drill-to-drill clearance"))
        assert findings[0]["gap_mm"] == 0.16
        assert findings[0]["clearance_mm"] == 0.25
        assert not explicit_via(part, (5.3, 5))


def test_hole_and_copper_clearance_errors_are_collected_together(connector):
    pads = pcb.place_part(connector()).pads
    pads.append({"net": "OTHER", "ref": "U1", "number": "1",
                 "shape": box(9, 4.5, 10, 5.5), "front": True, "through": False})
    routing = {"segments": [["SIG", 8, 5, 9.5, 5, "F.Cu"]], "vias": [["SIG", 6.6, 5.625]]}
    traces, vias, findings = routed.validate(routing, pads, [], 14, 12)
    assert traces == vias == []
    hole = next(f for f in findings if "hole clearance" in f.get("against", ""))
    copper = next(f for f in findings if "U1.1" in f.get("against", ""))
    assert (hole["net"], hole["at"], hole["gap_mm"], hole["clearance_mm"]) == (
        "SIG", [6.6, 5.625], 0.2413, 0.25)
    assert (copper["net"], copper["layer"], copper["gap_mm"], copper["clearance_mm"]) == (
        "SIG", "F.Cu", 0, 0.2)


@pytest.mark.parametrize(("diameter", "gap"), [(6.4, 0.258), (27, 0.245)])
def test_grid_checks_large_drill_clearance_between_buffer_vertices(connector, diameter, gap):
    import math

    angle = math.pi / 64  # Midway between consecutive vertices of the default round buffer.
    distance = diameter / 2 + 0.3 + gap
    sx, sy = 16 - distance * math.cos(angle), -distance * math.sin(angle)
    drill = (f'(pad "" np_thru_hole circle (at {sx} {sy}) (size {diameter} {diameter}) '
             f'(drill {diameter}) (layers "*.Mask"))')
    part = {**connector(drill), "x": 20, "y": 20}
    router = _Router(pcb.place_part(part).pads, [], 50, 40)
    assert not router._via_ok("SIG", 360, 200)
    assert router._via_ok("SIG", 361, 200)


EDGE_SLOT = '(pad "" np_thru_hole oval (at 0 0) (size 0.6 0.6) (drill oval 4 0.6) (layers "*.Mask"))'


def test_board_rejects_drill_extending_past_edge_even_without_courtyard(tmp_path, connector):
    part = {**connector(EDGE_SLOT), "x": 12.5}
    design = {"width": 14, "height": 12, "layers": 4, "components": [part]}
    findings = pcb.generate_pcb(design, tmp_path / "board.kicad_pcb")
    assert any(finding["code"] == "placement_out_of_bounds" and finding["ref"] == "J1" for finding in findings)


def test_placement_proposal_moves_a_slot_overhanging_its_courtyard(connector):
    from tracecad.placement import propose

    slot = EDGE_SLOT + '(fp_rect (start -2.5 -0.5) (end 0.5 0.5) (layer "F.CrtYd"))'
    part = {**connector(slot), "x": 12.5}
    result = propose({"width": 14, "height": 12, "components": [part]}, [])
    assert result["moved"] == ["J1"] and not result["unplaced"]
    assert result["design"]["components"][0]["x"] + 2 <= 14
