import json
from pathlib import Path

import pytest
import sexpdata

from tracecad.kicad_libraries import (
    EDGE_ESP,
    EDGE_USB,
    _referenced_footprints,
    edge_footprint,
    prepare_libraries,
)

ROOT = Path(__file__).resolve().parents[1]


def test_deeply_nested_schematic_footprint():
    node = [sexpdata.Symbol("symbol"), [sexpdata.Symbol("property"), "Footprint", "Parts:Deep"]]
    for _ in range(2000):
        node = [sexpdata.Symbol("nested"), node]
    assert _referenced_footprints({}, [], node) == {"Parts": {"Deep"}}


def test_libraries_are_derived_from_trusted_roots_and_embedded_symbols(tmp_path, monkeypatch):
    stock = tmp_path / "stock"
    stock.mkdir()
    (stock / "Resistor_SMD.pretty").mkdir()
    (stock / "Resistor_SMD.pretty" / "R_0603.kicad_mod").write_text("footprint")
    (stock / "Unused_Lib.pretty").mkdir()
    (stock / "Unused_Lib.pretty" / "U_01.kicad_mod").write_text("unused")
    (stock / 'bad"name.pretty').mkdir()
    (stock / 'bad"name.pretty' / "Bad.kicad_mod").write_text("bad")
    (stock / "Project.pretty").mkdir()
    (stock / "Project.pretty" / "StockPart.kicad_mod").write_text("project")
    outside = tmp_path / "outside.pretty"
    outside.mkdir()
    (outside / "Escaped.kicad_mod").write_text("escaped")
    (stock / "Escape.pretty").symlink_to(outside, target_is_directory=True)
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(stock))
    work = tmp_path / "work"
    work.mkdir()
    (work / "design.json").write_text(json.dumps({"components": [
        {"ref": "R1", "footprint": "Resistor_SMD:R_0603"},
        {"ref": "R2", "footprint": "Escape:Escaped"},
        {"ref": "R3", "footprint": 'bad"name:Bad'},
        {"ref": "R4", "footprint": "Project:StockPart"},
    ]}))
    (work / "board.kicad_sch").write_text(
        '(kicad_sch (version 20231120) (lib_symbols '
        '(symbol "Trace:R1" (property "Value" "10k"))))'
    )

    prepare_libraries(work)

    table = (work / "fp-lib-table").read_text()
    assert "Resistor_SMD" in table
    assert 'bad"name' not in table
    assert "Escape" not in table
    assert "Unused_Lib" not in table
    assert "Project" not in table
    for name in ('bad"name', "Escape", "Unused_Lib", "Project"):
        assert not (work / "StockFootprints" / f"{name}.pretty").exists()
    assert "${KIPRJMOD}/StockFootprints/Resistor_SMD.pretty" in table
    assert (work / "StockFootprints" / "Resistor_SMD.pretty" / "R_0603.kicad_mod").is_file()
    assert "${KIPRJMOD}/Espressif.pretty" in table
    assert (work / "Espressif.pretty" / "ESP32-MINI-1.kicad_mod").is_file()
    assert "${KIPRJMOD}/TraceEdge.pretty" in table
    assert (work / "TraceEdge.pretty" / "ESP32-MINI-1-Edge.kicad_mod").is_file()
    symbols = sexpdata.loads((work / "Trace.kicad_sym").read_text())
    symbol = next(item for item in symbols if isinstance(item, list) and str(item[0]) == "symbol")
    assert symbol[1] == "R1"
    assert "${KIPRJMOD}/Trace.kicad_sym" in (work / "sym-lib-table").read_text()


def test_stock_footprint_names_with_parentheses_and_missing_parts(tmp_path, monkeypatch):
    stock = tmp_path / "stock"
    library = stock / "Connector_Hirose_DF40.pretty"
    library.mkdir(parents=True)
    name = "Hirose_DF40C(2.0)-40DS"
    (library / f"{name}.kicad_mod").write_text("footprint")
    (stock / "Missing.pretty").mkdir()
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(stock))
    work = tmp_path / "work"
    work.mkdir()
    (work / "design.json").write_text(json.dumps({"components": [
        {"ref": "J1", "footprint": f"Connector_Hirose_DF40:{name}"},
        {"ref": "J2", "footprint": "Missing:Part"},
    ]}))
    (work / "board.kicad_sch").write_text("(kicad_sch (lib_symbols))")

    prepare_libraries(work)

    assert (work / "StockFootprints" / library.name / f"{name}.kicad_mod").is_file()
    missing = work / "StockFootprints" / "Missing.pretty"
    assert missing.is_dir() and not list(missing.iterdir())
    table = (work / "fp-lib-table").read_text()
    assert "${KIPRJMOD}/StockFootprints/Connector_Hirose_DF40.pretty" in table
    assert "${KIPRJMOD}/StockFootprints/Missing.pretty" in table


def test_untrusted_footprint_references_and_symlinks_are_not_copied(tmp_path, monkeypatch):
    stock = tmp_path / "stock"
    library = stock / "Resistor_SMD.pretty"
    library.mkdir(parents=True)
    outside = tmp_path / "outside.kicad_mod"
    outside.write_text("outside")
    (library / "linked.kicad_mod").symlink_to(outside)
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(stock))
    work = tmp_path / "work"
    work.mkdir()
    identifiers = ["../../outside:foo", "Resistor_SMD:../escape", "Resistor_SMD:linked"]
    (work / "design.json").write_text(json.dumps({"components": [
        {"ref": f"R{index}", "footprint": identifier} for index, identifier in enumerate(identifiers)
    ]}))
    (work / "board.kicad_pcb").write_text(
        "(kicad_pcb " + " ".join(f'(footprint "{i}")' for i in identifiers) + ")"
    )
    (work / "board.kicad_sch").write_text(
        '(kicad_sch (lib_symbols (symbol "Test" '
        + " ".join(f'(property "Footprint" "{i}")' for i in identifiers) + ")))"
    )

    prepare_libraries(work)

    staged = work / "StockFootprints" / "Resistor_SMD.pretty"
    assert staged.is_dir() and not list(staged.iterdir())
    assert "../../outside" not in (work / "fp-lib-table").read_text()
    assert outside.read_text() == "outside"


def test_board_and_schematic_only_footprints_are_staged(tmp_path, monkeypatch):
    stock = tmp_path / "stock"
    library = stock / "Parts.pretty"
    library.mkdir(parents=True)
    for name in ("Board", "Embedded", "Placed"):
        (library / f"{name}.kicad_mod").write_text(name)
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(stock))
    work = tmp_path / "work"
    work.mkdir()
    (work / "board.kicad_pcb").write_text('(kicad_pcb (footprint "Parts:Board"))')
    (work / "board.kicad_sch").write_text(
        '(kicad_sch (lib_symbols (symbol "Trace:Embedded" (property "Footprint" "Parts:Embedded"))) '
        '(symbol (property "Footprint" "Parts:Placed")))'
    )

    prepare_libraries(work)

    staged = work / "StockFootprints" / "Parts.pretty"
    assert {path.name for path in staged.iterdir()} == {
        "Board.kicad_mod", "Embedded.kicad_mod", "Placed.kicad_mod",
    }


def test_edited_stock_footprint_is_not_taken_for_a_stored_project_footprint(tmp_path, monkeypatch):
    from tracecad.artwork import inspect_artwork
    from tracecad.engine import generate

    library = tmp_path / "library" / "Demo.pretty"
    library.mkdir(parents=True)
    (library / "Part.kicad_mod").write_text(
        '(footprint "Part" (layer "F.Cu") (property "Reference" "REF**" (at 0 0) (layer "F.Fab") (hide yes)) '
        '(fp_text user "1" (at 1 2) (layer "F.SilkS")) '
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Mask")))'
    )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(library.parent))
    box = {"x": -1, "y": -1, "width": 2, "height": 2}
    pad = {"number": "1", "x": 0, "y": 0, "width": 1, "height": 1, "shape": "rect"}
    design = {"name": "board", "width": 20, "height": 20, "layers": 2,
              "project_footprints": {"part": {"source": "Drawing", "courtyard": box, "outline": box, "pads": [pad]}},
              "components": [{"ref": "D1", "value": "LED", "footprint": "Demo:Part", "x": 5, "y": 5, "pins": {"1": "N"}}]}
    inspected = inspect_artwork(design, "D1")
    design["artwork"] = [{"ref": "D1", "source": inspected["source"],
                          "mark": inspected["marks"][0]["mark"], "at": [3, 4]}]
    work = tmp_path / "work"
    work.mkdir()
    generate(design, work)
    prepare_libraries(work)
    derived, = (work / "TraceArtwork.pretty").iterdir()
    assert "(at 3.0 4.0)" in derived.read_text()


@pytest.mark.parametrize("board", [b"", b"(", b"(kicad_pcb))", b'(kicad_pcb "open', b"\xff", b"text", b"(kicad_pcb (footprint))"])
def test_corrupt_stored_board_does_not_stop_the_libraries(tmp_path, monkeypatch, board):
    monkeypatch.delenv("KICAD10_FOOTPRINT_DIR", raising=False)
    box = {"x": -1, "y": -1, "width": 2, "height": 2}
    pad = {"number": "1", "x": 0, "y": 0, "width": 1, "height": 1, "shape": "rect"}
    definition = {"source": "Drawing", "courtyard": box, "outline": box, "pads": [pad]}
    (tmp_path / "design.json").write_text(json.dumps({"project_footprints": {"part": definition}, "components": []}))
    (tmp_path / "board.kicad_pcb").write_bytes(board)
    (tmp_path / "board.kicad_sch").write_text("(kicad_sch (lib_symbols))")
    prepare_libraries(tmp_path)
    assert "fp_circle" in (tmp_path / "Project.pretty" / "part.kicad_mod").read_text()


@pytest.mark.parametrize("identifier", ["esp32-c6-mini-1", "custom-c6"])
def test_unused_invalid_c6_does_not_break_project_library(tmp_path, monkeypatch, identifier):
    monkeypatch.delenv("KICAD10_FOOTPRINT_DIR", raising=False)
    box = {"x": -1, "y": -1, "width": 2, "height": 2}
    pad = {"number": "1", "x": 0, "y": 0, "width": 1, "height": 1, "shape": "rect"}
    definition = {"source": "Drawing", "courtyard": box, "outline": box, "pads": [pad]}
    broken = {**definition, **({"antenna_keepout": "esp32-c6-mini-1"} if identifier == "custom-c6" else {})}
    (tmp_path / "design.json").write_text(json.dumps(
        {"project_footprints": {"part": definition, identifier: broken}, "components": []}))
    (tmp_path / "board.kicad_sch").write_text("(kicad_sch (lib_symbols))")
    prepare_libraries(tmp_path)
    assert (tmp_path / "Project.pretty" / "part.kicad_mod").is_file()
    assert not (tmp_path / "Project.pretty" / f"{identifier}.kicad_mod").exists()


def test_referenced_invalid_c6_is_not_silently_omitted(tmp_path, monkeypatch):
    monkeypatch.delenv("KICAD10_FOOTPRINT_DIR", raising=False)
    box = {"x": -1, "y": -1, "width": 2, "height": 2}
    pad = {"number": "1", "x": 0, "y": 0, "width": 1, "height": 1, "shape": "rect"}
    definition = {"source": "Drawing", "courtyard": box, "outline": box, "pads": [pad]}
    (tmp_path / "design.json").write_text(json.dumps({"project_footprints": {"esp32-c6-mini-1": definition},
        "components": [{"ref": "U1", "footprint": "Project:esp32-c6-mini-1"}]}))
    (tmp_path / "board.kicad_sch").write_text("(kicad_sch (lib_symbols))")
    with pytest.raises(ValueError, match="C6 antenna"):
        prepare_libraries(tmp_path)


def test_untrusted_schematic_symbol_names_are_not_used_as_paths(tmp_path, monkeypatch):
    monkeypatch.delenv("KICAD10_FOOTPRINT_DIR", raising=False)
    (tmp_path / "board.kicad_sch").write_text(
        '(kicad_sch (lib_symbols (symbol "../../outside:foo")))'
    )
    prepare_libraries(tmp_path)
    assert "../../outside" not in (tmp_path / "Trace.kicad_sym").read_text()
    assert "../../outside" not in (tmp_path / "fp-lib-table").read_text()


def test_esp_edge_variant_preserves_non_silkscreen_geometry():
    source = ROOT / "tracecad/footprints/Espressif.pretty/ESP32-MINI-1.kicad_mod"
    original = sexpdata.loads(source.read_text())
    variant = edge_footprint(EDGE_ESP)

    def non_silk(node):
        return [item for item in node[2:] if not (
            isinstance(item, list) and any(
                isinstance(child, list) and child[:2] == [sexpdata.Symbol("layer"), "F.SilkS"]
                for child in item
            )
        )]

    assert non_silk(variant) == non_silk(original)
    assert sum(1 for item in variant if isinstance(item, list) and item and str(item[0]) == "zone") == 1
    silk_lines = [item for item in variant if isinstance(item, list) and item
                  and str(item[0]) == "fp_line"
                  and [sexpdata.Symbol("layer"), "F.SilkS"] in item]
    assert silk_lines
    assert all(point[2] >= -6.7 for item in silk_lines for point in item
               if isinstance(point, list) and point and str(point[0]) in {"start", "end"})


def test_usb_variant_rejects_unknown_upstream(tmp_path, monkeypatch):
    source = tmp_path / "Connector_USB.pretty" / "USB_C_Receptacle_HRO_TYPE-C-31-M-12.kicad_mod"
    source.parent.mkdir()
    source.write_text("(footprint \"changed\")")
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path))
    with pytest.raises(ValueError, match="Unrecognized upstream"):
        edge_footprint(EDGE_USB)
