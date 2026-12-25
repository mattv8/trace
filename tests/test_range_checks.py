"""A run in which a part leaves its data is refused, whatever the bench records."""

import math
import random

import pytest

from tracecad.sim.backends import ngspice
from tracecad.sim.compiler import guards as range_checks
from tracecad.sim.contracts import LOOSEST_RELTOL, LOOSEST_VNTOL_V, SimulationSpec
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
    assert late["x"] == pytest.approx(complete["x"][first:], rel=1e-12, abs=0)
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
    assert wave["traces"][1]["values"][0] / (2 * math.pi * hertz) == pytest.approx(1e-6 * 0.6, rel=1e-6, abs=0)


@pytest.mark.parametrize("record_from_s", [None, RECORD_FROM_S])
def test_a_final_check_judges_only_the_end(monkeypatch, record_from_s):
    lower = range_checks.lower_guards
    monkeypatch.setattr("tracecad.sim.compiler.lower_guards",
                        lambda found, bench: lower([{**guard, "final": True} for guard in found], bench))
    assert not _refused(_circuit(CAPACITOR, _transient(_surge(3.0), record_from_s)))
    lasting = [[0.0, 0.0], [9e-5, 0.0], [9.1e-5, 3.0], [1.0, 3.0]]
    assert _refused(_circuit(CAPACITOR, _transient(lasting, record_from_s)))


@pytest.mark.parametrize("record_from_s", [None, RECORD_FROM_S])
@pytest.mark.parametrize("method", ["trap", "gear"])
def test_the_first_violated_check_is_named_and_the_output_stays_small(monkeypatch, record_from_s, method):
    """45 checks of one voltage. Three limits are crossed, and the first of these checks judges only the end of the run."""
    recorded = []
    solve_deck = ngspice._solve
    monkeypatch.setattr(ngspice, "_solve", lambda deck, saved, private: recorded.append(saved) or solve_deck(deck, saved, private))
    lower = range_checks.lower_guards

    def many(found, bench):
        [guard] = found
        return lower([{**guard, "limit": 2.5 if number in (0, 17, 44) else 5.0, "message": f"X{number}", "final": number == 0}
                      for number in range(45)], bench)

    monkeypatch.setattr("tracecad.sim.compiler.lower_guards", many)
    for level, last, expected in ((3.0, 3.0, "X0"), (3.0, 1.0, "X17"), (2.4, 2.4, None), (2.4, 1.0, None)):
        points = [[0.0, 0.0], [1e-5, level], [6e-5, level], [6.1e-5, last], [1.0, last]]
        design = _circuit(CAPACITOR, _transient(points, record_from_s, method=method))
        if expected is None:
            solve(design, {})
            continue
        with pytest.raises(ValueError, match=f"^{expected}$"):
            solve(design, {})
    # The probes, 44 checks in groups of six, and the final one.
    assert {len(saved) for saved in recorded} == {len(PROBES) + 8 + 1}


@pytest.mark.parametrize("record_from_s", [0, 7e-6])
@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize("others", [0, 5, 6, 7, 12, 40])
def test_checks_that_clear_do_not_hide_one_that_sets(method, others, record_from_s):
    """At the only point where the peak is outside, all the others clear. The settings are the loosest that a bench may ask for."""
    solver = {"method": method, "reltol": LOOSEST_RELTOL, "vntol": LOOSEST_VNTOL_V}
    passing = [{"quantity": "v(falls)", "limit": 1.0, "message": f"final {number}", "final": True} for number in range(others)]
    lines, checks = range_checks.lower_guards([*passing, {"quantity": "v(peak)", "limit": 1.0, "message": "peak"}],
                                              {"analysis": "tran", "solver": {"record_from_s": record_from_s}})
    deck = "\n".join([
        ngspice.COMPILER_TITLE, "vpeak peak 0 PWL(0 0 1u 0 1.1u 1.05 1.2u 0 10u 0)", "vfalls falls 0 PWL(0 2 1u 2 1.1u 0.95 1.2u 0.8 10u 0.8)",
        *lines, ".options " + " ".join(f"{key}={value}" for key, value in solver.items()), f".tran 0.05u 10u {record_from_s} 0.05u"])
    parsed, _ = ngspice._solve(deck, ["v(peak)", *dict.fromkeys(check["vector"] for check in checks)], False)
    peak = parsed["variables"].index("v(peak)")
    assert record_from_s or sum(row[peak] > 1 for row in parsed["values"]) == 1
    with pytest.raises(ValueError, match="^peak$"):
        ngspice._check_guards(parsed, checks)


def test_so_many_checks_share_a_node_as_the_loosest_settings_allow():
    """A changed check moves the sum by 1 V or more, and the solver may not take that for converged."""
    guards = [{"quantity": "v(1)", "limit": 1.0, "message": str(number), "final": number % 2 == 0} for number in range(26)]
    _, checks = range_checks.lower_guards(guards, {"analysis": "tran"})
    assert [check["message"] for check in checks] == [str(number) for number in range(26)]
    for vector in {check["vector"] for check in checks}:
        shared = [check for check in checks if check["vector"] == vector]
        largest = sum(2**check["bit"] for check in shared)
        assert len({check["bit"] for check in shared}) == len(shared) and len({check["final"] for check in shared}) == 1
        assert LOOSEST_RELTOL * largest + LOOSEST_VNTOL_V < 1
    assert len({check["vector"] for check in checks}) == 2 * math.ceil(13 / 6)


def test_the_backend_reads_every_sample_and_the_end():
    checks = [{"vector": "v(endchecks0)", "bit": 0, "final": True, "message": "end"},
              {"vector": "v(checks0)", "bit": 1, "final": False, "message": "second bit"},
              {"vector": "v(checks0)", "bit": 0, "final": False, "message": "first bit"}]

    def outcome(sums, ends):
        parsed = {"variables": ["time", "v(checks0)", "v(endchecks0)"],
                  "values": [[float(index), float(always), float(end)] for index, (always, end) in enumerate(zip(sums, ends, strict=True))]}
        try:
            ngspice._check_guards(parsed, checks)
        except ValueError as error:
            return str(error)
        return None

    assert outcome([0, 0, 0], [0, 1, 0]) is None  # Only the end counts for a final check.
    assert outcome([0, 1, 0], [0, 1, 0]) == "first bit"
    assert outcome([1, 2, 0], [0, 0, 0]) == "second bit"  # The first in the declared order, not in time.
    assert outcome([0, 3, 0], [0, 0, 1]) == "end"


@pytest.mark.parametrize("probes", [128, 129])
def test_checks_do_not_take_the_place_of_probes(probes):
    """The contract allows 128 probes. What the checks record comes on top."""
    parts = {f"C{number}": number % 20 for number in range(40)}
    nets = sorted({f"N{net}" for net in parts.values()})
    components = [{"ref": ref, "value": "1uF", "pins": {"1": f"N{net}", "2": "GND"}} for ref, net in parts.items()]
    spec = {"version": 1, "ground": "GND", "bindings": {ref: {"model": "capacitor", "pin_map": {"p": "1", "n": "2"}} for ref in parts},
            "testbenches": [{"id": "b", "analysis": "op", "sources": [{"id": net, "net": net, "kind": "dc", "value": 1.0} for net in nets],
                             "probes": [{"id": f"p{number}", "kind": "voltage", "net": nets[number % 20]} for number in range(probes)],
                             "corners": [{"id": "c", "variations": {ref: {"bias": CURVE} for ref in parts}}]}]}
    design = {"components": components, "simulation_spec": spec}
    if probes > 128:
        with pytest.raises(ValueError, match="at most 128 items"):
            solve(design, {})
        return
    solution = solve(design, {})
    assert len(solution.wave["traces"]) == probes and len(solution.compiled["guards"]) == 40


def test_the_backend_takes_no_more_probes_than_the_contract():
    with pytest.raises(ValueError, match="Invalid simulation vectors"):
        ngspice.run({"deck": ngspice.COMPILER_TITLE, "vectors": ["v(1)"] * 129}, {"analysis": "op"})


def test_an_unknown_quantity_is_refused():
    with pytest.raises(ValueError, match="range check"):
        range_checks.lower_guards([{"quantity": "v(3)*i(v1)", "limit": 1.0, "message": "X"}], {"analysis": "op"})
    assert range_checks.lower_guards([], {"analysis": "op"}) == ([], [])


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
