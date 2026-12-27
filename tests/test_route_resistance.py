import copy
import hashlib
import math
import os

import pytest

from tracecad.sim.characterization.series import resolve
from tracecad.sim.route_resistance import Stackup, feed_resistance

DESIGN = {"components": [
    {"ref": "J1", "mpn": "connector", "pins": {"1": "3V3"}},
    {"ref": "U1", "mpn": "ESP32-MINI-1", "pins": {"1": "3V3"}},
]}
STACK = Stackup({"F.Cu": (0.0, 0.035), "B.Cu": (1.6, 0.035)}, 1.68e-8, 25, 0.025, 0.1)


def board(tmp_path, tracks, extra=""):
    text = f'''(kicad_pcb
      (net 1 "3V3")
      (footprint "a" (layer "F.Cu") (at 0 0)
        (property "Reference" "J1") (pad "1" smd circle (at 0 0) (size 0.4 0.4) (layers "F.Cu") (net 1 "3V3")))
      (footprint "b" (layer "F.Cu") (at 10 0)
        (property "Reference" "U1") (pad "1" smd circle (at 0 0) (size 0.4 0.4) (layers "F.Cu") (net 1 "3V3")))
      {tracks} {extra})'''
    path = tmp_path / "board.kicad_pcb"
    path.write_text(text)
    return path


def segment(a, b, layer="F.Cu"):
    return f'(segment (start {a}) (end {b}) (width 0.2) (layer "{layer}") (net 1))'


def test_straight_route_is_resolved_characterization(tmp_path):
    path = board(tmp_path, segment("0 0", "10 0"))
    result = feed_resistance(DESIGN, path, ("J1", "1"), ("U1", "1"), STACK)
    value = resolve(result, DESIGN, {"temperature_c": 25})
    assert value.value == pytest.approx(1.68e-8 * 0.01 / (0.0002 * 0.000035))
    assert value.uncertainty == pytest.approx(value.value * 0.1)
    assert "sha256" in value.source
    assert result.route.board_sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert result.route.source == ("J1", "1")
    assert result.route.destination == ("U1", "1")


def test_parallel_branches_have_two_terminal_equivalent(tmp_path):
    tracks = " ".join(segment(a, b) for a, b in [
        ("0 0", "5 0"), ("5 0", "10 0"),
        ("0 0", "0 5"), ("0 5", "10 5"), ("10 5", "10 0"),
    ])
    value = feed_resistance(DESIGN, board(tmp_path, tracks), ("J1", "1"), ("U1", "1"), STACK)
    assert value.points[0].value == pytest.approx((1.68e-8 * 0.01 / (0.0002 * 0.000035)) * 2 / 3)


def test_t_junction_centerline_branch_has_no_effect_when_open(tmp_path):
    tracks = segment("0 0", "10 0") + segment("5 0", "5 5")
    result = feed_resistance(DESIGN, board(tmp_path, tracks), ("J1", "1"), ("U1", "1"), STACK)
    assert result.points[0].value == pytest.approx(0.024)


def test_same_pad_joins_offset_track_ends_but_air_gap_does_not(tmp_path):
    design = copy.deepcopy(DESIGN)
    design["components"].append({"ref": "C1", "pins": {"1": "3V3"}})
    capacitor = '''(footprint "c" (layer "F.Cu") (at 5 0)
        (property "Reference" "C1") (pad "1" smd rect (at 0 0) (size 1 0.5)
        (layers "F.Cu") (net 1 "3V3")))'''
    tracks = segment("0 0", "4.7 0") + segment("5.3 0", "10 0")
    result = feed_resistance(design, board(tmp_path, tracks, capacitor), ("J1", "1"), ("U1", "1"), STACK)
    assert result.points[0].value == pytest.approx(0.024 * 0.94)
    with pytest.raises(ValueError):
        feed_resistance(DESIGN, board(tmp_path, tracks), ("J1", "1"), ("U1", "1"), STACK)


def test_short_jog_is_connected_but_parallel_overlap_is_ambiguous(tmp_path):
    tracks = segment("0 0", "5 0") + segment("5 0", "5 0.1") + segment("5 0.1", "10 0")
    result = feed_resistance(DESIGN, board(tmp_path, tracks), ("J1", "1"), ("U1", "1"), STACK)
    assert result.points[0].value > 0.024
    folded = segment("0 0", "5 0") + segment("5 0", "5 0.1") + segment("5 0.1", "1 0.1")
    with pytest.raises(ValueError, match="intersection"):
        feed_resistance(DESIGN, board(tmp_path, folded), ("J1", "1"), ("U1", "1"), STACK)


@pytest.mark.parametrize("extra", [
    '(zone (net 1) (net_name "3V3") (layer "F.Cu"))',
    '(arc (start 0 0) (mid 5 1) (end 10 0) (width 0.2) (layer "F.Cu") (net 1))',
    '(segment (start 5 -2) (end 5 2) (width 0.2) (layer "F.Cu") (net 1))',
    '(segment (start 20 0) (end 21 0) (width 0.2) (layer "F.Cu") (net 1))',
])
def test_refuses_unmodeled_or_detached_geometry(tmp_path, extra):
    with pytest.raises(ValueError):
        feed_resistance(DESIGN, board(tmp_path, segment("0 0", "10 0"), extra),
                        ("J1", "1"), ("U1", "1"), STACK)


def test_via_barrels_are_counted(tmp_path):
    tracks = " ".join([segment("0 0", "2 0"), segment("2 0", "8 0", "B.Cu"),
                       segment("8 0", "10 0")])
    vias = ' '.join(f'(via (at {x} 0) (size 0.7) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1))'
                    for x in (2, 8))
    value = feed_resistance(DESIGN, board(tmp_path, tracks, vias), ("J1", "1"), ("U1", "1"), STACK)
    track = 1.68e-8 * 0.01 / (0.0002 * 0.000035)
    barrel = 1.68e-8 * 0.0016 / (math.pi * ((0.00015 + 0.000025) ** 2 - 0.00015 ** 2))
    assert value.points[0].value == pytest.approx(track + 2 * barrel)


def test_mixed_nets_rotated_rectangular_pads_and_unrelated_zone(tmp_path):
    path = board(tmp_path, segment("0 0", "10 0"))
    text = path.read_text().replace('(net 1 "3V3")\n', '(net 1 "3V3") (net 2 "GND")\n', 1)
    text = text.replace('(at 0 0)\n        (property', '(at 0 0 90)\n        (property', 1)
    text = text.replace('smd circle (at 0 0) (size 0.4 0.4)',
                        'smd roundrect (at 0 0 45) (size 0.4 0.8)', 1)
    text = text[:-1] + '''(segment (start 0 4) (end 10 4) (width 0.2) (layer "F.Cu") (net 2))
       (zone (net 2) (net_name "GND") (layer "B.Cu")))'''
    path.write_text(text)
    result = feed_resistance(DESIGN, path, ("J1", "1"), ("U1", "1"), STACK)
    assert result.points[0].value == pytest.approx(0.024)


def test_stack_is_a_snapshot():
    layers = {"F.Cu": [0, 0.035]}
    stack = Stackup(layers, 1.68e-8, 25, 0.025, 0.1)
    layers["F.Cu"][1] = 1
    assert stack.layers["F.Cu"] == (0, 0.035)
    with pytest.raises(TypeError):
        stack.layers["F.Cu"] = (0, 1)


def test_declared_physical_stack_must_match(tmp_path):
    path = board(tmp_path, segment("0 0", "10 0"))
    stackup = '''(setup (stackup
      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "core") (thickness 1.565))
      (layer "B.Cu" (type "copper") (thickness 0.035))))'''
    path.write_text(path.read_text().replace('(net 1 "3V3")', stackup + '(net 1 "3V3")', 1))
    assert feed_resistance(DESIGN, path, ("J1", "1"), ("U1", "1"), STACK).points
    path.write_text(path.read_text().replace('1.565', '1.4'))
    with pytest.raises(ValueError):
        feed_resistance(DESIGN, path, ("J1", "1"), ("U1", "1"), STACK)


def test_rejects_unassigned_copper_drawing(tmp_path):
    path = board(tmp_path, segment("0 0", "10 0"),
                 '(gr_line (start 3 0) (end 5 0) (stroke (width 0.2)) (layer "F.Cu"))')
    with pytest.raises(ValueError):
        feed_resistance(DESIGN, path, ("J1", "1"), ("U1", "1"), STACK)


def test_footprint_rotation_moves_offset_pad(tmp_path):
    path = board(tmp_path, segment("0 0", "10 0"))
    text = path.read_text().replace('(at 0 0)\n        (property', '(at 0 1 90)\n        (property', 1)
    text = text.replace('smd circle (at 0 0)', 'smd rect (at 1 0 45)', 1)
    path.write_text(text)
    assert feed_resistance(DESIGN, path, ("J1", "1"), ("U1", "1"), STACK).points[0].value == pytest.approx(0.024)


def test_mixed_net_pad_and_name_only_zone(tmp_path):
    design = copy.deepcopy(DESIGN)
    design["components"][0]["pins"]["2"] = "GND"
    path = board(tmp_path, segment("0 0", "10 0"))
    text = path.read_text().replace('(net 1 "3V3")\n', '(net 1 "3V3") (net 2 "GND")\n', 1)
    text = text.replace('(net 1 "3V3")))\n', '(net 1 "3V3"))'
                        ' (pad "2" smd rect (at 0 3) (size 1 1) (layers "F.Cu") (net 2 "GND")))\n', 1)
    path.write_text(text[:-1] + '(zone (net "GND") (layer "B.Cu")))')
    assert feed_resistance(design, path, ("J1", "1"), ("U1", "1"), STACK).points


@pytest.mark.parametrize("assignment", ['', '(net 0) (net_name "")'])
def test_rule_area_does_not_contribute_copper(tmp_path, assignment):
    zone = (f'(zone {assignment} (layer "F.Cu") (keepout (copperpour not_allowed)) '
            '(polygon (pts (xy 3 -1) (xy 7 -1) (xy 7 1) (xy 3 1))))')
    path = board(tmp_path, segment("0 0", "10 0"), zone)
    result = feed_resistance(DESIGN, path, ("J1", "1"), ("U1", "1"), STACK)
    assert result.points[0].value == pytest.approx(0.024)


@pytest.mark.parametrize("zone", [
    '(zone (layer "F.Cu"))',
    '(zone (net 0) (layer "F.Cu"))',
    '(zone (net 0) (net_name "3V3") (keepout (copperpour not_allowed)))',
    '(zone (net 0) (keepout) (layer "F.Cu"))',
    '(zone (net 0) (keepout (copperpour not_allowed)) (keepout (tracks allowed)))',
    '(zone (net 0) (keepout (copperpour not_allowed)) (fill yes))',
    '(zone (net 0) (keepout (copperpour not_allowed)) (filled_polygon (layer "F.Cu")))',
    '(zone (net 0) (keepout (copperpour not_allowed)) (fill_segments (layer "F.Cu")))',
    '(zone (net 2) (net_name "3V3") (layer "F.Cu"))',
    '(zone (net 2) (keepout (copperpour not_allowed)))',
])
def test_refuses_ambiguous_zone_copper(tmp_path, zone):
    path = board(tmp_path, segment("0 0", "10 0"), zone)
    text = path.read_text().replace('(net 1 "3V3")\n', '(net 1 "3V3") (net 0 "") (net 2 "GND")\n', 1)
    path.write_text(text)
    with pytest.raises(ValueError):
        feed_resistance(DESIGN, path, ("J1", "1"), ("U1", "1"), STACK)


def test_name_only_segment_uses_parity_checked_net_names(tmp_path):
    path = board(tmp_path, segment("0 0", "10 0"))
    text = path.read_text().replace('(net 1 "3V3")\n', '', 1).replace('(net 1 "3V3")', '(net "3V3")')
    text = text.replace('(net 1)', '(net "3V3")')
    path.write_text(text)
    result = feed_resistance(DESIGN, path, ("J1", "1"), ("U1", "1"), STACK)
    assert result.points[0].value == pytest.approx(0.024)
    unknown_track = segment("0 5", "10 5").replace('(net 1)', '(net "unknown")')
    path.write_text(text[:-1] + unknown_track + ")")
    with pytest.raises(ValueError, match="invalid routed net"):
        feed_resistance(DESIGN, path, ("J1", "1"), ("U1", "1"), STACK)


HOLE = 'thru_hole circle (at 0 0) (size 1 1) (drill 0.5) (layers "*.Cu" "*.Mask")'


@pytest.mark.parametrize("side, pad, extra, reason", [
    ("B.Cu", HOLE, "", "unsupported 3V3 pad"),
    ("F.Cu", HOLE, "", "unsupported 3V3 pad"),
    ("B.Cu", 'smd rect (at 0 0) (size 1 1) (layers "B.Cu")', "", "back-side footprint transform unsupported"),
    ("B.Cu", 'smd rect (at 0 0) (size 1 1) (drill 0.5) (layers "B.Cu")', "", "unsupported pad geometry"),
    ("F.Cu", 'smd roundrect (at 0 0) (size 1 1) (layers "F.Cu") (roundrect_rratio 0) (chamfer_ratio 0.25) (chamfer top_left)', "",
     "unsupported pad corners"),
    ("F.Cu", HOLE, '(zone (net 1) (net_name "3V3") (layer "F.Cu"))', "unsupported 3V3 pad"),
    ("F.Cu", 'smd rect (at 0 0) (size 1 1) (layers "F.Cu")', '(zone (net 1) (net_name "3V3") (layer "F.Cu"))',
     "unsupported arc or plane"),
])
def test_the_first_obstacle_is_the_one_that_was_always_named(tmp_path, side, pad, extra, reason):
    third = f'(footprint "c" (layer "{side}") (at 5 0) (property "Reference" "C1") (pad "1" {pad} (net 1 "3V3")))'
    design = {"components": [*DESIGN["components"], {"ref": "C1", "pins": {"1": "3V3"}}]}
    path = board(tmp_path, segment("0 0", "10 0"), third + extra)
    with pytest.raises(ValueError) as refusal:
        feed_resistance(design, path, ("J1", "1"), ("U1", "1"), STACK)
    assert str(refusal.value) == reason


def test_pad_parity_mismatch_refused(tmp_path):
    path = board(tmp_path, segment("0 0", "10 0"))
    path.write_text(path.read_text().replace('(pad "1" smd circle', '(pad "2" smd circle', 1))
    with pytest.raises(ValueError, match="parity"):
        feed_resistance(DESIGN, path, ("J1", "1"), ("U1", "1"), STACK)


def test_unlisted_unconnected_pad_warning_is_retained(tmp_path):
    path = board(tmp_path, segment("0 0", "10 0"))
    text = path.read_text().replace('(net 1 "3V3")))\n',
                                    '(net 1 "3V3")) (pad "MP" smd circle (at 0 5) '
                                    '(size 0.4 0.4) (layers "F.Cu")))\n', 1)
    path.write_text(text)
    result = feed_resistance(DESIGN, path, ("J1", "1"), ("U1", "1"), STACK)
    assert "J1 has pads that the design does not list: MP" in result.source


@pytest.mark.skipif(not os.getenv("KICAD_CLI") or not os.getenv("KICAD10_FOOTPRINT_DIR"),
                    reason="requires native KiCad and footprint libraries")
def test_optional_native_garage_board_extraction(tmp_path):
    from tracecad.cli import example
    from tracecad.jobs import Jobs
    from tracecad.store import Store

    design = example("garage-controller")
    store = Store(tmp_path / "store")
    project = store.save(design, None)
    assert not [finding for finding in project["findings"] if finding.get("severity") == "error"]
    path = store.source(project["name"], project["revision"]) / "board.kicad_pcb"
    source, destination = ("U3", "7"), ("U1", "3")
    stack = Stackup({"F.Cu": (0, 0.035), "In1.Cu": (0.5, 0.035), "In2.Cu": (1.0, 0.035),
                     "B.Cu": (1.6, 0.035)}, 1.72e-8, 25, 0.025, 0.1)
    result = feed_resistance(design, path, source, destination, stack)
    assert resolve(result, design, {"temperature_c": 25}).value > 0

    jobs = Jobs(store)
    queued = jobs.submit(project["name"], project["revision"], "checks")
    assert jobs.run_once()
    key = project["name"], queued["id"]
    checked = jobs.get(*key)
    assert checked["status"] == "ready", checked["findings"]
    native_path = jobs.file(*key, "board.kicad_pcb")
    native = feed_resistance(design, native_path, source, destination, stack)
    assert native.route.board_sha256 == hashlib.sha256(native_path.read_bytes()).hexdigest()
    assert resolve(native, design, {"temperature_c": 25}).value == pytest.approx(result.points[0].value)
