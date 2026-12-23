import pytest

from tracecad.parts.fixed_function import FixedFunction
from tracecad.parts.fixed_function import fixed_function as catalog_fixed_function
from tracecad.parts.fixed_function import names_other_part as catalog_names_other_part
from tracecad.parts.kicad import KICAD
from tracecad.parts.models import Part, SourceError


def fixed_function(number):
    try:
        return catalog_fixed_function(KICAD.library(), number)
    except SourceError:
        return None


def names_other_part(value):
    part = FixedFunction("LM358DR", "LM358", "Amplifier_Operational", None, None, "https://example.com")
    return catalog_names_other_part(KICAD.library(), value, part)


def write_symbols(directory, library, symbols):
    text = '(kicad_symbol_lib\n'
    for name, extra in symbols:
        text += (f'\t(symbol "{name}"\n'
                 '\t\t(property "Datasheet" "https://example.com/data")\n'
                 f'{extra}\n\t\t(symbol "unit" (pin input line (name "VCC")))\n\t)\n')
    (directory / f"{library}.kicad_sym").write_text(text + ')\n')


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(tmp_path))
    return tmp_path


def test_exact_base_pattern_and_voltage(library):
    write_symbols(library, "Regulator_Linear", [
        ("CLEAR123", ""), ("TPS3823-xxDBV", ""),
    ])
    for number in ("CLEAR123", "CLEAR123A", "TPS3823-33DBVR"):
        assert fixed_function(number)
    assert not fixed_function("CLEAR1234")
    assert KICAD.library().version is None


def test_digit_wildcard_and_foreign_veto(library):
    write_symbols(library, "Regulator_Linear", [
        ("MAX690xPA", ""), ("MCP1650x-xMC", ""), ("CLEAR123", ""), ("DUAL123", ""),
    ])
    write_symbols(library, "Memory_Test", [("CLEAR1234", ""), ("DUAL123", "")])
    assert not fixed_function("MAX6900PA")
    assert not fixed_function("MCP16502-EMC")
    assert not fixed_function("CLEAR1234")
    assert not fixed_function("DUAL123")


@pytest.mark.parametrize("pin", ["SDA", "DIN/SDA", "~{SDI}"])
@pytest.mark.parametrize("in_parent", [False, True])
def test_bus_pins_veto_including_inherited(library, pin, in_parent):
    pin_text = f'\t\t(symbol "unit" (pin input line (name "{pin}")))\n'
    symbols = [("PARENT", pin_text if in_parent else ""),
               ("CHILD123", '\t\t(extends "PARENT")\n' + ("" if in_parent else pin_text))]
    write_symbols(library, "Regulator_Linear", symbols)
    assert fixed_function("CHILD123") is None


@pytest.mark.parametrize("word", ["firmware", "eeprom", "non-volatile", "nonvolatile", "one-time programmable"])
def test_stored_settings_veto(library, word):
    write_symbols(library, "Regulator_Linear", [
        ("CLEAR123", f'\t\t(property "Description" "{word}")')])
    assert fixed_function("CLEAR123") is None


@pytest.mark.parametrize("pin", ["SDA1", "CLK", "SDAé"])
def test_unrelated_pins_allowed(library, pin):
    write_symbols(library, "Regulator_Linear", [
        ("CLEAR123", f'\t\t(symbol "unit" (pin input line (name "{pin}")))')])
    assert fixed_function("CLEAR123")


def test_parent_description_does_not_mark_child(library):
    write_symbols(library, "Regulator_Linear", [
        ("PARENT", '\t\t(property "Description" "firmware")'),
        ("CLEAR123", '\t\t(extends "PARENT")'),
    ])
    assert fixed_function("CLEAR123")


def test_unavailable_recovers_and_directory_changes(tmp_path, monkeypatch):
    monkeypatch.delenv("KICAD10_SYMBOL_DIR", raising=False)
    with pytest.raises(SourceError):
        KICAD.library()
    assert fixed_function("CLEAR123") is None
    first = tmp_path / "first"
    first.mkdir()
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(first))
    assert fixed_function("CLEAR123") is None
    write_symbols(first, "Regulator_Linear", [("CLEAR123", "")])
    assert fixed_function("CLEAR123")
    second = tmp_path / "second"
    second.mkdir()
    write_symbols(second, "Memory_Test", [("CLEAR123", "")])
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(second))
    assert fixed_function("CLEAR123") is None


def test_version_supplies_citable_link_and_parent_loops_terminate(library, monkeypatch):
    (library / "Regulator_Linear.kicad_sym").write_text(
        '(kicad_symbol_lib\n'
        '\t(symbol "CLEAR123"\n\t\t(extends "PARENT")\n\t)\n'
        '\t(symbol "PARENT"\n\t\t(extends "CLEAR123")\n\t)\n)')
    assert fixed_function("CLEAR123") is None
    other = library / "versioned"
    other.mkdir()
    (other / "Regulator_Linear.kicad_sym").write_text(
        '(kicad_symbol_lib\n\t(symbol "CLEAR123"\n'
        '\t\t(symbol "unit" (pin input line (name "VCC")))\n\t)\n)\n')
    (other / "trace-library.json").write_text('{"version":"10.0.9","date":"2026-12-11"}')
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(other))
    part = fixed_function("CLEAR123")
    assert part.version == "10.0.9"
    assert part.source.startswith("https://gitlab.com/")

def test_missing_citable_link(library):
    (library / "Regulator_Linear.kicad_sym").write_text(
        '(kicad_symbol_lib\n\t(symbol "CLEAR123"\n\t)\n)')
    assert KICAD.library().version is None
    assert fixed_function("CLEAR123") is None


def test_contradicting_values(library):
    write_symbols(library, "Regulator_Linear", [("LM358", "")])
    write_symbols(library, "MCU_Test", [("STM32F103C8", ""), ("ESP32-WROOM", "")])
    for value in ("STM32F103", "ESP32", "MCU"):
        assert names_other_part(value)
    for value in ("LM358", "unknown"):
        assert not names_other_part(value)


def test_library_snapshot_stays_immutable_after_directory_change(library, tmp_path, monkeypatch):
    write_symbols(library, "Regulator_Linear", [("CLEAR123", "")])
    first = KICAD.library()
    assert first is KICAD.library()
    assert fixed_function("CLEAR123")
    with pytest.raises(TypeError):
        first.symbols[0].properties["Description"] = "changed"
    other = tmp_path / "other"
    other.mkdir()
    write_symbols(other, "Memory_Test", [("CLEAR123", "")])
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(other))
    assert KICAD.library() is not first
    assert fixed_function("CLEAR123") is None
    assert first.covering("CLEAR123")[0].category == "Regulator_Linear"


def test_space_wildcard_and_foreign_base_are_not_accepted(library):
    write_symbols(library, "Regulator_Linear", [
        ("LM358", ""), ("MAX690xPA", ""), ("CHIP123", "")])
    write_symbols(library, "Memory_Test", [("CHIP12", "")])
    assert fixed_function("LM358 Z80") is None
    assert fixed_function("MAX690xPA") is None
    assert fixed_function("CHIP123") is None


def test_wildcard_name_is_not_an_ordering_code(library):
    write_symbols(library, "Regulator_Linear", [("MAX690", ""), ("MAX690xPA", "")])
    assert fixed_function("MAX690xPA") is None


@pytest.mark.parametrize("case", ["separate_parent", "grandparent", "missing", "loop", "no_pins", "truncated",
                                  "two_parents_last_harmless", "two_parents_first_harmless"])
def test_unknown_or_inherited_pins_fail_closed_but_search_remains(library, case):
    folder = library / "Regulator_Linear.kicad_symdir"
    folder.mkdir()
    pin = '(symbol "unit" (pin input line (name "SDA")))'
    harmless = '(symbol "unit" (pin input line (name "VCC")))'
    def put(name, body, ending=")\n", file=None):
        (folder / f"{file or name}.kicad_sym").write_text(
            f'(kicad_symbol_lib\n\t(symbol "{name}"\n'
            f'\t\t(property "Datasheet" "https://example.com/data")\n\t\t{body}\n\t)\n{ending}')
    if case == "separate_parent":
        put("PARENT", pin)
        put("CLEAR123", '(extends "PARENT")')
    elif case == "grandparent":
        put("GRAND", pin)
        put("PARENT", f'(extends "GRAND") {harmless}')
        put("CLEAR123", '(extends "PARENT")')
    elif case == "missing":
        put("CLEAR123", f'(extends "MISSING") {harmless}')
    elif case == "loop":
        put("CLEAR123", f'(extends "PARENT") {harmless}')
        put("PARENT", f'(extends "CLEAR123") {harmless}')
    elif case.startswith("two_parents"):
        bodies = (pin, harmless) if case == "two_parents_last_harmless" else (harmless, pin)
        for file, body in zip(("A", "B"), bodies, strict=True):
            put("PARENT", body, file=file)
        put("CLEAR123", '(extends "PARENT")')
    elif case == "no_pins":
        put("CLEAR123", "")
    else:
        put("CLEAR123", harmless, "")
    assert KICAD.search("CLEAR123", 1)[0].name == "CLEAR123"
    assert fixed_function("CLEAR123") is None


def test_short_covering_uses_index(library, monkeypatch):
    from tracecad.parts import kicad

    write_symbols(library, "Memory_Test", [(f"ABCDE{i:04}", "") for i in range(1000)])
    catalog = KICAD.library()
    original = kicad.compare_number
    compared = []
    def count(query, name):
        compared.append(name)
        return original(query, name)
    monkeypatch.setattr(kicad, "compare_number", count)
    catalog.covering("A")
    catalog.covering("AB")
    assert len(compared) < 10


def test_library_covering_exposes_catalog_parts(library):
    write_symbols(library, "Regulator_Linear", [("CLEAR123", "")])
    matches = KICAD.library().covering("CLEAR123A")
    assert len(matches) == 1 and isinstance(matches[0], Part)
    assert (matches[0].name, matches[0].match) == ("CLEAR123", "base")
