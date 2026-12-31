import hashlib

import pytest

from tracecad import routed_paths
from tracecad.routed_path_graph import find_all_polygon_accesses, read_board_copper
from tracecad.routed_paths import (
    evaluate_board,
    evaluate_file,
    finding_for_result,
    findings_for_evaluation,
)

NET_CODES = {"VCC": 1, "GND": 2}
HEADER = '(kicad_pcb (layers (0 "F.Cu" signal) (31 "B.Cu" signal)) (net 1 "VCC") (net 2 "GND")'


def pts(x0, y0, x1, y1):
    return f"(pts (xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) (xy {x0} {y1}))"


def pad_xml(pin, x, y, net):
    code = NET_CODES[net]
    return (
        f'(pad "{pin}" smd rect (at {x} {y}) (size 0.5 0.5) '
        f'(layers "F.Cu") (net {code} "{net}"))'
    )


def back_pad(pin, x, y, net):
    code = NET_CODES[net]
    return (
        f'(pad "{pin}" smd rect (at {x} {y}) (size 0.5 0.5) '
        f'(layers "B.Cu") (net {code} "{net}"))'
    )


UNREADABLE_PAD = (
    '(pad "4" smd custom (at -2 -1) (size 0.5 0.5) (layers "F.Cu") (net 2 "GND"))'
)


def footprint(ref, *pads):
    return (
        f'(footprint "test" (at 0 0) (property "Reference" "{ref}") {" ".join(pads)})'
    )


def footprints():
    return [
        footprint("U17", pad_xml("3", 0, 0, "VCC"), pad_xml("4", -2, -1, "GND")),
        footprint("C33", pad_xml("1", 2, 0, "VCC"), pad_xml("2", 2, -1, "GND")),
    ]


def segment(start, end, layer, net, width=0.2):
    code = NET_CODES[net]
    return (
        f"(segment (start {start[0]} {start[1]}) (end {end[0]} {end[1]}) "
        f'(width {width}) (layer "{layer}") (net {code}))'
    )


def via(at, net):
    code = NET_CODES[net]
    return (
        f"(via (at {at[0]} {at[1]}) (size 0.6) (drill 0.3) "
        f'(layers "F.Cu" "B.Cu") (net {code}))'
    )


def gnd_zone(outline, fills):
    """A GND zone on B.Cu. An empty `fills` list leaves the zone unfilled."""
    filled = "".join(f'(filled_polygon (layer "B.Cu") {pts(*box)})' for box in fills)
    return f'(zone (net 2) (layer "B.Cu") (polygon {pts(*outline)}) {filled})'


def board(*items):
    return HEADER + " " + " ".join(items) + ")"


def rule(**changes):
    return {
        "id": "supply",
        "from_pad": "U17.3",
        "to_pad": "C33.1",
        "max_length_mm": 5.0,
        "max_vias": 0,
        **changes,
    }


def design(*rules):
    return {"rules": {"routed_paths": list(rules)}}


def evaluate(board_text, *rules, revision="rev-1"):
    return evaluate_board(board_text, design(*rules), revision=revision)


def only_result(board_text, *rules):
    return evaluate(board_text, *rules)["rules"][0]


RETURN_COPPER = [
    segment((2, -1), (2, -3), "F.Cu", "GND"),
    segment((-2, -1), (-2, -3), "F.Cu", "GND"),
    via((2, -3), "GND"),
    via((-2, -3), "GND"),
    segment((2, -3), (2, -4), "B.Cu", "GND"),
    segment((-2, -3), (-2, -4), "B.Cu", "GND"),
]

PLANE_FILL = [(-10, -10, 10, 10)]


def return_board(zone):
    return board(*footprints(), *RETURN_COPPER, zone)


def return_rule(return_path, **changes):
    return rule(return_path=return_path, **changes)


def test_direct_front_trace_passes_and_produces_no_finding():
    text = board(*footprints(), segment((0, 0), (2, 0), "F.Cu", "VCC"))

    result = evaluate(text, rule(max_length_mm=2.0))

    item = result["rules"][0]
    assert item["status"] == "pass"
    assert item["length_mm"] == pytest.approx(1.5)
    assert item["net"] == "VCC"
    assert item["return_path"] == {"status": "not_requested"}
    assert findings_for_evaluation(result) == []


def test_multi_via_detour_fails_with_exact_supply_geometry():
    text = board(
        *footprints(),
        segment((0, 0), (0, 3), "F.Cu", "VCC"),
        segment((0, 3), (2, 3), "B.Cu", "VCC"),
        segment((2, 3), (2, 0), "F.Cu", "VCC"),
        via((0, 3), "VCC"),
        via((2, 3), "VCC"),
    )

    item = only_result(text, rule(max_length_mm=5.0, max_vias=0))

    assert item["status"] == "fail"
    assert item["reason"] is None
    assert item["length_mm"] == pytest.approx(7.5)
    assert (item["via_count"], item["layer_changes"]) == (2, 2)
    assert item["layers"] == ["F.Cu", "B.Cu"]
    assert item["limits"] == {"max_length_mm": 5.0, "max_vias": 0}
    assert item["geometry"] == {
        "segments": [
            {
                "from_mm": [0.0, 0.25],
                "to_mm": [0.0, 3.0],
                "layer": "F.Cu",
                "width_mm": 0.2,
            },
            {
                "from_mm": [0.0, 3.0],
                "to_mm": [2.0, 3.0],
                "layer": "B.Cu",
                "width_mm": 0.2,
            },
            {
                "from_mm": [2.0, 3.0],
                "to_mm": [2.0, 0.25],
                "layer": "F.Cu",
                "width_mm": 0.2,
            },
        ],
        "vias": [
            {"at_mm": [0.0, 3.0], "diameter_mm": 0.6, "drill_mm": 0.3},
            {"at_mm": [2.0, 3.0], "diameter_mm": 0.6, "drill_mm": 0.3},
        ],
        "pads": [
            {"ref": "U17", "pin": "3", "at_mm": [0.0, 0.0], "layer": "F.Cu"},
            {"ref": "C33", "pin": "1", "at_mm": [2.0, 0.0], "layer": "F.Cu"},
        ],
    }

    [finding] = findings_for_evaluation({"rules": [item]})
    assert finding["severity"] == "error"
    assert finding["code"] == "routed_path"
    assert finding["rule_id"] == "supply"
    assert finding["ref"] == "U17"
    assert "7.5 mm" in finding["message"]
    assert "2 vias" in finding["message"]
    assert "straight" not in finding["message"].lower()
    assert finding["routed_path"] is item


def test_return_path_direct_pad_trace_reports_routed_length():
    text = board(
        *footprints(),
        segment((2, -1), (-2, -1), "F.Cu", "GND"),
    )

    item = only_result(text, return_rule({"from_pad": "C33.2", "to_pad": "U17.4"}))

    assert item["return_path"] == {
        "status": "reported",
        "target": {"pad": "U17.4"},
        "routed_length_mm": pytest.approx(3.5),
        "via_count": 0,
        "layer_changes": 0,
        "layers": ["F.Cu"],
        "geometry": item["return_path"]["geometry"],
    }


def test_return_path_to_filled_plane_reports_access_leg_and_via():
    text = return_board(gnd_zone((-10, -10, 10, 10), PLANE_FILL))

    item = only_result(
        text,
        return_rule({"from_pad": "C33.2", "to_plane": {"net": "GND", "layer": "B.Cu"}}),
    )

    assert item["return_path"]["status"] == "reported"
    assert item["return_path"]["target"] == {"plane": {"net": "GND", "layer": "B.Cu"}}
    assert item["return_path"]["access_length_mm"] == pytest.approx(1.75)
    assert item["return_path"]["via_count"] == 1
    assert item["return_path"]["layer_changes"] == 1
    assert item["return_path"]["layers"] == ["F.Cu", "B.Cu"]
    assert item["return_path"]["geometry"] == {
        "segments": [
            {
                "from_mm": [2.0, -1.25],
                "to_mm": [2.0, -3.0],
                "layer": "F.Cu",
                "width_mm": 0.2,
            }
        ],
        "vias": [{"at_mm": [2.0, -3.0], "diameter_mm": 0.6, "drill_mm": 0.3}],
        "pads": [{"ref": "C33", "pin": "2", "at_mm": [2.0, -1.0], "layer": "F.Cu"}],
    }
    assert (item["status"], item["reason"]) == ("unknown", "unrouted")
    assert findings_for_evaluation({"rules": [item]})[0]["severity"] == "warning"


def test_return_path_to_pad_through_shared_filled_plane_combines_both_legs():
    text = return_board(gnd_zone((-10, -10, 10, 10), PLANE_FILL))

    item = only_result(text, return_rule({"from_pad": "C33.2", "to_pad": "U17.4"}))
    return_path = item["return_path"]

    assert return_path["status"] == "reported"
    assert return_path["target"] == {"pad": "U17.4"}
    assert return_path["via_plane"] == {"net": "GND", "layer": "B.Cu"}
    assert return_path["from_access_length_mm"] == pytest.approx(1.75)
    assert return_path["to_access_length_mm"] == pytest.approx(1.75)
    assert return_path["plane_span_mm"] == pytest.approx(4.0)
    assert return_path["via_count"] == 2
    assert return_path["layer_changes"] == 2
    assert return_path["layers"] == ["B.Cu", "F.Cu"]
    geometry = return_path["geometry"]
    assert [entry["ref"] + entry["pin"] for entry in geometry["pads"]] == [
        "C332",
        "U174",
    ]
    assert [entry["at_mm"] for entry in geometry["vias"]] == [[2.0, -3.0], [-2.0, -3.0]]
    assert [entry["from_mm"] for entry in geometry["segments"]] == [
        [2.0, -1.25],
        [-2.0, -1.25],
    ]


def test_return_path_split_plane_islands_are_never_bridged():
    islands = [(-10, -10, -1, 10), (1, -10, 10, 10)]
    text = return_board(gnd_zone((-10, -10, 10, 10), islands))

    item = only_result(text, return_rule({"from_pad": "C33.2", "to_pad": "U17.4"}))

    assert item["return_path"]["status"] == "unknown"
    assert item["return_path"]["reason"] == "split_plane"
    assert "geometry" not in item["return_path"]


def test_return_path_unfilled_zone_outline_is_missing_plane_fill():
    text = return_board(gnd_zone((-10, -10, 10, 10), []))

    to_plane = only_result(
        text,
        return_rule({"from_pad": "C33.2", "to_plane": {"net": "GND", "layer": "B.Cu"}}),
    )
    to_pad = only_result(text, return_rule({"from_pad": "C33.2", "to_pad": "U17.4"}))

    assert (to_plane["return_path"]["status"], to_plane["return_path"]["reason"]) == (
        "unknown",
        "missing_plane_fill",
    )
    assert (to_pad["return_path"]["status"], to_pad["return_path"]["reason"]) == (
        "unknown",
        "missing_plane_fill",
    )
    assert "geometry" not in to_pad["return_path"]


@pytest.mark.parametrize(
    ("zone", "return_path", "reason"),
    [
        (
            None,
            {"from_pad": "C33.2", "to_plane": {"net": "GND", "layer": "B.Cu"}},
            "no_plane_copper",
        ),
        (
            gnd_zone((-10, -10, 10, 10), PLANE_FILL),
            {"from_pad": "U99.1", "to_plane": {"net": "GND", "layer": "B.Cu"}},
            "missing_pad",
        ),
        (
            gnd_zone((-10, -10, 10, 10), PLANE_FILL),
            {"from_pad": "U17.3", "to_plane": {"net": "GND", "layer": "B.Cu"}},
            "net_mismatch",
        ),
        (
            gnd_zone((-10, -10, 10, 10), PLANE_FILL),
            {"from_pad": "U17.3", "to_pad": "C33.2"},
            "net_mismatch",
        ),
    ],
)
def test_return_path_refusals_name_the_reason(zone, return_path, reason):
    text = board(*footprints(), *RETURN_COPPER, *([zone] if zone else []))

    item = only_result(text, return_rule(return_path))

    assert (item["return_path"]["status"], item["return_path"]["reason"]) == (
        "unknown",
        reason,
    )
    assert "geometry" not in item["return_path"]


def test_open_supply_is_warning_without_euclidean_length_or_geometry():
    text = board(*footprints())

    result = evaluate(text, rule())
    item = result["rules"][0]
    [finding] = findings_for_evaluation(result)

    assert (item["status"], item["reason"]) == ("unknown", "unrouted")
    assert item["length_mm"] is None
    assert item["geometry"] is None
    assert finding["severity"] == "warning"
    assert finding["routed_path"]["length_mm"] is None
    assert "straight" not in finding["message"].lower()


def test_pass_and_unknown_statuses_map_to_findings_correctly():
    assert (
        finding_for_result({"status": "pass", "rule_id": "r", "from_pad": "U1.1"})
        is None
    )


def test_empty_rules_return_digest_without_parsing_the_board():
    text = "not a kicad board"

    result = evaluate_board(text, {"rules": {}}, revision="rev-0")

    assert result == {
        "revision": "rev-0",
        "board_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "rules": [],
    }


def test_evaluate_file_hashes_raw_bytes_and_records_revision(tmp_path):
    text = board(*footprints(), segment((0, 0), (2, 0), "F.Cu", "VCC"))
    raw = text.replace("(footprint", "\r\n(footprint", 1).encode("utf-8")
    assert b"\r\n" in raw
    path = tmp_path / "board.kicad_pcb"
    path.write_bytes(raw)

    result = evaluate_file(path, design(rule(max_length_mm=2.0)), revision="rev-7")

    assert result["board_sha256"] == hashlib.sha256(raw).hexdigest()
    assert result["revision"] == "rev-7"
    assert result["rules"][0]["revision"] == "rev-7"
    assert result["rules"][0]["status"] == "pass"


def test_public_evaluate_board_does_not_accept_a_digest_override():
    with pytest.raises(TypeError):
        evaluate_board("x", design(), board_sha256="0" * 64)


def test_near_limit_length_keeps_its_digits_in_payload_and_message():
    text = board(
        footprint("U17", pad_xml("3", 0, 0, "VCC")),
        footprint("C33", pad_xml("1", 2.0004, 0, "VCC")),
        segment((0, 0), (2.0004, 0), "F.Cu", "VCC"),
    )

    result = evaluate(text, rule(max_length_mm=1.5, max_vias=0))
    item = result["rules"][0]
    [finding] = findings_for_evaluation(result)

    assert item["status"] == "fail"
    assert item["length_mm"] == pytest.approx(1.5004, abs=1e-9)
    assert "measures 1.5004 mm" in finding["message"]
    assert "allows 1.5 mm" in finding["message"]


def test_overlap_bridge_segments_pass_through_finding_payload():
    text = board(
        footprint("U17", pad_xml("3", 0, 0, "VCC")),
        footprint("C33", pad_xml("1", 9, 0.8, "VCC")),
        segment((0, 0), (10, 0), "F.Cu", "VCC", width=1.0),
        segment((0, 0.8), (10, 0.8), "F.Cu", "VCC", width=1.0),
    )

    result = evaluate(text, rule(max_length_mm=0.5, max_vias=0))
    [finding] = findings_for_evaluation(result)
    segments = finding["routed_path"]["geometry"]["segments"]
    bridges = [seg for seg in segments if "kind" in seg]
    plain = [seg for seg in segments if "kind" not in seg]

    assert finding["routed_path"]["length_mm"] > 8.0
    assert bridges
    assert all(seg["kind"] == "overlap_bridge" for seg in bridges)
    assert plain
    assert all(set(seg) == {"from_mm", "to_mm", "layer", "width_mm"} for seg in plain)


def test_each_net_graph_is_built_once_per_board(monkeypatch):
    built = []
    original = routed_paths.build_net_graph

    def counting_build(copper, net):
        built.append(net)
        return original(copper, net)

    monkeypatch.setattr(routed_paths, "build_net_graph", counting_build)
    text = return_board(gnd_zone((-10, -10, 10, 10), PLANE_FILL))

    evaluate(
        text,
        rule(),
        return_rule({"from_pad": "C33.2", "to_pad": "U17.4"}),
        return_rule({"from_pad": "C33.2", "to_plane": {"net": "GND", "layer": "B.Cu"}}),
        return_rule({"from_pad": "U17.4", "to_pad": "C33.2"}),
    )

    assert sorted(built) == ["GND", "VCC"]


def test_unreadable_return_endpoint_is_unsupported_not_missing():
    text = board(
        footprint("U17", pad_xml("3", 0, 0, "VCC"), UNREADABLE_PAD),
        footprint("C33", pad_xml("1", 2, 0, "VCC"), pad_xml("2", 2, -1, "GND")),
        *RETURN_COPPER,
    )

    results = evaluate(
        text,
        return_rule({"from_pad": "U17.4", "to_plane": {"net": "GND", "layer": "B.Cu"}}),
        return_rule({"from_pad": "C33.2", "to_pad": "U17.4"}),
        return_rule({"from_pad": "U17.4", "to_pad": "C33.2"}),
    )["rules"]

    assert len(results) == 3
    for item in results:
        assert (item["return_path"]["status"], item["return_path"]["reason"]) == (
            "unknown",
            "unsupported_geometry",
        )


def private_and_shared_board():
    """Each pad has a nearer private island; both reach a shared island further down."""
    shared_layout = [
        (1.5, -3.5, 2.5, -2.5),
        (-2.5, -3.5, -1.5, -2.5),
        (-10, -10, 10, -7),
    ]
    return board(
        *footprints(),
        segment((2, -1), (2, -8), "F.Cu", "GND"),
        segment((-2, -1), (-2, -8), "F.Cu", "GND"),
        via((2, -3), "GND"),
        via((-2, -3), "GND"),
        via((2, -8), "GND"),
        via((-2, -8), "GND"),
        gnd_zone((-10, -10, 10, 10), shared_layout),
    )


def test_shared_island_wins_over_each_pads_nearer_private_island():
    text = private_and_shared_board()

    item = only_result(text, return_rule({"from_pad": "C33.2", "to_pad": "U17.4"}))
    return_path = item["return_path"]

    assert return_path["status"] == "reported"
    assert return_path["via_plane"] == {"net": "GND", "layer": "B.Cu"}
    assert return_path["plane_span_mm"] == pytest.approx(4.0)


def test_overlapping_fills_from_separate_zones_merge_into_one_island():
    text = board(
        *footprints(),
        segment((2, -1), (2, -3), "F.Cu", "GND"),
        segment((-2, -1), (-2, -3), "F.Cu", "GND"),
        via((2, -3), "GND"),
        via((-2, -3), "GND"),
        gnd_zone((-10, -10, 1, -1.5), [(-10, -10, 1, -1.5)]),
        gnd_zone((-1, -10, 10, -1.5), [(-1, -10, 10, -1.5)]),
    )

    item = only_result(text, return_rule({"from_pad": "C33.2", "to_pad": "U17.4"}))
    return_path = item["return_path"]

    assert return_path["status"] == "reported"
    assert return_path["plane_span_mm"] == pytest.approx(4.0)


def test_plane_span_uses_exact_landing_point_not_last_segment_end():
    text = board(
        *footprints(),
        segment((2, -1), (2, -3), "F.Cu", "GND"),
        segment((-2, -1), (-2, -3), "F.Cu", "GND"),
        via((2.3, -3), "GND"),
        via((-2.3, -3), "GND"),
        gnd_zone((-10, -10, 10, 10), PLANE_FILL),
    )

    item = only_result(text, return_rule({"from_pad": "C33.2", "to_pad": "U17.4"}))
    return_path = item["return_path"]

    assert return_path["status"] == "reported"
    assert return_path["plane_span_mm"] == pytest.approx(4.6)
    assert [via_entry["at_mm"] for via_entry in return_path["geometry"]["vias"]] == [
        [2.3, -3.0],
        [-2.3, -3.0],
    ]


def test_reduced_search_budget_reports_budget_not_unrouted(monkeypatch):
    monkeypatch.setattr(routed_paths, "_SEARCH_BUDGET", 1)

    item = only_result(
        private_and_shared_board(),
        return_rule({"from_pad": "C33.2", "to_pad": "U17.4"}),
    )

    assert (item["return_path"]["status"], item["return_path"]["reason"]) == (
        "unknown",
        "analysis_budget_exceeded",
    )


def test_settled_common_island_survives_budget_exhaustion(monkeypatch):
    # At 11 expansions both pads settle the shared island, then both searches run out.
    monkeypatch.setattr(routed_paths, "_SEARCH_BUDGET", 11)
    copper = read_board_copper(private_and_shared_board())
    fill = routed_paths._Board(copper).plane("GND", "B.Cu")
    legs = [
        find_all_polygon_accesses(
            copper,
            "GND",
            pad,
            "B.Cu",
            fill.components,
            graph=fill.graph,
            max_expansions=11,
        )
        for pad in (("C33", "2"), ("U17", "4"))
    ]

    assert all(leg.exhausted for leg in legs)
    assert set(legs[0].accesses) & set(legs[1].accesses)

    item = only_result(
        private_and_shared_board(),
        return_rule({"from_pad": "C33.2", "to_pad": "U17.4"}),
    )
    return_path = item["return_path"]

    assert return_path["status"] == "reported"
    assert return_path["via_plane"] == {"net": "GND", "layer": "B.Cu"}
    assert return_path["plane_span_mm"] == pytest.approx(4.0)


def test_each_layer_is_attached_once_per_net_across_rules_and_pads(monkeypatch):
    attached = []
    original = routed_paths.with_polygon_contacts

    def counting_attach(copper, net, layer, polygons, *, graph=None):
        attached.append((net, layer))
        return original(copper, net, layer, polygons, graph=graph)

    monkeypatch.setattr(routed_paths, "with_polygon_contacts", counting_attach)
    text = return_board(gnd_zone((-10, -10, 10, 10), PLANE_FILL))

    evaluate(
        text,
        return_rule({"from_pad": "C33.2", "to_pad": "U17.4"}),
        return_rule({"from_pad": "U17.4", "to_pad": "C33.2"}),
        return_rule({"from_pad": "C33.2", "to_plane": {"net": "GND", "layer": "B.Cu"}}),
    )

    assert attached == [("GND", "B.Cu")]


def test_edge_contact_span_measures_from_the_copper_overlap_not_the_pad_centre():
    # Each pad centre sits 0.2 mm outside the fill, so only the inner strip touches it.
    text = board(
        footprint("U17", back_pad("4", -2, -1, "GND")),
        footprint("C33", back_pad("2", 2, -1, "GND")),
        gnd_zone((-10, -10, 1.8, 0), [(-10, -10, 1.8, 0)]),
    )

    item = only_result(text, return_rule({"from_pad": "C33.2", "to_pad": "U17.4"}))
    return_path = item["return_path"]

    assert return_path["status"] == "reported"
    assert 3.75 - 1e-6 <= return_path["plane_span_mm"] <= 3.8 + 1e-6


def test_fail_message_widens_digits_when_measured_and_limit_would_look_equal():
    item = {
        "rule_id": "supply",
        "from_pad": "U17.3",
        "to_pad": "C33.1",
        "status": "fail",
        "reason": None,
        "length_mm": 1500.0,
        "via_count": 0,
        "limits": {"max_length_mm": 1499.999999998, "max_vias": 0},
    }

    finding = finding_for_result(item)

    assert f"measures {1500.0:.17g} mm" in finding["message"]
    assert f"allows {1499.999999998:.17g} mm" in finding["message"]
    assert f"{1500.0:.17g}" != f"{1499.999999998:.17g}"
