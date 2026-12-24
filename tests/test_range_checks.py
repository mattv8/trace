"""A run in which a part leaves its data is refused, whatever the bench records."""

import math
import random

import pytest

from tracecad.sim.backends import ngspice
from tracecad.sim.compiler import guards as range_checks
from tracecad.sim.contracts import SimulationSpec
from tracecad.sim.service import solve

END = 2.0  # The data of both parts end at 2 V and 2 A.
CURVE = [[0.0, 1.0], [1.0, 0.7], [END, 0.5]]
CAPACITOR, COIL = ("capacitor", "1uF"), ("inductor", "1uH")
DURATION_S, RECORD_FROM_S = 1e-4, 5e-5
PROBES = [{"id": "v", "kind": "voltage", "net": "OUT"}, {"id": "i", "kind": "current", "source": "drive"}]


def _circuit(part: tuple[str, str], bench: dict, ohm: str = "1") -> dict:
    """One part behind a resistor. With 1 ohm, its voltage or current follows the source within microseconds."""
    values = {"X1": (*part, "OUT", "GND"), "R1": ("resistor", ohm, "IN", "OUT")}
    spec = {"version": 1, "ground": "GND",
            "bindings": {ref: {"model": kind, "pin_map": {"p": "1", "n": "2"}} for ref, (kind, *_) in values.items()},
            "testbenches": [{"id": "b", "probes": PROBES, "corners": [{"id": "c", "variations": {"X1": {"bias": CURVE}}}], **bench}]}
    SimulationSpec.model_validate(spec)
    return {"name": "range", "simulation_spec": spec, "components": [
        {"ref": ref, "value": value, "pins": {"1": first, "2": second}} for ref, (_, value, first, second) in values.items()]}


def _transient(points: list, record_from_s: float | None = None, **solver) -> dict:
    solver |= {} if record_from_s is None else {"record_from_s": record_from_s}
    return {"analysis": "tran", "duration_s": DURATION_S, "step_s": DURATION_S / 200, "solver": solver,
            "sources": [{"id": "drive", "net": "IN", "kind": "pwl", "value": 0.0, "points": points}]}


def _surge(level: float) -> list:
    """A pulse that is over long before the late recording starts."""
    return [[0.0, 0.0], [1e-5, 0.0], [1.1e-5, level], [3e-5, level], [3.1e-5, 1.0], [1.0, 1.0]]


def _refused(design: dict) -> bool:
    try:
        solve(design, {})
    except ValueError as error:
        assert str(error).startswith("BIAS: X1: "), error
        return True
    return False


@pytest.mark.parametrize("part", [CAPACITOR, COIL])
@pytest.mark.parametrize("record_from_s", [None, RECORD_FROM_S])
@pytest.mark.parametrize("level", [3.0, -3.0, 1.9, -1.9])
def test_an_excursion_is_refused_whatever_the_bench_records(part, record_from_s, level):
    assert _refused(_circuit(part, _transient(_surge(level), record_from_s))) == (abs(level) > END)


@pytest.mark.parametrize("part", [CAPACITOR, COIL])
def test_an_excursion_at_the_start_counts(part):
    falling = [[0.0, 3.0], [1e-6, 1.0], [1.0, 1.0]]
    assert _refused(_circuit(part, _transient(falling, RECORD_FROM_S)))


def test_one_accepted_point_outside_is_enough():
    """The solver steps on every corner of a source, and here only the tip of the spike is outside."""
    spike = [[0.0, 0.0], [1e-5, 1.0], [1.001e-5, END * (1 + 3e-6)], [1.002e-5, 1.0], [1.0, 1.0]]
    design = _circuit(CAPACITOR, _transient(spike), ohm="1n")
    solution = solve({**design, "simulation_spec": _without_bias(design)}, {})
    volts = solution.wave["traces"][0]["values"]
    assert sum(volt > END * (1 + 1e-6) for volt in volts) == 1
    assert _refused(_circuit(CAPACITOR, _transient(spike, RECORD_FROM_S), ohm="1n"))


def _without_bias(design: dict) -> dict:
    [bench] = design["simulation_spec"]["testbenches"]
    return {**design["simulation_spec"], "testbenches": [{**bench, "corners": [{"id": "c"}]}]}


@pytest.mark.parametrize("part", [CAPACITOR, COIL])
def test_the_memory_does_not_disturb_a_part_inside_its_data(part):
    late, complete = (solve(_circuit(part, _transient(_surge(1.9), start)), {}).wave for start in (RECORD_FROM_S, None))
    first = next(index for index, time in enumerate(complete["x"]) if time >= RECORD_FROM_S)
    assert late["x"] == pytest.approx(complete["x"][first:], rel=1e-12)
    for now, before in zip(late["traces"], complete["traces"], strict=True):
        assert now["values"] == pytest.approx(before["values"][first:], rel=1e-9, abs=1e-12)


@pytest.mark.parametrize("seed", range(40))
def test_a_late_recording_refuses_exactly_what_a_complete_one_refuses(seed):
    rng = random.Random(seed)
    begin, width = rng.uniform(0, 3e-5), 10 ** rng.uniform(-8, -5)
    edge = width * 10 ** rng.uniform(-2, 0)
    level = rng.choice([-1, 1]) * END * rng.choice([0.5, 0.999, 1, 1.00001, 1.001, 1.1, 5])
    points = [[0.0, 0.0], [begin + edge, level], [begin + edge + width, level], [begin + 2 * edge + width, 0.0], [1.0, 0.0]]
    solver = {"method": rng.choice(["trap", "gear"]), "reltol": rng.choice([1e-2, 1e-3, 1e-6])}
    part, ohm = rng.choice([CAPACITOR, COIL]), rng.choice(["1m", "1", "100"])
    complete, late = (_refused(_circuit(part, _transient(points, start, **solver), ohm)) for start in (None, RECORD_FROM_S))
    assert late == complete


@pytest.mark.parametrize("part", [CAPACITOR, COIL])
@pytest.mark.parametrize("analysis", ["op", "dc", "ac"])
@pytest.mark.parametrize("level", [3.0, -3.0, 1.9, -1.9])
def test_every_analysis_is_judged_at_its_operating_point(part, analysis, level):
    source = {"id": "drive", "net": "IN", "kind": "dc", "value": level}
    bench = {"op": {}, "dc": {"sweep": {"source": "drive", "start": min(level, 0.0), "stop": max(level, 0.0), "points": 5}},
             "ac": {"sweep": {"start": 1e3, "stop": 2e3, "points": 3}}}[analysis]
    source |= {"ac": 1.0} if analysis == "ac" else {}
    assert _refused(_circuit(part, {"analysis": analysis, "sources": [source], **bench})) == (abs(level) > END)


def test_small_signals_keep_their_result():
    hertz, volts = 1e3, 1.5
    sweep = {"start": hertz, "stop": 2 * hertz, "points": 3}
    source = {"id": "drive", "net": "IN", "kind": "dc", "value": volts, "ac": 1.0}
    wave = solve(_circuit(CAPACITOR, {"analysis": "ac", "sources": [source], "sweep": sweep}, ohm="1m"), {}).wave
    assert wave["traces"][1]["values"][0] / (2 * math.pi * hertz) == pytest.approx(1e-6 * 0.6, rel=1e-6)


@pytest.mark.parametrize("record_from_s", [None, RECORD_FROM_S])
def test_a_final_check_judges_only_the_end(monkeypatch, record_from_s):
    lower = range_checks.lower_guards
    monkeypatch.setattr("tracecad.sim.compiler.lower_guards",
                        lambda found, bench: lower([{**guard, "final": True} for guard in found], bench))
    assert not _refused(_circuit(CAPACITOR, _transient(_surge(3.0), record_from_s)))
    lasting = [[0.0, 0.0], [9e-5, 0.0], [9.1e-5, 3.0], [1.0, 3.0]]
    assert _refused(_circuit(CAPACITOR, _transient(lasting, record_from_s)))


def test_a_complete_recording_needs_no_element_of_its_own():
    """The check reads the nodes of the part, so it cannot influence the circuit that it judges."""
    guards = [{"quantity": quantity, "limit": END, "message": "X"} for quantity in ("v(3,7)", "v(esr1,0)", "i(vwinding2)")]
    lines, checks = range_checks.lower_guards(guards, {"analysis": "tran"})
    assert lines == []
    assert [check["vectors"] for check in checks] == [["v(3)", "v(7)"], ["v(esr1)"], ["i(vwinding2)"]]
    # A part with both ends on ground has nothing to show.
    assert range_checks.lower_guards([{"quantity": "v(0,0)", "limit": END, "message": "X"}], {"analysis": "op"}) == ([], [])
    with pytest.raises(ValueError, match="range check"):
        range_checks.lower_guards([{"quantity": "v(3)*i(v1)", "limit": 1.0, "message": "X"}], {"analysis": "op"})


def test_a_failed_operating_point_stops_an_ac_analysis(monkeypatch):
    """The solver runs twice for small signals: first for the point at which they are taken."""
    decks = []
    execute = ngspice._execute
    monkeypatch.setattr(ngspice, "_execute", lambda executable, deck: decks.append(deck) or execute(executable, deck))
    source = {"id": "drive", "net": "IN", "kind": "dc", "value": 3.0, "ac": 1.0}
    assert _refused(_circuit(CAPACITOR, {"analysis": "ac", "sources": [source], "solver": {"reltol": 1e-5},
                                         "sweep": {"start": 1e3, "stop": 2e3, "points": 3}}))
    assert len(decks) == 1
    assert "\n.options reltol=1e-05\n.op\n" in decks[0]
