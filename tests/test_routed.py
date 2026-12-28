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
    assert [f["code"] for f in wrong.findings if f["code"] in {"routing_stale", "invalid_routing"}] == ["invalid_routing"]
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
