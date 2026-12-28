import hashlib

import pytest

from tracecad.sim import service
from tracecad.sim.compiler import compile_circuit
from tracecad.sim.devices import DEVICES, known_fault, versions
from tracecad.sim.models import inspect, resolve


def test_every_release_since_results_name_their_models_says_so():
    """Otherwise the search for the versions behind an older result would try combinations that never existed."""
    unnamed = {name: [version for version, entry in versions(name).items() if not entry.get("named_in_results")] for name in DEVICES}
    assert {name: found[-1] for name, found in unnamed.items() if found} == {
        "aqy212sx": "2", "ss110": "1", "smaj33a": "2", "fuse0466": "2", "lmr36510a": "3", "lmr36510a_switching": "1",
        "buck_averaged": "1", "buck_switching": "1", "power_mux": "1", "thermal_fuse": "1", "tvs": "1", "tps2116": "3",
        "ap2112": "1", "tlv803ea29": "2", "tps3808g01": "2"}


@pytest.mark.parametrize(("name", "version", "old_digest"), [
    ("lmr36510a", "1", "31bc72b13b643a90c9771b97f254275ba59e14afdddee34af8adf55b47b8f841"),
    ("lmr36510a", "2", "d412cf755438f6ffcadc7e2c03f1558c207eac08426e8911d33ce815ac2d59a0"),
    ("lmr36510a", "3", "2bbcb5b69cff540779bbf223ab410e67180cb5d5ad874ae20709c0d7879aa464"),
    ("lmr36510a", "4", "13ef4b0e67cf421eb2d63120d2548e7da7c3d12b8d3a40236cef1f8a2a1a7459"),
    ("lmr36510a_switching", "1", "edebb8d5d2a0dfc91bd330f0d4c7bc3c5e478995725a992110fa4e953b2d667c"),
    ("lmr36510a_switching", "2", "92f865df5e5791e7c6c9661ad08a3ed44c56f4194f6ccb49af53b09150c9a612"),
    ("tps2116", "1", "f7c056836bd87e356bbc113f0997320f8af99f5ac674e26b6de98dc90a03bb5e"),
    ("tps2116", "2", "6cce08bc9ca4fad9a754f6ac75f6fcaa29a6e27d610fdd9a96fdee29625799ec"),
])
def test_saved_binding_resolves_original_version(name, version, old_digest):
    current = inspect(name)
    component = {"mpn": current["mpn"], "footprint": current["footprint"],
                 "pins": {pad: f"net{pad}" for pad in current["pin_map"].values()}}
    saved = {"model": name, "pin_map": current["pin_map"], "digest": old_digest}
    old = resolve(component, saved)
    assert old["digest"] == old_digest
    assert old["version"] == version
    assert current["version"] == list(versions(name))[-1]
    assert (current["digest"] == old_digest) == (current["version"] == version)
    with pytest.raises(ValueError, match="digest mismatch"):
        resolve(component, {**saved, "digest": "0" * 64})
    invalid_pins = dict(saved["pin_map"])
    first, second = list(invalid_pins)[:2]
    invalid_pins[first], invalid_pins[second] = invalid_pins[second], invalid_pins[first]
    with pytest.raises(ValueError, match="pin mapping"):
        resolve(component, {**saved, "pin_map": invalid_pins})


def _power_design(buck_digest: str, mux_digest: str) -> dict:
    return {
        "components": [
            {"ref": "U1", "mpn": "LMR36510ADDAR",
             "footprint": "Package_SO:Texas_HTSOP-8-1EP_3.9x4.9mm_P1.27mm_EP2.95x4.9mm_Mask2.4x3.1mm_ThermalVias",
             "pins": {"1": "GND", "2": "VIN", "3": "VIN", "4": "GND", "5": "FB",
                      "6": "GND", "7": "SW", "8": "SW", "9": "GND"}},
            {"ref": "U2", "mpn": "TPS2116DRLR", "footprint": "Package_TO_SOT_SMD:SOT-583-8",
             "pins": {"1": "GND", "2": "OUT", "3": "VIN", "4": "FB",
                      "5": "VIN", "6": "ALT", "7": "OUT"}},
        ],
        "simulation_spec": {"ground": "GND", "bindings": {
            "U1": {"model": "lmr36510a",
                   "digest": buck_digest,
                   "pin_map": {"pgnd": "1", "vin": "2", "en": "3", "pg": "4", "fb": "5",
                               "vcc": "6", "boot": "7", "sw": "8", "gnd": "9"}},
            "U2": {"model": "tps2116",
                   "digest": mux_digest,
                   "pin_map": {"gnd": "1", "out1": "2", "in1": "3", "pr1": "4", "mode": "5",
                               "in2": "6", "out2": "7"}},
        }},
    }


POWER_BENCH = {"analysis": "op", "sources": [], "loads": [], "probes": [{"kind": "voltage", "net": "OUT"}]}


def test_persisted_spec_compiles_original_models():
    design = _power_design("31bc72b13b643a90c9771b97f254275ba59e14afdddee34af8adf55b47b8f841",
                           "f7c056836bd87e356bbc113f0997320f8af99f5ac674e26b6de98dc90a03bb5e")
    result = compile_circuit(design, POWER_BENCH, {})
    assert hashlib.sha256(result["deck"].encode()).hexdigest() == (
        "1df5c82c55c042eb2cf52414a5350d6ff4394c75e0607d2ae0391721b36acf0a"
    )
    assert "sbuckuvz0" not in result["deck"]
    assert "tanh(32*" in result["deck"]
    assert "bmuxpz1" in result["deck"]
    assert "min(max((v(" not in result["deck"]
    assert all(model["version"] == "1" for model in result["models"].values())


def test_persisted_spec_compiles_second_version_models():
    design = _power_design("d412cf755438f6ffcadc7e2c03f1558c207eac08426e8911d33ce815ac2d59a0",
                           "6cce08bc9ca4fad9a754f6ac75f6fcaa29a6e27d610fdd9a96fdee29625799ec")
    result = compile_circuit(design, POWER_BENCH, {})
    assert hashlib.sha256(result["deck"].encode()).hexdigest() == (
        "9b9b6f649b26470292f7e93ddfd57fcc6503ea0a891eaa619449778250d10197"
    )
    assert all(model["version"] == "2" for model in result["models"].values())


@pytest.mark.parametrize(("notes", "expected"), [
    ({}, None),
    ({"known_fault": "It can stay off.", "cured_by": "3"}, "It can stay off. Version 3 cures it."),
    ({"known_fault": "It can stay off.", "cured_by": None}, "It can stay off. No released version cures it yet."),
])
def test_a_known_fault_names_the_version_that_cures_it(monkeypatch, notes, expected):
    released = versions("tps2116")
    entry = {key: value for key, value in released["1"].items() if key not in ("known_fault", "cured_by")}
    monkeypatch.setitem(released, "1", entry | notes)
    assert known_fault("tps2116", "1") == expected


def test_the_author_of_a_fault_note_names_a_later_version_without_one():
    """A missing note does not prove a cure, so the note itself names it, or None if there is no cure yet."""
    noted = [(name, version, entry) for name in DEVICES for version, entry in versions(name).items() if "known_fault" in entry]
    assert noted
    for name, version, entry in noted:
        cure, released = entry["cured_by"], list(versions(name))
        assert cure is None or released.index(cure) > released.index(version), (name, version)
        assert cure is None or "known_fault" not in versions(name)[cure], (name, version)


def test_a_design_that_pins_a_faulty_version_is_told_and_its_circuit_stays_the_same(monkeypatch):
    design = _power_design("31bc72b13b643a90c9771b97f254275ba59e14afdddee34af8adf55b47b8f841",
                           "f7c056836bd87e356bbc113f0997320f8af99f5ac674e26b6de98dc90a03bb5e")
    second = design["components"][1]
    design["components"].append({**second, "ref": "U3"})
    design["simulation_spec"]["bindings"]["U3"] = design["simulation_spec"]["bindings"]["U2"]
    design["simulation_spec"] |= {"version": 1, "testbenches": [
        {**POWER_BENCH, "id": "idle", "probes": [{"id": "out", "kind": "voltage", "net": "OUT"}]}]}
    released = versions("tps2116")
    monkeypatch.setitem(released, "1", {key: value for key, value in released["1"].items() if key != "known_fault"})
    before = service.compile_report(design, {})
    monkeypatch.setitem(released, "1", released["1"] | {"known_fault": "It can stay off.", "cured_by": "3"})
    after = service.compile_report(design, {})
    assert before["status"] == after["status"] == "compiled"
    assert (after["compiled_sha256"], after["models"]) == (before["compiled_sha256"], before["models"])
    told = [item for item in after["diagnostics"] if item["code"] == "KNOWN_FAULT"]
    faults = [(item["ref"], item["message"]) for item in told if "tps2116" in item["message"]]
    assert faults == [(ref, f"{ref}: tps2116 version 1: It can stay off. Version 3 cures it.") for ref in ("U2", "U3")]
    assert not any("tps2116" in item["message"] for item in before["diagnostics"] if item["code"] == "KNOWN_FAULT")
