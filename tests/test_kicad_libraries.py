import pytest
import sexpdata

from tracecad.kicad_libraries import (
    EDGE_ESP,
    EDGE_USB,
    edge_footprint,
    prepare_libraries,
)


def test_libraries_are_derived_from_trusted_roots_and_embedded_symbols(tmp_path, monkeypatch):
    stock = tmp_path / "stock"
    stock.mkdir()
    (stock / "Resistor_SMD.pretty").mkdir()
    (stock / 'bad"name.pretty').mkdir()
    outside = tmp_path / "outside.pretty"
    outside.mkdir()
    (stock / "Escape.pretty").symlink_to(outside, target_is_directory=True)
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(stock))
    work = tmp_path / "work"
    work.mkdir()
    (work / "board.kicad_sch").write_text(
        '(kicad_sch (version 20231120) (lib_symbols '
        '(symbol "Trace:R1" (property "Value" "10k"))))'
    )

    prepare_libraries(work)

    table = (work / "fp-lib-table").read_text()
    assert "Resistor_SMD" in table
    assert 'bad"name' not in table
    assert "Escape" not in table
    assert "${KICAD10_FOOTPRINT_DIR}/Resistor_SMD.pretty" in table
    assert "${KIPRJMOD}/Espressif.pretty" in table
    assert (work / "Espressif.pretty" / "ESP32-MINI-1.kicad_mod").is_file()
    assert "${KIPRJMOD}/TraceEdge.pretty" in table
    assert (work / "TraceEdge.pretty" / "ESP32-MINI-1-Edge.kicad_mod").is_file()
    symbols = sexpdata.loads((work / "Trace.kicad_sym").read_text())
    symbol = next(item for item in symbols if isinstance(item, list) and str(item[0]) == "symbol")
    assert symbol[1] == "R1"
    assert "${KIPRJMOD}/Trace.kicad_sym" in (work / "sym-lib-table").read_text()


def test_untrusted_schematic_symbol_names_are_not_used_as_paths(tmp_path, monkeypatch):
    monkeypatch.delenv("KICAD10_FOOTPRINT_DIR", raising=False)
    (tmp_path / "board.kicad_sch").write_text(
        '(kicad_sch (lib_symbols (symbol "../../outside:foo")))'
    )
    prepare_libraries(tmp_path)
    assert "../../outside" not in (tmp_path / "Trace.kicad_sym").read_text()
    assert "../../outside" not in (tmp_path / "fp-lib-table").read_text()


def test_esp_edge_variant_preserves_non_silkscreen_geometry():
    from pathlib import Path

    source = Path("tracecad/footprints/Espressif.pretty/ESP32-MINI-1.kicad_mod")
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
