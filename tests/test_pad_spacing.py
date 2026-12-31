import math

import pytest

from tracecad.assembly_checks import assembly_findings
from tracecad.pad_spacing import pad_spacing_findings


def board(tmp_path, pads, rotation=0, extra=""):
    path = tmp_path / "board.kicad_pcb"
    path.write_text(
        f'(kicad_pcb (footprint "test" (at 123 245 {rotation}) '
        f'(property "Reference" "IC1") {extra} {pads}))'
    )
    return path


def pad(number, x, y=0, shape="rect", layers="F.Cu F.Mask", angle=0, extra=""):
    return (f'(pad "{number}" smd {shape} (at {x} {y} {angle}) (size 1 1) '
            f'(layers {layers}) {extra})')


def design(color="green", scope="assembly"):
    return {"fabrication": {"profile": "pcbway", "scope": scope, "pcbway": {
        "process": "standard", "outer_copper_oz": 1, "solder_mask_color": color}}}


@pytest.mark.parametrize("scope", ["assembly", "bare_board"])
@pytest.mark.parametrize("gap,color,expected", [
    (0.1899, "green", "below"), (0.19, "green", None), (0.20, "green", None),
    (0.20, "black", "below"), (0.2199, "black", "below"), (0.22, "black", None),
    (0.20, None, "depends"),
])
def test_limits(tmp_path, scope, gap, color, expected):
    findings = pad_spacing_findings(design(color, scope), board(tmp_path, pad(1, 0) + pad(2, 1 + gap)))
    assert (findings[0]["pad_spacing"]["status"] if findings else None) == expected


@pytest.mark.parametrize("rotation", [0, 30, 45, 90, 197.3])
def test_exact_circle_gap_at_angled_centers_and_footprint_rotation(tmp_path, rotation):
    angle = math.radians(2.8125)
    distance = 1.1899
    pads = pad(1, 0, shape="circle") + pad(2, distance * math.cos(angle), distance * math.sin(angle), shape="circle")
    result = pad_spacing_findings(design(), board(tmp_path, pads, rotation))
    assert result[0]["pad_spacing"]["pairs"][0]["gap_mm"] == 0.1899


def test_non_pcbway_does_not_read_board(tmp_path):
    assert pad_spacing_findings({"fabrication": {"profile": "generic"}}, tmp_path / "missing") == []


def test_side_and_shared_land_exclusions(tmp_path):
    pads = (pad(1, 0, layers="B.Cu B.Mask") + pad(2, 1.1, layers="B.Cu B.Mask")
            + pad(3, 0, layers="F.Cu F.Mask") + pad(4, 1.1, layers="F.Paste")
            + pad(5, 1.1, layers="F.Mask") + pad(6, 1.1, layers="F.Cu"))
    result = pad_spacing_findings(design(), board(tmp_path, pads))
    assert result[0]["pad_spacing"]["pairs"] == [
        {"pads": ["1", "2"], "side": "bottom", "gap_mm": 0.1, "exact": True, "status": "below"}
    ]
    assert not pad_spacing_findings(design(), board(tmp_path, pad(1, 0) + pad(1, 1.1)))
    tied = pad(1, 0) + pad(2, 1.1)
    assert not pad_spacing_findings(design(), board(tmp_path, tied, extra='(net_tie_pad_groups "1,2")'))


def test_pads_of_one_net_are_one_land_only_where_they_touch(tmp_path):
    ground = '(net 1 "GND")'
    assert not pad_spacing_findings(design(), board(tmp_path, pad(1, 0, extra=ground) + pad(2, 1.0, extra=ground)))
    apart = pad_spacing_findings(design(), board(tmp_path, pad(1, 0, extra=ground) + pad(2, 1.1, extra=ground)))
    assert apart[0]["pad_spacing"]["pairs"][0]["gap_mm"] == 0.1
    other = '(net 2 "VCC")'
    crossed = pad_spacing_findings(design(), board(tmp_path, pad(1, 0, extra=ground) + pad(2, 1.0, extra=other)))
    assert crossed[0]["pad_spacing"]["pairs"][0]["gap_mm"] == 0


def test_only_pads_with_copper_and_an_opening_count(tmp_path):
    def locator(size):
        return f'(pad "" np_thru_hole circle (at 1.0 0) (size {size} {size}) (drill 0.8) (layers *.Cu *.Mask))'

    assert not pad_spacing_findings(design(), board(tmp_path, pad(1, 0) + locator(0.8)))
    assert pad_spacing_findings(design(), board(tmp_path, pad(1, 0) + locator(0.9)))
    corners_outside_the_hole = locator(0.8).replace("circle", "rect")
    assert pad_spacing_findings(design(), board(tmp_path, pad(1, 0) + corners_outside_the_hole))
    covered = pad(1, 0) + pad(2, 1.1, extra="(solder_mask_margin -0.5)")
    assert not pad_spacing_findings(design(), board(tmp_path, covered))
    reduced = pad(1, 0) + pad(2, 1.1, extra="(solder_mask_margin -0.1)")
    assert pad_spacing_findings(design(), board(tmp_path, reduced))
    by_footprint = board(tmp_path, pad(1, 0) + pad(2, 1.1), extra="(solder_mask_margin -0.5)")
    assert not pad_spacing_findings(design(), by_footprint)
    by_board = board(tmp_path, pad(1, 0) + pad(2, 1.1))
    by_board.write_text(by_board.read_text().replace("(kicad_pcb ", "(kicad_pcb (setup (pad_to_mask_clearance -0.5)) "))
    assert not pad_spacing_findings(design(), by_board)


def test_unreadable_and_inexact_shapes_are_not_silent(tmp_path):
    pads = pad(1, 0) + pad(2, 1.1, shape="trapezoid") + pad(3, 4, shape="nonsense", extra="(padstack)")
    spacing = pad_spacing_findings(design(), board(tmp_path, pads))[0]["pad_spacing"]
    assert spacing["status"] == "unverified"
    assert spacing["pairs"][0]["exact"] is False
    assert spacing["unmeasured_pads"] == ["3"]


def test_custom_rectangular_anchor_and_polygon_are_exact(tmp_path):
    custom = ('(pad "1" smd custom (at 0 0) (size 1 1) (layers F.Cu F.Mask) '
              '(options (clearance outline) (anchor rect)) '
              '(primitives (gr_poly (pts (xy 0 0) (xy 0.6 0) (xy 0.6 0.2)) (width 0) (fill yes))))')
    result = pad_spacing_findings(design(), board(tmp_path, custom + pad(2, 1.2)))
    assert result[0]["pad_spacing"]["pairs"][0]["gap_mm"] == 0.1
    assert result[0]["pad_spacing"]["pairs"][0]["exact"] is True


def test_display_truncates_and_pairs_are_ordered(tmp_path):
    pads = pad(1, 0) + pad(2, 1.189999) + pad(3, 2.2)
    finding = pad_spacing_findings(design(), board(tmp_path, pads))[0]
    assert [pair["pads"] for pair in finding["pad_spacing"]["pairs"]] == [["2", "3"], ["1", "2"]]
    assert "other pad pair" in finding["message"]
    finding = pad_spacing_findings(design(), board(tmp_path, pad(1, 0) + pad(2, 1.189999)))[0]
    assert "0.1899 mm" in finding["message"]


def test_mask_web_and_copper_gap_are_independent(tmp_path):
    pads = pad(1, 0, extra="(solder_mask_margin 0.08)") + pad(2, 1.2, extra="(solder_mask_margin 0.08)")
    path = board(tmp_path, pads)
    assert [finding["code"] for finding in assembly_findings(design(), path)] == ["mask_web_narrow"]
    assert not pad_spacing_findings(design(), path)
    assert pad_spacing_findings(design("black"), path)


def test_rotated_rectangles_and_drill_offset(tmp_path):
    first = ('(pad "1" thru_hole rect (at 0 0 90) (size 2 1) '
             '(drill 0.5 (offset 0.1 0)) (layers *.Cu *.Mask))')
    second = '(pad "2" smd oval (at 0 1.3 90) (size 1 1) (layers F.Cu F.Mask))'
    pair = pad_spacing_findings(design(), board(tmp_path, first + second))[0]["pad_spacing"]["pairs"][0]
    assert pair["gap_mm"] == 0


def test_natural_pad_order_and_many_pairs(tmp_path):
    pads = "".join(pad(i, (i - 1) * 1.1) for i in range(1, 41))
    pairs = pad_spacing_findings(design(), board(tmp_path, pads))[0]["pad_spacing"]["pairs"]
    assert [pair["pads"] for pair in pairs] == [[str(i), str(i + 1)] for i in range(1, 40)]
    result = pad_spacing_findings(design(), board(tmp_path, pad(10, 0) + pad(9, 1.1)))[0]
    assert result["pad_spacing"]["pairs"][0]["pads"] == ["9", "10"]
    names = ["A10", "A2", "10", "9", "2", "A1"]
    pads = "".join(pad(name, index * 3, shape="unknown") for index, name in enumerate(names))
    result = pad_spacing_findings(design(), board(tmp_path, pads))[0]
    assert result["pad_spacing"]["unmeasured_pads"] == ["2", "9", "10", "A1", "A2", "A10"]


def test_split_pads_give_one_pair_with_the_tightest_gap(tmp_path):
    pads = pad(1, 0) + pad(2, 1.15) + pad(2, -1.1) + pad("", 0, 1.12)
    finding = pad_spacing_findings(design(), board(tmp_path, pads))[0]
    assert [(pair["pads"], pair["gap_mm"]) for pair in finding["pad_spacing"]["pairs"]] == [
        (["1", "2"], 0.1), (["1", "(unnumbered)"], 0.12), (["2", "(unnumbered)"], round(math.hypot(0.1, 0.12), 6))]
    assert finding["message"].endswith("2 other pad pairs are affected.")


def test_exact_gap_does_not_hide_a_tighter_lower_bound(tmp_path):
    pads = pad(1, 0) + pad(2, 1.2) + pad(2, -1.1, shape="trapezoid")
    finding = pad_spacing_findings(design("black"),
                                   board(tmp_path, pads))[0]
    pairs = [(pair["gap_mm"], pair["exact"], pair["status"]) for pair in finding["pad_spacing"]["pairs"]]
    assert pairs[0] == (0.2, True, "below")
    assert any(not exact and gap < 0.19 and status == "unverified" for gap, exact, status in pairs)
    assert finding["pad_spacing"]["compatible_colors"] == []


def test_unnumbered_pads_are_one_land_only_where_they_touch(tmp_path):
    assert not pad_spacing_findings(design(), board(tmp_path, pad("", 0) + pad("", 1.0)))
    finding = pad_spacing_findings(design(), board(tmp_path, pad("", 0) + pad("", 1.1)))[0]
    assert finding["pad_spacing"]["pairs"][0]["pads"] == ["(unnumbered)", "(unnumbered)"]
    row = pad("", 0) + pad("", 1.1) + pad("", 2.25)
    pairs = pad_spacing_findings(design(), board(tmp_path, row))[0]["pad_spacing"]["pairs"]
    assert [pair["gap_mm"] for pair in pairs] == [0.1, 0.15]


def test_unreadable_only_matters_against_another_land(tmp_path):
    broken = pad("10", 0, shape="unknown")
    assert not pad_spacing_findings(design(), board(tmp_path, broken))
    assert not pad_spacing_findings(design(), board(tmp_path, broken + pad("10", 1)))
    spacing = pad_spacing_findings(design(), board(tmp_path, broken + pad("2", 1) + pad("9", 2, shape="unknown")))[0]
    assert spacing["pad_spacing"]["unmeasured_pads"] == ["9", "10"]
    same_net = pad("3", 0, shape="unknown", extra='(net 1 "GND")') + pad("4", 1, extra='(net 1 "GND")')
    spacing = pad_spacing_findings(design(), board(tmp_path, same_net))[0]
    assert spacing["pad_spacing"]["unmeasured_pads"] == ["3"]  # Whether the two touch is unknown.


def test_marker_is_not_copper_in_custom_pad(tmp_path):
    custom = ('(pad "1" smd custom (at 0 0) (size 1 1) (layers F.Cu F.Mask) '
              '(options (anchor rect)) (primitives (gr_bbox) '
              '(gr_poly (pts (xy 0 0) (xy 0.6 0) (xy 0.6 0.2)) (width 0) (fill yes))))')
    pair = pad_spacing_findings(design(), board(tmp_path, custom + pad(2, 1.2)))[0]["pad_spacing"]["pairs"][0]
    assert pair["exact"] is True
    assert pair["gap_mm"] == 0.1


def test_compatible_colors_consider_smallest_inexact_gap(tmp_path):
    pads = pad(1, 0) + pad(2, 1.2) + pad(3, 5) + pad(4, 6.1, shape="trapezoid")
    result = pad_spacing_findings(design("black"), board(tmp_path, pads))[0]
    assert result["pad_spacing"]["compatible_colors"] == []
    assert "Otherwise" not in result["message"]


def test_message_limits_and_plural(tmp_path):
    pads = pad(1, 0) + pad(2, 1.2)
    finding = pad_spacing_findings(design("black"), board(tmp_path, pads))[0]
    assert finding["message"] == (
        "IC1: pads 1 and 2 on the top side are 0.20 mm apart. PCBWay needs at least 0.22 mm "
        "for a solder mask bridge with Standard PCB, 1 oz copper and black mask. "
        "Green, blue, red or purple mask would fit. Otherwise ask PCBWay to review the part."
    )
    data = design("green")
    data["fabrication"]["pcbway"]["outer_copper_oz"] = 3
    finding = pad_spacing_findings(data, board(tmp_path, pads + pad(3, 2.4)))[0]
    assert "0.25 mm" in finding["message"]
    assert "1 other pad pair is affected." in finding["message"]


def test_through_hole_pairs_both_sides(tmp_path):
    pads = pad(1, 0, layers="*.Cu *.Mask") + pad(2, 1.1, layers="F&B.Cu *.Mask")
    pairs = pad_spacing_findings(design(), board(tmp_path, pads))[0]["pad_spacing"]["pairs"]
    assert {pair["side"] for pair in pairs} == {"top", "bottom"}


def test_full_below_payload(tmp_path):
    finding = pad_spacing_findings(design("black"), board(tmp_path, pad(2, 0) + pad(3, 1.2)))[0]
    assert finding == {
        "severity": "warning", "code": "pcbway_pad_spacing", "ref": "IC1", "evidence": "pad-spacing-ic1",
        "message": ("IC1: pads 2 and 3 on the top side are 0.20 mm apart. PCBWay needs at least 0.22 mm "
                    "for a solder mask bridge with Standard PCB, 1 oz copper and black mask. "
                    "Green, blue, red or purple mask would fit. Otherwise ask PCBWay to review the part."),
        "pad_spacing": {
            "status": "below", "pairs": [{"pads": ["2", "3"], "side": "top", "gap_mm": 0.2,
                                           "exact": True, "status": "below"}],
            "unmeasured_pads": [], "choices": {"process": "standard", "outer_copper_oz": 1,
                                                 "solder_mask_color": "black"},
            "minimum_mm": 0.22, "limits": [{"process": "standard", "outer_copper_oz": 1,
                                              "colors": ["black"], "minimum_mm": 0.22}],
            "compatible_colors": ["green", "blue", "red", "purple"],
            "source": "https://www.pcbway.com/pcb_prototype/PCB_Solder_mask.html", "verified_on": "2026-12-31",
        },
    }


def test_depends_and_unverified_messages(tmp_path):
    path = board(tmp_path, pad(1, 0) + pad(2, 1.2))
    assert pad_spacing_findings(design(None), path)[0]["message"] == (
        "IC1: pads 1 and 2 on the top side are 0.20 mm apart. PCBWay needs 0.19 to 0.22 mm "
        "for a solder mask bridge, depending on what you order. Decide the solder mask color in the manufacturing target."
    )
    assert pad_spacing_findings({"fabrication": {"profile": "pcbway"}}, path)[0]["message"].endswith(
        "Decide the process, outer copper weight and solder mask color in the manufacturing target."
    )
    data = design("blue")
    data["fabrication"]["pcbway"]["process"] = "advanced"
    assert pad_spacing_findings(data, path)[0]["message"] == (
        "IC1: pads 1 and 2 on the top side are 0.20 mm apart. PCBWay publishes no limit for "
        "Advanced PCB, 1 oz copper and blue mask, so this is not verified. Ask PCBWay to review the part."
    )


@pytest.mark.parametrize("weight,color,gap,status", [
    (2, "green", 0.2, None), (3, "green", 0.2, "below"), (3, "yellow", 0.2, "unverified"),
])
def test_copper_weight_and_unlisted_combinations(tmp_path, weight, color, gap, status):
    data = design(color)
    data["fabrication"]["pcbway"]["outer_copper_oz"] = weight
    findings = pad_spacing_findings(data, board(tmp_path, pad(1, 0) + pad(2, 1 + gap)))
    assert (findings[0]["pad_spacing"]["status"] if findings else None) == status


def test_all_choices_undecided(tmp_path):
    data = {"fabrication": {"profile": "pcbway"}}
    spacing = pad_spacing_findings(data, board(tmp_path, pad(1, 0) + pad(2, 1.2)))[0]["pad_spacing"]
    assert spacing["status"] == "depends"
    assert spacing["choices"] == {"process": None, "outer_copper_oz": None, "solder_mask_color": None}


@pytest.mark.parametrize("shape1,shape2,x,y,expected", [
    ("oval", "oval", 0, 0.7, 0.2),
    ("oval", "oval", 2.2, 0, 0.2),
    ("roundrect", "roundrect", 1.0 + 0.05 / math.sqrt(2), 1.0 + 0.05 / math.sqrt(2),
     round(math.sqrt(2) * (0.5 + 0.05 / math.sqrt(2)) - 0.5, 6)),
    ("circle", "rect", 1.2, 0, 0.2),
])
def test_hand_computed_shape_gaps(tmp_path, shape1, shape2, x, y, expected):
    def shaped(number, shape, px, py):
        size = "2 0.5" if shape == "oval" else "1 1"
        extra = "(roundrect_rratio 0.25)" if shape == "roundrect" else ""
        return (f'(pad "{number}" smd {shape} (at {px} {py}) (size {size}) '
                f'(layers F.Cu F.Mask) {extra})')
    data = design("black")
    data["fabrication"]["pcbway"]["outer_copper_oz"] = 3
    result = pad_spacing_findings(data, board(tmp_path, shaped(1, shape1, 0, 0) + shaped(2, shape2, x, y)))
    assert result[0]["pad_spacing"]["pairs"][0]["gap_mm"] == expected


def test_chamfer_exact_and_inexact(tmp_path):
    def chamfer(ratio):
        return (f'(pad "1" smd roundrect (at 0 0) (size 1 1) (layers F.Cu F.Mask) '
                f'(roundrect_rratio {ratio}) (chamfer_ratio 0.2) (chamfer top_left))')
    for ratio, exact in [(0, True), (0.25, False)]:
        pair = pad_spacing_findings(design(), board(tmp_path, chamfer(ratio) + pad(2, 1.1)))[0]["pad_spacing"]["pairs"][0]
        assert pair["exact"] is exact
        assert pair["status"] == ("below" if exact else "unverified")
    assert not pad_spacing_findings(design(), board(tmp_path, chamfer(0.25) + pad(2, 1.3)))


def test_invalid_custom_polygon_does_not_raise(tmp_path):
    custom = ('(pad "1" smd custom (at 0 0) (size 1 1) (layers F.Cu F.Mask) (options (anchor rect)) '
              '(primitives (gr_poly (pts (xy -1 -1) (xy 1 1) (xy -1 1) (xy 1 -1)) (width 0))))')
    spacing = pad_spacing_findings(design(), board(tmp_path, custom + pad(2, 1.1)))[0]["pad_spacing"]
    assert spacing["unmeasured_pads"] == ["1"]


@pytest.mark.parametrize("primitive", [
    '(gr_circle (center 0 0) (end 0.5 0) (width 0) (fill yes))',
    '(gr_line (start -0.4 0) (end 0.4 0) (width 0.2))',
])
def test_custom_curved_or_stroked_is_conservative(tmp_path, primitive):
    custom = ('(pad "1" smd custom (at 0 0) (size 1 1) (layers F.Cu F.Mask) '
              f'(options (anchor rect)) (primitives {primitive}))')
    result = pad_spacing_findings(design(), board(tmp_path, custom + pad(2, 1.1)))[0]
    pair = result["pad_spacing"]["pairs"][0]
    assert pair["status"] == "unverified"
    assert 0.095 <= pair["gap_mm"] <= 0.1
    assert "at least 0.098 mm apart" in result["message"]
    assert "an outline around one of these pads, so the gap is not verified" in result["message"]


@pytest.mark.parametrize("rotation", [0, 30, 45, 90, 197.3])
def test_rotated_pads_inside_rotated_footprint(tmp_path, rotation):
    first = f'(pad "1" smd rect (at 0 0 {rotation + 90}) (size 2 1) (layers F.Cu F.Mask))'
    second = f'(pad "2" smd rect (at 1.2 0 {rotation + 90}) (size 2 1) (layers F.Cu F.Mask))'
    finding = pad_spacing_findings(design("black"), board(tmp_path, first + second, rotation))[0]
    assert finding["pad_spacing"]["pairs"][0]["gap_mm"] == 0.2


def test_angled_oval_core_distance(tmp_path):
    first = '(pad "1" smd oval (at 0 0 0) (size 2 0.5) (layers F.Cu F.Mask))'
    second = '(pad "2" smd oval (at 1.45 0.2 90) (size 2 0.5) (layers F.Cu F.Mask))'
    finding = pad_spacing_findings(design("black"), board(tmp_path, first + second))[0]
    assert finding["pad_spacing"]["pairs"][0]["gap_mm"] == 0.2


def test_non_u_and_duplicate_references(tmp_path):
    path = tmp_path / "refs.kicad_pcb"
    footprints = []
    for ref in ("Q1", "J3", "X1", "Q1"):
        footprints.append(f'(footprint "part" (at 0 0) (property "Reference" "{ref}") '
                          + pad(1, 0) + pad(2, 1.1) + ')')
    path.write_text("(kicad_pcb " + "".join(footprints) + ")")
    findings = pad_spacing_findings(design(), path)
    assert [finding["ref"] for finding in findings] == ["Q1", "J3", "X1"]
    assert len({finding["evidence"] for finding in findings}) == 3


def test_reference_from_older_footprint_format(tmp_path):
    path = tmp_path / "board.kicad_pcb"
    path.write_text('(kicad_pcb (footprint "test" (at 1 2) (fp_text user "${REFERENCE}") '
                    f'(fp_text reference "U1") {pad(1, 0)} {pad(2, 1.1)}))')
    assert pad_spacing_findings(design(), path)[0]["evidence"] == "pad-spacing-u1"


def test_pad_numbers_that_only_look_like_digits(tmp_path):
    path = tmp_path / "board.kicad_pcb"
    path.write_text(f'(kicad_pcb (footprint "test" (at 1 2) (property "Reference" "U1") {pad("²", 0)} {pad(2, 1.1)}))',
                    encoding="utf-8")
    assert len(pad_spacing_findings(design(), path)) == 1


@pytest.mark.parametrize("content", ["(", ")", "(kicad_pcb))", '"'])
def test_malformed_board_is_skipped(tmp_path, content):
    path = tmp_path / "invalid.kicad_pcb"
    path.write_text(content)
    assert pad_spacing_findings(design(), path) == []
