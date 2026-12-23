import hashlib

import pytest

from tracecad.sim.compiler import compile_circuit
from tracecad.sim.models import inspect, resolve


@pytest.mark.parametrize(("name", "old_digest"), [
    ("lmr36510a", "31bc72b13b643a90c9771b97f254275ba59e14afdddee34af8adf55b47b8f841"),
    ("tps2116", "f7c056836bd87e356bbc113f0997320f8af99f5ac674e26b6de98dc90a03bb5e"),
])
def test_saved_binding_resolves_original_version(name, old_digest):
    current = inspect(name)
    component = {"mpn": current["mpn"], "footprint": current["footprint"],
                 "pins": {pad: f"net{pad}" for pad in current["pin_map"].values()}}
    saved = {"model": name, "pin_map": current["pin_map"], "digest": old_digest}
    old = resolve(component, saved)
    assert old["digest"] == old_digest
    assert old["version"] == "1"
    assert current["version"] == "2"
    assert current["digest"] != old_digest
    with pytest.raises(ValueError, match="digest mismatch"):
        resolve(component, {**saved, "digest": "0" * 64})
    invalid_pins = dict(saved["pin_map"])
    first, second = list(invalid_pins)[:2]
    invalid_pins[first], invalid_pins[second] = invalid_pins[second], invalid_pins[first]
    with pytest.raises(ValueError, match="pin mapping"):
        resolve(component, {**saved, "pin_map": invalid_pins})


def test_persisted_spec_compiles_original_models():
    design = {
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
                   "digest": "31bc72b13b643a90c9771b97f254275ba59e14afdddee34af8adf55b47b8f841",
                   "pin_map": {"pgnd": "1", "vin": "2", "en": "3", "pg": "4", "fb": "5",
                               "vcc": "6", "boot": "7", "sw": "8", "gnd": "9"}},
            "U2": {"model": "tps2116",
                   "digest": "f7c056836bd87e356bbc113f0997320f8af99f5ac674e26b6de98dc90a03bb5e",
                   "pin_map": {"gnd": "1", "out1": "2", "in1": "3", "pr1": "4", "mode": "5",
                               "in2": "6", "out2": "7"}},
        }},
    }
    bench = {"analysis": "op", "sources": [], "loads": [], "probes": [{"kind": "voltage", "net": "OUT"}]}
    result = compile_circuit(design, bench, {})
    assert hashlib.sha256(result["deck"].encode()).hexdigest() == (
        "1df5c82c55c042eb2cf52414a5350d6ff4394c75e0607d2ae0391721b36acf0a"
    )
    assert "sbuckuvz0" not in result["deck"]
    assert "tanh(32*" in result["deck"]
    assert "bmuxpz1" in result["deck"]
    assert "min(max((v(" not in result["deck"]
    assert all(model["version"] == "1" for model in result["models"].values())
