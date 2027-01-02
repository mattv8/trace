import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from tracecad.cli import example
from tracecad.engine import MCU, Design, NonProgrammable
from tracecad.firmware.inventory import (
    EMULATOR_PARTS,
    SUPPORTED_TARGETS,
    esp32_with_pins,
    inventory,
    is_microcontroller,
    non_programmable,
    target_emulator,
    target_module,
)
from tracecad.firmware.ledger import Ledger
from tracecad.firmware.qualification import circuit_digest, digest, evaluate

ROOT = Path(__file__).resolve().parents[1]

STATEMENT = {"mpn": "LM358", "reason": "Analog amplifier", "source": "https://example.com/lm358.pdf"}


@pytest.mark.parametrize("footprint", [
    "Package_DFN_QFN:QFN-48-1EP_7x7mm_P0.5mm_EP5.6x5.6mm",
    "Package_QFP:UFQFPN-48-1EP_7x7mm_P0.5mm",
])
def test_stm32_reviewed_footprints(footprint):
    from tracecad.firmware.inventory import target_max_image_bytes

    component = {"ref": "U1", "mpn": "STM32F411CEU6", "value": "STM32F411CEUX",
                 "footprint": footprint, "pins": {"15": "LED"}}
    row, = inventory({"components": [component]})
    assert row["issues"] == []
    assert row["pins"] == {"5": "LED"}
    assert target_max_image_bytes(row["target"]) == 4_194_304
    assert target_max_image_bytes("unknown") is None


@pytest.mark.parametrize("missing", [False, True])
def test_stm32_project_footprint(missing):
    footprint = {
        "source": "https://example.com/part",
        "courtyard": {"x": -1, "y": -1, "width": 55, "height": 2},
        "outline": {"x": 0, "y": 0, "width": 53, "height": 1},
        "pads": [{"number": str(pad), "x": pad, "y": 0, "width": 0.4, "height": 0.8, "shape": "rect"}
                 for pad in range(1, 49) if not (missing and pad == 15)],
    }
    component = {"ref": "U1", "mpn": "STM32F411CEU6", "value": "STM32F411",
                 "footprint": "Project:stm", "pins": {"15": "LED"}}
    row, = inventory({"components": [component], "project_footprints": {"stm": footprint}})
    assert bool(row["issues"]) == missing


def test_stm32_partial_and_non_programmable():
    part = {"ref": "U1", "mpn": "STM32F411", "value": "STM32F411", "pins": {}}
    assert "Only the exact STM32F411CEU6 ordering code" in inventory({"components": [part]})[0]["issues"][0]
    part.update(mpn="STM32F411CEU6", non_programmable={
        "mpn": "STM32F411CEU6", "reason": "Fixed", "source": "https://example.com/part",
    })
    assert any("cannot be declared" in issue for issue in inventory({"components": [part]})[0]["issues"])

C6_MPN = "ESP32-C6-MINI-1-N4"
C6_TARGET = "esp32-c6-mini-1-n4"
C6_DATASHEET = "https://documentation.espressif.com/esp32-c6-mini-1_mini-1u_datasheet_en.pdf"
# Espressif Table 3-1, in module pad order.
C6_PAD_GPIOS = {
    5: 2, 6: 3, 9: 4, 10: 5, 12: 0, 13: 1, 15: 6, 16: 7, 17: 12, 18: 13,
    19: 14, 20: 15, 22: 8, 23: 9, 24: 18, 25: 19, 26: 20, 27: 21, 28: 22, 29: 23,
    30: 17, 31: 16,
}


def _c6_component(**overrides):
    return {
        "ref": "U1", "value": "ESP32-C6-MINI-1", "mpn": C6_MPN,
        "footprint": "RF_Module:ESP32-C6-MINI-1", "x": 10, "y": 10,
        "pins": {str(pad): f"PAD{pad}" for pad in range(1, 54)},
        **overrides,
    }


def test_c6_catalog_module_exposes_only_datasheet_gpios():
    design = {"components": [_c6_component()]}
    assert inventory(design) == [{
        "ref": "U1", "mpn": C6_MPN, "target": C6_TARGET, "required": ["functional"],
        "pins": {str(gpio): f"PAD{pad}" for pad, gpio in C6_PAD_GPIOS.items()}, "issues": [],
    }]
    assert target_module(C6_TARGET)["flash_bytes"] == 4194304
    assert EMULATOR_PARTS[C6_MPN]["chip"] == "esp32c6"
    assert target_emulator(C6_TARGET) == "qemu-esp32c6"


@pytest.mark.parametrize("mpn", [None, "ESP32-C6-MINI-1", "ESP32-C6-MINI-1-H4",
                                "ESP32-C6-MINI-1-H8", "ESP32-C6-MINI-1U-N4", "ESP32-MINI-1-N4"])
def test_c6_target_needs_exact_mpn_even_with_matching_value_and_override(mpn):
    component = _c6_component(mpn=mpn, value=C6_MPN, mcu={
        "target": C6_TARGET, "pads": {"2": "5"}, "source": C6_DATASHEET,
    })
    assert inventory({"components": [component]})[0]["issues"]


def test_c6_inference_rejects_exact_value_without_mpn():
    row, = inventory({"components": [_c6_component(mpn=None, value=C6_MPN)]})
    assert row["issues"]


def test_c6_value_with_conflicting_mpn_stays_in_inventory():
    component = _c6_component(ref="X1", mpn="UNKNOWN123", footprint="Project:c6", value=C6_MPN)
    row, = inventory({"components": [component]})
    assert row["target"] == "unsupported"
    assert row["issues"]


@pytest.mark.parametrize(("overrides", "issue"), [
    ({"footprint": "RF_Module:ESP32-MINI-1"}, "footprint"),
    ({"value": "ESP32-C6-MINI-1-H8"}, "identity"),
    ({"mcu": {"target": C6_TARGET, "pads": {"2": "6", "3": "5"}}}, "not reviewed"),
    ({"mcu": {"target": C6_TARGET, "pads": {"12": "18", "13": "17"}}}, "not reviewed"),
    ({"mcu": {"target": C6_TARGET, "pads": {"16": "30", "17": "31"}}}, "not reviewed"),
    ({"mcu": {"target": C6_TARGET, "pads": {"2": "5"}}, "pins": {"6": "SIGNAL"}}, "not connected"),
    ({"mcu": {"target": "esp32-mini-1-n4", "pads": {"2": "20"}}}, "lack a reviewed mapping"),
])
def test_c6_rejects_conflicting_footprint_identity_or_override(overrides, issue):
    row, = inventory({"components": [_c6_component(**overrides)]})
    assert any(issue in problem for problem in row["issues"])


@pytest.mark.parametrize("invalid", [None, "missing-pad", "missing-definition", "invalid-source"])
def test_c6_project_footprint_must_have_reviewed_pads_and_source(invalid):
    footprint = {
        "source": "unverified" if invalid == "invalid-source" else C6_DATASHEET,
        "courtyard": {"x": -1, "y": -1, "width": 55, "height": 2},
        "outline": {"x": 0, "y": 0, "width": 53, "height": 1},
        "pads": [{"number": str(pad), "x": pad, "y": 0, "width": 0.4, "height": 0.8, "shape": "rect"}
                 for pad in range(1, 54) if not (invalid == "missing-pad" and pad == 18)],
    }
    design = Design.model_validate({
        "name": "c6", "width": 60, "height": 20, "layers": 2,
        "components": [_c6_component(footprint="Project:module", pins={"5": "INPUT", "6": "OUTPUT"})],
        "project_footprints": {} if invalid == "missing-definition" else {"module": footprint},
    }).model_dump(exclude_none=True)
    row, = inventory(design)
    assert row["target"] == C6_TARGET
    if invalid:
        assert any("footprint" in problem for problem in row["issues"])
    else:
        assert row["issues"] == []
        assert row["pins"] == {"2": "INPUT", "3": "OUTPUT"}


def test_board_only_parts_are_excluded_but_remain_in_circuit_fingerprint():
    part = {"ref": "U1", "value": "test pad", "footprint": "TestPoint:Pad", "pins": {}}
    board = {"components": [{**part, "assembly": "board-only"}]}
    installed = {"components": [part]}
    assert inventory(board) == []
    assert inventory(installed)
    assert circuit_digest(board) != circuit_digest(installed)


@pytest.mark.parametrize(("value", "accepted"), [
    ("PIC16F18855-I/SO", False), ("STM32F103C8T6 (main controller)", False),
    ("RP2040", False), ("ESP32", False), ("ATtiny", False), ("Z80", False), ("MCU", False),
    ("8051", False), ("80C51", False),
    ("LM358DR/STM32F103C8T6", False), ("LM358DR-PIC16F18855-I/SO", False), ("LM358DR:RP2040", False),
    ("LM358", True), ("LM358DR", True), ("lm358", True), ("Dual op-amp", True),
    ("3.3V LDO", True), ("3V3", True), ("", True),
])
def test_catalog_chip_value_contradictions(clear_chip_library, value, accepted):
    from tracecad.firmware.inventory import accepted_chips

    design = {"components": [{"ref": "U1", "mpn": "LM358DR", "value": value, "pins": {}}]}
    assert bool(accepted_chips(design)) is accepted


def test_unavailable_library_is_loaded_once_per_inventory_call(tmp_path, monkeypatch):
    from tracecad.firmware.inventory import accepted_chips
    from tracecad.parts import kicad

    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(tmp_path))
    original = kicad._load
    calls = []
    def counted(path):
        calls.append(path)
        return original(path)
    monkeypatch.setattr(kicad, "_load", counted)
    design = {"components": [{"ref": f"U{i}", "mpn": f"TEST{i:04}", "pins": {}} for i in range(10)]}
    assert accepted_chips(design) == []
    assert len(calls) == 1


@pytest.mark.parametrize(("component", "expected"), [
    ({"mpn": " ESP32-MINI-1-N4 "}, True),
    ({"value": "esp32-s3-wroom-1"}, True),
    ({"mpn": "LM358", "value": "LM358"}, False),
])
def test_recognised_module(component, expected):
    from tracecad.firmware.inventory import is_recognised_module

    assert is_recognised_module(component) is expected


def test_accepted_chips_require_an_unclassified_inventory_chip(clear_chip_library):
    from tracecad.firmware.inventory import accepted_chips, chips_to_qualify

    component = {"ref": "U1", "mpn": "LM358", "value": "LM358", "pins": {}}
    design = {"components": [component]}
    assert accepted_chips(design) == [{
        "ref": "U1", "mpn": "LM358", "catalog": "KiCad", "version": None,
        "category": "Amplifier_Operational", "entry": "LM358",
        "description": "Amplifier <catalog>", "source": "https://example.com/lm358",
    }]
    assert chips_to_qualify(design) == []
    for change in (
        {"mpn": ""}, {"mcu": {}}, {"non_programmable": {}},
        {"non_programmable": {**STATEMENT, "mpn": "OTHER"}},
        {"footprint": "My_Module:Package"}, {"value": "STM32F103"},
        {"value": "ESP32-WROOM-32E-N4"}, {"value": "ESP32-WROOM-32D"},
        {"mpn": "ESP32-MINI-1-N4"},
    ):
        assert accepted_chips({"components": [{**component, **change}]}) == []
    for ref in ("Q1", "K1"):
        assert accepted_chips({"components": [{**component, "ref": ref}]}) == []


def test_evaluation_preserves_legacy_and_excludes_accepted(clear_chip_library, monkeypatch):
    from tracecad.firmware.inventory import accepted_chips

    unknown = {"components": [{"ref": "U1", "mpn": "MYSTERY", "value": "MYSTERY", "pins": {}}]}
    detail = ("Target is not supported; Look up the part in the manufacturer's datasheet or a supplier "
              "or KiCad catalog, then declare mcu or non_programmable with mpn, reason and source; "
              "No reviewed GPIO pads are connected")
    expected = {
        "status": "blocked",
        "rows": [{"ref": "U1", "scenario": "functional", "image": "", "status": "unsupported",
                  "detail": detail, "exception": None, "can_except": False}],
        "blockers": [f"U1: functional: {detail}"],
        "fingerprint": "032d40fa6972430b6415af5ecf04727d2945438cb527dfb008f3245d864a3042",
        "non_programmable": [],
    }
    assert evaluate(unknown, "revision", {}) == expected
    design = {"components": [{"ref": "U2", "mpn": "LM358", "value": "LM358", "pins": {}}]}
    with_library = evaluate(design, "revision", {})
    assert with_library["rows"] == []
    assert with_library["non_programmable"] == [
        {"ref": "U2", "mpn": "LM358", "basis": "catalog", "catalog": "KiCad",
         "category": "Amplifier_Operational", "entry": "LM358"}]
    assert len(accepted_chips(design)) == 1
    monkeypatch.delenv("KICAD10_SYMBOL_DIR")
    assert evaluate(unknown, "revision", {}) == expected
    assert evaluate(design, "revision", {})["fingerprint"] == with_library["fingerprint"]


def test_recorded_exception_survives_loading_catalog(tmp_path, clear_chip_library, monkeypatch):
    from tracecad.firmware.qualification import record_exception

    design = {"components": [
        {"ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"11": "SIGNAL"},
         "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "11"},
                 "source": "https://example.com/mcu"}},
        {"ref": "U2", "mpn": "LM358", "value": "LM358", "pins": {}},
    ]}
    ledger = Ledger(tmp_path / "ledger")
    revision = "a" * 32
    ledger.assign(revision, "U1", "esp32-mini-1-n4", "b" * 64)
    monkeypatch.delenv("KICAD10_SYMBOL_DIR")
    before = evaluate(design, revision, ledger.snapshot(revision))
    recorded = record_exception(ledger, design, revision, "U1", "functional", "risk",
                                "reviewed", "owner", before["fingerprint"])
    assert next(row for row in recorded["rows"] if row["ref"] == "U1")["status"] == "exception"
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(clear_chip_library))
    after = evaluate(design, revision, ledger.snapshot(revision))
    assert after["fingerprint"] == before["fingerprint"]
    assert next(row for row in after["rows"] if row["ref"] == "U1")["status"] == "exception"


def test_unknown_chips_only_search_matching_index_buckets(tmp_path, monkeypatch):
    from tracecad.parts import kicad

    (tmp_path / "Test.kicad_sym").write_text(
        '(kicad_symbol_lib\n' + ''.join(
            f'\t(symbol "ABC{i:05}"\n\t)\n' for i in range(1000)) + ')\n')
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(tmp_path))
    kicad.KICAD.library()
    original = kicad.compare_number
    counts = []

    def counted(query, number):
        counts.append(number)
        return original(query, number)

    monkeypatch.setattr(kicad, "compare_number", counted)
    design = {"components": [{"ref": f"U{i}", "mpn": f"UNKNOWN{i:04}", "pins": {}}
                             for i in range(256)]}
    evaluate(design, "revision", {})
    assert len(counts) < 1000


@pytest.mark.parametrize(("component", "expected"), [
    ({"mcu": {}}, True),
    ({"mpn": "ESP32-MINI-1-N4"}, True),
    ({"value": "  esp32-wroom-32e-n8  "}, True),
    ({"mpn": "ESP32-WROOM-32UE"}, True),
    ({"mpn": "AMS1117-3.3"}, False),
    ({}, False),
    ({"mcu": None}, False),
])
def test_is_microcontroller(component, expected):
    assert is_microcontroller(component) is expected

WROOM_PADS = {
    "36": "4", "39": "5", "34": "6", "35": "7", "32": "8", "33": "9",
    "25": "10", "26": "11", "27": "12", "14": "13", "12": "14", "13": "16",
    "15": "23", "2": "24", "0": "25", "4": "26", "16": "27", "17": "28",
    "5": "29", "18": "30", "19": "31", "21": "33", "3": "34", "1": "35",
    "22": "36", "23": "37",
}

NINA_PADS = {
    "23": "1", "34": "2", "39": "3", "36": "4", "33": "5", "32": "7",
    "21": "8", "25": "16", "26": "17", "27": "18", "22": "20", "19": "21",
    "1": "22", "3": "23", "4": "24", "2": "25", "0": "27", "5": "28",
    "18": "29", "14": "31", "15": "32", "35": "34", "13": "35", "12": "36",
}


@pytest.mark.parametrize(("suffix", "target", "size"), [
    ("00B", "nina-w106-00b", 4), ("00B-01", "nina-w106-00b", 4),
    ("10B", "nina-w106-10b", 8), ("10B-00", "nina-w106-10b", 8),
])
def test_nina_catalog(suffix, target, size):
    mpn = f"NINA-W106-{suffix}"
    assert EMULATOR_PARTS[mpn] == {
        "target": target, "emulator": "qemu-esp32", "chip": "esp32",
        "flash_bytes": size * 1024 * 1024, "package": "d0wd-v3", "pads": NINA_PADS,
    }
    assert target_module(target) == {"flash_bytes": size * 1024 * 1024, "package": "d0wd-v3"}
    row = inventory({"components": [{"ref": "U1", "mpn": mpn, "pins": {"7": "SIGNAL"}}]})[0]
    assert row["target"] == target and row["pins"] == {"32": "SIGNAL"} and not row["issues"]


def test_nina_unreviewed_identities_and_mappings():
    from tracecad.firmware.inventory import is_recognised_module

    for mpn in ("NINA-W101", "NINA-W102", "NINA-W1060"):
        assert not is_recognised_module({"mpn": mpn})
    bare = {"ref": "U1", "mpn": "NINA-W106", "pins": {}}
    assert is_recognised_module(bare)
    assert inventory({"components": [bare]})[0]["issues"] == [
        "Use the full ordering code, such as NINA-W106-00B, so that flash and PSRAM are known"]
    for mpn in ("NINA-W106", "NINA-W106-00B"):
        part = {"ref": "U1", "mpn": mpn, "pins": {},
                "non_programmable": {**STATEMENT, "mpn": mpn}}
        assert "Recognised microcontroller" in inventory({"components": [part]})[0]["issues"][0]
    for target in ("esp32-mini-1-n4", "nina-w106-10b"):
        part = {"ref": "U1", "mpn": "NINA-W106-00B", "pins": {"7": "SIGNAL"},
                "mcu": {"target": target, "pads": {"32": "7"}}}
        assert "Component identity and target lack a reviewed mapping" in inventory({"components": [part]})[0]["issues"]
    part = {"ref": "U1", "mpn": "NINA-W106-00B", "pins": {"5": "A", "7": "B"},
            "mcu": {"target": "nina-w106-00b", "pads": {"32": "5", "33": "7"}}}
    issues = inventory({"components": [part]})[0]["issues"]
    assert any("GPIO 32 pad 5 is not reviewed" in issue for issue in issues)
    assert any("GPIO 33 pad 7 is not reviewed" in issue for issue in issues)


@pytest.mark.parametrize("mpn", [
    "ESP32-WROOM-32E", "esp32-wroom-32ue", "ESP32-WROOM-32E-", "ESP32-WROOM-32UE-UNKNOWN",
])
def test_incomplete_wroom_ordering_code(mpn):
    part = {"ref": "X1", "mpn": mpn, "pins": {}}
    row = inventory({"components": [part]})[0]
    assert row["target"] == "unsupported"
    assert len(row["issues"]) == 1
    assert "full ordering code" in row["issues"][0]
    part["non_programmable"] = {**STATEMENT, "mpn": mpn}
    assert "Recognised microcontroller cannot be declared non-programmable" in inventory({"components": [part]})[0]["issues"]
    del part["non_programmable"]
    part["pins"] = {"4": "DATA"}
    part["mcu"] = {"target": "custom", "pads": {"36": "4"}, "source": "https://example.com/mcu"}
    assert inventory({"components": [part]}) == [{
        "ref": "X1", "target": "custom", "mpn": mpn, "pins": {"36": "DATA"},
        "required": ["functional"], "issues": [],
    }]


@pytest.mark.parametrize("mpn", ["ESP32-WROOM-32", "ESP32-WROOM-32D", "ESP32-WROOM-32EX"])
def test_other_wroom_families_require_classification_but_cannot_be_non_programmable(mpn):
    part = {"ref": "U1", "mpn": mpn, "pins": {}}
    assert "datasheet" in inventory({"components": [part]})[0]["issues"][0]
    part["non_programmable"] = {**STATEMENT, "mpn": mpn}
    assert "cannot be declared non-programmable" in inventory({"components": [part]})[0]["issues"][0]


def test_wroom_n4_existing_design_transitions():
    part = {"ref": "U1", "mpn": "ESP32-WROOM-32E-N4", "pins": {"8": "SIGNAL"}}
    assert inventory({"components": [part]}) == [{
        "ref": "U1", "target": "esp32-wroom-32e-n4", "mpn": "ESP32-WROOM-32E-N4",
        "pins": {"32": "SIGNAL"}, "required": ["functional"], "issues": [],
    }]
    part["mcu"] = {"target": "own-target", "pads": {"32": "8"}, "source": "https://example.com/mcu"}
    assert inventory({"components": [part]}) == [{
        "ref": "U1", "target": "own-target", "mpn": "ESP32-WROOM-32E-N4",
        "pins": {"32": "SIGNAL"}, "required": ["functional"], "issues": [],
    }]
    del part["mcu"]
    part["non_programmable"] = {**STATEMENT, "mpn": part["mpn"]}
    assert "Recognised microcontroller cannot be declared non-programmable" in inventory({"components": [part]})[0]["issues"]


@pytest.mark.parametrize("family", ["32E", "32UE"])
@pytest.mark.parametrize(("suffix", "size"), [("N4", 4), ("H4", 4), ("N8", 8), ("H8", 8), ("N16", 16)])
def test_wroom_catalog(family, suffix, size):
    mpn = f"ESP32-WROOM-{family}-{suffix}"
    target = f"esp32-wroom-{family.lower()}-n{size}"
    part = EMULATOR_PARTS[mpn]
    assert part == {"target": target, "flash_bytes": size * 1024 * 1024, "package": "d0wd-v3",
                    "emulator": "qemu-esp32", "chip": "esp32", "pads": WROOM_PADS}
    assert target_module(target) == {key: part[key] for key in ("flash_bytes", "package")}
    assert target_module("unknown") is None
    assert not set(part["pads"]) & {str(n) for n in (*range(6, 12), 37, 38)}
    assert not set(part["pads"].values()) & {str(n) for n in (1, 2, 3, 15, *range(17, 23), 32, 38, 39)}


def test_supported_targets_and_original_parts():
    assert SUPPORTED_TARGETS[:2] == ("esp32-mini-1-n4", "tinypico")
    assert len(SUPPORTED_TARGETS) == len(set(SUPPORTED_TARGETS)) == 12
    for mpn, package in [("ESP32-MINI-1-N4", "u4wdh"), ("TINYPICO", "pico-d4")]:
        assert EMULATOR_PARTS[mpn]["flash_bytes"] == 4 * 1024 * 1024
        assert EMULATOR_PARTS[mpn]["package"] == package
        assert target_emulator(EMULATOR_PARTS[mpn]["target"]) == "qemu-esp32"


def test_wroom_implicit_pads_and_explicit_wrong_pad():
    component = {"ref": "U1", "mpn": "esp32-wroom-32e-n8", "pins": {"8": "DATA", "10": "OTHER"}}
    row = inventory({"components": [component]})[0]
    assert row["target"] == "esp32-wroom-32e-n8"
    assert row["pins"] == {"32": "DATA", "25": "OTHER"}
    assert row["issues"] == []
    component["mcu"] = {"target": row["target"], "pads": {"32": "10"}}
    assert any("not reviewed" in issue for issue in inventory({"components": [component]})[0]["issues"])


@pytest.mark.parametrize("family", ["32E", "32UE"])
@pytest.mark.parametrize("suffix", ["N4R2", "N8R2", "N16R2"])
def test_psram_is_recognised_but_not_modelled(family, suffix):
    mpn = f"ESP32-WROOM-{family}-{suffix}"
    part = {"ref": "X1", "mpn": mpn.lower(), "pins": {}}
    row = inventory({"components": [part]})[0]
    assert row["target"] == "unsupported"
    assert len(row["issues"]) == 1
    assert "PSRAM" in row["issues"][0] and "does not model" in row["issues"][0]
    part["non_programmable"] = {**STATEMENT, "mpn": mpn}
    assert "Recognised microcontroller cannot be declared non-programmable" in inventory({"components": [part]})[0]["issues"]
    del part["non_programmable"]
    part["pins"] = {"4": "DATA"}
    part["mcu"] = {"target": "custom-psram", "pads": {"36": "4"}, "source": "https://example.com/mcu"}
    row = inventory({"components": [part]})[0]
    assert row["issues"] == []
    result = evaluate({"components": [part]}, "b" * 32,
                      {"assignments": {"X1": {"target": "custom-psram", "image": "a" * 64}}})
    assert result["rows"][0]["can_except"]


def test_unclassified_stm32_requires_catalog_lookup():
    component = {"ref": "U1", "mpn": "STM32F103C8T6", "pins": {"P1": "SIGNAL"}}
    row = inventory({"components": [component]})[0]
    assert all(word in " ".join(row["issues"]).lower() for word in ("catalog", "datasheet", "source", "reason"))


def test_supported_part_without_declaration_keeps_head_inventory_row():
    component = {"ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"11": "SIGNAL", "13": "OTHER"}}
    assert inventory({"components": [component]}) == [{
        "ref": "U1", "target": "esp32-mini-1-n4", "mpn": "ESP32-MINI-1-N4",
        "pins": {"32": "SIGNAL", "25": "OTHER"}, "required": ["functional"], "issues": [],
    }]
    tiny = {"ref": "X1", "mpn": "TinyPICO", "pins": {"GPIO23": "DATA"}}
    assert inventory({"components": [tiny]})[0]["pins"] == {"23": "DATA"}
    assert not inventory({"components": [tiny]})[0]["issues"]


def test_mcu_declaration_requires_datasheet_or_catalog_source():
    component = {"ref": "U1", "mpn": "STM32F103C8T6", "pins": {"11": "SIGNAL"},
                 "mcu": {"target": "stm32", "pads": {"32": "11"}}}
    assert any("source" in issue.lower() for issue in inventory({"components": [component]})[0]["issues"])
    component["mcu"]["source"] = "https://www.espressif.com/sites/default/files/documentation/esp32-mini-1_datasheet_en.pdf"
    assert not inventory({"components": [component]})[0]["issues"]


def test_supported_mcu_metadata_does_not_require_source():
    component = {"ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"11": "SIGNAL"},
                 "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "11"}}}
    assert not inventory({"components": [component]})[0]["issues"]


@pytest.mark.parametrize("source", [
    "https://example.com/<x", "https://example.com/>x", 'https://example.com/"x',
    "https://example.com/`x", "https://example.com/\\x", "https://user@example.com/path",
])
def test_source_rejects_checklist_unsafe_urls(source):
    with pytest.raises(ValidationError):
        NonProgrammable.model_validate({**STATEMENT, "source": source})
    with pytest.raises(ValidationError):
        MCU.model_validate({"target": "custom", "source": source})


def test_mcu_source_change_preserves_historical_failure(tmp_path):
    mcu = {"ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"11": "SIGNAL"},
           "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "11"}}}
    original = {"components": [mcu]}
    revised = {"components": [{**mcu, "mcu": {**mcu["mcu"], "source": "https://example.com/mcu"}}]}
    ledger = Ledger(tmp_path / "lab")
    rev = "a" * 32
    ledger.assign(rev, "U1", "esp32-mini-1-n4", "b" * 64)
    ledger.save_scenario(rev, "U1", {"id": "functional", "end_ns": 100, "checks": [{"kind": "level"}]})
    run = ledger.enqueue(rev, digest(original), "U1", "functional", "qualification", "local",
                         circuit_sha256=circuit_digest(original))
    ledger.claim("local")
    ledger.finish(run["id"], "fail", [{"status": "fail"}], "engine")
    assert circuit_digest(original) == circuit_digest(revised)
    assert any(row["status"] == "fail" for row in evaluate(revised, "c" * 32, ledger.snapshot("c" * 32))["rows"])
    corrected = {"components": [{**mcu, "mcu": {**mcu["mcu"], "source": "https://example.com/corrected"}}]}
    assert circuit_digest(revised) == circuit_digest(corrected)


def test_old_non_mcu_part_now_requires_declaration():
    component = {"ref": "U1", "mpn": "LMR36510ADDAR", "pins": {}}
    assert inventory({"components": [component]})[0]["issues"]
    statement = {"mpn": component["mpn"], "reason": "Buck regulator",
                 "source": "https://www.ti.com/lit/ds/symlink/lmr36510.pdf"}
    assert not inventory({"components": [{**component, "non_programmable": statement}]})


def test_module_library_requires_classification_but_footprint_name_does_not():
    module = {"ref": "X1", "value": "unknown", "footprint": "RF_Module:Generic", "pins": {}}
    assert inventory({"components": [module]})[0]["issues"]
    assert not inventory({"components": [{**module, "footprint": "Package:Module"}]})


@pytest.mark.parametrize("ref,pads,blocked", [
    ("VR1", 4, True), ("Q1", 5, False), ("D1", 5, False), ("QF1", 4, True),
])
def test_package_library_requires_classification_except_standard_transistor_and_diode_refs(ref, pads, blocked):
    part = {"ref": ref, "value": "component", "footprint": "Package_TO_SOT_SMD:SOT-23",
            "pins": {str(i): "GND" for i in range(1, pads + 1)}}
    assert bool(inventory({"components": [part]})) is blocked


def test_photo_relay_in_package_library_requires_statement():
    part = {"ref": "K1", "value": "relay", "mpn": "AQY212S", "footprint": "Package_SO:SO-4",
            "pins": {str(i): "GND" for i in range(1, 5)}}
    assert inventory({"components": [part]})[0]["issues"]
    statement = {"mpn": "AQY212S", "reason": "Photo relay",
                 "source": "https://industry.panasonic.com/ac/cdn/e/control/relay/photomos/catalog/semi_eng_gu1a_aqy21_s.pdf"}
    assert not inventory({"components": [{**part, "non_programmable": statement}]})


def test_unsupported_issues_are_visible_in_qualification():
    design = {"components": [{"ref": "U1", "value": "unknown", "pins": {}}]}
    result = evaluate(design, "a" * 32, {})
    assert result["rows"][0]["status"] == "unsupported"
    assert "datasheet" in result["rows"][0]["detail"]
    assert "datasheet" in result["blockers"][0]


@pytest.mark.parametrize("change", ["explicit", "requirements", "source", "mapping"])
def test_mcu_metadata_changes_preserve_real_ledger_failure(tmp_path, change):
    base = {"ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"11": "SIGNAL", "13": "OTHER"}}
    metadata = {"target": "esp32-mini-1-n4", "pads": {"32": "11"}}
    original = {"components": [base if change == "explicit" else {**base, "mcu": metadata}]}
    changed = dict(metadata)
    if change == "requirements":
        changed["required"] = ["new"]
    elif change == "source":
        changed["source"] = "https://example.com/mcu"
    elif change == "mapping":
        changed["pads"] = {"25": "13"}
    revised = {"components": [{**base, "mcu": changed}]}
    ledger = Ledger(tmp_path / "lab")
    revision = "a" * 32
    ledger.assign(revision, "U1", "esp32-mini-1-n4", "b" * 64)
    ledger.save_scenario(revision, "U1", {"id": "functional", "end_ns": 100, "checks": [{"kind": "level"}]})
    run = ledger.enqueue(revision, digest(original), "U1", "functional", "qualification", "local",
                         circuit_sha256=circuit_digest(original))
    ledger.claim("local")
    ledger.finish(run["id"], "fail", [{"status": "fail"}], "engine")
    assert circuit_digest(original) == circuit_digest(revised)
    result = evaluate(revised, "c" * 32, ledger.snapshot("c" * 32))
    assert any(row["status"] == "fail" for row in result["rows"])


def test_passing_run_cannot_qualify_changed_mcu_declaration(tmp_path):
    part = {"ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"11": "SIGNAL"}}
    original = {"components": [part]}
    revised = {"components": [{**part, "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "11"}}}]}
    ledger = Ledger(tmp_path / "lab")
    old, new = "a" * 32, "c" * 32
    scenario = {"id": "functional", "end_ns": 100, "checks": [{"kind": "level"}]}
    ledger.assign(old, "U1", "esp32-mini-1-n4", "b" * 64)
    ledger.save_scenario(old, "U1", scenario)
    run = ledger.enqueue(old, digest(original), "U1", "functional", "qualification", "local",
                         circuit_sha256=circuit_digest(original))
    ledger.claim("local")
    ledger.finish(run["id"], "pass", [{"status": "pass"}], "engine")
    ledger.assign(new, "U1", "esp32-mini-1-n4", "b" * 64)
    ledger.save_scenario(new, "U1", scenario)
    assert evaluate(revised, new, ledger.snapshot(new))["rows"][0]["status"] == "missing"


@pytest.mark.parametrize("source", ["https://example.com:bad/data", "https://example.com:99999/data"])
def test_source_rejects_invalid_port(source):
    with pytest.raises(ValidationError):
        NonProgrammable.model_validate({**STATEMENT, "source": source})


def test_resistor_value_does_not_imply_microcontroller():
    assert not inventory({"components": [{"ref": "R1", "value": "ESP32", "pins": {}}]})


def test_unknown_stm32_declaration_not_rejected_by_name():
    statement = {"mpn": "STM32F103C8T6", "reason": "Catalog statement",
                 "source": "https://example.com/part"}
    assert not inventory({"components": [{"ref": "U1", "mpn": statement["mpn"],
                                           "non_programmable": statement, "pins": {}}]})


def test_requirements_do_not_depend_on_garage_name_or_net_names():
    part = {"ref": "U1", "mpn": "ESP32-MINI-1-N4",
            "pins": {"11": "DOOR_A", "13": "DOOR_B", "15": "LIGHT_A", "21": "LIGHT_B",
                     "35": "LOCK_A", "36": "LOCK_B"},
            "mcu": {"target": "esp32-mini-1-n4", "source": "https://example.com/mcu",
                    "pads": {"32": "11", "25": "13", "27": "15", "0": "21", "3": "35", "1": "36"},
                    "required": ["pulses"]}}
    garage = {"name": "garage-controller", "components": [part]}
    other = {"name": "other", "components": [{**part, "pins": {
        pad: f"N{i}" for i, pad in enumerate(part["pins"], 1)
    }}]}
    assert inventory(garage)[0]["required"] == inventory(other)[0]["required"] == ["pulses"]
    assert evaluate(garage, "a" * 32, {})["rows"][0]["status"] == evaluate(other, "a" * 32, {})["rows"][0]["status"]


def test_garage_named_scenario_passing_retest_clears_failure(tmp_path):
    component = {"ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"11": "SIGNAL"},
                 "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "11"},
                         "required": ["pulses"], "source": "https://example.com/mcu"}}
    design = {"name": "garage-controller", "components": [component]}
    revision = "a" * 32
    ledger = Ledger(tmp_path / "lab")
    ledger.assign(revision, "U1", "esp32-mini-1-n4", "b" * 64)
    ledger.save_scenario(revision, "U1", {"id": "pulses", "end_ns": 100, "checks": [{"kind": "level"}]})
    for status in ("fail", "pass"):
        run = ledger.enqueue(revision, digest(design), "U1", "pulses", "qualification", "local")
        ledger.claim("local")
        ledger.finish(run["id"], status, [{"status": status}], "engine")
    assert evaluate(design, revision, ledger.snapshot(revision))["status"] == "pass"


@pytest.mark.parametrize("field,value", [
    ("reason", "analog\n# injected"), ("reason", "analog\u2028heading"),
    ("reason", "analog\x00amplifier"), ("source", "https://example.com/a\x00b"),
])
def test_non_programmable_rejects_nonprintable_text(field, value):
    with pytest.raises(ValidationError):
        NonProgrammable.model_validate({**STATEMENT, field: value})


def test_non_programmable_classification_and_refusals():
    part = {"ref": "U2", "value": "LM358", "mpn": "LM358", "pins": {},
            "non_programmable": STATEMENT}
    assert inventory({"components": [part]}) == []
    assert inventory({"components": [{**part, "mpn": "lm358"}]}) == []
    assert [item["ref"] for item in non_programmable({"components": [part, {**part, "ref": "U1"}]})] == [
        "U1", "U2"
    ]
    for changes, text in [
        ({"mpn": None}, "MPN"),
        ({"mpn": "LM359"}, "match"),
        ({"mpn": "ESP32-MINI-1-N4"}, "microcontroller"),
    ]:
        row = inventory({"components": [{**part, **changes}]})[0]
        assert any(text.lower() in issue.lower() for issue in row["issues"])
    assert "datasheet" in inventory({"components": [{k: v for k, v in part.items()
                                                        if k != "non_programmable"}]})[0]["issues"][0]


def test_non_programmable_schema_validation():
    design = json.loads((ROOT / "examples/garage-controller/design.json").read_text())
    part = design["components"][0]
    part.pop("mcu", None)
    part["non_programmable"] = STATEMENT
    assert Design.model_validate(design).model_dump(exclude_none=True)["components"][0]["non_programmable"] == STATEMENT
    invalid = [
        {**STATEMENT, "reason": "   "}, {**STATEMENT, "reason": "x" * 257},
        {**STATEMENT, "source": "http://example.com/a"},
        {**STATEMENT, "source": "https:///a"}, {**STATEMENT, "source": "https://x/" + "a" * 1024},
        {**STATEMENT, "extra": "x"},
    ]
    for statement in invalid:
        part["non_programmable"] = statement
        with pytest.raises(ValidationError):
            Design.model_validate(design)
    part["non_programmable"] = STATEMENT
    part["mcu"] = {"target": "x"}
    with pytest.raises(ValidationError):
        Design.model_validate(design)


def test_existing_design_digest_is_unchanged():
    design = json.loads((ROOT / "examples/garage-controller/design.json").read_text())
    design["components"][0].pop("mcu", None)
    for part in design["components"]:
        part.pop("non_programmable", None)
    design.pop("rules", None)
    normalized = Design.model_validate(design).model_dump(mode="json", exclude_none=True)
    assert digest(normalized) == "7a6f5cfb9728caff4b823e14b1214ce252357b69abba6eefbefcbc74ae3544eb"


def test_classifying_other_part_preserves_failure_and_recognised_mcu_cannot_be_suppressed(tmp_path):
    mcu = {"ref": "U1", "mpn": "ESP32-MINI-1-N4", "value": "ESP32-MINI-1-N4",
           "pins": {"11": "SIGNAL"}, "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "11"},
                                               "source": "https://example.com/mcu"}}
    amp = {"ref": "U2", "mpn": "LM358", "value": "LM358", "pins": {}}
    original = {"components": [mcu, amp]}
    classified = {"components": [mcu, {**amp, "non_programmable": STATEMENT}]}
    ledger = Ledger(tmp_path / "lab")
    revision = "a" * 32
    ledger.assign(revision, "U1", "esp32-mini-1-n4", "b" * 64)
    ledger.save_scenario(revision, "U1", {"id": "functional", "end_ns": 100, "checks": [{"kind": "level"}]})
    run = ledger.enqueue(revision, digest(original), "U1", "functional", "qualification", "local",
                         circuit_sha256=circuit_digest(original))
    ledger.claim("local")
    ledger.finish(run["id"], "fail", [{"status": "fail"}], "engine")
    snapshot = ledger.snapshot("c" * 32)
    result = evaluate(classified, "c" * 32, snapshot)
    assert circuit_digest(original) == circuit_digest(classified)
    assert any(row["status"] == "fail" for row in result["rows"])
    assert result["non_programmable"] == [{"ref": "U2", **STATEMENT}]
    replacement = {k: v for k, v in mcu.items() if k != "mcu"}
    replacement["non_programmable"] = {**STATEMENT, "mpn": mcu["mpn"]}
    assert evaluate({"components": [replacement]}, "c" * 32, snapshot)["status"] == "blocked"
    assert inventory({"components": [replacement]})[0]["issues"]


def test_unknown_ic_blocks_and_passive_design_does_not():
    assert inventory({"name": "simple", "components": [{"ref": "R1", "value": "10k", "pins": {}}]}) == []
    rows = inventory({"name": "simple", "components": [{"ref": "U1", "value": "mystery", "pins": {}}]})
    assert rows[0]["target"] == "unsupported"
    assert rows[0]["issues"]


def test_previously_reviewed_non_mcu_components_need_classification():
    components = [
        {"ref": "U1", "value": "Ideal opamp", "pins": {}},
        {"ref": "U2", "value": "LMR36510ADDA", "mpn": "LMR36510ADDAR", "pins": {}},
    ]
    assert len(inventory({"name": "simple", "components": components})) == 2


def test_mcu_without_connected_reviewed_gpio_blocks():
    component = {"ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"3": "3V3"}}
    assert inventory({"name": "test", "components": [component]})[0]["issues"]


def test_explicit_mapping_must_match_reviewed_target():
    component = {
        "ref": "U1", "value": "ESP32-MINI-1-N4", "mpn": "ESP32-MINI-1-N4",
        "pins": {"11": "SIGNAL", "13": "OTHER"},
        "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "13"}, "required": ["functional"]},
    }
    assert inventory({"name": "test", "components": [component]})[0]["issues"]


def test_mcu_metadata_round_trips_and_absent_metadata_is_omitted():
    design = json.loads((ROOT / "examples/garage-controller/design.json").read_text())
    design["components"][0]["mcu"] = {
        "target": "esp32-mini-1-n4", "pads": {"32": "11"}, "required": ["functional"]
    }
    saved = Design.model_validate(design).model_dump(mode="json", exclude_none=True)
    assert saved["components"][0]["mcu"] == design["components"][0]["mcu"]
    assert "mcu" not in saved["components"][1]


def test_declared_unsupported_mcu_can_be_covered_by_human_exception():
    component = {
        "ref": "X1", "mpn": "STM32F103C8T6", "pins": {"P1": "SIGNAL"},
        "mcu": {"target": "stm32f103", "pads": {"5": "P1"}, "required": [], "source": "https://example.com/mcu"},
    }
    row = inventory({"name": "test", "components": [component]})[0]
    assert row["target"] == "stm32f103"
    assert row["pins"] == {"5": "SIGNAL"}
    assert row["issues"] == []
    snapshot = {"assignments": {"X1": {"target": "stm32f103", "image": "a" * 64}}}
    result = evaluate({"name": "test", "components": [component]}, "b" * 32, snapshot)
    assert result["rows"][0]["status"] == "unsupported"
    assert result["rows"][0]["can_except"]


def test_unsupported_mcu_rejects_missing_mpn_duplicate_pad_and_noncanonical_gpio():
    component = {
        "ref": "U1", "value": "unknown", "pins": {"P1": "SIGNAL"},
        "mcu": {"target": "stm32", "pads": {"01": "P1", "2": "P1"}},
    }
    assert inventory({"components": [component]})[0]["issues"]


def test_tinypico_uses_reviewed_header_labels():
    component = {
        "ref": "X1", "mpn": "TinyPICO", "pins": {"GPIO23": "DATA"},
        "mcu": {"target": "tinypico", "pads": {"23": "GPIO23"}, "source": "https://example.com/mcu"},
    }
    row = inventory({"components": [component]})[0]
    assert row["pins"] == {"23": "DATA"}
    assert not row["issues"]
    component["mcu"]["pads"] = {"23": "GPIO19"}
    assert inventory({"components": [component]})[0]["issues"]
    del component["mcu"]
    assert not inventory({"components": [component]})[0]["issues"]


def test_mini_supports_additional_datasheet_pads():
    component = {
        "ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"30": "CLK"},
        "mcu": {"target": "esp32-mini-1-n4", "pads": {"18": "30"}, "source": "https://example.com/mcu"},
    }
    row = inventory({"components": [component]})[0]
    assert row["pins"] == {"18": "CLK"}
    assert not row["issues"]


def test_only_module_library_with_nonstandard_reference_is_inventoried():
    component = {"ref": "X1", "mpn": "ESP32-S3-WROOM-1", "pins": {"1": "GND"}}
    assert inventory({"components": [component]}) == []
    component = {"ref": "X2", "value": "module", "footprint": "RF_Module:ESP32-X", "pins": {"1": "GND"}}
    assert inventory({"components": [component]})[0]["issues"]
    component = {"ref": "X3", "value": "module", "footprint": "MCU_Generic:Package", "pins": {"1": "GND"}}
    assert inventory({"components": [component]}) == []


def _esp32(design):
    return next(part for part in design["components"] if part["ref"] == "U1")


def test_esp32_with_pins_names_the_only_supported_esp32_with_those_gpios():
    design = example("garage-controller")
    row = esp32_with_pins(design, (25, 27, 32))
    assert row["ref"] == "U1" and row["target"] == "esp32-mini-1-n4"
    assert esp32_with_pins(design, (26,)) is None
    assert esp32_with_pins(design, ()) is not None


def test_any_project_with_a_supported_esp32_and_the_pins_qualifies():
    design = example("garage-controller")
    design["name"] = "other-board"
    design["components"] = [part for part in design["components"] if part["ref"] != "R6"]
    assert esp32_with_pins(design, (25, 27, 32))["ref"] == "U1"


def test_esp32_with_pins_refuses_a_second_supported_esp32_and_an_esp32_with_issues():
    design = example("garage-controller")
    second = {**_esp32(design), "ref": "U8"}
    design["components"].append(second)
    assert esp32_with_pins(design, (25,)) is None
    design = example("garage-controller")
    _esp32(design)["mcu"] = {"target": "esp32-mini-1-n4"}
    assert esp32_with_pins(design, (25,)) is None


def test_esp32_with_pins_is_none_without_an_esp32():
    design = example("led-circuit")
    assert esp32_with_pins(design, ()) is None
