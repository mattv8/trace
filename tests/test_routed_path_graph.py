import time

import pytest
from shapely.geometry import Point, box
from shapely.ops import unary_union

from tracecad import routed_path_graph
from tracecad.routed_path_graph import (
    BoardCopper,
    PadContact,
    TrackSegment,
    ViaBarrel,
    build_net_graph,
    find_access_to_polygons,
    find_all_polygon_accesses,
    find_supply_path,
    read_board_copper,
    with_polygon_contacts,
)


def pad(ref, pin, center, layers=("F.Cu",), net="N", half=0.25, through=False):
    x, y = center
    return PadContact(
        ref,
        pin,
        net,
        center,
        tuple(layers),
        box(x - half, y - half, x + half, y + half),
        through,
    )


def track(start, end, layer="F.Cu", width=0.2):
    return TrackSegment(start, end, layer, width)


def via(at, layers=("F.Cu", "B.Cu"), diameter=0.6, drill=0.3):
    return ViaBarrel(at, tuple(layers), diameter, drill)


def copper(
    pads=(),
    tracks=(),
    vias=(),
    layers=("F.Cu", "B.Cu"),
    net="N",
    unsupported=(),
    unfilled=(),
):
    by_pad: dict[tuple[str, str], list[PadContact]] = {}
    for contact in pads:
        by_pad.setdefault((contact.ref, contact.pin), []).append(contact)
    return BoardCopper(
        layers,
        by_pad,
        {net: list(tracks)},
        {net: list(vias)},
        {},
        set(unfilled),
        set(unsupported),
    )


def segment_length(segment):
    (x0, y0), (x1, y1) = segment["from_mm"], segment["to_mm"]
    return ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5


def has_vertical_bridge(geometry, x, dy):
    return any(
        seg["from_mm"][0] == x
        and seg["to_mm"][0] == x
        and abs(abs(seg["to_mm"][1] - seg["from_mm"][1]) - dy) < 1e-6
        for seg in geometry["segments"]
    )


def test_reads_repeated_pads_and_records_unfilled_zone():
    board = """(kicad_pcb
      (layers (0 "F.Cu" signal) (31 "B.Cu" signal))
      (net 1 "VCC")
      (footprint "test" (at 0 0) (property "Reference" "J1")
        (pad "1" thru_hole circle (at 0 0) (size 1 1) (layers "*.Cu") (net 1 "VCC"))
        (pad "1" smd rect (at 2 0) (size 1 1) (layers "F.Cu") (net 1 "VCC")))
      (segment (start 0 0) (end 2 0) (width 0.2) (layer "F.Cu") (net 1))
      (via (at 2 0) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1))
      (zone (net 1) (layer "B.Cu")
        (polygon (pts (xy 0 0) (xy 3 0) (xy 3 3) (xy 0 3)))))
    """
    copper_read = read_board_copper(board)
    assert len(copper_read.pads["J1", "1"]) == 2
    assert copper_read.pads["J1", "1"][0].layers == ("F.Cu", "B.Cu")
    assert copper_read.tracks["VCC"][0].end == (2, 0)
    assert copper_read.vias["VCC"][0].layers == ("F.Cu", "B.Cu")
    assert copper_read.fills == {}
    assert copper_read.unfilled_zone_layers == {("VCC", "B.Cu")}


def test_named_nets_keep_kicad_stack_order_not_numeric_ids_and_unsupported_arc():
    # KiCad 10 table in physical stack order; the numeric IDs are not monotonic.
    board = """(kicad_pcb
      (layers (0 "F.Cu" signal) (4 "In1.Cu" signal)
              (6 "In2.Cu" signal) (2 "B.Cu" signal))
      (footprint "test" (at 0 0) (property "Reference" "J1")
        (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net "VCC")))
      (segment (start 0 0) (end 2 0) (width 0.2) (layer "In1.Cu") (net "VCC"))
      (via (at 2 0) (size 0.6) (drill 0.3) (layers "F.Cu" "In2.Cu") (net "VCC"))
      (arc (net "VCC")))
    """
    copper_read = read_board_copper(board)
    assert copper_read.stack_layers == ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
    assert copper_read.vias["VCC"][0].layers == ("F.Cu", "In1.Cu", "In2.Cu")
    assert copper_read.tracks["VCC"][0].layer == "In1.Cu"
    assert copper_read.pads["J1", "1"][0].net == "VCC"
    assert copper_read.unsupported_nets == {"VCC"}


def test_route_through_inner_layer_uses_stack_order_for_via_span():
    stack = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
    board = copper(
        pads=[pad("J1", "1", (0, 0)), pad("J2", "1", (4, 0), ("In2.Cu",))],
        tracks=[track((0, 0), (2, 0), "F.Cu"), track((2, 0), (4, 0), "In2.Cu")],
        vias=[via((2, 0), layers=("F.Cu", "In1.Cu", "In2.Cu"))],
        layers=stack,
    )

    outcome = find_supply_path(
        board, ("J1", "1"), ("J2", "1"), max_length_mm=4.0, max_vias=1
    )

    assert outcome.status == "pass"
    assert outcome.length_mm == pytest.approx(3.5)
    assert outcome.via_count == 1
    assert outcome.layer_changes == 1
    assert outcome.layers == ("F.Cu", "In2.Cu")


def test_direct_front_trace_passes_with_plain_segment_between_pad_edges():
    board = copper(
        pads=[pad("J1", "1", (0, 0)), pad("J1", "2", (2, 0))],
        tracks=[track((0, 0), (2, 0))],
    )

    outcome = find_supply_path(
        board, ("J1", "1"), ("J1", "2"), max_length_mm=2.0, max_vias=0
    )

    assert outcome.status == "pass"
    assert outcome.reason is None
    assert outcome.length_mm == pytest.approx(1.5)
    assert (outcome.via_count, outcome.layer_changes) == (0, 0)
    assert outcome.layers == ("F.Cu",)
    assert outcome.geometry["segments"] == [
        {"from_mm": [0.25, 0.0], "to_mm": [1.75, 0.0], "layer": "F.Cu", "width_mm": 0.2}
    ]
    assert outcome.geometry["vias"] == []
    assert [entry["pin"] for entry in outcome.geometry["pads"]] == ["1", "2"]


def test_b_cu_detour_between_nearby_pads_fails_on_via_budget():
    board = copper(
        pads=[pad("J1", "1", (0, 0)), pad("J1", "2", (2, 0))],
        tracks=[
            track((0, 0), (0, 3)),
            track((0, 3), (2, 3), "B.Cu"),
            track((2, 3), (2, 0)),
        ],
        vias=[via((0, 3)), via((2, 3))],
    )

    outcome = find_supply_path(
        board, ("J1", "1"), ("J1", "2"), max_length_mm=10.0, max_vias=1
    )

    assert outcome.status == "fail"
    assert outcome.length_mm == pytest.approx(7.5)
    assert outcome.via_count == 2
    assert outcome.layer_changes == 2
    assert outcome.layers == ("F.Cu", "B.Cu")
    assert sum(
        segment_length(seg) for seg in outcome.geometry["segments"]
    ) == pytest.approx(7.5)
    assert {tuple(v["at_mm"]) for v in outcome.geometry["vias"]} == {(0, 3), (2, 3)}
    assert all(
        v["diameter_mm"] == 0.6 and v["drill_mm"] == 0.3
        for v in outcome.geometry["vias"]
    )


def test_same_detour_passes_when_via_budget_allows_it():
    board = copper(
        pads=[pad("J1", "1", (0, 0)), pad("J1", "2", (2, 0))],
        tracks=[
            track((0, 0), (0, 3)),
            track((0, 3), (2, 3), "B.Cu"),
            track((2, 3), (2, 0)),
        ],
        vias=[via((0, 3)), via((2, 3))],
    )

    outcome = find_supply_path(
        board, ("J1", "1"), ("J1", "2"), max_length_mm=10.0, max_vias=2
    )

    assert outcome.status == "pass"
    assert outcome.length_mm == pytest.approx(7.5)


def test_pareto_shorter_two_via_route_fails_while_longer_zero_via_route_passes():
    board = copper(
        pads=[pad("J1", "1", (0, 0)), pad("J1", "2", (10, 0))],
        tracks=[
            track((0, 0), (0, -2)),
            track((0, -2), (10, -2)),
            track((10, -2), (10, 0)),
            track((0, 0), (0, 1)),
            track((0, 1), (10, 1), "B.Cu"),
            track((10, 1), (10, 0)),
        ],
        vias=[via((0, 1)), via((10, 1))],
    )

    passing = find_supply_path(
        board, ("J1", "1"), ("J1", "2"), max_length_mm=14.0, max_vias=1
    )
    failing = find_supply_path(
        board, ("J1", "1"), ("J1", "2"), max_length_mm=12.0, max_vias=1
    )

    assert passing.status == "pass"
    assert passing.length_mm == pytest.approx(13.5)
    assert passing.via_count == 0
    assert failing.status == "fail"
    assert failing.length_mm == pytest.approx(11.5)
    assert failing.via_count == 2


def test_wide_overlapping_parallel_tracks_connect_without_centerline_crossing():
    board = copper(
        pads=[pad("J1", "1", (0, 0)), pad("J1", "2", (2, 3))],
        tracks=[track((0, 0), (4, 0), width=1.0), track((2, 0.3), (2, 3), width=1.0)],
    )

    outcome = find_supply_path(
        board, ("J1", "1"), ("J1", "2"), max_length_mm=5.0, max_vias=0
    )

    assert outcome.status == "pass"
    assert outcome.length_mm == pytest.approx(4.5)
    assert outcome.via_count == 0
    assert has_vertical_bridge(outcome.geometry, 2.0, 0.3)


def test_true_parallel_wide_tracks_bridge_at_pad_split_points_not_overlap_ends():
    # Two 10 mm tracks, 1 mm wide, 0.8 mm apart; both pads at x=9.
    board = copper(
        pads=[pad("J1", "1", (9, 0)), pad("J1", "2", (9, 0.8))],
        tracks=[
            track((0, 0), (10, 0), width=1.0),
            track((0, 0.8), (10, 0.8), width=1.0),
        ],
    )

    outcome = find_supply_path(
        board, ("J1", "1"), ("J1", "2"), max_length_mm=2.0, max_vias=0
    )

    assert outcome.status == "pass"
    assert outcome.length_mm == pytest.approx(0.8)
    assert outcome.via_count == 0
    bridges = [seg for seg in outcome.geometry["segments"] if "kind" in seg]
    assert bridges
    assert all(seg["kind"] == "overlap_bridge" for seg in bridges)
    assert all(seg["width_mm"] == 1.0 for seg in bridges)


def test_t_junction_mid_segment_connects_tracks():
    board = copper(
        pads=[pad("J1", "1", (0, 0)), pad("J1", "2", (2, 3))],
        tracks=[track((0, 0), (4, 0)), track((2, 0), (2, 3))],
    )

    outcome = find_supply_path(
        board, ("J1", "1"), ("J1", "2"), max_length_mm=5.0, max_vias=0
    )

    assert outcome.status == "pass"
    assert outcome.length_mm == pytest.approx(4.5)


def test_same_layer_crossing_connects_tracks():
    board = copper(
        pads=[pad("J1", "1", (0, 0)), pad("J1", "2", (2, 2))],
        tracks=[track((0, 0), (4, 0)), track((2, -2), (2, 2))],
    )

    outcome = find_supply_path(
        board, ("J1", "1"), ("J1", "2"), max_length_mm=4.0, max_vias=0
    )

    assert outcome.status == "pass"
    assert outcome.length_mm == pytest.approx(3.5)


def test_unjoined_cross_layer_crossing_is_unrouted_not_euclidean():
    board = copper(
        pads=[pad("J1", "1", (0, 0)), pad("J1", "2", (2, 2), layers=("B.Cu",))],
        tracks=[track((0, 0), (4, 0)), track((2, -2), (2, 2), "B.Cu")],
    )

    outcome = find_supply_path(
        board, ("J1", "1"), ("J1", "2"), max_length_mm=10.0, max_vias=5
    )

    assert outcome.status == "unknown"
    assert outcome.reason == "unrouted"
    assert outcome.length_mm is None
    assert outcome.geometry is None


def test_track_envelope_contacts_pad_it_only_overlaps_by_width():
    # 0.20 mm track ends at (2, 0); the pad's bottom edge is 0.05 mm off the centreline,
    # so the track's envelope first meets the pad at the centreline point nearest it.
    board = copper(
        pads=[pad("J1", "1", (0, 0)), pad("J1", "2", (2, 0.30), half=0.25)],
        tracks=[track((0, 0), (2, 0), width=0.2)],
    )

    outcome = find_supply_path(
        board, ("J1", "1"), ("J1", "2"), max_length_mm=2.0, max_vias=0
    )

    assert outcome.status == "pass"
    assert outcome.length_mm == pytest.approx(1.5)
    assert outcome.geometry["segments"][-1]["to_mm"] == [1.75, 0.0]


def test_exact_length_limit_passes_despite_float_noise():
    board = copper(
        pads=[
            pad("J1", "1", (100, 0), half=0.25),
            pad("J1", "2", (101.7, 0), half=0.25),
        ],
        tracks=[track((100, 0), (101.7, 0))],
    )

    outcome = find_supply_path(
        board, ("J1", "1"), ("J1", "2"), max_length_mm=1.2, max_vias=0
    )

    assert outcome.status == "pass"
    assert outcome.length_mm == pytest.approx(1.2)


def test_repeated_pad_numbers_on_one_footprint_are_all_sources():
    board = copper(
        pads=[pad("J1", "1", (0, 0)), pad("J1", "1", (4, 0)), pad("J2", "1", (8, 0))],
        tracks=[track((4, 0), (8, 0))],
    )

    outcome = find_supply_path(
        board, ("J1", "1"), ("J2", "1"), max_length_mm=4.0, max_vias=0
    )

    assert outcome.status == "pass"
    assert outcome.length_mm == pytest.approx(3.5)


def test_through_hole_pad_transition_counts_a_layer_change_without_a_via():
    board = copper(
        pads=[
            pad("J1", "1", (0, 0)),
            pad("T1", "1", (2, 0), ("F.Cu", "B.Cu"), through=True),
            pad("J2", "1", (4, 0), ("B.Cu",)),
        ],
        tracks=[track((0, 0), (2, 0), "F.Cu"), track((2, 0), (4, 0), "B.Cu")],
    )

    outcome = find_supply_path(
        board, ("J1", "1"), ("J2", "1"), max_length_mm=4.0, max_vias=0
    )

    assert outcome.status == "pass"
    assert outcome.length_mm == pytest.approx(3.0)
    assert outcome.via_count == 0
    assert outcome.layer_changes == 1
    assert outcome.layers == ("F.Cu", "B.Cu")
    assert [entry["ref"] for entry in outcome.geometry["pads"]] == ["J1", "T1", "J2"]


def test_four_layer_single_through_via_counts_exactly_one_via():
    stack = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
    board = copper(
        pads=[pad("J1", "1", (0, 0)), pad("J2", "1", (0, 4), ("B.Cu",))],
        tracks=[track((0, 0), (0, 2), "F.Cu"), track((0, 2), (0, 4), "B.Cu")],
        vias=[via((0, 2), layers=stack)],
        layers=stack,
    )

    outcome = find_supply_path(
        board, ("J1", "1"), ("J2", "1"), max_length_mm=4.0, max_vias=1
    )

    assert outcome.status == "pass"
    assert outcome.length_mm == pytest.approx(3.5)
    assert outcome.via_count == 1
    assert outcome.layer_changes == 1
    assert outcome.layers == ("F.Cu", "B.Cu")
    assert len(outcome.geometry["vias"]) == 1


def test_missing_pad_is_unknown():
    board = copper(pads=[pad("J1", "1", (0, 0))], tracks=[])

    outcome = find_supply_path(
        board, ("J1", "1"), ("X", "9"), max_length_mm=10.0, max_vias=0
    )

    assert (outcome.status, outcome.reason) == ("unknown", "missing_pad")


def test_net_mismatch_is_unknown():
    board = copper(
        pads=[pad("J1", "1", (0, 0), net="N"), pad("J1", "2", (2, 0), net="M")],
        tracks=[track((0, 0), (2, 0))],
    )

    outcome = find_supply_path(
        board, ("J1", "1"), ("J1", "2"), max_length_mm=10.0, max_vias=0
    )

    assert (outcome.status, outcome.reason) == ("unknown", "net_mismatch")


def test_empty_net_is_unrouted():
    board = copper(
        pads=[pad("J1", "1", (0, 0), net=""), pad("J1", "2", (2, 0), net="")], tracks=[]
    )

    outcome = find_supply_path(
        board, ("J1", "1"), ("J1", "2"), max_length_mm=10.0, max_vias=0
    )

    assert (outcome.status, outcome.reason) == ("unknown", "unrouted")


def test_open_route_is_unrouted_and_never_reports_euclidean_distance():
    board = copper(pads=[pad("J1", "1", (0, 0)), pad("J1", "2", (1, 1))], tracks=[])

    outcome = find_supply_path(
        board, ("J1", "1"), ("J1", "2"), max_length_mm=10.0, max_vias=0
    )

    assert (outcome.status, outcome.reason) == ("unknown", "unrouted")
    assert outcome.length_mm is None
    assert outcome.geometry is None


def test_unsupported_geometry_on_the_net_is_unknown_even_with_a_track():
    board = copper(
        pads=[pad("J1", "1", (0, 0)), pad("J1", "2", (2, 0))],
        tracks=[track((0, 0), (2, 0))],
        unsupported=["N"],
    )

    outcome = find_supply_path(
        board, ("J1", "1"), ("J1", "2"), max_length_mm=10.0, max_vias=0
    )

    assert (outcome.status, outcome.reason) == ("unknown", "unsupported_geometry")


def test_unsupported_pad_is_unknown_not_missing_and_rotated_pad_connects():
    board = """(kicad_pcb
      (layers (0 "F.Cu" signal) (2 "B.Cu" signal))
      (footprint "test" (at 0 0) (property "Reference" "J1")
        (pad "1" smd trapezoid (at 0 0) (size 1 1) (layers "F.Cu") (net "VCC"))
        (pad "2" smd rect (at 2 0) (size 1 1) (layers "F.Cu") (net "VCC")))
      (footprint "test" (at 0 0) (property "Reference" "J2")
        (pad "1" smd rect (at 0 0 90) (size 2 0.5) (layers "F.Cu") (net "VCC")))
      (segment (start 0 0) (end 2 0) (width 0.2) (layer "F.Cu") (net "VCC")))
    """
    copper_read = read_board_copper(board)

    assert ("J1", "1") in copper_read.unsupported_pads
    assert ("J1", "1") not in copper_read.pads
    outcome = find_supply_path(
        copper_read, ("J1", "1"), ("J1", "2"), max_length_mm=10.0, max_vias=0
    )
    assert (outcome.status, outcome.reason) == ("unknown", "unsupported_geometry")

    rotated = copper_read.pads["J2", "1"][0].polygon.bounds
    assert rotated == pytest.approx((-0.25, -1.0, 0.25, 1.0))


def test_rotated_pad_connects_along_its_long_axis():
    board = """(kicad_pcb
      (layers (0 "F.Cu" signal) (2 "B.Cu" signal))
      (footprint "test" (at 0 0) (property "Reference" "J1")
        (pad "1" smd rect (at 0 0 90) (size 2 0.5) (layers "F.Cu") (net "VCC")))
      (footprint "test" (at 0 3) (property "Reference" "J2")
        (pad "1" smd rect (at 0 0) (size 0.5 0.5) (layers "F.Cu") (net "VCC")))
      (segment (start 0 0) (end 0 3) (width 0.2) (layer "F.Cu") (net "VCC")))
    """
    copper_read = read_board_copper(board)

    outcome = find_supply_path(
        copper_read, ("J1", "1"), ("J2", "1"), max_length_mm=2.0, max_vias=0
    )

    assert outcome.status == "pass"
    assert outcome.length_mm == pytest.approx(1.75)


def test_expansion_budget_is_reported_as_unknown():
    board = copper(
        pads=[pad("J1", "1", (0, 0)), pad("J1", "2", (2, 0))],
        tracks=[track((0, 0), (2, 0))],
    )

    outcome = find_supply_path(
        board,
        ("J1", "1"),
        ("J1", "2"),
        max_length_mm=10.0,
        max_vias=0,
        max_expansions=2,
    )

    assert (outcome.status, outcome.reason) == ("unknown", "analysis_budget_exceeded")


def test_track_pair_budget_is_reported_as_unknown(monkeypatch):
    monkeypatch.setattr(routed_path_graph, "_MAX_TRACK_PAIRS", 0)
    board = copper(
        pads=[pad("J1", "1", (9, 0)), pad("J1", "2", (9, 0.8))],
        tracks=[
            track((0, 0), (10, 0), width=1.0),
            track((0, 0.8), (10, 0.8), width=1.0),
        ],
    )

    outcome = find_supply_path(
        board, ("J1", "1"), ("J1", "2"), max_length_mm=2.0, max_vias=0
    )

    assert (outcome.status, outcome.reason) == ("unknown", "analysis_budget_exceeded")


def test_sparse_tracks_are_queried_quickly_without_pair_blowup():
    tracks = [track((10 * i, 0), (10 * i + 1, 0)) for i in range(400)]
    board = copper(
        pads=[pad("J1", "1", (0, 0)), pad("J2", "1", (3991, 0))],
        tracks=tracks,
    )

    started = time.perf_counter()
    outcome = find_supply_path(
        board, ("J1", "1"), ("J2", "1"), max_length_mm=10_000.0, max_vias=0
    )
    elapsed = time.perf_counter() - started

    assert (outcome.status, outcome.reason) == ("unknown", "unrouted")
    assert elapsed < 5.0


def test_access_to_polygon_under_a_pad_is_found_immediately():
    board = copper(pads=[pad("J1", "1", (0, 0))], tracks=[])
    polygons = [box(10, 10, 11, 11), box(-1, -1, 1, 1)]

    outcome = find_access_to_polygons(board, "N", ("J1", "1"), "F.Cu", polygons)

    assert outcome.status == "found"
    assert outcome.polygon_index == 1
    assert outcome.length_mm == 0.0
    assert (outcome.via_count, outcome.layer_changes) == (0, 0)
    assert outcome.layers == ("F.Cu",)
    assert outcome.contact_point == (0.0, 0.0)
    assert [entry["ref"] for entry in outcome.geometry["pads"]] == ["J1"]


def test_access_hits_a_filled_polygon_in_the_middle_of_a_track():
    board = copper(pads=[pad("J1", "1", (0, 0))], tracks=[track((0, 0), (10, 0))])
    polygons = [box(5, -1, 6, 1)]

    outcome = find_access_to_polygons(board, "N", ("J1", "1"), "F.Cu", polygons)

    assert outcome.status == "found"
    assert outcome.polygon_index == 0
    assert outcome.length_mm == pytest.approx(4.75)
    assert outcome.via_count == 0
    assert outcome.layers == ("F.Cu",)
    assert outcome.geometry["segments"][0]["to_mm"] == [5.0, 0.0]
    assert outcome.contact_point == pytest.approx((5.0, 0.0))


def test_f_cu_track_ends_at_through_via_inside_b_cu_fill_without_b_cu_track():
    board = copper(
        pads=[pad("J1", "1", (0, 0))],
        tracks=[track((0, 0), (0, 2))],
        vias=[via((0, 2))],
    )

    outcome = find_access_to_polygons(
        board, "N", ("J1", "1"), "B.Cu", [box(-1, 1.5, 1, 3)]
    )

    assert outcome.status == "found"
    assert outcome.polygon_index == 0
    assert outcome.length_mm == pytest.approx(1.75)
    assert outcome.via_count == 1
    assert outcome.layer_changes == 1
    assert "B.Cu" in outcome.layers
    assert outcome.contact_point == pytest.approx((0.0, 2.0))


def test_f_cu_track_ends_at_through_hole_pad_inside_b_cu_fill():
    board = copper(
        pads=[
            pad("J1", "1", (0, 0)),
            pad("T1", "1", (2, 0), ("F.Cu", "B.Cu"), through=True),
        ],
        tracks=[track((0, 0), (2, 0))],
    )

    outcome = find_access_to_polygons(
        board, "N", ("J1", "1"), "B.Cu", [box(1.5, -1, 3, 1)]
    )

    assert outcome.status == "found"
    assert outcome.polygon_index == 0
    assert outcome.length_mm == pytest.approx(1.5)
    assert outcome.via_count == 0
    assert outcome.layer_changes == 1
    assert outcome.layers == ("F.Cu", "B.Cu")
    assert outcome.contact_point == pytest.approx((2.0, 0.0))


def test_unfilled_zone_outline_is_never_treated_as_copper():
    board = copper(
        pads=[pad("J1", "1", (0, 0))],
        tracks=[track((0, 0), (4, 0))],
        unfilled=[("N", "F.Cu")],
    )
    polygons = [box(20, -1, 21, 1)]

    outcome = find_access_to_polygons(board, "N", ("J1", "1"), "F.Cu", polygons)

    assert (outcome.status, outcome.reason) == ("unknown", "unrouted")
    assert outcome.polygon_index is None


def test_access_reports_unsupported_geometry():
    board = copper(
        pads=[pad("J1", "1", (0, 0))],
        tracks=[track((0, 0), (10, 0))],
        unsupported=["N"],
    )

    outcome = find_access_to_polygons(
        board, "N", ("J1", "1"), "F.Cu", [box(5, -1, 6, 1)]
    )

    assert (outcome.status, outcome.reason) == ("unknown", "unsupported_geometry")


def test_all_polygon_accesses_reports_every_reachable_component():
    board = copper(pads=[pad("J1", "1", (0, 0))], tracks=[track((0, 0), (10, 0))])
    polygons = [box(2, -1, 2.5, 1), box(8, -1, 9, 1)]

    result = find_all_polygon_accesses(board, "N", ("J1", "1"), "F.Cu", polygons)
    found = result.accesses

    assert not result.exhausted
    assert set(found) == {0, 1}
    assert found[0].polygon_index == 0
    assert found[0].length_mm == pytest.approx(1.75)
    assert found[1].polygon_index == 1
    assert found[1].length_mm == pytest.approx(7.75)


def test_reduced_budget_reports_exhausted_not_unrouted():
    board = copper(pads=[pad("J1", "1", (0, 0))], tracks=[track((0, 0), (10, 0))])

    result = find_all_polygon_accesses(
        board, "N", ("J1", "1"), "F.Cu", [box(8, -1, 9, 1)], max_expansions=1
    )

    assert result.exhausted
    assert result.accesses == {}
    assert result.reason == "analysis_budget_exceeded"


def test_exhausted_search_keeps_direct_pad_hits():
    board = copper(pads=[pad("J1", "1", (0, 0))], tracks=[track((0, 0), (10, 0))])

    result = find_all_polygon_accesses(
        board,
        "N",
        ("J1", "1"),
        "F.Cu",
        [box(-1, -1, 1, 1), box(8, -1, 9, 1)],
        max_expansions=1,
    )

    assert result.exhausted
    assert result.reason is None
    assert set(result.accesses) == {0}
    assert result.accesses[0].length_mm == 0.0


def test_layer_graph_is_attached_once_and_serves_every_pad_on_that_layer():
    board = copper(
        pads=[pad("J1", "1", (0, 0)), pad("J1", "2", (4, 0))],
        tracks=[track((0, 0), (4, 0))],
    )
    polygons = [box(2, -1, 2.5, 1)]
    layer_graph = with_polygon_contacts(board, "N", "F.Cu", polygons)

    assert routed_path_graph._polygon_graph(
        board, "N", layer_graph, "F.Cu", polygons
    ) is (layer_graph)
    from_one = find_all_polygon_accesses(
        board, "N", ("J1", "1"), "F.Cu", polygons, graph=layer_graph
    ).accesses
    from_two = find_all_polygon_accesses(
        board, "N", ("J1", "2"), "F.Cu", polygons, graph=layer_graph
    ).accesses

    assert from_one[0].length_mm == pytest.approx(1.75)
    assert from_two[0].length_mm == pytest.approx(1.25)


def test_pad_edge_contact_lands_inside_the_overlap_not_at_the_centre():
    # The pad centre sits 0.2 mm outside the fill; the pad's right half overlaps it.
    board = copper(pads=[pad("J1", "1", (0, 0), layers=("B.Cu",))])

    outcome = find_access_to_polygons(
        board, "N", ("J1", "1"), "B.Cu", [box(0.2, -1, 1, 1)]
    )

    assert outcome.status == "found"
    assert outcome.length_mm == 0.0
    x, y = outcome.contact_point
    assert 0.2 <= x <= 0.25
    assert -0.25 <= y <= 0.25


def test_via_edge_contacts_land_inside_each_overlap_not_at_the_centre():
    # The via centre sits 0.2 mm outside each fill; the 0.6 mm barrel reaches both.
    board = copper(
        pads=[pad("J1", "1", (0, -2))],
        tracks=[track((0, -2), (0, 0))],
        vias=[via((0, 0))],
    )
    fills = [box(-1, -1, -0.2, 1), box(0.2, -1, 1, 1)]

    found = find_all_polygon_accesses(board, "N", ("J1", "1"), "B.Cu", fills).accesses

    assert set(found) == {0, 1}
    left_x, left_y = found[0].contact_point
    right_x, right_y = found[1].contact_point
    assert -0.3 <= left_x <= -0.2 and -0.3 <= left_y <= 0.3
    assert 0.2 <= right_x <= 0.3 and -0.3 <= right_y <= 0.3
    assert (found[0].via_count, found[1].via_count) == (1, 1)


def test_track_touching_fill_only_by_its_width_envelope_lands_inside_the_fill():
    # The 0.20 mm track's centreline is at x=-2.0; the fill starts at x=-1.95. Only the
    # envelope x in [-2.1, -1.9] reaches the fill, so the landing must be inside it.
    fill = box(-1.95, -1, 1, 1)
    board = copper(
        pads=[pad("J1", "1", (-2, -5))],
        tracks=[track((-2, -5), (-2, 0))],
    )

    outcome = find_access_to_polygons(board, "N", ("J1", "1"), "F.Cu", [fill])

    assert outcome.status == "found"
    assert fill.covers(Point(outcome.contact_point))
    assert -1.95 <= outcome.contact_point[0] <= -1.9


def test_track_landing_anchors_to_the_leg_contact_not_a_far_overlap_on_the_same_track():
    # One connected fill meets the 0.20 mm track's width envelope in two places. The near
    # part (y in 0.9..1.1) is the leg's nearest contact. The far part (y in 6..9) has the
    # larger overlap, so a representative point over the whole overlap lands near y=7.5.
    fill = unary_union(
        [box(0.05, 0.9, 1, 1.1), box(0.5, 1.1, 1, 6), box(0.05, 6, 1, 9)]
    )
    board = copper(pads=[pad("J1", "1", (0, 0))], tracks=[track((0, 0), (0, 10))])

    outcome = find_access_to_polygons(board, "N", ("J1", "1"), "F.Cu", [fill])

    assert outcome.status == "found"
    assert fill.covers(Point(outcome.contact_point))
    assert abs(outcome.contact_point[1] - 1.0) <= 0.2


def test_narrow_pad_edge_overlap_landing_is_never_rounded_outside_the_fill():
    # Pad centre is outside the fill. The overlap is only 0.000006 mm wide, which
    # 4-dp rounding would move to x=0.2250, outside the fill that starts at 0.22504.
    fill = box(0.22504, -1, 1, 1)
    board = copper(pads=[pad("J1", "1", (0, 0), layers=("B.Cu",), half=0.225045)])

    outcome = find_access_to_polygons(board, "N", ("J1", "1"), "B.Cu", [fill])

    assert outcome.status == "found"
    assert fill.covers(Point(outcome.contact_point))


def test_prebuilt_graph_is_reused_and_left_unmodified():
    board = copper(
        pads=[pad("J1", "1", (0, 0)), pad("J1", "2", (2, 0))],
        tracks=[track((0, 0), (2, 0))],
    )
    graph = build_net_graph(board, "N")

    supply = find_supply_path(
        board, ("J1", "1"), ("J1", "2"), max_length_mm=2.0, max_vias=0, graph=graph
    )
    access = find_access_to_polygons(
        board, "N", ("J1", "1"), "F.Cu", [box(1, -1, 1.2, 1)], graph=graph
    )

    assert supply.status == "pass"
    assert supply.length_mm == pytest.approx(1.5)
    assert access.status == "found"
    assert access.length_mm == pytest.approx(0.75)
    assert graph.polygon_contacts == {}


def test_sparse_pad_via_and_fill_contacts_are_spatially_filtered(monkeypatch):
    from tracecad import routed_path_graph as graph_module

    board = copper(
        pads=[pad("J1", "1", (0, 0)), pad("J1", "2", (2, 0))],
        tracks=[track((0, 0), (2, 0))]
        + [track((100 + i * 3, 0), (101 + i * 3, 0)) for i in range(100)],
        vias=[via((1, 0))],
    )
    with monkeypatch.context() as baseline:
        baseline.setattr(
            graph_module._Builder,
            "_near_tracks",
            lambda self, layers, geometry, extra: [
                i for i, candidate in enumerate(self.tracks) if candidate.layer in layers
            ],
        )
        expected_path = find_supply_path(
            board, ("J1", "1"), ("J1", "2"), max_length_mm=2, max_vias=0
        )
        expected_access = find_access_to_polygons(
            board, "N", ("J1", "1"), "F.Cu", [box(1, -1, 1.2, 1)]
        )
    calls = []
    candidates = []
    original = graph_module._Builder._contacts
    near_tracks = graph_module._Builder._near_tracks

    def counted(self, index, geometry):
        calls.append(index)
        return original(self, index, geometry)

    def counted_candidates(self, layers, geometry, extra):
        found = near_tracks(self, layers, geometry, extra)
        candidates.extend(found)
        return found

    monkeypatch.setattr(graph_module._Builder, "_contacts", counted)
    monkeypatch.setattr(graph_module._Builder, "_near_tracks", counted_candidates)
    path = find_supply_path(board, ("J1", "1"), ("J1", "2"), max_length_mm=2, max_vias=0)
    access = find_access_to_polygons(board, "N", ("J1", "1"), "F.Cu", [box(1, -1, 1.2, 1)])

    assert path == expected_path
    assert access == expected_access
    assert (path.status, path.length_mm) == ("pass", 1.5)
    assert (access.status, access.length_mm) == ("found", 0.75)
    assert len(calls) <= 10
    assert len(candidates) <= 10


def test_shared_via_reports_both_disjoint_fills_on_its_layer():
    board = copper(
        pads=[pad("J1", "1", (0, 0))],
        tracks=[track((0, 0), (0, 2))],
        vias=[via((0, 2))],
    )
    fills = [box(-1, 1.5, -0.1, 3), box(0.1, 1.5, 1, 3)]

    found = find_all_polygon_accesses(board, "N", ("J1", "1"), "B.Cu", fills).accesses

    assert set(found) == {0, 1}
    for index in (0, 1):
        assert found[index].polygon_index == index
        assert found[index].length_mm == pytest.approx(1.75)
        assert (found[index].via_count, found[index].layer_changes) == (1, 1)


def test_pad_overlapping_via_disc_connects_without_via_centre_inside_pad():
    # The via centre sits 0.4 mm from the pad centre, outside its 0.25 mm half-size,
    # but the 0.6 mm barrel overlaps the pad.
    board = copper(
        pads=[pad("J1", "1", (0, 0)), pad("J2", "1", (2, 0), ("B.Cu",))],
        tracks=[track((0.4, 0), (2, 0), "B.Cu")],
        vias=[via((0.4, 0))],
    )

    outcome = find_supply_path(
        board, ("J1", "1"), ("J2", "1"), max_length_mm=5.0, max_vias=1
    )

    assert outcome.status == "pass"
    assert outcome.length_mm == pytest.approx(1.35)
    assert outcome.via_count == 1
    assert outcome.layer_changes == 1


def test_coincident_tracks_on_different_layers_do_not_consume_pair_budget(monkeypatch):
    monkeypatch.setattr(routed_path_graph, "_MAX_TRACK_PAIRS", 0)
    board = copper(
        pads=[pad("J1", "1", (0, 0)), pad("J1", "2", (2, 0))],
        tracks=[track((0, 0), (2, 0), "F.Cu"), track((0, 0), (2, 0), "B.Cu")],
    )

    outcome = find_supply_path(
        board, ("J1", "1"), ("J1", "2"), max_length_mm=2.0, max_vias=0
    )

    assert outcome.reason != "analysis_budget_exceeded"
    assert outcome.status == "pass"
    assert outcome.length_mm == pytest.approx(1.5)
