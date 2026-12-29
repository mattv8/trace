import pytest
from pydantic import ValidationError
from shapely.geometry import box

from tracecad import routed
from tracecad.engine import Design
from tracecad.pcb import generate_pcb


def design():
    return {
        "name": "test", "width": 20, "height": 20, "layers": 4, "autoroute": True,
        "components": [{"ref": "R1", "value": "R", "footprint": "X:Y",
                        "x": 5, "y": 5, "pins": {"1": "A"}}],
    }


def test_routing_accepts_json_lists_and_rejects_coercion():
    data = design()
    data["routing"] = {"fingerprint": "a" * 64, "segments": [["A", 1, 2, 3, 4, "F.Cu"]], "vias": []}
    assert Design.model_validate(data).routing.segments[0][0] == "A"
    data["routing"]["segments"][0][1] = "1"
    with pytest.raises(ValidationError):
        Design.model_validate(data)


def test_mixed_widths_resolve_per_segment():
    pads = [{"net": "A", "shape": box(15, 15, 16, 16), "front": True, "through": False}]
    routing = {"segments": [["A", 3, 3, 7, 3, "F.Cu"],
                            ["A", 7, 3, 8, 3, "F.Cu", 0.2]],
               "vias": [], "net_widths_mm": {"A": 0.8}}
    traces, _, findings = routed.validate(routing, pads, [], 20, 20)
    assert not findings
    assert [trace[3] for trace in traces] == [0.8, 0.2]


@pytest.mark.parametrize("width", [0.19, 10.01, True, float("nan"), float("inf")])
@pytest.mark.parametrize("in_segment", [False, True])
def test_invalid_widths_are_rejected(width, in_segment):
    data = design()
    segment = ["A", 1, 2, 3, 4, "F.Cu"]
    routing = {"fingerprint": "a" * 64, "segments": [segment], "vias": []}
    if in_segment:
        segment.append(width)
    else:
        routing["net_widths_mm"] = {"A": width}
    data["routing"] = routing
    with pytest.raises(ValidationError):
        Design.model_validate(data)


def test_orphan_width_net_does_not_block_inherited_design(tmp_path):
    import json

    import anyio

    from tracecad.engine import generate_route_candidate
    from tracecad.mcp_server import create_server
    from tracecad.store import Store

    data = design()
    data["routing"] = {"fingerprint": "a" * 64, "segments": [], "vias": [], "net_widths_mm": {}}
    assert Design.model_validate(data).routing.model_dump(mode="json") == {
        "fingerprint": "a" * 64, "segments": [], "vias": []}
    data["routing"]["net_widths_mm"] = {"UNKNOWN": 0.8}
    with pytest.raises(ValidationError, match="net_widths_mm"):
        Design.model_validate(data)
    findings = routed.validate(data["routing"], [{"net": "A", "shape": box(15, 15, 16, 16),
                                "front": True, "through": False}], [], 20, 20, strict=True)[2]
    assert any("UNKNOWN" in finding["message"] for finding in findings)
    data["routing"]["net_widths_mm"] = {"A": 0.8}
    store = Store(tmp_path)
    saved = store.save(data, None)
    server = create_server(store, hosted=True)
    changed_component = {**data["components"][0], "pins": {"1": "RENAMED"}}
    result = anyio.run(server.call_tool, "schematic_apply",
                       {"name": "test", "expected": saved["revision"], "upsert": [changed_component], "remove": []})
    updated = result[1] if isinstance(result, tuple) else json.loads(result[0].text)
    assert store.inspect("test")["revision"] == updated["revision"]
    changed = store.inspect("test")["design"]
    assert "net_widths_mm" not in changed["routing"]
    changed["routing"]["net_widths_mm"] = {"A": 0.8}
    assert any("A" in item["message"] for item in
               generate_route_candidate(changed, changed["routing"], tmp_path))
    result = anyio.run(server.call_tool, "pcb_route_check",
                       {"name": "test", "expected": updated["revision"], "upsert": [], "remove": [],
                        "routing": changed["routing"]})
    rejected = result[1] if isinstance(result, tuple) else json.loads(result[0].text)
    assert rejected["status"] == "rejected"
    assert any("A" in item["message"] for item in rejected["findings"])


def test_prune_orphaned_widths_retains_known_net_overrides():
    from tracecad.engine import prune_orphaned_net_widths

    data = design()
    data["routing"] = {"fingerprint": "a" * 64, "segments": [], "vias": [],
                       "net_widths_mm": {"A": 0.8, "REMOVED": 0.4}}
    prune_orphaned_net_widths(data)
    assert data["routing"]["net_widths_mm"] == {"A": 0.8}
    assert Design.model_validate(data).routing.net_widths_mm == {"A": 0.8}


@pytest.mark.parametrize("component", [{}, {"pins": None}, {"pins": {"1": []}}, None])
def test_prune_preserves_widths_when_components_are_malformed(component):
    from tracecad.engine import prune_orphaned_net_widths

    data = {"components": [component], "routing": {"net_widths_mm": {"A": 0.8}}}
    assert prune_orphaned_net_widths(data) is None
    assert data["routing"]["net_widths_mm"] == {"A": 0.8}


@pytest.mark.parametrize("pins", [None, {"1": []}, []])
def test_schematic_apply_invalid_pins_reports_validation_error(tmp_path, pins):
    import anyio
    from mcp.server.fastmcp.exceptions import ToolError

    from tracecad.mcp_server import create_server
    from tracecad.store import Store

    data = design()
    data["routing"] = {"fingerprint": "a" * 64, "segments": [], "vias": [], "net_widths_mm": {"A": 0.8}}
    store = Store(tmp_path)
    saved = store.save(data, None)
    replacement = dict(data["components"][0])
    if pins is None:
        del replacement["pins"]
    else:
        replacement["pins"] = pins
    with pytest.raises(ToolError, match="validation error") as error:
        anyio.run(create_server(store, hosted=True).call_tool, "schematic_apply",
                  {"name": "test", "expected": saved["revision"], "upsert": [replacement], "remove": []})
    assert "pins" in str(error.value)
    assert isinstance(error.value.__cause__, ValidationError)
    assert store.inspect("test")["revision"] == saved["revision"]


def test_strict_unplated_hole_clearance_and_segment_metadata():
    pads = [{"net": "A", "shape": box(15, 15, 16, 16), "front": True, "through": False},
            {"net": "", "shape": box(4, 3.33, 5, 4), "front": True, "through": True}]
    routing = {"segments": [["A", 3, 3, 7, 3, "F.Cu", 0.2]], "vias": []}
    assert not routed.validate(routing, pads, [], 20, 20)[2]
    findings = routed.validate(routing, pads, [], 20, 20, strict=True, unplated_holes={1: pads[1]["shape"]})[2]
    assert findings[0]["segment_index"] == 0
    assert findings[0]["width_mm"] == 0.2
    assert findings[0]["clearance_mm"] == 0.25


def test_unreadable_segment_and_via_finding_subject_metadata():
    pads = [{"net": "A", "shape": box(15, 15, 16, 16), "front": True, "through": False}]
    route = {"segments": [["A", 3, 3, 3, 3, "F.Cu", 0.8]], "vias": [["A", 0.4, 4]]}
    findings = routed.validate(route, pads, [], 20, 20)[2]
    assert findings[0]["segment_index"] == 0 and findings[0]["width_mm"] == 0.8
    via = next(item for item in findings if item.get("via_index") == 0)
    assert "segment_index" not in via and "width_mm" not in via
    assert via["diameter_mm"] > 0


def test_dense_saved_copper_stays_under_check_budget(tmp_path, monkeypatch):
    from tracecad.pcb import place_part, write_board

    root = tmp_path / "library"
    (root / "X.pretty").mkdir(parents=True)
    (root / "X.pretty" / "Y.kicad_mod").write_text(
        '(footprint "Y" (layer "F.Cu") (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))')
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(root))
    monkeypatch.setattr(routed, "MAX_CHECKS", 2000)
    data = design()
    data["height"] = 700
    pads = place_part(data["components"][0]).pads
    data["routing"] = {"fingerprint": routed.fingerprint(pads, [], 20, 700),
                       "segments": [["A", 10, 2 + i * 0.55, 11, 2 + i * 0.55, "F.Cu"]
                                    for i in range(1200)], "vias": []}
    board = write_board(data, tmp_path / "board")
    assert not [f for f in board.findings if f["code"] == "invalid_routing"]
    assert (tmp_path / "board").read_text().count("(segment ") == 1200


@pytest.mark.parametrize(("pad", "segment", "invalid", "rotation"), [
    ('(pad "" np_thru_hole circle (at 2 2) (size 1 1) (drill 1) (layers "*.Cu" "*.Mask"))',
     ["A", 7.7283, 7.7283, 8.5, 8.5, "F.Cu", 0.2], False, 0),
    ('(pad "" np_thru_hole oval (at 2 2 45) (size 2 1) (drill oval 2 1) (layers "*.Cu" "*.Mask"))',
     ["A", 3.6, 7.7, 4, 7.7, "F.Cu", 0.2], True, 90),
])
def test_strict_unplated_uses_transformed_drill(tmp_path, monkeypatch, pad, segment, invalid, rotation):
    from tracecad.pcb import place_part, write_board

    root = tmp_path / "library"
    (root / "X.pretty").mkdir(parents=True)
    (root / "X.pretty" / "Y.kicad_mod").write_text(
        '(footprint "Y" (layer "F.Cu") (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")) ' + pad + ')')
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(root))
    data = design()
    data["components"][0]["rotation"] = rotation
    pads = place_part(data["components"][0]).pads
    data["routing"] = {"fingerprint": routed.fingerprint(pads, [], 20, 20),
                       "segments": [segment], "vias": []}
    board = write_board(data, tmp_path / "board", strict_routing=True, fingerprint_supplied=True)
    assert any(f.get("clearance_mm") == 0.25 for f in board.findings) is invalid


@pytest.mark.parametrize("obstacle", ["pad", "via", "track", "edge"])
def test_wide_segment_reports_index_width_and_competing_copper(obstacle):
    pads = [{"net": net, "shape": box(x, 15, x + 1, 16), "front": True, "through": False}
            for net, x in (("A", 15), ("B", 17))]
    segments = [["A", 3, 3, 7, 3, "F.Cu", 0.8]]
    vias = []
    if obstacle == "pad":
        pads[1]["shape"] = box(4, 3.5, 5, 4)
    elif obstacle == "via":
        vias.append(["B", 5, 3.7])
    elif obstacle == "track":
        segments.append(["B", 3, 3.65, 7, 3.65, "F.Cu"])
    else:
        segments[0][2] = segments[0][4] = 0.5
    findings = routed.validate({"segments": segments, "vias": vias}, pads, [], 20, 20)[2]
    finding = findings[0]
    assert finding["segment_index"] == 0
    assert finding["width_mm"] == 0.8
    if obstacle in {"via", "track"}:
        assert finding["other_via_index" if obstacle == "via" else "other_segment_index"] == (
            0 if obstacle == "via" else 1)


def test_only_through_hole_ground_can_rely_on_the_inner_plane_without_tracks():
    pads = [{"net": "GND", "shape": box(x, 2, x + 1, 3), "front": True, "through": True}
            for x in (3, 8)]
    empty = {"segments": [], "vias": []}
    assert not routed.validate(empty, pads, [], 20, 20)[2]
    pads[0]["through"] = False
    assert routed.validate(empty, pads, [], 20, 20)[2][0]["code"] == "invalid_routing"


def test_fingerprint_tracks_geometry_and_flags():
    pad = {"net": "A", "shape": box(2, 2, 3, 3), "center": (2.5, 2.5), "front": True,
           "through": False, "stencil_only": False}
    first = routed.fingerprint([pad], [], 20, 20)
    assert first == routed.fingerprint([pad], [], 20, 20)
    noise = {**pad, "center": (2.5 + 1e-14, 2.5), "shape": box(2 + 1e-14, 2, 3, 3)}
    assert first == routed.fingerprint([noise], [], 20, 20)
    assert first != routed.fingerprint([{**pad, "front": False}], [], 20, 20)
    assert first != routed.fingerprint([pad], [box(8, 8, 9, 9)], 20, 20)


def test_rejects_short_between_tracks_and_via_inside_pad():
    pads = [{"net": "A", "shape": box(2, 2, 3, 3), "center": (2.5, 2.5),
             "front": True, "through": False, "stencil_only": False},
            {"net": "B", "shape": box(15, 15, 16, 16), "center": (15.5, 15.5),
             "front": True, "through": False, "stencil_only": False}]
    routing = {"segments": [["A", 4, 4, 6, 4, "F.Cu"],
                            ["B", 5, 3, 5, 5, "F.Cu"]], "vias": []}
    assert routed.validate(routing, pads, [], 20, 20)[2]
    touching_drills = {"segments": [], "vias": [["A", 5, 5], ["A", 5.2, 5]]}
    assert routed.validate(touching_drills, pads, [], 20, 20)[2]
    routing = {"segments": [], "vias": [["A", 2.5, 2.5]]}
    assert routed.validate(routing, pads, [], 20, 20)[2]


@pytest.mark.parametrize("reverse", [False, True])
def test_wide_track_clearance_is_checked_in_both_orders(reverse):
    from shapely.geometry import LineString

    thin = routed._Piece("A", LineString([(3, 3), (7, 3)]), 0.1, {0}, False)
    wide = routed._Piece("B", LineString([(3, 3.8), (7, 3.8)]), 0.6, {0}, False)
    copper = [wide, thin] if reverse else [thin, wide]
    assert len(list(routed._too_close(copper, [], [], 20, 20))) == 1


def test_reports_every_violation_not_only_the_first():
    pads = [{"net": net, "shape": box(15, y, 16, y + 1), "front": True, "through": False}
            for net, y in (("A", 10), ("B", 13))]
    routing = {"segments": [["A", 3, 3, 7, 3, "F.Cu"], ["B", 5, 2, 5, 4, "F.Cu"],
                            ["A", 3, 7, 7, 7, "F.Cu"], ["B", 5, 6, 5, 8, "F.Cu"],
                            ["UNKNOWN", 3, 9, 4, 9, "F.Cu"]], "vias": []}
    traces, vias, findings = routed.validate(routing, pads, [], 20, 20)
    assert traces == vias == []
    assert len(findings) == 3
    assert any("Segment 4 names the net UNKNOWN" in finding["message"] for finding in findings)
    assert {(f["net"], tuple(f["at"]), f["against"]) for f in findings if "against" in f} == {
        ("A", (5, 3), "the B track on F.Cu"), ("A", (5, 7), "the B track on F.Cu")}


def test_clearance_finding_states_gap_width_and_clearance():
    pads = [{"net": "A", "shape": box(15, 15, 16, 16), "front": True, "through": False},
            {"net": "VBAT", "shape": box(17, 15, 18, 16), "front": True, "through": False}]
    routing = {"segments": [["VBAT", 3, 3, 7, 3, "F.Cu"], ["A", 3, 3.41, 7, 3.41, "F.Cu"]], "vias": []}
    finding = routed.validate(routing, pads, [], 20, 20)[2][0]
    assert finding["net"] == "VBAT"
    assert finding["layer"] == "F.Cu"
    assert finding["gap_mm"] == 0.16
    assert finding["clearance_mm"] == 0.2
    assert finding["against"] == "the A track on F.Cu"
    assert "0.16 mm from the A track" in finding["message"]
    assert "VBAT track 0.3 mm and the A track 0.2 mm wide." in finding["message"]


def test_missing_copper_lists_every_net_and_still_checks_geometry():
    pads = [{"net": net, "shape": box(x, y, x + 0.5, y + 0.5), "front": True, "through": False}
            for net, y in (("A", 10), ("B", 13)) for x in (10, 12)]
    routing = {"segments": [["A", 0.5, 3, 3, 3, "F.Cu"]], "vias": []}
    findings = routed.validate(routing, pads, [], 20, 20)[2]
    assert len(findings) == 2
    assert findings[0]["message"].startswith("No copper for net B.")
    assert findings[1]["against"] == "board edge"


def test_reports_are_capped():
    pads = [{"net": "A", "shape": box(15, 15, 16, 16), "front": True, "through": False}]
    routing = {"segments": [["UNKNOWN", 1, 1, 2, 2, "F.Cu"]] * 53, "vias": []}
    findings = routed.validate(routing, pads, [], 20, 20)[2]
    assert len(findings) == 51
    assert findings[-1]["message"] == "3 more problems are not listed."


def test_one_omitted_problem_uses_singular():
    pads = [{"net": "A", "shape": box(15, 15, 16, 16), "front": True, "through": False}]
    routing = {"segments": [["UNKNOWN", 1, 1, 2, 2, "F.Cu"]] * 51, "vias": []}
    assert routed.validate(routing, pads, [], 20, 20)[2][-1]["message"] == "1 more problem is not listed."


@pytest.mark.parametrize(("segment", "via", "text"), [
    (["UNKNOWN", 1, 1, 2, 2, "F.Cu"], None, "Segment 0 names the net UNKNOWN, which no pad is on."),
    (["A", 1, 1, 2, 2, "In1.Cu"], None, "Segment 0 is on In1.Cu, the GND plane; only GND copper may be drawn there."),
    (["A", 1, 1, 1, 1, "F.Cu"], None, "Segment 0 of net A has no length."),
    (None, ["UNKNOWN", 1, 1], "Via 0 names the net UNKNOWN, which no pad is on."),
])
def test_segment_errors_name_the_segment_and_reason(segment, via, text):
    pads = [{"net": "A", "shape": box(15, 15, 16, 16), "front": True, "through": False}]
    routing = {"segments": [segment] if segment else [], "vias": [via] if via else []}
    assert routed.validate(routing, pads, [], 20, 20)[2][0]["message"] == text


def test_a_via_keeps_its_distance_from_its_own_net():
    pads = [{"net": "A", "ref": "J1", "number": "1", "shape": box(4, 4, 5, 5),
             "front": True, "through": False}]
    routing = {"segments": [], "vias": [["A", 4.5, 4.5], ["A", 4.6, 4.5]]}
    findings = routed.validate(routing, pads, [], 20, 20)[2]
    assert len(findings) == 3
    assert any("pad J1.1 of its own net" in f["message"] for f in findings)
    assert all("Vias keep this distance from every pad and via, also of their own net." in f["message"] for f in findings)


def test_an_unlisted_pad_says_that_it_blocks_every_layer():
    pads = [{"net": "A", "shape": box(15, 15, 16, 16), "front": True, "through": False},
            {"net": "", "ref": "J1", "number": "MP", "shape": box(4, 4, 6, 6), "front": True, "through": False}]
    routing = {"segments": [["A", 3, 5, 7, 5, "B.Cu"]], "vias": []}
    assert "which the design does not list and which therefore blocks every layer" in (
        routed.validate(routing, pads, [], 20, 20)[2][0]["message"])


def test_a_gap_never_prints_as_the_required_clearance():
    pads = [{"net": "A", "shape": box(15, 15, 16, 16), "front": True, "through": False},
            {"net": "B", "shape": box(3, 3.29999, 7, 4), "front": True, "through": False}]
    routing = {"segments": [["A", 3, 3, 7, 3, "F.Cu"]], "vias": []}
    finding = routed.validate(routing, pads, [], 20, 20)[2][0]
    assert finding["gap_mm"] == 0.1999
    assert "0.1999 mm from" in finding["message"]


def test_an_exhausted_budget_is_reported(monkeypatch):
    monkeypatch.setattr(routed, "MAX_CHECKS", 0)
    monkeypatch.setattr(routed, "MAX_REPORTED", 1)
    pads = [{"net": "A", "shape": box(15, 15, 16, 16), "front": True, "through": False}]
    routing = {"segments": [["UNKNOWN", 1, 1, 2, 2, "F.Cu"], ["UNKNOWN", 2, 2, 3, 3, "F.Cu"],
                            ["A", 3, 3, 4, 3, "F.Cu"]], "vias": []}
    findings = routed.validate(routing, pads, [], 20, 20)[2]
    assert findings[0]["message"] == "Segment 0 names the net UNKNOWN, which no pad is on."
    assert findings[1]["message"] == "The copper is too dense to check completely; the check stopped after 0 comparisons."
    assert findings[2]["message"] == "1 more problem is not listed."


def test_full_cap_precedes_budget_and_omitted_count(monkeypatch):
    monkeypatch.setattr(routed, "MAX_CHECKS", 0)
    pads = [{"net": "A", "shape": box(20, 20, 21, 21), "front": True, "through": False}]
    routing = {"segments": [["UNKNOWN", 1, 1, 2, 2, "F.Cu"]] * 51 + [["A", 3, 3, 4, 3, "F.Cu"]], "vias": []}
    findings = routed.validate(routing, pads, [], 30, 30)[2]
    assert len(findings) == 52
    assert findings[49]["message"].startswith("Segment 49 ")
    assert findings[50]["message"] == "The copper is too dense to check completely; the check stopped after 0 comparisons."
    assert findings[51]["message"] == "1 more problem is not listed."


def test_plural_missing_nets_message():
    pads = [{"net": net, "shape": box(x, y, x + 0.5, y + 0.5), "front": True, "through": False}
            for net, y in (("A", 10), ("B", 13), ("C", 16)) for x in (10, 12)]
    findings = routed.validate({"segments": [], "vias": []}, pads, [], 30, 30)[2]
    assert findings[0]["message"] == ("No copper for 3 nets: A, B, C. Every net with two or more pads needs "
                                       "segments or vias, unchanged nets included.")


def test_tiny_positive_gap_is_described_as_touching():
    pads = [{"net": net, "shape": box(x, 25, x + 1, 26), "front": True, "through": False}
            for net, x in (("A", 20), ("B", 23))]
    routing = {"segments": [["A", 10, 10, 10, 20, "F.Cu"],
                            ["B", 10.20005, 10, 10.20005, 20, "F.Cu"]], "vias": []}
    finding = routed.validate(routing, pads, [], 30, 30)[2][0]
    assert finding["message"] == ("A track on F.Cu at (10, 10) touches the B track on F.Cu; "
                                   "0.2 mm is required. Trace draws this A track 0.2 mm wide.")
    assert finding["at"] == [10, 10]
    assert finding["gap_mm"] == 0


@pytest.mark.parametrize(("segment", "at"), [
    ([-5, -5, -4, -5], [-5, -5]),
    ([50, 10, 52, 10], [52, 10]),
    ([-3, 10, 5, 10], [-3, 10]),
])
def test_track_outside_board_names_position(segment, at):
    pads = [{"net": "A", "shape": box(20, 20, 21, 21), "front": True, "through": False}]
    routing = {"segments": [["A", *segment, "F.Cu"]], "vias": []}
    finding = routed.validate(routing, pads, [], 30, 30)[2][0]
    assert finding["message"] == (f"A track on F.Cu at ({at[0]}, {at[1]}) runs outside the board; "
                                   "copper keeps 0.5 mm from its edge.")
    assert finding["at"] == at
    assert finding["gap_mm"] == 0


def test_via_outside_board_names_position():
    pads = [{"net": "A", "shape": box(20, 20, 21, 21), "front": True, "through": False}]
    finding = routed.validate({"segments": [], "vias": [["A", -1, 5]]}, pads, [], 30, 30)[2][0]
    assert finding["message"] == "A via at (-1, 5) lies outside the board; copper keeps 0.5 mm from its edge."
    assert finding["gap_mm"] == 0


def test_via_near_board_corner_reports_exact_gap():
    pads = [{"net": "A", "shape": box(20, 20, 21, 21), "front": True, "through": False}]
    finding = routed.validate({"segments": [], "vias": [["A", 0.7, 0.7]]}, pads, [], 30, 30)[2][0]
    assert finding["message"] == "A via at (0.7, 0.7) is 0.4 mm from the board edge; 0.5 mm is required."
    assert finding["gap_mm"] == 0.4
    assert finding["at"] == [0.7, 0.7]


def test_copper_edge_reaching_board_edge_still_touches():
    pads = [{"net": "A", "shape": box(20, 20, 21, 21), "front": True, "through": False}]
    finding = routed.validate({"segments": [["A", 0.05, 5, 3, 5, "F.Cu"]], "vias": []},
                              pads, [], 30, 30)[2][0]
    assert finding["message"] == "A track on F.Cu at (0.05, 5) touches the board edge; 0.5 mm is required."


def test_exact_gap_between_vias_has_no_float_noise():
    pads = [{"net": "A", "shape": box(20, 20, 21, 21), "front": True, "through": False}]
    finding = routed.validate({"segments": [], "vias": [["A", 10, 10], ["A", 10.7, 10]]},
                              pads, [], 30, 30)[2][0]
    assert finding["message"] == ("A via at (10, 10) is 0.1 mm from the A via at (10.7, 10); "
                                   "0.2 mm is required. Vias keep this distance from every pad and via, also of their own net.")
    assert finding["gap_mm"] == 0.1


@pytest.mark.parametrize(("other", "keepouts", "expected"), [
    ({"net": "B", "ref": "U1", "number": "3", "no_connect": True}, [],
     "pad U1.3 (not connected)"),
    ({"net": "", "ref": "J1", "number": ""}, [], "a hole of J1"),
    ({"net": "", "ref": "U5", "number": "", "stencil_only": True}, [], "a paste opening of U5"),
    (None, [box(4, 4, 5, 5)], "a keepout from (4, 4) to (5, 5)"),
])
def test_via_reports_other_object(other, keepouts, expected):
    pads = [{"net": "A", "shape": box(20, 20, 21, 21), "front": True, "through": False}]
    if other:
        pads.append({"shape": box(4, 4, 5, 5), "front": True, "through": False, **other})
    finding = routed.validate({"segments": [], "vias": [["A", 4.5, 4.5]]}, pads, keepouts, 30, 30)[2][0]
    assert finding["message"] == f"A via at (4.5, 4.5) touches {expected}; 0.2 mm is required."
    assert finding["at"] == [4.5, 4.5]


def test_point_never_displays_negative_zero():
    pads = [{"net": "A", "shape": box(20, 20, 21, 21), "front": True, "through": False}]
    finding = routed.validate({"segments": [], "vias": [["A", -0.00001, 5]]}, pads, [], 30, 30)[2][0]
    assert finding["message"] == "A via at (0, 5) lies outside the board; copper keeps 0.5 mm from its edge."


@pytest.mark.parametrize("segment", [
    ["A", 0.5, 4, 5, 4, "F.Cu"],
    ["A", 4, 4, 6, 4, "In1.Cu"],
    ["UNKNOWN", 4, 4, 6, 4, "F.Cu"],
    ["A", 4, 4, 4, 4, "F.Cu"],
])
def test_rejects_invalid_segment(segment):
    pads = [{"net": "A", "shape": box(2, 2, 3, 3), "center": (2.5, 2.5),
             "front": True, "through": False, "stencil_only": False}]
    assert routed.validate({"segments": [segment], "vias": []}, pads, [], 20, 20)[2]


def test_keepout_clearance_and_power_width():
    pads = [{"net": "VCC", "shape": box(2, 2, 3, 3), "center": (2.5, 2.5),
             "front": True, "through": False, "stencil_only": False}]
    routing = {"segments": [["VCC", 4, 4, 6, 4, "F.Cu"]], "vias": []}
    traces, _, findings = routed.validate(routing, pads, [], 20, 20)
    assert not findings
    assert traces[0][3] == 0.3
    assert routed.validate(routing, pads, [box(5, 4.3, 6, 5)], 20, 20)[2]


def test_missing_copper_for_connected_pads_is_a_generation_error():
    pads = [{"net": "A", "shape": box(x, 2, x + 1, 3), "front": True, "through": False}
            for x in (2, 10)]
    assert routed.validate({"segments": [], "vias": []}, pads, [], 20, 20)[2]


@pytest.mark.parametrize("layers,autoroute", [(2, True), (4, False)])
def test_routing_requires_four_layer_autoroute(layers, autoroute):
    data = design()
    data.update(layers=layers, autoroute=autoroute,
                routing={"fingerprint": "a" * 64, "segments": [], "vias": []})
    with pytest.raises(ValidationError):
        Design.model_validate(data)


def test_stale_routing_falls_back_and_invalid_routing_blocks(tmp_path, monkeypatch):
    root = tmp_path / "library"
    (root / "X.pretty").mkdir(parents=True)
    (root / "X.pretty" / "Y.kicad_mod").write_text(
        '(footprint "Y" (layer "F.Cu") '
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))'
    )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(root))
    data = design()
    data["routing"] = {"fingerprint": "0" * 64, "segments": [], "vias": []}
    findings = generate_pcb(data, tmp_path / "stale")
    assert any(finding["code"] == "routing_stale" for finding in findings)
    pad = {"net": "A", "shape": box(4.5, 4.5, 5.5, 5.5), "center": (5, 5),
           "front": True, "through": False, "stencil_only": False}
    data["routing"] = {"fingerprint": routed.fingerprint([pad], [], 20.0, 20.0),
                       "segments": [["A", 0.5, 4, 5, 4, "F.Cu"]], "vias": []}
    findings = generate_pcb(data, tmp_path / "invalid")
    assert any(finding["code"] == "invalid_routing" for finding in findings)
    assert "(segment " not in (tmp_path / "invalid").read_text()


def test_native_mixed_width_and_saved_unplated_clearance(tmp_path, monkeypatch):
    from tracecad.pcb import place_part, write_board

    root = tmp_path / "library"
    (root / "X.pretty").mkdir(parents=True)
    (root / "X.pretty" / "Y.kicad_mod").write_text(
        '(footprint "Y" (layer "F.Cu") '
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")) '
        '(pad "" np_thru_hole circle (at 2 0.83) (size 1 1) (drill 1) (layers "*.Cu" "*.Mask")))'
    )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(root))
    data = design()
    pads = place_part(data["components"][0]).pads
    data["routing"] = {"fingerprint": routed.fingerprint(pads, [], 20, 20),
                       "segments": [["A", 5, 5, 9, 5, "F.Cu", 0.2],
                                    ["A", 9, 5, 10, 5, "F.Cu"]],
                       "vias": [], "net_widths_mm": {"A": 0.8}}
    saved = write_board(data, tmp_path / "saved")
    assert not [f for f in saved.findings if f["code"] == "invalid_routing"]
    content = (tmp_path / "saved").read_text()
    assert "(width 0.2)" in content and "(width 0.8)" in content
    strict = write_board(data, tmp_path / "strict", strict_routing=True, fingerprint_supplied=True)
    assert any(f.get("clearance_mm") == 0.25 for f in strict.findings)
    assert "(segment " not in (tmp_path / "strict").read_text()


def test_no_connect_fingerprints_preserve_legacy_name():
    pad = {"shape": box(0, 0, 1, 1), "center": (0.5, 0.5), "net": "unconnected-(J1-Pad1)",
           "front": True, "through": False, "ref": "J1", "number": "1", "no_connect": True}
    fingerprints = routed.Fingerprints([pad], [], 10, 10)
    assert fingerprints.naming({("J1", "1")}) == "d24b65214babf41069f4444ee79dbeeac8ac1ea7e3521d34a6bc0a9f89169495"
    unlisted = {**pad, "net": "", "no_connect": False}
    assert fingerprints.current == routed.fingerprint([unlisted], [], 10, 10)


def test_binding_no_connects_and_history(tmp_path, monkeypatch):
    import copy
    import json

    import sexpdata

    from tracecad import pcb
    from tracecad.engine import generate

    root = tmp_path / "library"
    (root / "X.pretty").mkdir(parents=True)
    (root / "X.pretty" / "Y.kicad_mod").write_text(
        '(footprint "Y" (layer "F.Cu") '
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")) '
        '(pad "2" smd rect (at 5 0) (size 1 1) (layers "F.Cu")) '
        '(pad "3" smd rect (at 0 5) (size 1 1) (layers "F.Cu")) '
        '(pad "MP" smd rect (at 5 5) (size 1 1) (layers "F.Cu")) '
        '(pad "MP" smd rect (at 8 5) (size 1 1) (layers "F.Cu")))'
    )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(root))
    data = design()
    data["components"][0]["pins"] = {"1": "A", "2": "A"}
    captured = []

    def capture(pads, keepouts, width, height, *args):
        captured[:] = [routed.Fingerprints(pads, keepouts, width, height)]
        return [], [], []

    monkeypatch.setattr(pcb, "route_multilayer", capture)
    pcb.write_board(data, tmp_path / "initial")
    current = captured[0].current
    data["routing"] = {"fingerprint": current, "segments": [["A", 5, 5, 10, 5, "F.Cu"]], "vias": []}
    initial = pcb.write_board(data, tmp_path / "bound")
    assert not any(f["code"] in {"routing_stale", "invalid_routing"} for f in initial.findings)
    data["components"][0]["pins"].update({"3": "", "MP": ""})
    marked = pcb.write_board(data, tmp_path / "marked")
    assert not any(f["code"] in {"routing_stale", "invalid_routing"} for f in marked.findings)
    board = sexpdata.loads((tmp_path / "marked").read_text())
    names = [node[2] for node in board if isinstance(node, list) and str(node[0]) == "net"]
    assert "unconnected-(R1-PadMP)" in names
    assert "unconnected-(R1-PadMP)_1" in names
    copper = lambda path: [node for node in sexpdata.loads(path.read_text())
                           if isinstance(node, list) and str(node[0]) in {"segment", "via"}]
    assert copper(tmp_path / "bound") == copper(tmp_path / "marked")
    assert copper(tmp_path / "marked")
    own = {("R1", "3"), ("R1", "MP")}
    data["routing"]["fingerprint"] = captured[0].naming(own)
    legacy_own = pcb.write_board(data, tmp_path / "legacy-own")
    assert legacy_own.restamped is None
    assert not any(f["code"] in {"routing_stale", "invalid_routing"} for f in legacy_own.findings)
    generate(data, tmp_path)
    assert json.loads((tmp_path / "design.json").read_text())["routing"]["fingerprint"] == data["routing"]["fingerprint"]
    real_change = copy.deepcopy(data)
    real_change["components"][0]["pins"]["1"] = ""
    assert any(f["code"] == "routing_stale" for f in pcb.write_board(real_change, tmp_path / "real-change", [set()]).findings)

    old = copy.deepcopy(data)
    old["components"][0]["pins"].pop("MP")
    old["routing"] = None
    pcb.write_board(old, tmp_path / "old")
    earlier = {("R1", "3")}
    legacy = captured[0].naming(earlier)
    data["routing"]["fingerprint"] = legacy
    assert any(f["code"] == "routing_stale" for f in pcb.write_board(data, tmp_path / "stale").findings)
    result = pcb.write_board(data, tmp_path / "restamped", [earlier])
    assert result.restamped == current
    generate(data, tmp_path, [earlier])
    assert json.loads((tmp_path / "design.json").read_text())["routing"]["fingerprint"] == current
    data["routing"]["fingerprint"] = current

    def unexpected():
        raise AssertionError("history was consumed")
        yield

    assert pcb.write_board(data, tmp_path / "lazy", unexpected()).restamped is None
    data["components"][0]["x"] += 1
    assert any(f["code"] == "routing_stale" for f in pcb.write_board(data, tmp_path / "moved", [earlier]).findings)


def test_unlisted_pad_blocks_back_copper_after_no_connect_removed():
    base = {"shape": box(4.5, 4.5, 5.5, 5.5), "center": (5, 5), "front": True, "through": False}
    pads = [{**base, "net": "unconnected-(R1-Pad1)", "no_connect": True},
            {**base, "shape": box(1.5, 4.5, 2.5, 5.5), "center": (2, 5), "net": "A"}]
    routing = {"segments": [["A", 2, 5, 8, 5, "B.Cu"]], "vias": []}
    assert not routed.validate(routing, pads, [], 20, 20)[2]
    pads[0] = {**pads[0], "net": "", "no_connect": False}
    assert routed.validate(routing, pads, [], 20, 20)[2][0]["code"] == "invalid_routing"


def test_copper_under_a_pad_that_is_no_longer_listed_is_stale_not_invalid(tmp_path, monkeypatch):
    from tracecad import pcb

    root = tmp_path / "library"
    (root / "X.pretty").mkdir(parents=True)
    (root / "X.pretty" / "Y.kicad_mod").write_text(
        '(footprint "Y" (layer "F.Cu") '
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")) '
        '(pad "2" smd rect (at 6 0) (size 1 1) (layers "F.Cu")) '
        '(pad "3" smd rect (at 3 0) (size 1 1) (layers "F.Cu")))'
    )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(root))
    data = design()
    data["components"][0]["pins"] = {"1": "A", "2": "A", "3": ""}
    under_pad_3 = [["A", 5, 5, 11, 5, "B.Cu"]]
    stamped = []

    def stamp(pads, keepouts, width, height):
        stamped.append(routed.fingerprint(pads, keepouts, width, height))
        return [], [], []

    monkeypatch.setattr(pcb, "route_multilayer", stamp)
    pcb.write_board(data, tmp_path / "unrouted")
    monkeypatch.undo()
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(root))
    data["routing"] = {"fingerprint": stamped[0], "segments": under_pad_3, "vias": []}
    listed = pcb.write_board(data, tmp_path / "listed")
    assert not any(f["code"] in {"routing_stale", "invalid_routing"} for f in listed.findings)
    assert '(layer "B.Cu")' in (tmp_path / "listed").read_text()

    del data["components"][0]["pins"]["3"]
    unlisted = pcb.write_board(data, tmp_path / "unlisted")
    assert [f["code"] for f in unlisted.findings if f["code"] in {"routing_stale", "invalid_routing"}] == ["routing_stale"]
    assert unlisted.restamped is None

    data["routing"]["segments"] = [["A", 0.5, 5, 11, 5, "B.Cu"]]
    wrong = pcb.write_board(data, tmp_path / "wrong")
    assert {f["code"] for f in wrong.findings if f["code"] in {"routing_stale", "invalid_routing"}} == {"invalid_routing"}
    assert "(segment " not in (tmp_path / "wrong").read_text()


def test_legacy_net_table_and_pad_nodes(tmp_path, monkeypatch):
    import sexpdata

    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path / "missing"))
    data = design()
    data["autoroute"] = False
    data["components"][0]["pins"] = {"1": "A", "2": ""}
    generate_pcb(data, tmp_path / "board")
    board = sexpdata.loads((tmp_path / "board").read_text())
    nets = [node for node in board if isinstance(node, list) and str(node[0]) == "net"]
    assert [(node[1], node[2]) for node in nets] == [(0, ""), (1, "A"), (2, "unconnected-(R1-Pad2)")]
    footprint = next(node for node in board if isinstance(node, list) and str(node[0]) == "footprint")
    pads = [node for node in footprint if isinstance(node, list) and str(node[0]) == "pad"]
    assert [(pad[1], str(pad[-1][0]), pad[-1][1], pad[-1][2]) for pad in pads] == [
        ("1", "net", 1, "A"), ("2", "net", 2, "unconnected-(R1-Pad2)")
    ]


@pytest.mark.parametrize("layers", [2, 4])
def test_regular_routers_do_not_join_duplicate_no_connects(tmp_path, monkeypatch, layers):
    import sexpdata

    root = tmp_path / "library"
    (root / "X.pretty").mkdir(parents=True)
    (root / "X.pretty" / "Y.kicad_mod").write_text(
        '(footprint "Y" (layer "F.Cu") '
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")) '
        '(pad "2" smd rect (at 5 0) (size 1 1) (layers "F.Cu")) '
        '(pad "MP" smd rect (at 0 5) (size 1 1) (layers "F.Cu")) '
        '(pad "MP" smd rect (at 5 5) (size 1 1) (layers "F.Cu")))'
    )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(root))
    data = design()
    data["layers"] = layers
    data["components"][0]["pins"] = {"1": "A", "2": "A", "MP": ""}
    generate_pcb(data, tmp_path / "board")
    board = sexpdata.loads((tmp_path / "board").read_text())
    nets = {node[1]: node[2] for node in board if isinstance(node, list) and str(node[0]) == "net"}
    segments = [node for node in board if isinstance(node, list) and str(node[0]) == "segment"]
    assert segments
    assert all(not nets[next(part[1] for part in segment if isinstance(part, list) and str(part[0]) == "net")]
               .startswith("unconnected-(") for segment in segments)
