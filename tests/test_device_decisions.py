"""The element that keeps the solver from stepping over a decision, on real ngspice and at the edges of the allowed settings."""

import re
import shutil
import subprocess
from itertools import pairwise

import pytest

from tracecad.sim.devices.decisions import (
    decision,
    doubt,
    held,
    reference,
    state,
    timer,
    yes,
)

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
WITHIN = 1e-7
SETTINGS = [("trap", 1e-7), ("trap", 1e-2), ("gear", 1e-7), ("gear", 1e-2)]


def _run(tmp_path, lines: list[str], stop: float, step: float, nodes: list[str], options: str) -> tuple[list[list[float]], str]:
    """Time and node voltages of every accepted step, and what the solver printed."""
    deck = ["decisions", *lines, f".options abstol=1e-15 {options}", f".tran {step:g} {stop:g} 0 {step:g}", ".control", "run",
            f"wrdata samples.txt {' '.join(f'v({node})' for node in nodes)}", "rusage all", "quit", ".endc", ".end"]
    (tmp_path / "deck.cir").write_text("\n".join(deck))
    result = subprocess.run(["ngspice", "-b", "deck.cir"], cwd=tmp_path, capture_output=True, text=True, check=False, timeout=60)
    rows = [[float(field) for field in line.split()] for line in (tmp_path / "samples.txt").read_text().splitlines()]
    return [[row[0], *row[1::2]] for row in rows], result.stdout + result.stderr


def _crossings(rows: list[list[float]], level: float) -> list[tuple[float, float, bool]]:
    """When the straight line between two samples of the input crosses a level, how long that step is, and to which side."""
    return [(before + (level - x) / (y - x) * (after - before), after - before, y > level)
            for (before, x, _), (after, y, _) in pairwise(rows) if (x > level) != (y > level)]


def _errors(rows: list[list[float]], level: float) -> list[float]:
    """What every crossing adds to a sum in seconds, beyond the straight lines between the samples. It ends where the next begins."""
    errors, above = [], 0.0
    for (before, x, total), (after, y, _) in pairwise(rows):
        if (x > level) != (y > level):
            errors.append(total - above)
            above += (after - before) * (max(x, y) - level) / abs(y - x)
        elif x > level:
            above += after - before
    return [later - earlier for earlier, later in pairwise([*errors, rows[-1][2] - above])]


@pytest.mark.parametrize(("method", "reltol"), SETTINGS)
@pytest.mark.parametrize("known", [False, True])
def test_every_change_is_seen_in_time(tmp_path, method, reltol, known):
    """Slow and fast changes, some of them just over the threshold, with and without corners that the solver knows of."""
    corners = [(0, 0), (2e-3, 1.5), (3e-3, 0.5), (4e-3, 0.5), (4.000001e-3, 9), (4.0002e-3, 9), (4.000201e-3, 0.999), (5e-3, 0.999),
               (5.00001e-3, 1.0001), (6e-3, 1.0001), (6.5e-3, -7), (8e-3, 3), (1e-2, 3)]
    source = (" ".join(["vx x 0 pwl("] + [f"{time:g} {volts:g}" for time, volts in corners]) + ")" if known
              else f"bx x 0 v=pwl(time, {', '.join(f'{time:g}, {volts:g}' for time, volts in corners)})")
    rows, _ = _run(tmp_path, [source, *reference("ref", WITHIN), *decision("d", "ref", "v(x)>1", WITHIN)], 1e-2, 1e-3, ["x", "d"],
                   f"method={method} reltol={reltol:g}")
    changes = _crossings(rows, 1.0)
    assert len(changes) == 7 or not known  # A short visit without corners may lie between two steps.
    assert changes
    for (moment, step, above), (following, _, _) in pairwise([*changes, (1e-2, 0.0, False)]):
        assert step < WITHIN
        settled = [decided > 5 for time, _, decided in rows if moment + WITHIN <= time < following]
        assert settled and set(settled) == {above}


@pytest.mark.parametrize("method", ["trap", "gear"])
def test_a_change_that_lasts_is_seen_after_a_flurry_of_short_ones(tmp_path, method):
    """With the trapezoidal rule, short visits can hold the decision in the middle, where a long step passes unnoticed."""
    longest = []
    for stretch in (0.8, 0.9, 1.0, 1.1, 1.2):
        for steps in (100, 317, 1000):
            times = [1e-4 + stretch * WITHIN * at for at in (0, 0.6, 0.7, 1.4, 2.0, 2.03, 2.4, 2.5, 2.53)]
            corners = [(0.0, 0)] + [corner for number, at in enumerate(times) for corner in ((at, 2 * (number % 2)), (at + 1e-11, 2 - 2 * (number % 2)))]
            source = f"bx x 0 v=pwl(time, {', '.join(f'{time:.12g}, {volts}' for time, volts in corners)}, 1, 2)"
            lines = [source, *reference("ref", WITHIN), *decision("d", "ref", "v(x)>1", WITHIN), *doubt("d", "ref", WITHIN)]
            rows, _ = _run(tmp_path, lines, 5e-4, 5e-4 / steps, ["x", "d"], f"method={method}")
            longest.append(max(step for _, step, _ in _crossings(rows, 1.0)))
            assert rows[-1][2] > 9.9
    assert max(longest) < WITHIN


@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize(("step", "pulse"), [(4, ((17.1, 1.0856), (2.53, 1.0856), (7.52, 0.9814), (0.396, 0.9814))),
                                             (0.5, ((0.061, 1.64), (0.0292, 1.64), (9.94, 0.9614), (1.59, 0.9614)))])
@pytest.mark.parametrize("known", [False, True])
def test_a_sum_beside_a_decision_errs_by_half_of_within_at_every_change_at_most(tmp_path, method, step, pulse, known):
    """Pulses with uneven edges, whose errors have one sign and add up."""
    corners, time = [(0.0, 0.0), (1e-4, pulse[-1][1])], 1e-4
    for _ in range(60):
        for length, volts in pulse:
            time += length * WITHIN
            corners.append((time, volts))
    source = (f"vx x 0 pwl({' '.join(f'{at:.13g} {volts:g}' for at, volts in corners)})" if known
              else f"bx x 0 v=pwl(time, {', '.join(f'{at:.13g}, {volts:g}' for at, volts in corners)}, 1, {pulse[-1][1]:g})")
    lines = [source, *reference("ref", WITHIN), *decision("d", "ref", "v(x)>1", WITHIN), *state("sum", "ref", f"v(x)>1 ? {0.1 / WITHIN:g} : 0", "0")]
    rows, _ = _run(tmp_path, lines, time + 1e-5, step * WITHIN, ["x", "sum"], f"method={method}")
    errors = _errors([[at, volts, total * WITHIN / 0.1] for at, volts, total in rows], 1.0)
    assert len(errors) == 120
    assert max(abs(error) for error in errors) < WITHIN / 2


@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize("share", [0.001, 0.5, 0.999])
def test_a_change_within_the_first_step_counts_for_that_step_at_most(tmp_path, method, share):
    """The solver never checks this step. It counts whole for the side at its end, wherever the change lies in it."""
    lines = [f"bx x 0 v=time<{share * WITHIN:.12g} ? 0 : 2", *reference("ref", WITHIN), *decision("d", "ref", "v(x)>1", WITHIN),
             *state("sum", "ref", f"v(x)>1 ? {0.1 / WITHIN:g} : 0", "0")]
    rows, _ = _run(tmp_path, lines, 1e-2, 1e-3, ["x", "sum"], f"method={method}")
    assert rows[1][0] == pytest.approx(WITHIN, rel=1e-3)
    time, _, total = [row for row in rows if row[0] < 100 * WITHIN][-1]
    assert -1e-3 * WITHIN < total * WITHIN / 0.1 - (time - share * WITHIN) < 1.001 * WITHIN


def test_a_change_right_after_the_start_is_not_lost_in_the_first_step(tmp_path):
    """The solver accepts its first step without a check. Here it would be 6 ms long, and the input falls below 1 V after 2 us."""
    lines = ["cx x 0 1n", "rx x 0 3k", ".ic v(x)=2", *reference("ref", WITHIN), *decision("d", "ref", "v(x)>1", WITHIN)]
    rows, _ = _run(tmp_path, lines, 60, 1, ["x", "d"], "method=trap")
    [(moment, step, _)] = _crossings(rows, 1.0)
    assert moment == pytest.approx(2.08e-6, rel=0.05) and step < WITHIN
    assert rows[1][0] == pytest.approx(WITHIN, rel=1e-3)  # Not shorter: the solver takes the order of its equations from this step.


@pytest.mark.parametrize(("method", "reltol"), SETTINGS)
def test_a_held_decision_waits_for_the_other_threshold(tmp_path, method, reltol):
    source = "vx x 0 pwl(0 2 1m 2 1.1m 4.1 2m 4.1 2.1m 3 4m 3 4.1m 1.9 5m 1.9 5.1m 3 6m 3)"
    rule = f"v(x)>4 ? 1 : (v(x)<2 ? 0 : {held('d')})"
    rows, _ = _run(tmp_path, [source, *reference("ref", WITHIN), *decision("d", "ref", rule, WITHIN, "v(x)>4")], 6e-3, 1e-3, ["x", "d"],
                   f"method={method} reltol={reltol:g}")
    changes = [after for (_, _, first), (after, _, second) in pairwise(rows) if (first > 5) != (second > 5)]
    assert changes == pytest.approx([1.09524e-3, 4.09091e-3], abs=WITHIN)


def test_the_reference_carries_a_current_that_hides_the_rounding_of_its_capacitors(tmp_path):
    """The solver holds this current to its tolerance. Of nothing but rounding, 1 pA is hard to reach in a very short step."""
    lines = ["vx x 0 pwl(0 0 1p 2 1 2)", *reference("ref", WITHIN), *decision("d", "ref", "v(x)>1", WITHIN)]
    rows, _ = _run(tmp_path, [*lines, "bload load 0 v=i(vref)"], 1e-5, 1e-6, ["load", "ref"], "method=trap")
    assert all(amperes == pytest.approx(-1000) and volts == -1e5 for _, amperes, volts in rows)


@pytest.mark.parametrize(("ohms", "farads", "edge"), [
    (100, 1e-9, 1e-9), (1000, 1e-10, 1e-12), (1000, 1e-10, 1e-10), (1000, 1e-9, 1e-9), (10000, 1e-10, 1e-11)])
def test_a_run_at_the_tightest_tolerance_gets_to_its_end(tmp_path, ohms, farads, edge):
    """Without the load on the reference all five stood still, but only on amd64."""
    stop = 20 * ohms * farads
    lines = [f"vx x 0 pwl(0 0 {edge:g} 2 1 2)", f"rx x y {ohms:g}", f"cx y 0 {farads:g}", *reference("ref", WITHIN),
             *(line for n in range(3) for line in decision(f"d{n}", "ref", f"v(y)<1.{n}", WITHIN))]
    rows, _ = _run(tmp_path, lines, stop, stop / 100, ["y", "d0"], "method=trap reltol=1e-7")
    end, _, below = rows[-1]
    assert end == pytest.approx(stop) and below < 0.1


def test_the_limiter_sees_a_clipped_copy_of_the_node(tmp_path):
    """The trapezoidal rule can carry the node itself past the thresholds of the limiter. A step of 100 times `within_s` then passed here."""
    visits = (0.43, 0.48, 360, 2500, 0.65, 0.067, 63, 12, 0.57, 0.45, 5.6, 0.095, 280, 0.088, 0.041, 0.22)
    corners, time = [(0.0, 0)], 1e-4
    for number, stay in enumerate(visits):
        corners += [(time, 2 * (number % 2)), (time + WITHIN * 1e-3 * min(stay, 1), 2 - 2 * (number % 2))]
        time += stay * WITHIN
    source = f"bx x 0 v=pwl(time, {', '.join(f'{at:.12g}, {volts}' for at, volts in corners)}, 1, 0)"
    lines = [source, *reference("ref", WITHIN), *decision("d", "ref", "v(x)>1", WITHIN)]
    rows, _ = _run(tmp_path, lines, time + 1e-4, 1e-5, ["x", "d"], "method=trap")
    assert max(step for _, step, _ in _crossings(rows, 1.0)) < WITHIN


@pytest.mark.parametrize("method", ["trap", "gear"])
def test_a_decision_that_is_held_in_the_middle_is_no_doubt(tmp_path, method):
    """A visit of a fifth of `within_s` below the band ends inside it, so the node stays where the visit left it."""
    rule = f"v(x)>1 ? 1 : (v(x)<0.99 ? 0 : {held('d')})"
    source = f"vx x 0 pwl(0 2 1m 2 {1e-3 + 1e-10:.12g} 0.9 {1e-3 + 0.2 * WITHIN:.12g} 0.9 {1e-3 + 0.2 * WITHIN + 1e-10:.12g} 0.995 2m 0.995)"
    lines = [source, *reference("ref", WITHIN), *decision("d", "ref", rule, WITHIN, "v(x)>1"), *doubt("d", "ref", WITHIN, rule)]
    rows, _ = _run(tmp_path, lines, 2e-3, 1e-4, ["d", "ddoubt"], f"method={method}")
    assert 2.5 < rows[-1][1] < 7.5
    assert max(count for _, _, count in rows) < 1


def test_doubt_counts_only_strictly_inside_the_band_and_beyond_the_held_tolerance(tmp_path):
    # Drive the held input separately: 0.51 - 0.5 is slightly more than 0.01, but 0.01 - 0 is exact.
    lines = reference("ref", WITHIN)
    for node, volts, seen, request in [("low", 2.5, 2.5, "1"), ("high", 7.5, 7.5, "0"),
                                       ("equal", 5, 0, "0.01"), ("above", 5, 0, "0.0101"), ("fall", 5, 5, "0")]:
        lines += [f"v{node} {node} 0 {volts}", f"v{node}seen {node}seen 0 {seen}", *doubt(node, "ref", WITHIN, request)]
    lines += ["vplain plain 0 5", *doubt("plain", "ref", WITHIN)]
    counts = ["lowdoubt", "highdoubt", "equaldoubt", "abovedoubt", "falldoubt", "plaindoubt"]
    rows, _ = _run(tmp_path, lines, 3 * WITHIN, WITHIN / 10, counts, "method=trap")
    assert rows[-1][1:] == pytest.approx([0, 0, 0, 3, 3, 3], abs=1e-4)


@pytest.mark.parametrize(("method", "reltol"), SETTINGS)
def test_a_part_at_rest_costs_nothing(tmp_path, method, reltol):
    """A larger reference or capacitor leaves a rounding noise in the currents of a settled timer that never counts as solved."""
    timed = timer("t", "ref", f"({yes('d')}) ? 1e7*min((110-v(t))/5,1) : -v(t)/{WITHIN:g}", "0")
    lines = ["vx x 0 2", *reference("ref", WITHIN), *decision("d", "ref", "v(x)>1", WITHIN), *timed]
    rows, printed = _run(tmp_path, lines, 1e-2, 1e-4, ["x", "t"], f"method={method} reltol={reltol:g}")
    iterations = int(re.search(r"(?im)^transient iterations\s*=\s*(\d+)", printed)[1])
    assert len(rows) < 400 and iterations < 5 * len(rows)
    assert all(105 < volts < 115 for time, _, volts in rows if time > 1e-4)
