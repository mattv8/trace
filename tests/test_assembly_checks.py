import pytest
import sexpdata
from pypdf import PdfWriter

from tracecad.assembly_checks import _paste_geometry, assembly_findings


def test_narrow_mask_web_and_thermal_hole(tmp_path):
    board = tmp_path / "board.kicad_pcb"
    board.write_text('''(kicad_pcb
      (footprint "part" (at 0 0) (property "Reference" "U1")
        (pad "1" smd rect (at 0 0) (size 1 1)
          (layers "F.Cu" "F.Paste" "F.Mask") (solder_mask_margin 0.05) (net 1 "A"))
        (pad "2" smd rect (at 1.15 0) (size 1 1)
          (layers "F.Cu" "F.Mask") (solder_mask_margin 0.05) (net 2 "B"))
        (pad "1" thru_hole circle (at 0 0) (size 0.4 0.4) (drill 0.33)
          (layers "*.Cu" "*.Mask") (net 1 "A")))
      (via (at 8 8) (size 0.6) (drill 0.3)))''')
    findings = assembly_findings({}, board)
    assert {item["code"] for item in findings} == {"mask_web_narrow", "thermal_holes_under_paste"}
    assert "1 plated footprint hole(s)" in next(item["message"] for item in findings
                                                if item["code"] == "thermal_holes_under_paste")


def test_tented_routing_vias_and_no_paste_do_not_warn(tmp_path):
    board = tmp_path / "board.kicad_pcb"
    board.write_text('''(kicad_pcb
      (footprint "part" (at 0 0) (property "Reference" "U1")
        (pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu" "F.Mask"))
        (pad "1" thru_hole circle (at 0 0) (size 0.4 0.4) (drill 0.33) (layers "*.Cu" "*.Mask")))
      (via (at 0 0) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu")))''')
    assert assembly_findings({}, board) == []


def test_export_missing_position_for_offset_part(tmp_path):
    board = tmp_path / "board.kicad_pcb"
    board.write_text('(kicad_pcb (footprint "Project:p" (at 0 0) (property "Reference" "U1")))')
    (tmp_path / "position.csv").write_text("ref,x,y\nU2,0,0\n")
    design = {"project_footprints": {"p": {"outline": {"x": 1, "y": 0, "width": 1, "height": 2}}},
              "components": [{"ref": "U1", "footprint": "Project:p"}]}
    findings = assembly_findings(design, board, tmp_path)
    assert [item["code"] for item in findings] == ["assembly_export_mismatch"]


def test_incomplete_pad_is_skipped(tmp_path):
    board = tmp_path / "board.kicad_pcb"
    board.write_text('(kicad_pcb (footprint "p" (property "Reference" "U1") (pad "MP")))')
    assert assembly_findings({}, board) == []


@pytest.mark.parametrize(("assembly", "csv", "expected"), [
    ("board-only", "Ref,Val\nU2,U1\n", False),
    ("normal", "Ref,Val\nU2,U1\n", True),
    ("normal", "Designator,Val\nU1,other\n", False),
])
def test_position_reference_column_and_board_only(tmp_path, assembly, csv, expected):
    board = tmp_path / "board.kicad_pcb"
    board.write_text('(kicad_pcb (footprint "Project:p" (property "Reference" "U1" (layer "F.Fab"))))')
    (tmp_path / "position.csv").write_text(csv)
    design = {"project_footprints": {"p": {"outline": {"x": -0.5, "y": -0.5, "width": 1, "height": 1}}},
              "components": [{"ref": "U1", "footprint": "Project:p", "rotation": 90, "assembly": assembly}]}
    findings = assembly_findings(design, board, tmp_path)
    if expected:
        assert len(findings) == 1
        assert findings[0]["code"] == "assembly_export_mismatch"
        assert "U1" in findings[0]["message"]
        assert "position" in findings[0]["message"]
    else:
        assert findings == []


def test_corrupt_position_export_is_reported(tmp_path):
    board = tmp_path / "board.kicad_pcb"
    board.write_text("(kicad_pcb)")
    (tmp_path / "position.csv").write_bytes(b"Ref\n\xff")
    assert [item["code"] for item in assembly_findings({}, board, tmp_path)] == ["assembly_export_mismatch"]


def test_corrupt_exported_board_is_reported(tmp_path):
    board = tmp_path / "source.kicad_pcb"
    board.write_text("(kicad_pcb)")
    (tmp_path / "board.kicad_pcb").write_text("(kicad_pcb")
    assert [item["code"] for item in assembly_findings({}, board, tmp_path)] == ["assembly_export_mismatch"]


def test_narrow_mask_webs_are_summarized_per_footprint(tmp_path):
    board = tmp_path / "board.kicad_pcb"
    board.write_text('''(kicad_pcb (footprint "p" (at 0 0) (property "Reference" "U1")
      (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Mask"))
      (pad "2" smd rect (at 1.02 0) (size 1 1) (layers "F.Mask"))
      (pad "3" smd rect (at 2.07 0) (size 1 1) (layers "F.Mask"))))''')
    findings = assembly_findings({}, board)
    assert len(findings) == 1
    assert findings[0]["evidence"] == "assembly-mask-u1"
    assert "2 narrow" in findings[0]["message"] and "0.0200 mm" in findings[0]["message"]


def test_six_footprint_holes_under_paste_count_once(tmp_path):
    board = tmp_path / "board.kicad_pcb"
    holes = "".join(f'(pad "1" thru_hole circle (at {x / 5} 0) (size 0.4 0.4) '
                    '(drill 0.33) (layers "*.Cu" "*.Mask"))' for x in range(6))
    board.write_text('(kicad_pcb (footprint "part" (at 0 0) (property "Reference" "U1") '
                     '(pad "1" smd rect (at 0.5 0) (size 2 2) (layers "F.Cu" "F.Paste" "F.Mask"))'
                     f'{holes}))')
    findings = assembly_findings({}, board)
    assert len(findings) == 1
    assert findings[0]["code"] == "thermal_holes_under_paste"
    assert "6 plated footprint hole(s)" in findings[0]["message"]


def test_paste_ratio_shrinks_each_axis_and_uses_inherited_defaults(tmp_path):
    board = tmp_path / "board.kicad_pcb"
    board.write_text('''(kicad_pcb (setup (solder_paste_margin_ratio -0.1))
      (footprint "part" (at 0 0) (property "Reference" "U1")
        (pad "1" smd rect (at 0 0) (size 4 1) (layers "F.Cu" "F.Paste"))
        (pad "2" thru_hole circle (at 1.8 0) (size 0.1 0.1) (drill 0.1) (layers "*.Cu" "*.Mask"))))''')
    assert assembly_findings({}, board) == []
    board.write_text(board.read_text().replace('(at 1.8 0)', '(at 1.5 0)'))
    assert [item["code"] for item in assembly_findings({}, board)] == ["thermal_holes_under_paste"]


def test_footprint_mask_margin_overrides_board_default(tmp_path):
    board = tmp_path / "board.kicad_pcb"
    board.write_text('''(kicad_pcb (setup (solder_mask_margin 0.05))
      (footprint "part" (at 0 0) (property "Reference" "U1") (solder_mask_margin 0)
        (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Mask") (net 1 "A"))
        (pad "2" smd rect (at 1.15 0) (size 1 1) (layers "F.Mask") (net 2 "B"))))''')
    assert assembly_findings({}, board) == []
    board.write_text(board.read_text().replace('(solder_mask_margin 0)', '(solder_mask_margin 0.05)'))
    assert [item["code"] for item in assembly_findings({}, board)] == ["mask_web_narrow"]


@pytest.mark.parametrize(("filename", "content"), [
    ("assembly.pdf", b"invalid"),
    ("board-F_Mask.gts", b""),
    ("board-B_Mask.gbs", b"%ADD10C,0.1*%\nM01*"),
    ("board-F_Paste.gtp", b"M02*"),
    ("board-PTH.drl", b"M48\n"),
])
def test_invalid_existing_export_is_reported(tmp_path, filename, content):
    board = tmp_path / "board.kicad_pcb"
    board.write_text('''(kicad_pcb (footprint "p" (at 0 0) (property "Reference" "U1")
      (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask"))))''')
    (tmp_path / filename).write_bytes(content)
    findings = assembly_findings({}, board, tmp_path)
    assert [(item["code"], item["message"]) for item in findings] == [
        ("assembly_export_mismatch", f"Assembly export {filename} is unreadable, empty or incomplete.")
    ]


def test_clean_web_and_valid_exports(tmp_path):
    board = tmp_path / "board.kicad_pcb"
    board.write_text('''(kicad_pcb (footprint "Project:p" (at 0 0 90)
      (property "Reference" "U1" (layer "F.Fab"))
      (fp_rect (start -3 -3) (end 3 3) (layer "F.CrtYd"))
      (fp_circle (center 0.1 0.1) (end 0.15 0.1) (layer "F.Fab"))
      (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Mask" "F.Paste") (net 1 "A"))
      (pad "2" smd rect (at 2 0) (size 1 1) (layers "F.Cu" "F.Mask") (net 2 "B"))))''')
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(tmp_path / "assembly.pdf")
    (tmp_path / "position.csv").write_text("Ref,PosX,PosY\nU1,0,0\n")
    for name in ("board-F_Mask.gts", "board-B_Mask.gbs", "board-F_Paste.gtp"):
        (tmp_path / name).write_text("%ADD10C,0.1*%\nM02*\n")
    (tmp_path / "board.drl").write_text("M48\nM30\n")
    design = {"project_footprints": {"p": {"outline": {"x": 1, "y": 0, "width": 1, "height": 2},
                                             "pads": [{"number": "1"}]}},
              "components": [{"ref": "U1", "footprint": "Project:p", "rotation": 90}]}
    assert assembly_findings(design, board, tmp_path) == []


def test_export_fab_mark_must_be_near_pin_one(tmp_path):
    board = tmp_path / "board.kicad_pcb"
    board.write_text('''(kicad_pcb (footprint "Project:p" (at 0 0) (property "Reference" "U1" (layer "F.Fab"))
      (fp_rect (start -3 -3) (end 3 3) (layer "F.CrtYd"))
      (fp_line (start 2 2) (end 2.2 2) (layer "F.Fab"))
      (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu"))))''')
    design = {"project_footprints": {"p": {"outline": {"x": 1, "y": 0, "width": 1, "height": 2},
                                             "pads": [{"number": "1"}]}},
              "components": [{"ref": "U1", "footprint": "Project:p"}]}
    assert [item["code"] for item in assembly_findings(design, board, tmp_path)] == ["assembly_export_mismatch"]


def test_paste_aperture_per_axis_rotation_and_precedence():
    footprint = sexpdata.loads('''(footprint "p" (at 10 20 90)
      (solder_paste_margin 0.1) (solder_paste_margin_ratio -0.1)
      (pad "1" smd roundrect (at 1 0 90) (size 4 2) (roundrect_rratio 0.25)
        (layers "F.Paste") (solder_paste_margin 0.2)))''')
    pad = next(item for item in footprint if isinstance(item, list) and str(item[0]) == "pad")
    setup = sexpdata.loads('(setup (solder_paste_margin 0.3) (solder_paste_margin_ratio -0.2))')
    shape = _paste_geometry(footprint, pad, setup)
    assert shape.bounds == pytest.approx((9, 17.2, 11, 20.8), abs=1e-6)


def test_empty_pdf_is_an_export_mismatch(tmp_path):
    board = tmp_path / "board.kicad_pcb"
    board.write_text("(kicad_pcb)")
    PdfWriter().write(tmp_path / "assembly.pdf")
    assert [item["code"] for item in assembly_findings({}, board, tmp_path)] == ["assembly_export_mismatch"]


def test_valid_nearby_pin_one_mark_passes(tmp_path):
    board = tmp_path / "board.kicad_pcb"
    board.write_text('''(kicad_pcb (footprint "Project:p" (at 0 0) (property "Reference" "U1" (layer "F.Fab"))
      (fp_rect (start -3 -3) (end 3 3) (layer "F.CrtYd"))
      (fp_circle (center 0.1 0.1) (end 0.15 0.1) (layer "F.Fab"))
      (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu"))))''')
    design = {"project_footprints": {"p": {"outline": {"x": 1, "y": 0, "width": 1, "height": 2},
                                             "pads": [{"number": "1"}]}},
              "components": [{"ref": "U1", "footprint": "Project:p"}]}
    assert assembly_findings(design, board, tmp_path) == []


@pytest.mark.parametrize("missing", ["ref", "mark", "position", "none"])
def test_centered_unrotated_project_part_export_is_checked(tmp_path, missing):
    from tracecad.project_footprints import footprint_node

    definition = {
        "source": "Package drawing",
        "courtyard": {"x": -2, "y": -2, "width": 4, "height": 4},
        "outline": {"x": -1, "y": -1, "width": 2, "height": 2},
        "pads": [{"number": "1", "x": -0.5, "y": 0, "width": 0.6, "height": 0.6, "shape": "rect"}],
    }
    node = footprint_node("p", definition)
    if missing == "ref":
        node = [item for item in node if not (isinstance(item, list) and str(item[0]) == "property" and item[1] == "Reference")]
    elif missing == "mark":
        node = [item for item in node if not (isinstance(item, list) and str(item[0]) == "fp_circle")]
    else:
        for item in node:
            if isinstance(item, list) and str(item[0]) == "property" and item[1] == "Reference":
                item[2] = "U1"
    board = tmp_path / "board.kicad_pcb"
    board.write_text(f"(kicad_pcb {sexpdata.dumps(node)})")
    (tmp_path / "position.csv").write_text("Ref,PosX,PosY\n" + ("" if missing == "position" else "U1,0,0\n"))
    design = {"project_footprints": {"p": definition},
              "components": [{"ref": "U1", "footprint": "Project:p", "rotation": 0}]}
    findings = assembly_findings(design, board, tmp_path)
    if missing == "none":
        assert findings == []
    else:
        assert [item["code"] for item in findings] == ["assembly_export_mismatch"]


@pytest.mark.parametrize(("name", "positions", "expected"), [
    ("Project:p", "U1,0,0\n", []),
    ("TraceArtwork:fp0123", "U1,0,0\n", []),
    ("Project:p", "", ["assembly_export_mismatch"]),
])
def test_board_stored_before_fab_artwork_still_needs_its_position(tmp_path, name, positions, expected):
    from tracecad.project_footprints import footprint_node

    definition = {
        "source": "Package drawing",
        "courtyard": {"x": -2, "y": -2, "width": 4, "height": 4},
        "outline": {"x": -1, "y": -1, "width": 2, "height": 2},
        "pads": [{"number": "1", "x": -0.5, "y": 0, "width": 0.6, "height": 0.6, "shape": "rect"}],
    }
    node = footprint_node("p", definition, fab_artwork=False)
    node[1] = name
    next(item for item in node if str(item[0]) == "property")[2] = "U1"
    board = tmp_path / "board.kicad_pcb"
    board.write_text(f"(kicad_pcb {sexpdata.dumps(node)})")
    (tmp_path / "position.csv").write_text("Ref,PosX,PosY\n" + positions)
    design = {"project_footprints": {"p": definition}, "components": [{"ref": "U1", "footprint": "Project:p"}]}
    assert [item["code"] for item in assembly_findings(design, board, tmp_path)] == expected
