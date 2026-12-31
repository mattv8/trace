import json

import pytest
import sexpdata

from tracecad.artwork import ArtworkEdit, apply_artwork, inspect_artwork
from tracecad.kicad_libraries import prepare_libraries
from tracecad.pcb import generate_pcb
from tracecad.schematic import generate_schematic


def test_inspect_exposes_local_marks_and_source(tmp_path, monkeypatch):
    library = tmp_path / "Demo.pretty"
    library.mkdir()
    (library / "Part.kicad_mod").write_text(
        '(footprint "Part" (layer "F.Cu") '
        '(fp_text user "1" (at 1 2) (layer "F.SilkS")) '
        '(fp_line (start 0 1) (end 2 1) (stroke (width 0.1) (type default)) (layer "F.SilkS")) '
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Mask")))'
    )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path))
    design = {"components": [{"ref": "D1", "footprint": "Demo:Part", "pins": {"1": "N"},
                               "x": 10, "y": 10, "rotation": 270}]}
    result = inspect_artwork(design, "D1")
    assert len(result["source"]) == 64
    assert [mark["kind"] for mark in result["marks"]] == ["fp_text", "fp_line"]
    assert result["marks"][0]["at"] == [1, 2]
    assert result["marks"][0]["text"] == "1"
    assert result["marks"][1]["start"] == [0, 1]
    assert len({mark["mark"] for mark in result["marks"]}) == 2
    from tracecad.pcb import _footprint

    source = _footprint(design["components"][0])
    mark = result["marks"][0]
    edit = {"ref": "D1", "source": result["source"], "mark": mark["mark"], "at": [3, 4]}
    changed = apply_artwork(source, [edit])
    assert list(next(m for m in changed if isinstance(m, list) and str(m[0]) == "fp_text")[3][1:]) == [3.0, 4.0]
    with pytest.raises(ValueError, match="stale"):
        apply_artwork(source, [{**edit, "source": "stale"}])
    with pytest.raises(ValueError, match="Duplicate"):
        apply_artwork(source, [edit, edit])
    with pytest.raises(ValueError, match="Unsupported"):
        apply_artwork(source, [{**edit, "at": None, "start": [1, 1]}])
    duplicate = source + [source[3]]
    ambiguous_edit = {**edit, "source": inspect_duplicate_source(duplicate)}
    with pytest.raises(ValueError, match="ambiguous"):
        apply_artwork(duplicate, [ambiguous_edit])


def inspect_duplicate_source(node):
    import hashlib

    return hashlib.sha256(sexpdata.dumps(node).encode()).hexdigest()


def test_edit_rejects_unknown_fields():
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        ArtworkEdit.model_validate({"ref": "D1", "source": "x", "mark": "y", "at": [1, 2], "hide": True})


def test_edited_rotated_footprint_and_package_documentation_are_consistent(tmp_path, monkeypatch):
    library = tmp_path / "Demo.pretty"
    library.mkdir()
    (library / "Part.kicad_mod").write_text(
        '(footprint "Part" (layer "F.Cu") (property "Datasheet" "https://example.test/package.pdf") '
        '(fp_text user "1" (at 1 2) (layer "F.SilkS") (effects (font (size 1 1) (thickness 0.15)))) '
        '(fp_line (start 0 1) (end 2 1) (stroke (width 0.1) (type default)) (layer "F.SilkS")) '
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Mask")))'
    )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path))
    component = {"ref": "D1", "value": "LED", "footprint": "Demo:Part", "pins": {"1": "N"},
                 "x": 10, "y": 10, "rotation": 270,
                 "non_programmable": {"source": "https://example.test/device.pdf"}}
    design = {"width": 30, "height": 30, "components": [component]}
    inspected = inspect_artwork(design, "D1")
    assert inspected["device_documentation"] == "https://example.test/device.pdf"
    assert inspected["package_documentation"] == "https://example.test/package.pdf"
    design["artwork"] = [{"ref": "D1", "source": inspected["source"],
                          "mark": inspected["marks"][0]["mark"], "at": [3, 4]}]
    work = tmp_path / "work"
    work.mkdir()
    generate_schematic(design, work / "board.kicad_sch")
    generate_pcb(design, work / "board.kicad_pcb")
    (work / "design.json").write_text(json.dumps(design))
    prepare_libraries(work)
    board = sexpdata.loads((work / "board.kicad_pcb").read_text())
    footprint = next(p for p in board if isinstance(p, list) and str(p[0]) == "footprint")
    assert footprint[1].startswith("TraceArtwork:")
    derived = work / "TraceArtwork.pretty" / (footprint[1].split(":")[1] + ".kicad_mod")
    node = sexpdata.loads(derived.read_text())
    text = next(p for p in node if isinstance(p, list) and str(p[0]) == "fp_text")
    assert text[3][1:] == [3.0, 4.0]
    placed_text = next(p for p in footprint if isinstance(p, list) and str(p[0]) == "fp_text")
    assert placed_text[3][1:] == [3.0, 4.0]
    assert next(p for p in footprint if isinstance(p, list) and str(p[0]) == "at")[1:] == [10, 10, -270.0]
    schematic = (work / "board.kicad_sch").read_text()
    assert schematic.count('(property "Datasheet" "https://example.test/package.pdf"') == 2
    assert schematic.count(footprint[1]) == 2
    assert any(str(p[0]) == "property" and p[1:3] == ["Datasheet", "https://example.test/package.pdf"]
               for p in footprint if isinstance(p, list) and p)
