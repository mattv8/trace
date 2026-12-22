import pytest

from tracecad.sim.backends import digital


def fixture(kind="not", roles=None, **settings):
    roles = roles or {"a": "a", "out": "out"}
    design = {
        "components": [{"ref": "U1", "pins": {pad: pad for pad in roles.values()}}],
        "simulation_spec": {"bindings": {"U1": {"model": "digital", "pin_map": roles}}},
    }
    gate = {"ref": "U1", "kind": kind, "delay_s": 1.0, "vil": 0.3,
            "vih": 0.7, "resistance_ohm": 100.0, **settings}
    bench = {"duration_s": 10.0, "digital": {"gates": [gate], "events": []},
             "probes": [{"id": "out", "kind": "logic", "net": "out"}]}
    return design, bench


def event(net, time, level):
    return {"net": net, "time_s": time, "level": level}


def values_at(wave, time):
    return wave["traces"][0]["values"][wave["x"].index(time)]


def test_not_delay_and_undriven():
    design, bench = fixture()
    bench["digital"]["events"] = [event("a", 0, "0"), event("a", 3, "1")]
    wave = digital.run(design, bench, {})
    assert values_at(wave, 1) == 1
    assert values_at(wave, 4) == 0


def test_conflict_and_release():
    design, bench = fixture("tristate", {"a": "a", "b": "b", "out": "out"})
    bench["digital"]["events"] = [event("a", 0, "1"), event("b", 0, "1"),
                                  event("out", 2, "0"), event("out", 4, "Z"),
                                  event("b", 6, "0")]
    wave = digital.run(design, bench, {})
    assert values_at(wave, 2) == -1
    assert values_at(wave, 4) == 1
    assert values_at(wave, 7) == -2


def test_dff_reset_and_setup_hold_violations():
    design, bench = fixture("dff", {"d": "d", "clk": "clk", "reset": "reset", "out": "out"},
                            setup_s=0.5, hold_s=0.5)
    bench["digital"]["events"] = [
        event("reset", 0, "1"), event("clk", 0, "0"), event("d", 0, "1"),
        event("reset", 2, "0"), event("clk", 3, "1"), event("clk", 4, "0"),
        event("d", 4.75, "0"), event("clk", 5, "1"), event("clk", 6, "0"),
        event("clk", 7, "1"), event("d", 7.25, "1"),
        event("clk", 8, "0"), event("clk", 9, "1"),
    ]
    wave = digital.run(design, bench, {})
    assert values_at(wave, 1) == 0
    assert values_at(wave, 4) == 1
    assert values_at(wave, 6) == -1
    assert values_at(wave, 8.25) == -1
    assert values_at(wave, 10) == 1


def test_rejects_missing_role_and_non_digital_binding():
    design, bench = fixture()
    design["simulation_spec"]["bindings"]["U1"]["pin_map"].pop("a")
    with pytest.raises(ValueError):
        digital.run(design, bench, {})
    design, bench = fixture()
    design["simulation_spec"]["bindings"]["U1"]["model"] = "resistor"
    with pytest.raises(ValueError):
        digital.run(design, bench, {})


@pytest.mark.parametrize(("kind", "a", "b", "expected"), [
    ("and", "0", "X", 0), ("or", "1", "Z", 1), ("xor", "1", "X", -1),
    ("open_drain", "1", None, -2), ("open_drain", "0", None, 0),
])
def test_gate_four_state_rules(kind, a, b, expected):
    roles = {"a": "a", "out": "out"}
    if b is not None:
        roles["b"] = "b"
    design, bench = fixture(kind, roles)
    bench["digital"]["events"] = [event("a", 0, a)]
    if b is not None:
        bench["digital"]["events"].append(event("b", 0, b))
    assert values_at(digital.run(design, bench, {}), 1) == expected


def test_rejects_excessive_events():
    design, bench = fixture()
    bench["digital"]["events"] = [event("a", 0, "0")] * 10_001
    with pytest.raises(ValueError, match="limit"):
        digital.run(design, bench, {})


@pytest.mark.parametrize("invalid", ["missing_role", "probe", "duplicate", "late",
                                    "negative", "temperature", "extra_role"])
def test_preflight_rejects_invalid_request(invalid):
    design, bench = fixture()
    corner = {}
    if invalid == "missing_role":
        del design["simulation_spec"]["bindings"]["U1"]["pin_map"]["a"]
    elif invalid == "probe":
        bench["probes"][0]["kind"] = "voltage"
    elif invalid == "duplicate":
        bench["digital"]["events"] = [event("a", 0, "0"), event("a", 0, "1")]
    elif invalid == "late":
        bench["digital"]["events"] = [event("a", 11, "0")]
    elif invalid == "negative":
        bench["digital"]["events"] = [event("a", -1, "0")]
    elif invalid == "temperature":
        corner = {"temperature_c": 25.0}
    else:
        design["simulation_spec"]["bindings"]["U1"]["pin_map"]["clk"] = "clk"
    with pytest.raises(ValueError):
        digital.validate(design, bench, corner)
    with pytest.raises(ValueError):
        digital.run(design, bench, corner)


def test_preflight_allows_ignored_rail_roles_and_returns_none():
    design, bench = fixture(roles={"a": "a", "out": "out", "vp": "vp", "vn": "vn"})
    assert digital.validate(design, bench, {}) is None


def test_samples_multiple_probes_at_each_event_time():
    design, bench = fixture()
    bench["probes"].append({"id": "input", "kind": "logic", "net": "a"})
    bench["digital"]["events"] = [event("a", 0, "0"), event("a", 3, "1")]
    wave = digital.run(design, bench, {})
    assert wave["traces"][0]["values"] == [-1, 1, 1, 0, 0]
    assert wave["traces"][1]["values"] == [0, 0, 1, 1, 1]
    assert len(wave["x"]) == len(wave["traces"][0]["values"])
