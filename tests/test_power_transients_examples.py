"""The circuits in examples/power-transients, solved from their files like any user design."""

import json
import math
from functools import cache
from itertools import pairwise
from pathlib import Path

import pytest
from power_transients_reference import FuseReference, Run, integrate, run

from tracecad.engine import Design
from tracecad.sim.service import inspect_design

DIRECTORY = Path(__file__).parents[1] / "examples/power-transients"
# Every bench and corner, with the checks that fail on purpose.
CASES = {
    ("hot-plug-input", "plug-in", "nominal"): set(),
    ("hot-plug-input", "plug-in", "long-cable"): set(),
    ("hot-plug-input", "plug-in", "damping-missing"): {"converter-limit"},
    ("hot-plug-input", "bouncing-plug", "nominal"): set(),
    ("hot-plug-input", "wrong-adapter", "small-suppressor"): {"fuse-opens", "clamp-in-pulse-rating"},
    ("hot-plug-input", "wrong-adapter", "large-suppressor"): set(),
    ("coin-cell-beacon", "beacon", "worn-cell"): set(),
    ("coin-cell-beacon", "beacon", "worn-cell-without-storage"): {"supply-minimum"},
    ("coin-cell-beacon", "beacon", "flat-cell"): set(),
    ("coin-cell-beacon", "beacon", "flat-cell-swra349"): {"supply-minimum"},
    ("coin-cell-beacon", "cell-change", "nominal"): set(),
    ("fuse-coordination", "branch-short", "nominal"): set(),
    ("fuse-coordination", "branch-short", "equal-fuses"): {"main-fuse-holds", "branch-fuse-opens", "branch-b-recovers"},
    ("fuse-coordination", "switch-on", "nominal"): set(),
    ("fuse-coordination", "overload", "nominal"): set(),
    ("fuse-coordination", "rated-current", "nominal"): set(),
}
# The fuses of these circuits as separately integrated heat balances.
FUSE_3A = FuseReference(0.019, 3.48, 0.576, 5.07, ((0.394, 0.0765), (0.393, 15.4)))
FUSE_750MA = FuseReference(0.106, 1.9, 0.0276, 1.17, ((0.53, 0.048), (0.29, 15.0)))


def load(name: str) -> dict:
    return Design.model_validate_json((DIRECTORY / f"{name}.json").read_text()).model_dump(mode="json", exclude_none=True)


def solved(name: str, bench: str, corner: str) -> tuple[Run, dict[str, dict]]:
    design = load(name)
    declared = next(item for item in design["simulation_spec"]["testbenches"] if item["id"] == bench)
    expected = {check["id"] for check in declared["assertions"]}
    assert expected
    result = run(design, corner, bench)
    checks = {check["name"]: check for check in result.solution.checks()}
    assert checks.keys() == expected
    return result, checks


def test_every_case_in_the_files_is_listed():
    found = {(path.stem, bench["id"], corner["id"])
             for path in DIRECTORY.glob("*.json")
             for bench in json.loads(path.read_text())["simulation_spec"]["testbenches"]
             for corner in bench["corners"]}
    assert found == set(CASES)


@pytest.mark.parametrize("name", sorted({name for name, _, _ in CASES}))
def test_every_part_pin_and_requirement_is_covered(name):
    report = inspect_design(load(name))
    coverage = report["coverage"]
    assert not coverage["missing"]
    assert {diagnostic["code"] for diagnostic in report["diagnostics"]} == {"UNVERIFIED"}
    for kind in ("terminals", "requirements"):
        assert coverage[kind]["covered"] == coverage[kind]["total"]


@pytest.mark.parametrize("case", CASES, ids="/".join)
def test_example_passes_and_fails_where_it_should(case):
    _, results = solved(*case)
    assert {name for name, check in results.items() if check["status"] != "pass"} == CASES[case]
    assert {check["status"] for check in results.values()} <= {"pass", "fail"}


# --- 12 V input ---

REFERENCE_STEP_S = 2e-8



def _plugged_in(ohm: float, henry: float, *, damped: bool) -> list[tuple[float, float, float]]:
    """Time, lead current and input voltage after insertion, from the circuit's own differential equations."""
    ceramic, electrolytic = (13.2e-6, 0.004), (47e-6, 0.44)
    series = ohm + 0.02 + FUSE_3A.cold_ohm
    branches = (1 / ceramic[1], 1 / electrolytic[1] if damped else 0.0)

    def converter(volts: float) -> float:
        share = min(max(volts / 9.0, 0.0), 1.0)
        return 0.5 * 12.0 / max(volts, 9.0) * share**2 * (3 - 2 * share)

    def terminal(amps: float, first: float, second: float) -> float:
        fed = amps - converter(first) + first * branches[0] + second * branches[1]
        open_circuit = fed / sum(branches)
        clamp = 1 / 0.089
        return open_circuit if open_circuit < 17.6 else (fed + 17.6 * clamp) / (sum(branches) + clamp)

    def derivative(_, state):
        amps, first, second = state
        volts = terminal(amps, first, second)
        return ((12.0 - series * amps - volts) / henry, (volts - first) * branches[0] / ceramic[0],
                (volts - second) * branches[1] / electrolytic[0])

    return [(time, amps, terminal(amps, first, second))
            for time, (amps, first, second) in integrate(derivative, (0.0, 0.0, 0.0), 3.9e-4, REFERENCE_STEP_S)]


@pytest.mark.parametrize(("corner", "ohm", "henry"), [
    ("nominal", 0.08, 1e-6), ("long-cable", 0.2, 2.5e-6), ("damping-missing", 0.08, 1e-6)])
def test_insertion_matches_a_separate_solver(corner, ohm, henry):
    result, checks = solved("hot-plug-input", "plug-in", corner)
    expected = _plugged_in(ohm, henry, damped=corner != "damping-missing")
    assert result.peak("fuse-current")[1] == pytest.approx(max(amps for _, amps, _ in expected), rel=1e-3)
    assert result.peak("input")[1] == pytest.approx(max(volts for _, _, volts in expected), rel=1e-3)
    pulse = [amps for _, amps, _ in expected]
    melting = FUSE_3A.melting(lambda time: pulse[min(round(time / REFERENCE_STEP_S), len(pulse) - 1)], 3.8e-4, 2e-7)
    assert checks["fuse-margin"]["value"] == pytest.approx(max(level for _, level in melting), rel=1e-3)


def test_the_wrong_adapter_is_a_race_between_suppressor_and_fuse():
    """The small part reaches its pulse rating first. The large one clamps lower, so F1 sees more current."""
    small, _ = solved("hot-plug-input", "wrong-adapter", "small-suppressor")
    large, _ = solved("hot-plug-input", "wrong-adapter", "large-suppressor")
    assert small.crossing("clamp-stress", 1.0) < 30e-3
    assert max(small.traces["fuse-melting"]) < 1.0
    assert max(large.traces["clamp-stress"]) < 1.0
    melted = large.crossing("fuse-melting", 1.0)
    heating = FUSE_3A.melting(lambda time: large.at("fuse-current", max(time, 1e-9)), melted, 5e-6)
    assert heating[-1][1] == pytest.approx(1.0, abs=0.02)


# --- Coin cell ---

BURST = [(1e-4, 5e-3), (8e-3, 2e-3), (30e-3, 1e-3), (8e-3, 2e-3), (1e-4, 0.2), (8e-3, 2e-3), (30e-3, 1e-3), (8e-3, 2e-3)]


@pytest.mark.parametrize(("corner", "cell_ohm", "farad"), [
    ("worn-cell", 30.0, 150e-6), ("flat-cell", 1000.0, 150e-6), ("flat-cell-swra349", 1000.0, 87e-6)])
def test_supply_dip_follows_the_piecewise_closed_form(corner, cell_ohm, farad):
    """During each state the capacitor moves exponentially towards the cell voltage less the drop in the cell."""
    esr, cell_v = 0.1, 2.7
    stored, lowest = cell_v - BURST[0][0] * cell_ohm, math.inf
    for amps, seconds in BURST:
        settled = cell_v - amps * cell_ohm
        for elapsed in (1e-9, seconds):
            level = settled + (stored - settled) * math.exp(-elapsed / ((cell_ohm + esr) * farad))
            lowest = min(lowest, (settled * esr + level * cell_ohm) / (cell_ohm + esr))
        stored = level
    _, checks = solved("coin-cell-beacon", "beacon", corner)
    # The published burst has no edges; 10 µs of edge carry up to 2 mV of charge.
    assert checks["supply-minimum"]["value"] == pytest.approx(lowest, abs=3e-3)


def test_the_memory_outlasts_a_cell_change():
    result, checks = solved("coin-cell-beacon", "cell-change", "nominal")
    # Sleep current and a 1 Mohm leakage discharge 150 µF for 10 s.
    settled = -1.9e-6 * 1e6
    expected = settled + (result.at("supply", 0.99) - settled) * math.exp(-10.0 / 150.0)
    assert checks["memory-kept"]["value"] == pytest.approx(expected, abs=2e-3)


# --- Fuse coordination ---

def test_only_the_branch_fuse_clears_a_branch_short():
    result, _ = solved("fuse-coordination", "branch-short", "nominal")
    cleared = result.crossing("branch-opened", 0.5)
    pulse = result.integral("branch-current", 1e-3, cleared, of=lambda amps: amps**2)
    assert pulse == pytest.approx(FUSE_750MA.melting_i2t, rel=0.35)
    # The main fuse carries nearly the same pulse, a twentieth of what melts it.
    let_through = result.integral("main-current", 1e-3, of=lambda amps: amps**2)
    assert let_through < 0.1 * FUSE_3A.melting_i2t
    # The energy of the supply inductance ends up in the capacitor of the healthy branch.
    amps = result.at("main-current", result.crossing("branch-melting", 1.0))
    assert result.peak("branch-b")[1] == pytest.approx(math.sqrt(12.0**2 + 1e-6 * amps**2 / 10e-6), rel=0.15)


def test_twice_the_rating_opens_the_branch_fuse_when_the_heat_balance_says_so():
    """The datasheet allows up to 5 s at 200 % of the rating."""
    result, _ = solved("fuse-coordination", "overload", "nominal")
    melting = FUSE_750MA.melting(lambda _: 1.5, 5.0, 1e-3)
    expected = next(time for time, level in melting if level >= 1)
    assert result.crossing("branch-opened", 0.5) - 0.1 == pytest.approx(expected, rel=0.03)
    assert expected < 5.0


@cache
def _checks(case: tuple[str, str, str], step: float = 1.0, **solver) -> dict[str, dict]:
    """The checks of a case whose solver alone is changed. The whole run stays in view, also what follows the event."""
    name, bench, corner = case
    design = load(name)
    item = next(item for item in design["simulation_spec"]["testbenches"] if item["id"] == bench)
    item["step_s"] *= step
    item["solver"] = item.get("solver", {}) | solver
    expected = {check["id"] for check in item["assertions"]}
    assert expected
    checks = {check["name"]: check for check in run(design, corner, bench).solution.checks()}
    assert checks.keys() == expected
    return checks


@pytest.mark.parametrize("change", [{"step": 0.5}, {"step": 4.0, "reltol": 1e-2}, {"method": "gear"}], ids=["half-step", "coarse", "gear"])
@pytest.mark.parametrize("case", CASES, ids="/".join)
def test_no_verdict_depends_on_the_solver_settings(case, change):
    expected, found = _checks(case), _checks(case, **change)
    assert {name: check["status"] for name, check in found.items()} == {name: check["status"] for name, check in expected.items()}
    assert {name: check["value"] for name, check in found.items()} == pytest.approx(
        {name: check["value"] for name, check in expected.items()}, rel=0.02, abs=1e-3)


def test_loads_are_written_as_the_profile_builder_writes_them():
    """The file holds the plain points; they come from the operating sequence in its notes."""
    bench = next(item for item in load("coin-cell-beacon")["simulation_spec"]["testbenches"] if item["id"] == "beacon")
    points = bench["loads"][0]["current"]["points"]
    charge = sum((later - earlier) * (before + after) / 2 for (earlier, before), (later, after) in pairwise(points))
    assert charge == pytest.approx(sum(amps * seconds for amps, seconds in BURST) + 1e-4 * 0.05, rel=1e-2)
