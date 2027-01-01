import pytest
import sexpdata
from shapely.geometry import Polygon

from tracecad import router_exchange
from tracecad.pcb import place_part


@pytest.fixture
def board(tmp_path, monkeypatch):
    library = tmp_path / "X.pretty"
    library.mkdir()
    (library / "Y.kicad_mod").write_text(
        '(footprint "Y" (layer "F.Cu") '
        '(pad "1" smd rect (at 1 0) (size 1 2) (layers "F.Cu")) '
        '(pad "2" smd rect (at -1 0) (size 1 2) (layers "F.Cu")))'
    )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path))
    part = {"ref": "U1", "value": "Test", "footprint": "X:Y", "x": 5, "y": 5,
            "rotation": 90, "pins": {"1": "GND", "2": "A"}}
    return {"name": "test", "width": 20, "height": 20, "layers": 4, "components": [part]}


def parsed(design):
    text = router_exchange.dsn(design)
    return sexpdata.loads("\n".join(line for line in text.splitlines() if "(parser " not in line))


def children(node, name):
    return [item for item in node if isinstance(item, list) and str(item[0]) == name]


def polygon_of(node):
    coords = node[3:]
    return Polygon([(coords[i] / 1000, -coords[i + 1] / 1000) for i in range(0, len(coords), 2)])


def test_two_layer_boards_and_unusable_footprints_are_refused(board):
    with pytest.raises(ValueError, match="Only a four-layer board"):
        router_exchange.dsn({**board, "layers": 2})
    board["components"][0]["footprint"] = "X:Missing"
    with pytest.raises(ValueError, match="Trace cannot use the footprints of U1"):
        router_exchange.dsn(board)


def test_rules_leave_room_for_rounding(board):
    structure = children(parsed(board), "structure")[0]
    rule = children(structure, "rule")[0]
    assert children(rule, "clearance")[0][1] == 201.0
    assert children(rule, "width")[0][1] == 200.0
    clearances = children(rule, "clearance")
    assert any(item[1] == 50.0 and str(children(item, "type")[0][1]) == "smd_smd"
               for item in clearances if children(item, "type"))


def test_repeated_pad_numbers_stay_apart(board, tmp_path):
    footprint = tmp_path / "X.pretty" / "Y.kicad_mod"
    footprint.write_text(footprint.read_text().replace('pad "2"', 'pad "1"'))
    board["components"][0]["pins"] = {"1": "GND"}
    library = children(parsed(board), "library")[0]
    pins = children(children(library, "image")[0], "pin")
    assert {str(pin[2]) for pin in pins} == {"1@0", "1@1"}


def test_pin_references_are_unquoted_for_router(board):
    board["components"].append({**board["components"][0], "ref": "U2", "x": 10})
    assert "(pins U1-1@0 U2-1@0)" in router_exchange.dsn(board)


def test_pads_are_pins_at_negated_y(board):
    image = children(children(parsed(board), "library")[0], "image")[0]
    pins = children(image, "pin")
    for pin, pad in zip(pins, place_part(board["components"][0]).pads, strict=True):
        assert pin[3:] == pytest.approx([pad["center"][0] * 1000, -pad["center"][1] * 1000])


def test_the_boundary_leaves_the_edge_clearance(board):
    board["height"] = 30
    structure = children(parsed(board), "structure")[0]
    path = children(children(structure, "boundary")[0], "path")[0]
    coordinates = path[3:]
    assert min(coordinates[::2]) == 300.0
    assert max(coordinates[::2]) == 19700.0
    assert max(coordinates[1::2]) == -300.0
    assert min(coordinates[1::2]) == -29700.0


def test_the_ground_plane_needs_a_ground_net_and_keeps_its_cutouts(board):
    board["constraints"] = {"plane_cutouts": [{"x": 8, "y": 8, "width": 1, "height": 2}]}
    board["components"].append({**board["components"][0], "ref": "U2", "x": 12})
    structure = children(parsed(board), "structure")[0]
    plane = children(structure, "plane")[0]
    assert len(children(plane, "window")) == 1
    window = children(children(plane, "window")[0], "polygon")[0]
    assert polygon_of(window).bounds == pytest.approx((8, 8, 9, 10))
    classes = children(children(parsed(board), "network")[0], "class")
    assert all(not children(children(item, "circuit")[0], "use_layer") for item in classes)
    board["components"][0]["pins"]["1"] = "A"
    board["components"][1]["pins"] = {"1": "A", "2": "A"}
    assert not children(children(parsed(board), "structure")[0], "plane")


def test_an_unlisted_pad_becomes_a_keepout_and_a_listed_one_a_pin(board):
    board["components"][0]["pins"] = {"1": "GND"}
    root = parsed(board)
    structure = children(root, "structure")[0]
    keepouts = children(structure, "keepout")
    assert len(keepouts) == 3
    unlisted = place_part(board["components"][0]).pads[1]["shape"]
    assert all(polygon_of(children(item, "polygon")[0]).hausdorff_distance(unlisted) < 0.0001 for item in keepouts)
    assert len(children(structure, "via_keepout")) == 1
    assert len(children(children(children(root, "library")[0], "image")[0], "pin")) == 1


def test_design_keepouts_are_on_every_routed_layer(board):
    board["constraints"] = {"keepouts": [{"x": 10, "y": 10, "width": 2, "height": 2}]}
    keepouts = children(children(parsed(board), "structure")[0], "keepout")
    assert {str(children(item, "polygon")[0][1]) for item in keepouts} == {"F.Cu", "In2.Cu", "B.Cu"}
    assert all(polygon_of(children(item, "polygon")[0]).bounds == pytest.approx((10, 10, 12, 12)) for item in keepouts)


def test_track_widths_follow_the_net_name(board):
    board["components"].append({**board["components"][0], "ref": "U2", "x": 10})
    classes = children(children(parsed(board), "network")[0], "class")
    widths = {str(item[1]): children(children(item, "rule")[0], "width")[0][1] for item in classes}
    assert widths == {"power": 300.0, "signal": 200.0}
    assert {str(item[1]): {str(member) for member in item[2:] if not isinstance(member, list)}
            for item in classes} == {"power": {"GND"}, "signal": {"A"}}


def test_per_net_widths_override_default_classes(board):
    board["components"].append({**board["components"][0], "ref": "U2", "x": 10})
    board["routing"] = {"segments": [], "vias": [], "net_widths_mm": {"A": 0.8}}
    root = parsed(board)
    classes = children(children(root, "network")[0], "class")
    widths = {str(member): children(children(item, "rule")[0], "width")[0][1]
              for item in classes for member in item[2:] if not isinstance(member, list)}
    assert widths == {"GND": 300.0, "A": 800.0}
    assert not children(children(root, "wiring")[0], "wire")


def test_a_stencil_aperture_blocks_only_vias(board, tmp_path):
    footprint = tmp_path / "X.pretty" / "Y.kicad_mod"
    text = footprint.read_text()
    footprint.write_text(text[:-1] + '(pad "" smd rect (at 0 2) (size 1 1) (layers "F.Paste")))')
    root = parsed(board)
    structure = children(root, "structure")[0]
    assert len(children(structure, "via_keepout")) == 3
    assert not children(structure, "keepout")
    assert len(children(children(children(root, "library")[0], "image")[0], "pin")) == 2


def test_the_same_design_produces_the_same_text(board):
    assert router_exchange.dsn(board) == router_exchange.dsn(board)


def test_all_unusable_footprints_are_named_in_design_order(board):
    first = {**board["components"][0], "ref": "U3", "footprint": "X:Missing"}
    second = {**first, "ref": "J1"}
    board["components"] = [first, second]
    with pytest.raises(ValueError, match="footprints of U3 and J1; see their findings"):
        router_exchange.dsn(board)


def test_listed_no_connect_is_a_pin_without_a_network(board):
    board["components"][0]["pins"]["2"] = ""
    root = parsed(board)
    assert len(children(children(children(root, "library")[0], "image")[0], "pin")) == 2
    assert not children(children(root, "network")[0], "net")


def test_every_padstack_disables_via_attachment(board):
    stacks = children(children(parsed(board), "library")[0], "padstack")
    assert all(str(children(stack, "attach")[0][1]) == "off" for stack in stacks)


def test_each_surface_pad_also_blocks_vias_of_its_own_net(board):
    structure = children(parsed(board), "structure")[0]
    keepouts = children(structure, "via_keepout")
    assert len(keepouts) == 2
    pads = place_part(board["components"][0]).pads
    for keepout, pad in zip(keepouts, pads, strict=True):
        assert polygon_of(children(keepout, "polygon")[0]).hausdorff_distance(pad["shape"]) < 0.0001


def test_single_ground_pad_has_no_plane_or_network(board):
    root = parsed(board)
    assert not children(children(root, "structure")[0], "plane")
    assert not children(children(root, "network")[0], "net")


@pytest.mark.parametrize("ground_pads", [0, 1])
def test_plane_less_nets_restrict_tracks_to_routed_layers(board, ground_pads):
    board["components"].append({**board["components"][0], "ref": "U2", "x": 10,
                                "pins": {"1": "A", "2": "A"}})
    board["components"][0]["pins"] = {"1": "GND" if ground_pads else "A", "2": "A"}
    root = parsed(board)
    assert not children(children(root, "structure")[0], "plane")
    classes = children(children(root, "network")[0], "class")
    assert classes
    for net_class in classes:
        circuit = children(net_class, "circuit")[0]
        assert [str(layer) for layer in children(circuit, "use_layer")[0][1:]] == ["F.Cu", "In2.Cu", "B.Cu"]
        assert str(children(circuit, "use_via")[0][1]) == "Via"
    via = next(stack for stack in children(children(root, "library")[0], "padstack") if str(stack[1]) == "Via")
    assert {str(shape[1][1]) for shape in children(via, "shape")} == {"F.Cu", "In1.Cu", "In2.Cu", "B.Cu"}


def test_part_with_no_pins_has_no_placement_or_image(board):
    board["components"][0]["pins"] = {}
    root = parsed(board)
    assert not children(children(root, "placement")[0], "component")
    assert not children(children(root, "library")[0], "image")


def test_through_hole_padstack_has_copper_on_all_layers(board, tmp_path):
    footprint = tmp_path / "X.pretty" / "Y.kicad_mod"
    footprint.write_text(
        '(footprint "Y" (layer "F.Cu") '
        '(pad "1" thru_hole circle (at 0 0) (size 2 2) (drill 1) (layers "*.Cu" "*.Mask")))'
    )
    board["components"][0]["pins"] = {"1": "GND"}
    stacks = children(children(parsed(board), "library")[0], "padstack")
    pin_stack = next(stack for stack in stacks if str(stack[1]) != "Via")
    shapes = children(pin_stack, "shape")
    assert {str(children(shape, "polygon")[0][1]) for shape in shapes} == {"F.Cu", "In1.Cu", "In2.Cu", "B.Cu"}
    assert len(children(children(parsed(board), "structure")[0], "via_keepout")) == 1


def test_equal_pad_shapes_share_a_padstack(board):
    board["components"].append({**board["components"][0], "ref": "U2", "x": 10})
    library = children(parsed(board), "library")[0]
    images = children(library, "image")
    first = children(images[0], "pin")
    second = children(images[1], "pin")
    assert [str(pin[1]) for pin in first] == [str(pin[1]) for pin in second]


def test_net_names_are_quoted_and_existing_copper_is_not_exported(board):
    board["components"][0]["pins"]["1"] = "+3V3/A"
    board["components"].append({**board["components"][0], "ref": "U2", "x": 10})
    board["routing"] = {"segments": [["+3V3/A", 5, 5, 10, 5, "F.Cu"]], "vias": []}
    text = router_exchange.dsn(board)
    assert '(net "+3V3/A"' in text
    assert children(parsed(board), "wiring") == [[sexpdata.Symbol("wiring")]]


def test_back_surface_padstack_stays_on_back_copper(board, tmp_path):
    footprint = tmp_path / "X.pretty" / "Y.kicad_mod"
    footprint.write_text(
        '(footprint "Y" (layer "F.Cu") '
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "B.Cu" "B.Mask")))'
    )
    board["components"][0]["pins"] = {"1": "A"}
    stacks = children(children(parsed(board), "library")[0], "padstack")
    pin_stack = next(stack for stack in stacks if str(stack[1]) != "Via")
    shapes = children(pin_stack, "shape")
    assert [str(children(shape, "polygon")[0][1]) for shape in shapes] == ["B.Cu"]


def test_pin_padstack_preserves_the_transformed_pad_shape(board):
    root = parsed(board)
    library = children(root, "library")[0]
    image = children(library, "image")[0]
    stacks = {str(stack[1]): stack for stack in children(library, "padstack")}
    pads = place_part(board["components"][0]).pads
    for pin, pad in zip(children(image, "pin"), pads, strict=True):
        shape = children(stacks[str(pin[1])], "shape")[0]
        coordinates = children(shape, "polygon")[0][3:]
        polygon = Polygon([((coordinates[i] + pin[3]) / 1000, -(coordinates[i + 1] + pin[4]) / 1000)
                           for i in range(0, len(coordinates), 2)])
        assert polygon.hausdorff_distance(pad["shape"]) < 0.0001


def test_footprint_keepouts_follow_the_placed_part():
    component = {"ref": "U1", "value": "Test", "footprint": "Espressif:ESP32-MINI-1",
                 "x": 15, "y": 15, "rotation": 90, "pins": {}}
    design = {"name": "test", "width": 40, "height": 40, "layers": 4, "components": [component]}
    expected = place_part(component).keepouts[0]
    keepouts = children(children(parsed(design), "structure")[0], "keepout")
    matching_layers = set()
    for keepout in keepouts:
        polygon = children(keepout, "polygon")[0]
        coords = polygon[3:]
        shape = Polygon([(coords[i] / 1000, -coords[i + 1] / 1000) for i in range(0, len(coords), 2)])
        if shape.hausdorff_distance(expected) < 0.0001:
            matching_layers.add(str(polygon[1]))
    assert matching_layers == {"F.Cu", "In2.Cu", "B.Cu"}


def test_ground_plane_windows_cover_placed_and_board_keepouts_not_smd_pads(board):
    board["components"][0]["pins"] = {"1": "GND"}
    board["components"].append({**board["components"][0], "ref": "U2", "x": 12})
    antenna = {"ref": "U3", "value": "Test", "footprint": "Espressif:ESP32-MINI-1",
               "x": 0, "y": 10, "rotation": 30, "pins": {}}
    board["components"].append(antenna)
    board["constraints"] = {"keepouts": [{"x": 15, "y": 15, "width": 2, "height": 2}]}
    expected = place_part(antenna).keepouts[0]
    assert expected.bounds[0] < 0
    plane = children(children(parsed(board), "structure")[0], "plane")[0]
    windows = [polygon_of(children(window, "polygon")[0]) for window in children(plane, "window")]
    assert len(windows) == 2
    assert any(window.covers(expected) for window in windows)
    assert any(window.covers(Polygon([(15, 15), (17, 15), (17, 17), (15, 17)])) for window in windows)


def test_board_only_hole_is_a_clearance_keepout_not_a_pin(board, tmp_path):
    footprint = tmp_path / "X.pretty" / "Y.kicad_mod"
    footprint.write_text(
        '(footprint "Y" (layer "F.Cu") '
        '(pad "" np_thru_hole oval (at 0 0) (size 2 1) (drill oval 2 1) (layers "*.Cu" "*.Mask")))'
    )
    board["components"][0].update(pins={}, assembly="board-only")
    root = parsed(board)
    assert not children(children(root, "library")[0], "image")
    keepouts = children(children(root, "structure")[0], "keepout")
    assert len(keepouts) == 3
    shape = polygon_of(children(keepouts[0], "polygon")[0])
    assert shape.bounds[2] - shape.bounds[0] > 1.0
    assert shape.bounds[3] - shape.bounds[1] > 2.0


def test_project_footprint_is_exported(board):
    board["components"][0]["footprint"] = "Project:part"
    board["components"][0]["pins"] = {"1": "A"}
    board["project_footprints"] = {"part": {
        "source": "datasheet", "courtyard": {"x": -2, "y": -2, "width": 4, "height": 4},
        "outline": {"x": -1, "y": -1, "width": 2, "height": 2},
        "pads": [{"number": "1", "x": 0, "y": 0, "width": 1, "height": 1, "shape": "rect"}],
    }}
    assert "(pin " in router_exchange.dsn(board)


def test_shifted_plated_pad_exports_its_copper(board, tmp_path):
    footprint = tmp_path / "X.pretty" / "Y.kicad_mod"
    footprint.write_text(
        '(footprint "Y" (layer "F.Cu") '
        '(pad "1" thru_hole circle (at 0 0) (size 3 3) (drill 1 (offset 0.3 0)) (layers "*.Cu" "*.Mask")))'
    )
    board["components"][0]["pins"] = {"1": "A"}
    root = parsed(board)
    library = children(root, "library")[0]
    stack = next(item for item in children(library, "padstack") if str(item[1]) != "Via")
    pin = children(children(library, "image")[0], "pin")[0]
    coords = children(children(stack, "shape")[0], "polygon")[0][3:]
    shape = Polygon([((coords[i] + pin[3]) / 1000, -(coords[i + 1] + pin[4]) / 1000)
                     for i in range(0, len(coords), 2)])
    copper = place_part(board["components"][0]).pads[0]["copper_shape"]
    assert shape.hausdorff_distance(copper) < 0.0001


@pytest.mark.parametrize(("offset", "accepted"), [(0, True), (0.5, False)])
def test_rotated_plated_pad_checks_real_drill_clearance(board, tmp_path, offset, accepted):
    footprint = tmp_path / "X.pretty" / "Y.kicad_mod"
    footprint.write_text(
        '(footprint "Y" (layer "F.Cu") '
        f'(pad "1" thru_hole rect (at 0 0 45) (size 1 1) (drill 0.8 (offset {offset} 0)) '
        '(layers "*.Cu" "*.Mask")))'
    )
    board["components"][0]["pins"] = {"1": "A"}
    if accepted:
        assert "(pin " in router_exchange.dsn(board)
    else:
        with pytest.raises(ValueError, match="Cannot safely export drill geometry"):
            router_exchange.dsn(board)
