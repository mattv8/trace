"""A run in which a packaged part leaves the limits that its design states is refused."""

import json
import shutil

import pytest
from power_transients_reference import circuit, part, voltage

from tracecad.sim import models, service, tools
from tracecad.sim.contracts import Binding
from tracecad.sim.devices import DEVICES
from tracecad.sim.operating_limits import beyond, keeps_temperature
from tracecad.sim.study.engine import Execution, run_study
from tracecad.sim.study.testbench import bench_problem

MODEL = "tps389001dser"
LIMITS = {"vdd-gnd": [-0.3, 3.6], "sense-gnd": [-0.3, 1.6], "reset-gnd": [-0.3, 3.6], "sink": [-1e-6, 1e-3]}
requires_ngspice = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")


def supervised(limits: dict | None, *, corner: dict | None = None, **solver) -> dict:
    """A supervisor on a 3.3 V rail that dips to 2.6 V, so that RESET falls and sinks the pull-up."""
    parts = {"U7": part(MODEL, sense="SENSE", gnd="GND", mr="RAIL", vdd="RAIL", ct="CT", reset="EN"),
             "R1": part("resistor", "170k", p="RAIL", n="SENSE"), "R2": part("resistor", "100k", p="SENSE", n="GND"),
             "R3": part("resistor", "47k", p="RAIL", n="EN"), "C1": part("capacitor", "4.7n", p="CT", n="GND")}
    dip = [[0, 3.3], [0.002, 3.3], [0.004, 2.6], [0.006, 2.6], [0.007, 3.3], [0.02, 3.3]]
    design = circuit(parts, {"duration_s": 0.02, "step_s": 2e-5, "solver": solver, "probes": [voltage("EN"), voltage("RAIL")],
                             "sources": [{"id": "rail", "net": "RAIL", "kind": "pwl", "value": 3.3, "points": dip}],
                             **({"corners": [{"id": "c", **corner}]} if corner else {})})
    if limits is not None:
        design["simulation_spec"]["bindings"]["U7"]["operating_limits"] = limits
    return design


def refusal(design: dict) -> str:
    report = service.run(design, {})
    assert report["status"] == "unavailable" and not report["traces"], report["status"]
    assert report["diagnostics"][-1]["code"] == "OPERATING_LIMITS"
    return report["diagnostics"][-1]["message"]


@requires_ngspice
@pytest.mark.parametrize("solver", [{}, {"method": "gear"}, {"reltol": 1e-6}, {"record_from_s": 0.015}],
                         ids=["trap", "gear", "tight", "late recording"])
@pytest.mark.parametrize(("name", "limits", "text"), [
    ("vdd-gnd", [2.8, 3.6], "the voltage vdd-gnd leaves its operating limits, 2.8 to 3.6 V"),
    ("vdd-gnd", [-0.3, 3.2], "the voltage vdd-gnd leaves its operating limits, -0.3 to 3.2 V"),
    ("reset-gnd", [1.0, 3.6], "the voltage reset-gnd leaves its operating limits, 1 to 3.6 V"),
    ("sink", [-1e-6, 3e-5], "the current sink leaves its operating limits, -1e-06 to 3e-05 A"),
])
def test_a_run_beyond_one_limit_is_refused_by_name(solver, name, limits, text):
    assert refusal(supervised(LIMITS | {name: limits}, **solver)) == (
        f"OPERATING_LIMITS: U7: {text}. The model is not characterized beyond them.")


@requires_ngspice
@pytest.mark.parametrize(("name", "limits"), [
    ("vdd-gnd", [-1e6, 3.2]), ("vdd-gnd", [-1e100, 3.2]),
    ("vdd-gnd", [2.8, 1e100]), ("sink", [-1e3, 3e-5]),
])
@pytest.mark.parametrize("solver", [{}, {"record_from_s": 0.015}], ids=["normal", "late"])
def test_a_wide_opposite_end_does_not_hide_a_violation(name, limits, solver):
    assert f"OPERATING_LIMITS: U7: the {'current' if name == 'sink' else 'voltage'} {name}" in refusal(
        supervised({name: limits}, **solver))


@requires_ngspice
def test_zero_voltage_and_low_sink_current_at_limits_are_allowed():
    design = supervised({"mr-vdd": [0, 1], "sink": [0, 1]})
    assert service.run(design, {})["status"] == "simulated"


def diode(temperature=None, *, limited=True):
    parts = {"D1": part("ss110", a="OUT", k="GND"), "R1": part("resistor", "100", p="IN", n="OUT")}
    bench = {"analysis": "op", "probes": [voltage("OUT")],
             "sources": [{"id": "in", "net": "IN", "kind": "dc", "value": 5.0, "ac": 1.0}],
             **({"corners": [{"id": "c", "temperature_c": temperature}]} if temperature is not None else {})}
    design = circuit(parts, bench)
    if limited:
        design["simulation_spec"]["bindings"]["D1"]["operating_limits"] = {"temperature_c": [24, 26]}
    return design


def shorted_diode(junction: list[float]) -> dict:
    """Both pins are on one net, so the current is exactly zero."""
    design = diode(limited=False)
    design["components"][0]["pins"]["1"] = "OUT"
    resistor = part("resistor", "1k", p="OUT", n="GND")
    design["components"].append({"ref": "R2", **resistor["component"]})
    spec = design["simulation_spec"]
    spec["bindings"]["R2"] = resistor["binding"]
    spec["bindings"]["D1"]["operating_limits"] = {"junction": junction}
    spec["testbenches"][0]["probes"].append({"id": "junction", "kind": "device_current", "ref": "D1", "observable": "junction"})
    return design


@requires_ngspice
def test_zero_current_at_a_limit_is_allowed():
    report = service.run(shorted_diode([0, 1]), {})
    assert report["status"] == "simulated"
    [trace] = [trace for trace in report["traces"] if trace["name"] == "junction"]
    assert trace["values"][0] == 0


@requires_ngspice
def test_unnamed_temperature_is_really_25_c_for_native_diode():
    def volts(temperature, limited):
        return service.solve(diode(temperature, limited=limited), {}).wave["traces"][0]["values"][0]

    implicit, explicit, warmer = volts(None, True), volts(25, True), volts(27, False)
    assert implicit == pytest.approx(explicit, abs=1e-9)
    assert abs(implicit - warmer) > 0.001


def test_reference_temperature_is_emitted_only_when_needed_and_in_ac_operating_point():
    assert ".temp " not in service._compile(diode(limited=False), {})[2]["deck"]
    parts = {"U1": part("buck_averaged", vin="VIN", gnd="GND", en="VIN", fb="FB", sw="SW"),
             "L1": part("inductor", "22u", p="SW", n="OUT"), "C1": part("capacitor", "66u", p="OUT", n="GND"),
             "R1": part("resistor", "10", p="OUT", n="GND"), "R2": part("resistor", "100k", p="OUT", n="FB"),
             "R3": part("resistor", "43.2k", p="FB", n="GND")}
    design = circuit(parts, {"analysis": "ac", "sweep": {"start": 1e3, "stop": 1e4, "points": 3}, "probes": [voltage("OUT")],
                             "sources": [{"id": "in", "net": "VIN", "kind": "dc", "value": 12.0, "ac": 1.0}]})
    design["simulation_spec"]["bindings"]["U1"]["operating_limits"] = {"temperature_c": [24, 26], "vin-gnd": [0, 15]}
    compiled = service._compile(design, {})[2]
    assert ".temp 25\n" in compiled["deck"] and ".temp 25\n" in compiled["operating_point"]


@requires_ngspice
@pytest.mark.parametrize("solver", [{}, {"method": "gear"}, {"record_from_s": 0.015}], ids=["trap", "gear", "late recording"])
def test_limits_that_hold_do_not_change_the_result(solver):
    free, limited = (service.solve(supervised(limits, **solver), {}) for limits in (None, LIMITS))
    assert free.compiled_sha256 != limited.compiled_sha256  # An approval covers the limits.
    for before, after in zip(free.wave["traces"], limited.wave["traces"], strict=True):
        assert (min(after["values"]), max(after["values"])) == pytest.approx((min(before["values"]), max(before["values"])), abs=1e-3)


@requires_ngspice
def test_a_corner_must_keep_the_temperature_that_the_limits_name():
    limits = LIMITS | {"temperature_c": [20, 30]}
    assert service.run(supervised(limits), {})["status"] == "simulated"  # Without a temperature, a part runs at 25 °C.
    assert refusal(supervised(limits, corner={"temperature_c": 85.0})) == (
        "OPERATING_LIMITS: U7: 85 °C is outside its operating limits, 20 to 30 °C. The model is not characterized beyond them.")
    assert "25 °C is outside" in refusal(supervised(LIMITS | {"temperature_c": [40, 60]}))


def test_temperature_membership_uses_reference_only_when_missing():
    assert keeps_temperature({}, 1000)
    assert keeps_temperature({"temperature_c": [24, 26]}, None)
    assert keeps_temperature({"temperature_c": [24, 26]}, 24)
    assert not keeps_temperature({"temperature_c": [24, 26]}, 27)


@requires_ngspice
def test_small_signals_are_judged_at_their_operating_point():
    parts = {"U1": part("buck_averaged", vin="VIN", gnd="GND", en="VIN", fb="FB", sw="SW"), "L1": part("inductor", "22u", p="SW", n="OUT"),
             "C1": part("capacitor", "66u", p="OUT", n="GND"), "R1": part("resistor", "10", p="OUT", n="GND"),
             "R2": part("resistor", "100k", p="OUT", n="FB"), "R3": part("resistor", "43.2k", p="FB", n="GND")}
    design = circuit(parts, {"analysis": "ac", "sweep": {"start": 1e3, "stop": 1e4, "points": 3}, "probes": [voltage("OUT")],
                             "sources": [{"id": "in", "net": "VIN", "kind": "dc", "value": 12.0, "ac": 1.0}]})
    binding = design["simulation_spec"]["bindings"]["U1"]
    binding["operating_limits"] = {"vin-gnd": [0, 15]}
    assert service.run(design, {})["status"] == "simulated"
    binding["operating_limits"] = {"vin-gnd": [0, 10]}
    assert "vin-gnd leaves" in refusal(design)


@requires_ngspice
def test_operating_point_refuses_a_part_outside_its_limits():
    design = supervised(LIMITS)
    bench = design["simulation_spec"]["testbenches"][0]
    bench.update({"analysis": "op", "sources": [{"id": "rail", "net": "RAIL", "kind": "dc", "value": 3.3}]})
    assert service.run(design, {})["status"] == "simulated"
    design["simulation_spec"]["bindings"]["U7"]["operating_limits"] = {"vdd-gnd": [0, 3.2]}
    assert "OPERATING_LIMITS: U7" in refusal(design)


@requires_ngspice
def test_study_names_the_part_outside_its_limits():
    design = supervised({"vdd-gnd": [0, 3.5]})
    spec = design["simulation_spec"]
    bench = spec["testbenches"][0]
    bench.update({"analysis": "op", "sources": [{"id": "rail", "net": "RAIL", "kind": "dc", "value": 3.3}],
                  "assertions": [{"id": "out", "requirement": "r", "probe": "RAIL", "metric": "last", "minimum": 1.0}]})
    spec["requirements"] = {"r": "test"}
    spec["studies"] = [{"id": "study", "bench": bench["id"], "one_at_a_time": {},
                        "parameters": [{"id": "supply", "unit": "V", "nominal": 3.3, "low": 3.0, "high": 4.0,
                                        "targets": [{"kind": "source", "id": "rail"}],
                                        "provenance": "assumption", "source": "invented for this test"}]}]
    report = run_study(bench_problem(design, "study"), Execution(workers=1))
    assert report.status == "incomplete"
    assert any("OPERATING_LIMITS: U7" in problem for problem in report.problems)


@requires_ngspice
def test_the_allowance_of_an_end_at_zero_belongs_to_zero_only():
    """MR is tied to VDD, so both quantities are exactly zero, just below the smallest value that is allowed."""
    assert "mr-vdd leaves its operating limits" in refusal(supervised({"mr-vdd": [5e-7, 6e-7]}))
    assert "junction leaves its operating limits" in refusal(shorted_diode([1e-13, 2e-13]))


def test_a_part_with_a_fault_does_not_use_its_limits():
    parts = {"K1": part("aqy212sx", anode="A", cathode="GND", a="X", b="GND"), "R1": part("resistor", "1k", p="A", n="X")}
    design = circuit(parts, {"duration_s": 1e-3, "step_s": 1e-5, "probes": [voltage("X")], "corners": [{"id": "stuck", "faults": {"K1": "contact_short"}}],
                             "sources": [{"id": "s", "net": "A", "kind": "dc", "value": 3.0}]})
    free = service.compile_report(design, {})
    design["simulation_spec"]["bindings"]["K1"]["operating_limits"] = {"a-b": [-1, 1]}
    limited = service.compile_report(design, {})
    assert free["status"] == limited["status"] == "compiled"


def test_a_connector_beside_a_limited_part_compiles():
    """A port has terminals but no nodes in the circuit."""
    design = supervised(LIMITS)
    design["components"].append({"ref": "J1", "value": "connector", "pins": {"1": "RAIL", "2": "GND"}})
    design["simulation_spec"]["bindings"]["J1"] = {"model": "port", "pin_map": {"out": "1", "return": "2"}}
    assert service.compile_report(design, {})["status"] == "compiled"


def test_the_order_in_the_design_does_not_matter_and_absent_limits_leave_no_trace():
    straight, reverse = (service.compile_report(supervised(dict(items)), {})["compiled_sha256"]
                         for items in (LIMITS.items(), reversed(LIMITS.items())))
    assert straight == reverse
    assert "operating_limits" not in Binding(model=MODEL).model_dump(exclude_none=True)


@pytest.mark.parametrize(("limits", "text"), [
    ({"vin-gnd": [0, 5]}, "unknown operating limit: vin-gnd"), ({"vdd-vdd": [0, 5]}, "unknown operating limit: vdd-vdd"),
    ({"vdd": [0, 5]}, "unknown operating limit: vdd"), ({"source": [0, 5]}, "unknown operating limit: source"),
])
def test_a_limit_that_names_nothing_is_refused_when_the_part_is_bound(limits, text):
    design = supervised(limits)
    [component] = [item for item in design["components"] if item["ref"] == "U7"]
    with pytest.raises(ValueError, match=text):
        models.resolve(component, design["simulation_spec"]["bindings"]["U7"])


def test_limits_follow_the_pinned_release_and_need_a_packaged_model():
    current = models.inspect("lmr36510a")
    component = {"mpn": current["mpn"], "footprint": current["footprint"], "pins": {pad: f"n{pad}" for pad in current["pin_map"].values()}}
    binding = {"model": "lmr36510a", "pin_map": current["pin_map"], "operating_limits": {"inductor": [0, 2]}}
    assert models.resolve(component, binding)["operating_limits"] == {"inductor": [0, 2]}
    first = "31bc72b13b643a90c9771b97f254275ba59e14afdddee34af8adf55b47b8f841"
    with pytest.raises(ValueError, match="unknown operating limit: inductor"):
        models.resolve(component, binding | {"digest": first})
    with pytest.raises(ValueError, match="need a packaged model"):
        models.resolve({"value": "1k", "pins": {"1": "A", "2": "B"}},
                       {"model": "resistor", "pin_map": {"p": "1", "n": "2"}, "operating_limits": {"p-n": [0, 1]}})


@pytest.mark.parametrize("limits", [{}, {"vdd-gnd": [3, 3]}, {"vdd-gnd": [3, 1]}, {"vdd-gnd": [1]},
                                  {"vdd-gnd": [0, float("inf")]}, {"vdd-gnd": [0, 1e101]}])
def test_the_contract_refuses_invalid_limits(limits):
    with pytest.raises(ValueError):
        Binding.model_validate({"model": MODEL, "operating_limits": limits})


def test_no_terminal_has_a_name_that_could_be_read_as_two():
    assert not [(kind, name) for kind in DEVICES for name in models.inspect(kind)["terminals"] if "-" in name]


def test_limits_beyond_the_reviewed_ones_are_named():
    reviewed = {"vdd-gnd": [0, 5], "sink": [0, 1e-3]}
    assert beyond({"vdd-gnd": [0, 5], "sink": [0, 1e-3], "ct-gnd": [0, 9]}, reviewed) == []
    assert beyond({"vdd-gnd": [-0.1, 5]}, reviewed) == ["sink", "vdd-gnd"]


def test_tools_store_limits_and_refuse_wrong_ones(tmp_path):
    from tracecad.store import Store

    manifest = models.inspect(MODEL)
    store = Store(tmp_path)
    design = {"name": "supervised", "layers": 2, "width": 20, "height": 20, "components": [{"ref": "U7", "x": 10, "y": 10, "value": MODEL, "mpn": manifest["mpn"], "footprint": manifest["footprint"],
              "pins": {pad: "GND" if terminal == "gnd" else terminal.upper() for terminal, pad in manifest["pin_map"].items()}}]}
    revision = store.save(design, None)["revision"]
    binding = {"model": MODEL, "pin_map": manifest["pin_map"], "operating_limits": LIMITS}
    with pytest.raises(ValueError, match="unknown operating limit"):
        tools.model_bind(store, "supervised", revision, "U7", binding | {"operating_limits": {"vin-gnd": [0, 1]}})
    bound = tools.model_bind(store, "supervised", revision, "U7", binding)["revision"]
    saved = store.inspect("supervised", bound)["design"]["simulation_spec"]["bindings"]["U7"]
    assert saved["operating_limits"] == LIMITS and "Infinity" not in json.dumps(saved)
