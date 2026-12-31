import copy

import pytest
import sexpdata
from pydantic import ValidationError

from tracecad import pcb
from tracecad.engine import Design
from tracecad.project_footprints import (
    ProjectFootprint,
    footprint_node,
    uses_legacy_fab_artwork,
)


@pytest.fixture
def definition():
    return {
        "source": "Maker datasheet, page 5",
        "courtyard": {"x": -3, "y": -3, "width": 6, "height": 6},
        "outline": {"x": -2, "y": -2, "width": 4, "height": 4},
        "pads": [
            {"number": "1", "x": -1, "y": 0, "width": 1, "height": 1, "shape": "circle"},
            {"number": "A2", "x": 1, "y": 0, "width": 1, "height": 2, "shape": "oval", "drill": 0.5},
        ],
    }


@pytest.fixture
def sot666():
    return {
        "source": "Package drawing",
        "courtyard": {"x": -2, "y": -2, "width": 4, "height": 4},
        "outline": {"x": -0.8, "y": -0.7, "width": 1.6, "height": 1.4},
        "pads": [{"number": str(i + 1), "x": -0.8 if i < 3 else 0.8,
                  "y": (i % 3 - 1) * 0.5, "width": 0.99, "height": 0.30,
                  "shape": "roundrect", "roundrect_rratio": 0.25} for i in range(6)],
    }


def test_sot666_roundrect_native_pad_geometry(sot666):
    from shapely.geometry import Point

    node = footprint_node("sot666", sot666)
    pads = [item for item in node if isinstance(item, list) and str(item[0]) == "pad"]
    assert len(pads) == 6
    assert all(next(item[1] for item in pad if isinstance(item, list)
                    and str(item[0]) == "roundrect_rratio") == 0.25 for pad in pads)
    geometry = pcb._pad_geometry(pads[0], {"footprint": "Project:sot666", "x": 0, "y": 0})[0]
    assert geometry.bounds == pytest.approx((-1.295, -0.65, -0.305, -0.35))
    assert not geometry.covers(Point(-1.294, -0.649))


def test_native_node_roundtrip_and_geometry(definition):
    node = footprint_node("example", definition)
    assert sexpdata.loads(sexpdata.dumps(node)) == node
    component = {"footprint": "Project:example", "x": 10, "y": 20, "pins": {"1": "a", "A2": "b"}}
    pads = [part for part in node if isinstance(part, list) and str(part[0]) == "pad"]
    assert [str(pad[2]) for pad in pads] == ["smd", "thru_hole"]
    assert [pcb._pad_geometry(pad, component)[1] for pad in pads] == [(9, 20), (11, 20)]
    assert pcb._courtyard(node, component).bounds == (7, 17, 13, 23)
    assert footprint_node("example", definition) == node


@pytest.mark.parametrize(("path", "value"), [
    (("source",), ""), (("source",), "line\nbreak"), (("source",), "x" * 513),
    (("courtyard", "x"), float("nan")), (("outline", "width"), float("inf")),
    (("outline", "height"), 0.049), (("outline", "x"), 301),
    (("outline", "x"), 2), (("pads", 0, "x"), 3),
    (("pads", 0, "number"), "bad/path"), (("pads", 0, "shape"), "roundrect"),
    (("pads", 0, "width"), 2), (("pads", 1, "drill"), 1.1),
    (("pads", 1, "drill"), 0), (("pads", 1, "number"), "1"),
    (("pads",), []),
    (("outline", "file"), "other.kicad_mod"), (("path",), "/tmp/a"),
])
def test_rejects_invalid_definitions(definition, path, value):
    changed = copy.deepcopy(definition)
    target = changed
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ValidationError):
        ProjectFootprint.model_validate(changed)


def test_rejects_too_many_valid_pads(definition):
    definition["pads"] = [{**definition["pads"][0], "number": str(i)} for i in range(257)]
    with pytest.raises(ValidationError) as error:
        ProjectFootprint.model_validate(definition)
    assert any(item["loc"] == ("pads",) and item["type"] == "too_long" for item in error.value.errors())


@pytest.mark.parametrize("identifier", ["../bad", "", "Foo", "a" * 41])
def test_rejects_invalid_identifiers(definition, identifier):
    with pytest.raises(ValueError):
        footprint_node(identifier, definition)


def test_containment_respects_native_precision(definition):
    definition["courtyard"] = {"x": -0.3, "y": -0.3, "width": 0.6, "height": 0.6}
    definition["outline"] = {"x": -0.3, "y": -0.3, "width": 0.6, "height": 0.6}
    definition["pads"] = [{"number": "1", "x": 0.2, "y": 0, "width": 0.2, "height": 0.2, "shape": "rect"}]
    ProjectFootprint.model_validate(definition)
    definition["pads"][0]["x"] = 0.200002
    with pytest.raises(ValidationError, match="pads must fit"):
        ProjectFootprint.model_validate(definition)


def test_roundrect_pad_options_and_fab_reference(definition):
    definition["outline"] = {"x": 0.7, "y": -1, "width": 2, "height": 2}
    definition["pads"][0].update(shape="roundrect", roundrect_rratio=0.25, angle=45,
                                 solder_mask_margin=0.05, solder_paste_margin=-0.02,
                                 solder_paste_margin_ratio=-0.1, paste=False)
    node = footprint_node("example", definition)
    pad = next(item for item in node if str(item[0]) == "pad")
    options = {str(item[0]): item[1:] for item in pad[4:]}
    assert options["at"] == [-1, 0, 45]
    assert options["roundrect_rratio"] == [0.25]
    assert options["solder_mask_margin"] == [0.05]
    assert options["solder_paste_margin"] == [-0.02]
    assert options["solder_paste_margin_ratio"] == [-0.1]
    assert "F.Paste" not in next(item for item in pad if isinstance(item, list) and str(item[0]) == "layers")
    ref = next(item for item in node if str(item[0]) == "property" and item[1] == "Reference")
    assert [str(x) for x in ref[3]] == ["at", "1.7", "0.0"]
    assert not any(isinstance(item, list) and str(item[0]) == "hide" for item in ref)
    assert any(str(item[0]) == "fp_circle" for item in node)


@pytest.mark.parametrize("ratio", [None, 0, -0.1, 0.6])
def test_roundrect_requires_valid_radius(definition, ratio):
    definition["pads"][0].update(shape="roundrect", roundrect_rratio=ratio)
    with pytest.raises(ValidationError):
        ProjectFootprint.model_validate(definition)


def test_radius_forbidden_for_other_shapes(definition):
    definition["pads"][0]["roundrect_rratio"] = 0.25
    with pytest.raises(ValidationError, match="roundrect_rratio is only valid for roundrect pads"):
        ProjectFootprint.model_validate(definition)


def test_roundrect_missing_ratio_has_specific_error(definition):
    definition["pads"][0]["shape"] = "roundrect"
    with pytest.raises(ValidationError, match="roundrect pads require roundrect_rratio"):
        ProjectFootprint.model_validate(definition)


def test_roundrect_geometry_excludes_sharp_corner(definition):
    from shapely.geometry import Point

    definition["pads"][0].update(shape="roundrect", roundrect_rratio=0.25)
    pad = next(item for item in footprint_node("example", definition) if str(item[0]) == "pad")
    component = {"footprint": "Project:example", "x": 0, "y": 0}
    shape, _, _ = pcb._pad_geometry(pad, component)
    assert not shape.covers(Point(-1.49, 0.49))


def test_legacy_circle_route_fingerprint_keeps_rectangular_envelope(definition):
    from shapely.geometry import box

    from tracecad.routed import fingerprint

    pad = next(item for item in footprint_node("example", definition) if str(item[0]) == "pad")
    component = {"ref": "U1", "footprint": "Project:example", "x": 0, "y": 0, "pins": {"1": "a"}}
    placed = pcb._placed_pads(component, [pad], [pcb._pad_geometry(pad, component)])
    old = [{**placed[0], "shape": box(-1.5, -0.5, -0.5, 0.5)}]
    old[0].pop("fingerprint_shape", None)
    assert fingerprint(placed, [], 10, 10) == fingerprint(old, [], 10, 10)


def test_shifted_drilled_oval_fingerprint_keeps_legacy_copper(definition):
    from tracecad.routed import fingerprint

    pad = sexpdata.loads('(pad "1" thru_hole oval (at 0 0) (size 2 1) '
                         '(drill 0.5 (offset 0.1 0)) (layers "*.Cu" "*.Mask"))')
    component = {"ref": "U1", "footprint": "Project:example", "x": 0, "y": 0, "pins": {"1": "a"}}
    placed = pcb._placed_pads(component, [pad], [pcb._pad_geometry(pad, component)])
    rectangular = list(pad)
    rectangular[3] = sexpdata.Symbol("rect")
    old_shape, center, _ = pcb._pad_geometry(rectangular, component)
    old_drill = pcb._drilled_pad(pad, component, old_shape, center)
    old = [{**placed[0], "shape": old_shape, **old_drill}]
    old[0].pop("fingerprint_shape", None)
    old[0].pop("fingerprint_copper_shape", None)
    assert fingerprint(placed, [], 10, 10) == fingerprint(old, [], 10, 10)


def test_project_roundrect_route_fingerprint_follows_radius(definition):
    from shapely.geometry import Point

    from tracecad.routed import fingerprint

    def placed_for(shape, **options):
        definition["pads"][0].pop("roundrect_rratio", None)
        definition["pads"][0].update(shape=shape, **options)
        node = footprint_node("example", definition)
        pad = next(item for item in node if str(item[0]) == "pad")
        component = {"ref": "U1", "footprint": "Project:example", "x": 0, "y": 0, "pins": {"1": "a"}}
        return pcb._placed_pads(component, [pad], [pcb._pad_geometry(pad, component)])

    coarse = placed_for("roundrect", roundrect_rratio=0.25)
    assert not coarse[0]["shape"].covers(Point(-1.49, 0.49))
    assert fingerprint(coarse, [], 10, 10) != fingerprint(placed_for("roundrect", roundrect_rratio=0.10), [], 10, 10)
    assert fingerprint(coarse, [], 10, 10) != fingerprint(placed_for("rect"), [], 10, 10)


def test_library_roundrect_keeps_rectangular_envelope():
    from shapely.geometry import box

    from tracecad.routed import fingerprint

    component = {"ref": "C1", "footprint": "Capacitor_SMD:C_1206_3216Metric", "x": 0, "y": 0, "pins": {"1": "a"}}
    rounded = sexpdata.loads('(pad "1" smd roundrect (at 0 0) (size 1.6 1.0) '
                             '(layers "F.Cu" "F.Paste" "F.Mask") (roundrect_rratio 0.25))')
    rectangular = sexpdata.loads('(pad "1" smd rect (at 0 0) (size 1.6 1.0) '
                                 '(layers "F.Cu" "F.Paste" "F.Mask"))')
    placed = pcb._placed_pads(component, [rounded], [pcb._pad_geometry(rounded, component)])
    plain = pcb._placed_pads(component, [rectangular], [pcb._pad_geometry(rectangular, component)])
    assert placed[0]["shape"].equals(box(-0.8, -0.5, 0.8, 0.5))
    assert fingerprint(placed, [], 10, 10) == fingerprint(plain, [], 10, 10)


@pytest.mark.parametrize("shape", ["rect", "circle", "oval"])
def test_legacy_pad_serialization_and_digest_unchanged(definition, shape):
    from tracecad.qualification import design_digest

    definition["pads"][0]["shape"] = shape
    normalized = ProjectFootprint.model_validate(definition).model_dump(exclude_none=True)
    previous = copy.deepcopy(definition)
    for rectangle in (previous["outline"], previous["courtyard"]):
        for key in ("x", "y", "width", "height"):
            rectangle[key] = float(rectangle[key])
    for pad in previous["pads"]:
        for key in ("x", "y", "width", "height", "drill"):
            if key in pad:
                pad[key] = float(pad[key])
    assert normalized == previous
    assert design_digest(normalized) == design_digest(previous)


def test_placed_pad_budget_counts_each_instance_and_other_pins(definition):
    definition["pads"] = [
        {"number": str(i), "x": 0, "y": 0, "width": 1, "height": 1, "shape": "rect"}
        for i in range(256)
    ]
    design = {
        "name": "test", "width": 20, "height": 20, "layers": 2,
        "project_footprints": {"example": definition},
        "components": [
            {"ref": f"U{i}", "value": "part", "footprint": "Project:example",
             "x": 1, "y": 1, "pins": {"0": ""}}
            for i in range(8)
        ],
    }
    Design.model_validate(design)
    design["components"].append(
        {"ref": "R1", "value": "part", "footprint": "Other:part", "x": 1, "y": 1, "pins": {"1": ""}}
    )
    with pytest.raises(ValidationError, match="2048"):
        Design.model_validate(design)


def test_connected_pin_budget_retains_existing_message(definition):
    design = {
        "name": "test", "width": 20, "height": 20, "layers": 2,
        "components": [
            {"ref": f"U{i}", "value": "part", "footprint": "Other:part", "x": 1, "y": 1,
             "pins": {str(pin): "" for pin in range(256)}}
            for i in range(9)
        ],
    }
    with pytest.raises(ValidationError, match="design exceeds 2048 connected pins"):
        Design.model_validate(design)


def test_footprint_level_margins_validate_emit_and_preserve_default_digest(definition):
    from tracecad.qualification import design_digest

    base = ProjectFootprint.model_validate(definition).model_dump(exclude_none=True)
    previous = copy.deepcopy(definition)
    for rectangle in (previous["outline"], previous["courtyard"]):
        for key in ("x", "y", "width", "height"):
            rectangle[key] = float(rectangle[key])
    for pad in previous["pads"]:
        for key in ("x", "y", "width", "height", "drill"):
            if key in pad:
                pad[key] = float(pad[key])
    assert not any(k in base for k in ("solder_mask_margin", "solder_paste_margin", "solder_paste_margin_ratio"))
    assert base == previous
    assert design_digest(base) == design_digest(previous)

    with_margins = {
        **definition,
        "solder_mask_margin": 0.05,
        "solder_paste_margin": -0.02,
        "solder_paste_margin_ratio": -0.1,
    }
    node = footprint_node("example", with_margins)
    assert [sexpdata.Symbol("solder_mask_margin"), 0.05] in node
    assert [sexpdata.Symbol("solder_paste_margin"), -0.02] in node
    assert [sexpdata.Symbol("solder_paste_margin_ratio"), -0.1] in node
    assert design_digest(with_margins) != design_digest(base)

    with pytest.raises(ValidationError):
        ProjectFootprint.model_validate({**definition, "solder_mask_margin": 0.8})
    with pytest.raises(ValidationError):
        ProjectFootprint.model_validate({**definition, "solder_paste_margin_ratio": 0.1})


def test_legacy_fab_artwork_changes_only_the_fabrication_layer(definition):
    definition["outline"]["x"] = -1
    current = footprint_node("example", definition)
    legacy = footprint_node("example", definition, fab_artwork=False)

    def artwork(node):
        return [item for item in node if isinstance(item, list) and str(item[0]) in {"property", "fp_circle"}]

    assert [item for item in legacy if item not in artwork(legacy)] == [
        item for item in current if item not in artwork(current)]
    effects = "(effects (font (size 1 1)))"
    assert artwork(legacy) == [
        sexpdata.loads(f'(property "{name}" "{name}" (at 0 0) (layer "F.Fab") (hide yes) {effects})')
        for name in ("Reference", "Value")]


def test_legacy_fab_artwork_is_recognized_only_when_every_copy_has_it(definition):
    legacy = footprint_node("example", definition, fab_artwork=False)
    current = footprint_node("example", definition)
    assert uses_legacy_fab_artwork([legacy, legacy], "example")
    assert not uses_legacy_fab_artwork([legacy, current], "example")
    assert not uses_legacy_fab_artwork([current], "example")
    assert not uses_legacy_fab_artwork([legacy], "other")
    assert not uses_legacy_fab_artwork([], "example")
    assert not uses_legacy_fab_artwork([[sexpdata.Symbol("footprint")]], "example", {"U1"})
    circle = next(item for item in current if str(item[0]) == "fp_circle")
    assert not uses_legacy_fab_artwork([[*legacy, circle]], "example")


@pytest.mark.parametrize(("before", "after"), [
    ("(at 0 0)", "(at 1 0)"), ('"F.Fab"', '"F.SilkS"'), ("(hide yes)", "(hide no)"), ('"Reference"', '"Other"'),
])
def test_legacy_reference_must_be_hidden_at_the_fab_origin(definition, before, after):
    text = sexpdata.dumps(footprint_node("example", definition, fab_artwork=False))
    assert before in text
    assert not uses_legacy_fab_artwork([sexpdata.loads(text.replace(before, after))], "example")


def test_silkscreen_edited_copies_are_found_by_reference(definition):
    node = footprint_node("example", definition, fab_artwork=False)
    node[1] = "TraceArtwork:fp0123"
    next(item for item in node if str(item[0]) == "property")[2] = "U1"
    assert uses_legacy_fab_artwork([node], "example", {"U1"})
    assert not uses_legacy_fab_artwork([node], "example", {"U2"})
    assert not uses_legacy_fab_artwork([node], "example")
