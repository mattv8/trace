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
