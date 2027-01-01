import json
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from shutil import which

import pytest
from recorded import plot
from test_interconnect import ENTRY
from test_usb_charging import charging_board

from tracecad.sim import models, record, service, tools
from tracecad.sim.compiler import assemble
from tracecad.sim.connectivity import resolve_elements
from tracecad.store import Store

V1 = "6ce3d6ec7bd17f8d13154b84750997836b6998da3f5d45470b9524a80d24484a"
requires_ngspice = pytest.mark.skipif(not which("ngspice"), reason="requires ngspice")


def test_bq_iterm_explicitly_open_in_latest_release():
    board = charging_board(0, 1000)
    charger = next(part for part in board["components"] if part["ref"] == "U2")
    charger["pins"]["15"] = ""
    binding = board["simulation_spec"]["bindings"]["U2"]
    model = models.resolve(charger, binding)
    assert model["optional_open"] == ["iterm"]
    element = next(part for part in resolve_elements(board, {}) if part.ref == "U2")
    assert element.nodes[14] not in ("0", *[str(n) for n in range(1, 100)])


def test_bq_v1_does_not_accept_open_iterm():
    board = charging_board(0, 1000)
    charger = next(part for part in board["components"] if part["ref"] == "U2")
    charger["pins"]["15"] = ""
    binding = board["simulation_spec"]["bindings"]["U2"]
    binding["digest"] = V1
    with pytest.raises(ValueError):
        models.resolve(charger, binding)


@requires_ngspice
def test_open_terminal_is_not_a_recorded_board_pad(tmp_path):
    board = charging_board(0, 1000)
    charger = next(part for part in board["components"] if part["ref"] == "U2")
    charger["pins"]["15"] = ""
    settings = {"bench": "recover"}
    whole, proof = plot(board, settings, tmp_path)
    found = record.read(board, settings, whole, proof)
    assert ("U2", "15") not in found.pads
    assert any("15" in item["message"] and "iterm" in item["message"]
               for item in service._inspect(board, None, None)["diagnostics"])


@pytest.mark.parametrize("change", ["missing_pad", "null_pad", "missing_mapping", "other_open", "wrong_pad", "duplicate_pad"])
def test_only_the_explicitly_present_iterm_pad_may_be_open(change):
    board = charging_board(0, 1000)
    charger = next(part for part in board["components"] if part["ref"] == "U2")
    binding = board["simulation_spec"]["bindings"]["U2"]
    charger["pins"]["15"] = ""
    if change == "missing_pad":
        del charger["pins"]["15"]
    elif change == "null_pad":
        charger["pins"]["15"] = None
    elif change == "missing_mapping":
        del binding["pin_map"]["iterm"]
    elif change == "other_open":
        charger["pins"]["14"] = ""
    elif change == "wrong_pad":
        binding["pin_map"]["iterm"], binding["pin_map"]["tmr"] = "14", "15"
    else:
        binding["pin_map"]["iterm"] = "14"
    with pytest.raises(ValueError):
        models.resolve(charger, binding)


def test_pinned_release_keeps_its_manifest_and_connected_deck():
    board = charging_board(0, 1000)
    charger = next(part for part in board["components"] if part["ref"] == "U2")
    binding = board["simulation_spec"]["bindings"]["U2"]
    current = models.resolve(charger, binding)
    binding["digest"] = V1
    old = models.resolve(charger, binding)
    assert old["digest"] == V1 and old["version"] == "1"
    assert "optional_open" not in old and current["optional_open"] == ["iterm"]
    deck = service._compile(board, {"bench": "recover"})[2]["deck"]
    assert sha256(deck.encode()).hexdigest() == "2a8dd3954a8ac458aae12782883ec162f6890cabe119a86c983b513e5eb33f54"


def test_multiple_open_terminals_have_distinct_private_nodes():
    board = charging_board(0, 1000)
    charger = next(part for part in board["components"] if part["ref"] == "U2")
    charger["pins"]["15"] = ""
    other = deepcopy(charger)
    other["ref"] = "U3"
    board["components"].append(other)
    board["simulation_spec"]["bindings"]["U3"] = deepcopy(board["simulation_spec"]["bindings"]["U2"])
    elements = {part.ref: part for part in resolve_elements(board, {})}
    assert elements["U2"].nodes[14] != elements["U3"].nodes[14]
    case = service.prepare(board, {"bench": "recover"})
    deck = assemble(case.design, case.bench, case.corner).compiled["deck"]
    for ref in ("U2", "U3"):
        assert any(elements[ref].nodes[14] in line and "1g" in line for line in deck.splitlines())


@requires_ngspice
def test_open_terminal_survives_interconnect_and_remains_private(tmp_path):
    board = charging_board(0, 1000)
    charger = next(part for part in board["components"] if part["ref"] == "U2")
    charger["pins"]["15"] = ""
    entry = deepcopy(ENTRY)
    entry.update(net="SYS", return_net="GND", terminals=[
        {"node": "supply", "ref": "U2", "pad": "10"},
        {"node": "near", "ref": "R7", "pad": "1"},
        {"node": "far", "ref": "C_SYS", "pad": "1"},
    ])
    board["simulation_spec"]["interconnect"] = [entry]
    case = service.prepare(board, {"bench": "recover"})
    circuit = assemble(case.design, case.bench, case.corner)
    part = next(part for part in circuit.parts if part.ref == "U2")
    private = part.nodes[14]
    assert private not in circuit.located.values()
    assert part.nodes[9] == circuit.wiring.pins["U2", "10"]
    assert any(private in line and "1g" in line for line in circuit.compiled["deck"].splitlines())
    whole, proof = plot(board, {"bench": "recover"}, tmp_path)
    found = record.read(board, {"bench": "recover"}, whole, proof)
    assert ("U2", "15") not in found.pads
    assert ("U2", "10") in found.pads


@pytest.mark.parametrize("limit", ["iterm-vss", "vss-iterm"])
def test_open_terminal_cannot_have_a_voltage_operating_limit(limit):
    board = charging_board(0, 1000)
    charger = next(part for part in board["components"] if part["ref"] == "U2")
    binding = board["simulation_spec"]["bindings"]["U2"]
    binding["operating_limits"] = {limit: [-1.0, 1.0]}
    assert models.resolve(charger, binding)["operating_limits"] == binding["operating_limits"]
    charger["pins"]["15"] = ""
    with pytest.raises(ValueError, match="iterm.*open"):
        models.resolve(charger, binding)


def test_v2_binding_coverage_error_explains_optional_pads():
    board = charging_board(0, 1000)
    charger = next(part for part in board["components"] if part["ref"] == "U2")
    charger["pins"]["14"] = ""
    with pytest.raises(ValueError, match="iterm.*15"):
        models.resolve(charger, board["simulation_spec"]["bindings"]["U2"])


def test_open_terminal_through_public_store_and_inspection(tmp_path):
    path = Path(__file__).resolve().parents[1] / "examples" / "usb-charging.json"
    design = json.loads(path.read_text())
    charger = next(part for part in design["components"] if part["ref"] == "U2")
    charger["pins"]["15"] = ""
    spec = design.pop("simulation_spec")
    store = Store(tmp_path)
    initial = store.save(design, None)["revision"]
    result = tools.testbench_apply(store, design["name"], initial, spec)
    saved = store.inspect(design["name"], result["revision"])
    binding = saved["design"]["simulation_spec"]["bindings"]["U2"]
    assert saved["revision"] == result["revision"] != initial
    assert binding["digest"] == models.inspect("bq24074")["digest"]
    assert binding["pin_map"]["iterm"] == "15"
    report = tools.inspect_design(store, design["name"], result["revision"])
    diagnostic, = [item for item in report["diagnostics"] if item["code"] == "OPEN_TERMINAL"]
    assert diagnostic["ref"] == "U2"
    assert all(text in diagnostic["message"] for text in ("15", "iterm", "no termination is simulated"))
