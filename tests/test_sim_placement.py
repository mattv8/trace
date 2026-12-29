import json
import runpy
import shutil
from pathlib import Path

import pytest

from tracecad.sim import service
from tracecad.sim.placement import place

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
# What a reader of the garage schematic expects: the connector feeds USB, the bridge ends its lines, the module takes 3V3.
EXPECTED = {
    "ACC_IN": ("J1", 1), "USB_DTR": ("U4", 1), "USB_RTS": ("U4", 1), "GPIO25": ("U1", 1), "GPIO27": ("U1", 1), "GPIO32": ("U1", 1),
    "DOOR_A": ("J2", 1), "LIGHT_A": ("J2", 1), "LOCK_A": ("J2", 1), "DOOR_B": ("J2", 1), "LIGHT_B": ("J2", 1), "LOCK_B": ("J2", 1),
    "3V3": ("U1", 2), "USB_5V": ("J3", 2), "USB_DP": ("U4", 3), "USB_DM": ("U4", 3), "UART_RX": ("U1", 2), "UART_TX": ("U1", 2),
}


def example(name):
    return json.loads((EXAMPLES / name).read_text())


@pytest.fixture(scope="module")
def garage():
    return runpy.run_path(str(EXAMPLES / "garage-controller/simulation/loader.py"))["load_design"]()


def by_id(design, settings=None, overrides=None):
    return {item.id: item for item in place(design, settings or {}, overrides or {})}


def test_every_driven_or_loaded_garage_net_is_placed(garage):
    placed = place(garage, {"bench": "startup"}, {})
    assert {item.net: (item.pads[0][0], len(item.candidates)) for item in placed} == EXPECTED
    assert {item.chosen for item in placed if len(item.candidates) == 1} == {"only"}
    assert {item.chosen for item in placed if len(item.candidates) > 1} == {"automatic"}
    assert sum(len(item.candidates) == 1 for item in placed) == 12


def test_pads_of_one_part_on_one_net_are_one_contact(garage):
    items = by_id(garage, {"bench": "startup"})
    assert items["source:usb"].pads == (("J3", "A4"), ("J3", "A9"), ("J3", "B4"), ("J3", "B9"))
    assert items["source:accessory"].return_pads == (("J1", "2"),)
    assert items["source:panel-door"].return_pads == (("J2", "2"),)


def test_an_override_moves_an_item_with_its_return(garage):
    settings = {"bench": "startup"}
    [load] = [item.id for item in place(garage, settings, {}) if item.net == "3V3"]
    moved = by_id(garage, settings, {load: ("U4", "6")})[load]
    assert (moved.chosen, moved.pads) == ("override", (("U4", "5"), ("U4", "6"), ("U4", "7")))
    assert {ref for ref, _ in moved.return_pads} == {"U4"}
    assert ("U1", "3") in moved.candidates
    for wrong in ({"load:none": ("U1", "3")}, {load: ("U1", "1")}, {load: ("U9", "1")}):
        with pytest.raises(ValueError, match="^PLACEMENT: "):
            place(garage, settings, wrong)


def test_copper_and_bench_name_pads():
    items = by_id(example("interconnect/plane-feed/design.json"))
    assert (items["source:supply"].chosen, items["source:supply"].pads) == ("copper", (("J1", "1"),))
    assert (items["load:device"].chosen, items["load:device"].pads) == ("bench", (("J2", "1"),))
    assert items["load:device"].return_pads == (("J2", "2"),)


def test_an_override_cannot_contradict_the_circuit_that_was_solved():
    design = example("interconnect/plane-feed/design.json")
    items = by_id(design)
    for name, pin in (("load:device", ("J1", "1")), ("source:supply", ("J2", "1")), ("source:supply", ("C1", "1"))):
        assert pin not in items[name].candidates
        with pytest.raises(ValueError, match="^PLACEMENT: .*" + ("bench" if name.startswith("load") else "copper model")):
            place(design, {}, {name: pin})
    for name, item in items.items():
        assert by_id(design, overrides={name: item.pads[0]})[name] == item


def test_pin_names_mark_supplier_and_consumer():
    items = by_id(example("power-transients/coin-cell-beacon.json"))
    assert items["source:cell"].pads == (("J1", "1"),)
    assert items["load:radio"].pads == (("J2", "1"),)


def test_a_driver_connects_its_output_and_its_supply():
    items = by_id(example("coupling/pump.json"))
    assert (items["driver:float"].net, items["driver:float:supply"].net) == ("LEVEL", "3V3")
    assert items["driver:float"].kind == items["driver:float:supply"].kind == "driver"


def test_an_item_without_a_boundary_pad_and_with_a_far_return_takes_the_nearest_part():
    design = {"components": [
        {"ref": "R1", "value": "1k", "x": 0, "y": 0, "pins": {"1": "A", "2": "B"}},
        {"ref": "R2", "value": "1k", "x": 50, "y": 0, "pins": {"1": "B", "2": "GND"}},
        {"ref": "R3", "value": "1k", "x": 10, "y": 0, "pins": {"1": "B", "2": "GND"}}],
        "simulation_spec": {"version": 1, "ground": "GND",
                            "bindings": {ref: {"model": "resistor", "pin_map": {"p": "1", "n": "2"}} for ref in ("R1", "R2", "R3")},
                            "testbenches": [{"id": "b", "analysis": "op", "sources": [{"id": "s", "net": "A", "kind": "dc", "value": 1}],
                                             "probes": [{"id": "a", "kind": "voltage", "net": "A"}]}]}}
    [source] = place(design, {}, {})
    assert (source.pads, source.return_pads, source.chosen) == ((("R1", "1"),), (("R3", "2"),), "only")


def test_a_generator_sits_where_the_settings_say():
    design = example("amplifier/design.json")
    settings = {"bench": "operating-point", "gen_wave": "dc", "gen_level": 1.0, "gen_net": "IN", "gen_replaces": "signal"}
    items = by_id(design, settings)
    assert "source:signal" not in items
    assert (items["generator"].kind, items["generator"].chosen, items["generator"].pads) == ("generator", "only", (("J2", "1"),))
    named = by_id(design, {**settings, "gen_ref": "J2", "gen_pad": "1"})
    assert named["generator"].chosen == "bench"


def test_automatic_placement_keeps_unbound_test_pads_as_contacts():
    design = {"components": [
        {"ref": "R1", "value": "1k", "pins": {"1": "IN", "2": "GND"}},
        {"ref": "TP10", "assembly": "board-only", "pins": {"1": "IN"}},
        {"ref": "TP2", "assembly": "board-only", "pins": {"1": "IN"}}],
        "simulation_spec": {"version": 1, "ground": "GND",
                            "bindings": {"R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}},
                            "testbenches": [{"id": "b", "analysis": "op",
                                             "sources": [{"id": "feed", "net": "IN", "kind": "dc", "value": 1}],
                                             "probes": [{"id": "in", "kind": "voltage", "net": "IN"}]}]}}
    [source] = place(design, {}, {})
    assert (source.chosen, source.pads) == ("automatic", (("TP2", "1"),))
    assert source.candidates == (("TP2", "1"), ("TP10", "1"), ("R1", "1"))
    assert source.return_pads == (("R1", "2"),)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_generator_can_drive_a_board_only_test_pad_and_still_warn_about_chips():
    design = example("amplifier/design.json")
    design["components"] += [
        {"ref": "TP1", "assembly": "board-only", "pins": {"1": "IN"}},
        {"ref": "U99", "pins": {"7": "IN"}},
    ]
    design["simulation_spec"]["bindings"]["U99"] = {"model": "port", "pin_map": {"io": "7"}}
    settings = {"bench": "operating-point", "gen_wave": "dc", "gen_level": 1.0, "gen_replaces": "signal",
                "gen_net": "IN", "gen_ref": "TP1", "gen_pad": "1"}
    report = service.run(design, settings)
    assert report["status"] == "simulated", report["diagnostics"]
    assert (report["generator"]["ref"], report["generator"]["pad"]) == ("TP1", "1")
    assert [notice["ref"] for notice in report["diagnostics"] if notice["code"] == "GENERATOR_UNMODELED_DRIVER"] == ["U99"]
