import pytest

from tracecad.cli import example
from tracecad.sim import models, service, tools

DEVICES = {
    "K1": "aqy212sx", "F1": "fuse0466", "D10": "ss110", "D11": "smaj33a",
    "U2": "lmr36510a", "U3": "tps2116", "U5": "ap2112", "U6": "tlv803ea29",
}


@pytest.mark.parametrize(("ref", "model"), DEVICES.items())
def test_device_discovery_exposes_exact_pinout_and_exploratory_scope(ref, model):
    component = next(c for c in example("garage-controller")["components"] if c["ref"] == ref)
    manifest = tools.model_inspect(model, hosted=True)
    assert manifest in tools.model_search(component["mpn"], hosted=True)
    assert manifest["manufacturer"] and manifest["footprint"] == component["footprint"]
    assert manifest["characterization"] and manifest["currents"]
    assert not manifest["verified"] and not manifest["qualification_eligible"]
    assert manifest["effects"] == (["op", "tran", "ac"] if model == "lmr36510a" else ["op", "tran"])
    binding = {"model": model, "pin_map": manifest["pin_map"], "digest": manifest["digest"]}
    design = {"components": [component], "simulation_spec": {"bindings": {ref: binding}}}
    assert service.inspect_design(design)["models"][0]["fidelity"] == "behavioral"
    with pytest.raises(ValueError, match="MPN"):
        models.resolve({**component, "mpn": "substitute"}, binding)
    with pytest.raises(ValueError, match="footprint"):
        models.resolve({**component, "footprint": "other-package"}, binding)
    reversed_pins = dict(zip(manifest["terminals"], reversed(manifest["pin_map"].values()), strict=True))
    with pytest.raises(ValueError, match="pin mapping"):
        models.resolve(component, {**binding, "pin_map": reversed_pins})
    with pytest.raises(ValueError, match="digest"):
        models.resolve(component, {**binding, "digest": "0" * 64})


def test_relays_cannot_claim_ac_characterization():
    relay = next(c for c in example("garage-controller")["components"] if c["ref"] == "K1")
    bench = {"id": "frequency", "analysis": "ac", "probes": [{"id": "v", "kind": "voltage", "net": "DOOR_LED"}]}
    bench["sweep"] = {"start": 1, "stop": 100, "points": 10}
    binding = {"model": "aqy212sx", "pin_map": models.inspect("aqy212sx")["pin_map"]}
    spec = {"version": 1, "ground": "GND", "bindings": {"K1": binding}, "testbenches": [bench]}
    report = service.compile_report({"components": [relay], "simulation_spec": spec}, {})
    assert report["status"] == "unavailable"
    assert "unsupported" in report["limitations"][0].lower()
