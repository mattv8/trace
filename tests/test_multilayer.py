from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union

from tracecad.multilayer import TWO_LAYERS, _Router, route_multilayer


def smd(net, x, y, front=True, through=False, size=0.6):
    shape = box(x - size / 2, y - size / 2, x + size / 2, y + size / 2)
    return {"net": net, "shape": shape, "center": (x, y), "front": front, "through": through}


def wall(net, x0, y0, x1, y1, through=False):
    return {"net": net, "shape": box(x0, y0, x1, y1), "center": ((x0 + x1) / 2, (y0 + y1) / 2),
            "front": True, "through": through}


def errors(findings):
    return [finding for finding in findings if finding["severity"] == "error"]


def front_copper(segments):
    return unary_union([LineString([start, end]) for net, start, end, _, layer in segments
                        if layer == "F.Cu"])


def test_three_terminal_net_routes_on_front_copper_without_vias():
    pads = [smd("SIG", 3, 10), smd("SIG", 17, 10), smd("SIG", 10, 17)]
    segments, vias, findings = route_multilayer(pads, [], 20, 20)
    assert errors(findings) == []
    assert vias == []
    assert segments
    assert all(width == 0.2 for _, _, _, width, _ in segments)
    copper = front_copper(segments)
    # A connected branch can consist of multiple lines; test the actual track area.
    assert copper.buffer(0.1).geom_type == "Polygon"
    for pad in pads:
        assert copper.intersects(pad["shape"])


def test_route_detours_through_via_around_front_only_wall():
    pads = [smd("SIG", 3, 10), smd("SIG", 17, 10)]
    blocker = wall("BLK", 9.5, 1, 10.5, 19)
    segments, vias, findings = route_multilayer(pads + [blocker], [], 20, 20)
    assert errors(findings) == []
    assert vias
    assert all(layer != "In1.Cu" for _, _, _, _, layer in segments)
    for _, x, y in vias:
        assert not blocker["shape"].buffer(0.3).contains(Point(x, y))


def test_power_net_uses_wider_traces():
    pads = [smd("VCC", 3, 10), smd("VCC", 17, 10)]
    segments, _, findings = route_multilayer(pads, [], 20, 20)
    assert errors(findings) == []
    assert segments
    assert all(width == 0.3 for _, _, _, width, _ in segments)


def test_signal_escapes_between_fine_pitch_lands():
    pads = [smd("SIG", 3, 5, size=0.25), smd("SIG", 12, 5)]
    pads.extend(smd("", 3, y, size=0.3) for y in (4.5, 5.5))
    segments, _, findings = route_multilayer(pads, [], 14, 10)
    assert not findings and segments


def test_vias_clear_neighbouring_vias_and_signal_lands():
    pads = [smd(net, x, y, size=0.3) for net, y in (("A", 5), ("B", 5.7)) for x in (2, 12)]
    pads.append(wall("BLK", 6, 0, 7, 10))
    _, vias, findings = route_multilayer(pads, [], 14, 10)
    assert not findings and len(vias) == 4
    for index, (_, x, y) in enumerate(vias):
        for _, other_x, other_y in vias[:index]:
            assert Point(x, y).distance(Point(other_x, other_y)) >= 0.8 - 1e-9
        for pad in pads:
            assert pad["shape"].distance(Point(x, y)) >= 0.5 - 1e-9


def test_plated_through_obstacle_blocks_every_layer():
    pads = [smd("SIG", 3, 10), smd("SIG", 17, 10)]
    blocker = wall("BLK", 9.5, 1, 10.5, 19, through=True)
    _, _, findings = route_multilayer(pads + [blocker], [], 20, 20)
    assert [finding["code"] for finding in errors(findings)] == ["route_blocked"]


def test_blocked_tree_still_connects_reachable_remaining_pads():
    pads = [smd("SIG", 2, 5), smd("SIG", 10, 4), smd("SIG", 10, 6)]
    blocker = wall("BLK", 5, 0, 6, 10, through=True)
    segments, _, findings = route_multilayer(pads + [blocker], [], 12, 10)
    assert len(findings) == 1
    assert "2 pad(s) could not be connected" in findings[0]["message"]
    copper = front_copper(segments)
    assert copper.intersects(pads[1]["shape"])
    assert copper.intersects(pads[2]["shape"])
    assert not copper.intersects(pads[0]["shape"])


def test_keepout_on_all_layers_reports_missed_route():
    pads = [smd("SIG", 3, 10), smd("SIG", 17, 10)]
    _, _, findings = route_multilayer(pads, [box(9, 0, 11, 20)], 20, 20)
    assert [finding["code"] for finding in errors(findings)] == ["route_blocked"]


def test_oversized_board_fails_explicitly():
    segments, vias, findings = route_multilayer([smd("SIG", 3, 5), smd("SIG", 50, 5)], [], 61, 10)
    assert segments == [] and vias == []
    assert [finding["code"] for finding in errors(findings)] == ["route_limit"]
    assert "61 x 10 mm with 2 pads" in findings[0]["message"]


def test_routing_is_deterministic():
    pads = [smd("SIG", 3, 10), smd("SIG", 17, 10), smd("SIG", 10, 17)]
    blocker = wall("BLK", 9.5, 1, 10.5, 19)
    first = route_multilayer(pads + [blocker], [], 20, 20)
    second = route_multilayer(pads + [blocker], [], 20, 20)
    assert first == second


def test_pad_has_multiple_available_connection_cells():
    pad = smd("SIG", 3, 5, size=0.6)
    router = _Router([pad], [], 14, 10)
    anchors = router._anchors("SIG", pad)
    assert len(anchors) > 1
    assert all(pad["shape"].covers(Point(x * 0.1, y * 0.1)) for _, x, y in anchors)
    assert all(Point(x * 0.1, y * 0.1).distance(Point(pad["center"])) <= 0.101
               for _, x, y in anchors)


def test_fine_pitch_pad_anchors_are_on_actual_roundrect_copper():
    # U3 pad 2's envelope and roundrect copper at the garage example's alignment.
    roundrect = box(23.79, 25.355, 23.99, 25.925).buffer(0.05)
    pad = {"net": "VCC", "shape": box(23.74, 25.305, 24.04, 25.975),
           "copper_shape": roundrect,
           "center": (23.89, 25.64), "front": True, "through": False}
    router = _Router([pad], [], 40, 30)
    anchors = router._anchors("VCC", pad)
    assert anchors
    assert all(layer == 0 and roundrect.contains(Point(x * 0.1, y * 0.1))
               for layer, x, y in anchors)
    assert not router._via_ok("VCC", 239, 261)


def test_committed_track_clearance_depends_on_both_widths():
    router = _Router([], [], 14, 10)
    router._commit("SIG", [(0, 30, 50), (0, 31, 50)])
    assert router._passable("OTHER", 0, 30, 55)
    assert router._passable("VCC", 0, 30, 55)
    assert not router._passable("OTHER", 0, 30, 54)
    assert not router._passable("OTHER", 0, 31, 54)
    assert not router._passable("VCC", 0, 32, 54)
    power_router = _Router([], [], 14, 10)
    power_router._commit("VCC", [(0, 30, 50), (0, 31, 50)])
    assert power_router._passable("OTHER", 0, 30, 55)
    assert not power_router._passable("VDD", 0, 30, 55)


def test_different_nets_keep_track_clearance():
    pads = [smd(net, x, y, size=0.25)
            for net, y in (("SIG", 5), ("VCC", 5.7)) for x in (3, 12)]
    segments, _, findings = route_multilayer(pads, [], 14, 10)
    assert not findings
    for net, start, end, width, layer in segments:
        for other_net, other_start, other_end, other_width, other_layer in segments:
            if net != other_net and layer == other_layer:
                distance = LineString([start, end]).distance(LineString([other_start, other_end]))
                assert distance >= width / 2 + other_width / 2 + 0.2 - 1e-9


def test_fractional_board_keeps_vias_and_tracks_off_every_edge():
    width, height = 14.16, 10.37
    router = _Router([], [], width, height)
    cells = [(x, y) for x in range(143) for y in range(105)]
    vias = [(x, y) for x, y in cells if router._via_ok("SIG", x, y)]
    assert vias
    # Via copper (radius 0.3) must keep 0.5 mm from every edge; the last grid cell inside is 13.3 mm and 9.5 mm.
    assert min(x for x, _ in vias) == 8 and max(x for x, _ in vias) == 133
    assert min(y for _, y in vias) == 8 and max(y for _, y in vias) == 95
    for x, y in vias:
        gaps = (x * 0.1 - 0.3, y * 0.1 - 0.3, width - x * 0.1 - 0.3, height - y * 0.1 - 0.3)
        assert min(gaps) >= 0.5 - 1e-9
    for net, half_width in (("SIG", 0.1), ("VCC", 0.15)):
        tracks = [(x, y) for x, y in cells if router._passable(net, 0, x, y)]
        assert tracks
        for x, y in tracks:
            gaps = (x * 0.1 - half_width, y * 0.1 - half_width,
                    width - x * 0.1 - half_width, height - y * 0.1 - half_width)
            assert min(gaps) >= 0.5 - 1e-9


def test_two_layer_board_connects_nets_with_many_pads_on_outer_copper():
    pads = [smd("GND", 3, 3), smd("GND", 17, 3), smd("GND", 10, 17), smd("GND", 3, 17, through=True),
            smd("SIG", 3, 10), smd("SIG", 17, 10), wall("BLK", 9.5, 5, 10.5, 15)]
    segments, vias, findings = route_multilayer(pads, [], 20, 20, TWO_LAYERS)
    assert findings == []
    assert vias
    assert {net for net, *_ in segments} == {"GND", "SIG"}
    assert {layer for *_, layer in segments} == {"F.Cu", "B.Cu"}


def test_two_layer_routes_keep_the_wider_two_layer_rules():
    pads = [smd(net, x, y) for index, net in enumerate(("A", "B", "C", "VCC"))
            for x, y in ((3, 4 + 3 * index), (17, 13 - 3 * index), (10, 4 + 3 * index))]
    segments, vias, findings = route_multilayer(pads, [], 20, 20, TWO_LAYERS)
    assert findings == []
    assert vias
    assert {width for net, _, _, width, _ in segments if net != "VCC"} == {0.25}
    copper = [(net, layer, LineString([start, end]).buffer(width / 2))
              for net, start, end, width, layer in segments]
    copper += [(net, layer, Point(x, y).buffer(0.3)) for net, x, y in vias for layer in ("F.Cu", "B.Cu")]
    copper += [(pad["net"], "F.Cu", pad["shape"]) for pad in pads]
    for index, (net, layer, shape) in enumerate(copper):
        for other_net, other_layer, other in copper[index + 1:]:
            if net != other_net and layer == other_layer:
                assert shape.distance(other) >= 0.25 - 1e-6


def test_two_layer_vias_keep_the_wider_clearance_to_each_other():
    router = _Router([], [], 20, 20, TWO_LAYERS)
    router._commit("A", [(0, 100, 100), (3, 100, 100)])
    allowed = [(x, y) for x in range(85, 116) for y in range(85, 116) if router._via_ok("A", x, y)]
    assert allowed
    assert min(((x - 100) ** 2 + (y - 100) ** 2) ** 0.5 * 0.1 for x, y in allowed) >= 0.6 + 0.25


def test_router_limits_include_the_board_dimensions():
    from tracecad.multilayer import beyond_limits

    assert beyond_limits(300, 60, 60) is None
    assert beyond_limits(301, 60, 60) is not None
    assert beyond_limits(300, 60.1, 60) is not None
    assert beyond_limits(300, 60, 60.1) is not None
    assert "50 x 40 mm with 389 pads" in beyond_limits(389, 50, 40)
    assert "60.0001 x 60 mm" in beyond_limits(300, 60.0001, 60)
    assert "60.0000001 x 60 mm" in beyond_limits(300, 60.0000001, 60)
