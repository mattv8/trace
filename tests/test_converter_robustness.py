"""The averaged form gives the same, right result at every solver setting, or the run does not finish.

A converter that silently stops delivering looks like a valid waveform. These tests therefore judge
the output against closed forms, on circuits that have shown such faults in an earlier version.
"""

import random
import shutil
from dataclasses import replace

import numpy as np
import pytest
from converter_designs import (
    REGULATOR,
    Converter,
    current,
    design,
    part,
    passive,
    random_converter,
    settled_output,
    waveforms,
    with_parts,
)

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
SOLVERS = [{"method": method, **tolerance} for method in ("trap", "gear") for tolerance in ({}, {"reltol": 1e-4}, {"reltol": 1e-5})]
PROBES = [{"id": "output", "kind": "voltage", "net": "RAIL"}, {"id": "pin", "kind": "voltage", "net": "FEED"}]


def restarting(seed: int) -> tuple[Converter, random.Random]:
    """An unrelated converter that restarts after a short circuit."""
    source = random.Random(seed)
    converter = random_converter(source)
    trip = {"short_circuit_voltage": 0.4 * converter.value("reference"), "hiccup_on": 3e-3, "hiccup_off": 6e-3}
    return replace(converter, parameters={**converter.parameters, **trip}), source


def supplied(converter: Converter, points: list, load: list, solver: dict) -> dict[str, np.ndarray]:
    """A board-level run with coarse steps: a supply with some resistance and storage, and a current demand."""
    supply = converter.supply(kind="pwl", points=points, resistance_ohm=0.005 * converter.output_v / converter.rated_a)
    demand = {"net": "RAIL", "id": "load", "current": {"kind": "pwl", "value": load[0][1], "knee_v": 0.5, "points": load}}
    storage = {"net": "FEED", "capacitance_f": 5e-6}
    return waveforms(design(converter, {
        "analysis": "tran", "duration_s": points[-1][0], "step_s": 50e-6, "sources": [supply], "loads": [demand, storage],
        "probes": PROBES, "solver": solver}))


def at(wave: dict[str, np.ndarray], name: str, moment: float) -> float:
    return float(np.interp(moment, wave["x"], wave[name]))


def lowest(wave: dict[str, np.ndarray], start: float, stop: float) -> float:
    return float(wave["output"][(wave["x"] >= start) & (wave["x"] <= stop)].min())


@pytest.mark.parametrize("seed", range(6))
def test_a_load_step_from_idle_is_served(seed):
    """The converter has idled for longer than hiccup_on when the load comes."""
    converter, source = (REGULATOR, random.Random(seed)) if seed == 0 else restarting(seed)
    load = source.uniform(0.2, 0.9) * converter.rated_a
    points = [[0, 0], [1e-3, converter.vin], [0.04, converter.vin]]
    demand = [[0, 0.0], [0.025, 0.0], [0.025 + source.choice([1e-7, 1e-6, 5e-5]), load], [0.04, load]]
    waves = [supplied(converter, points, demand, solver) for solver in SOLVERS]
    ends = [at(wave, "output", 0.0399) for wave in waves]
    assert ends == pytest.approx([converter.output_v] * len(ends), rel=0.01)
    assert min(lowest(wave, 0.027, 0.04) for wave in waves) > 0.985 * converter.output_v
    assert np.ptp(ends) < 1e-3 * converter.output_v


@pytest.mark.parametrize("seed", range(10))
def test_a_slow_supply_decay_ends_in_dropout_not_in_a_stop(seed):
    """The input settles between the two thresholds of the undervoltage lockout, where a stopped converter stays off."""
    converter, source = (replace(REGULATOR, top_ohm=46.4e3), random.Random(seed)) if seed == 0 else restarting(100 + seed)
    load = source.uniform(0.3, 0.9) * converter.rated_a
    low = 0.93 * converter.output_v
    if seed:
        lockout = {"uvlo_rising": min(1.15 * low, 0.8 * converter.vin), "uvlo_falling": 0.85 * low,
                   "enable_rising": 0.4 * low, "enable_falling": 0.35 * low}
        converter = replace(converter, parameters={**converter.parameters, **lockout})
    else:
        low = 3.45
    points = [[0, 0], [1e-3, converter.vin], [0.03, converter.vin], [0.04, low], [0.055, low]]
    idle, edge = 0.02 * converter.rated_a, 1e-6
    demand = [[0, idle], [0.043, idle], [0.043 + edge, load], [0.048, load], [0.048 + edge, idle],
              [0.05, idle], [0.05 + edge, load], [0.055, load]]
    ends = []
    for solver in SOLVERS:
        wave = supplied(converter, points, demand, solver)
        ends.append(at(wave, "output", 0.0549))
        expected = settled_output(converter, at(wave, "pin", 0.0549), load)
        assert ends[-1] == pytest.approx(expected, rel=0.005)
        # An interruption that recovers is as wrong as one that lasts.
        assert lowest(wave, 0.03, 0.043) > 0.94 * min(low, converter.output_v)
        assert min(lowest(wave, 0.0445, 0.048), lowest(wave, 0.0515, 0.055)) > 0.97 * expected
    assert np.ptp(ends) < 2e-3 * converter.output_v


@pytest.mark.parametrize("seed", [33, 39, 50, 52])
def test_a_discharged_bank_behind_a_multiplexer_is_charged_and_supplied(seed):
    """The converter has idled for longer than hiccup_on when the multiplexer connects the bank with its load."""
    converter, source = restarting(seed)
    unit_ohm, half = converter.output_v / converter.rated_a, 0.5 * converter.output_v
    load, bank = source.uniform(0.02, 0.6) * converter.rated_a, source.uniform(0.3, 1.3) * converter.capacitance
    connects = {"startup_delay": source.uniform(12e-3, 18e-3), "startup_rise": source.choice([2e-4, 1.3e-3])}
    nets = {"gnd": "RETURN", "out": "BANK", "in1": "RAIL", "pr1": "RAIL", "mode": "RAIL", "in2": "RETURN"}
    pads = {terminal: str(number) for number, terminal in enumerate(nets, 1)}
    mux = part("U7", nets, pads, "power_mux", {"on_resistance": 0.012 * unit_ohm, "priority_reference": half, "uvlo": half, **connects})
    supply = converter.supply(kind="pwl", points=[[0, 0], [1e-3, converter.vin], [0.04, converter.vin]], resistance_ohm=0.005 * unit_ohm)
    ends = []
    for solver in SOLVERS:
        circuit = with_parts(design(converter, {
            "analysis": "tran", "duration_s": 0.04, "step_s": 50e-6, "sources": [supply], "probes": PROBES, "solver": solver,
            "loads": [{**current(load, knee_v=0.5), "net": "BANK"}, {"net": "FEED", "capacitance_f": 5e-6}],
        }), mux, passive("C7", "capacitor", "BANK", "RETURN", bank))
        circuit["simulation_spec"]["testbenches"][0]["corners"][0]["variations"]["C7"] = {"esr_ohm": converter.esr_ohm}
        wave = waveforms(circuit)
        ends.append(at(wave, "output", 0.0399))
        assert lowest(wave, 0.03, 0.04) > 0.985 * converter.output_v
    assert ends == pytest.approx([converter.output_v] * len(ends), rel=0.01)


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("analysis", ["op", "tran"])
def test_a_settled_board_starts_between_ground_and_its_source(analysis, seed):
    """Source, series diode, suppressor, converter and a constant-current load, from no load to the rated one."""
    source = random.Random(seed)
    converter = REGULATOR if seed == 0 else random_converter(source)
    supply_v = converter.vin + 0.6
    diode = part("D1", {"a": "SOURCE", "k": "FEED"}, {"a": "1", "k": "2"}, "diode", {"is": 1.7e-5, "n": 2.0})
    limits = {"breakdown_voltage": 1.3 * supply_v, "dynamic_resistance": 0.4, "heating_rise": 0.25 * supply_v}
    suppressor = part("D2", {"a": "RETURN", "k": "FEED"}, {"a": "1", "k": "2"}, "tvs", limits)
    supply = {**converter.supply(kind="dc", value=supply_v, resistance_ohm=0.02 * converter.output_v / converter.rated_a), "net": "SOURCE"}
    timing = {"duration_s": 1e-3, "step_s": 50e-6} if analysis == "tran" else {}
    for share in (0, 0.003, 0.03, 0.1, 0.2, 0.35, 0.5, 0.7, 0.9, 1.0):
        load = share * converter.rated_a
        wave = waveforms(with_parts(design(converter, {
            "analysis": analysis, "sources": [supply], "loads": [current(load, knee_v=0.5)], "probes": PROBES, **timing}), diode, suppressor))
        assert 0 < wave["pin"].min() <= wave["pin"].max() < supply_v
        assert wave["output"] == pytest.approx(np.full(len(wave["output"]), converter.output_v), rel=0.012)
