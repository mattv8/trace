"""What a study may state and conclude from its runs. The evaluators here are made up, so the truth is known."""

import argparse
import itertools
import json
import math
import random
from collections import Counter
from dataclasses import fields, replace
from functools import partial
from typing import get_args

import pytest

from tracecad.sim import matrix
from tracecad.sim.matrix import CaseResult, MatrixReport, Unavailable
from tracecad.sim.study import engine
from tracecad.sim.study import replay as replaying
from tracecad.sim.study.command import execute
from tracecad.sim.study.engine import REFINEMENT, Problem, run_study
from tracecad.sim.study.report import Ending, Objective
from tracecad.sim.study.space import Space
from tracecad.sim.study.statistics import fraction
from tracecad.sim.study.verdict import Evidence, judge
from tracecad.sim.study_contracts import Plan

SOLVER = {"solver": "test-1"}
OUT = Objective("out", "minimum", 0.0, "V")  # So the margin of a case is its value.
SOURCED = {"unit": "V", "provenance": "assumption", "source": "invented for this test"}
UNIFORM = {"distribution": {"kind": "uniform", "justification": "invented for this test"}}
DRAWN = {"sampling": {"kind": "monte_carlo", "samples": 40, "seed": 1}}


@pytest.fixture(autouse=True)
def in_this_process(monkeypatch):
    """Judge cases as the matrix does, without its worker processes, whose start takes far longer than this arithmetic."""
    def run(cases, evaluate, **_):
        judged = [(case, *matrix._judge(evaluate, case)) for case in cases]
        results = tuple(CaseResult(case, status, metrics, findings, 0.0, provenance)
                        for case, status, metrics, findings, provenance in judged)
        return MatrixReport(tuple(cases), results, {}, {}, ("solver",))

    monkeypatch.setattr(engine, "run_matrix", run)
    monkeypatch.setattr(replaying, "run_matrix", run)


def parameter(name, nominal=0.0, low=-1.0, high=1.0, **extra):
    return {"id": name, "nominal": nominal, "low": low, "high": high, **SOURCED, **extra}


def study(evaluate, *inputs, objectives=(OUT,), refinable=False, unbounded=(), **plan):
    """Run a plan on this evaluator; an input is a name or a whole parameter."""
    declared = [parameter(item) if isinstance(item, str) else item for item in inputs or ("x",)]
    return run_study(Problem("made-up", Plan.model_validate({"parameters": declared, **(plan or {"one_at_a_time": {}})}),
                             tuple(objectives), evaluate, refinable=refinable, unbounded=unbounded))


def solved(case):
    """What a solver leaves behind: its name, and a digest that its settings change as well."""
    return {**SOLVER, "compiled_sha256": f"{sorted(case.axes.items())}"}


def runs(report, stage):
    return sum(record.stage == stage for record in report.records)


# One rule after the other

MISSING, REFUSED = ({"other": 1.0}, []), "the licence server is down"
UNMEASURED = ({"other": 1.0}, ["out: measurement unavailable"])


def answer(case, coarse, fine):
    """The entry for this value of x: a margin, metrics with findings, or the reason why there is no result."""
    entry = (fine if REFINEMENT in case.axes else coarse)[case.axes["x"]]
    if isinstance(entry, str):
        raise Unavailable(entry)
    metrics, findings = entry if isinstance(entry, tuple) else ({"out": entry}, [])
    return metrics, findings, solved(case)


@pytest.mark.parametrize("low, fine, status, named", [
    # The lowest margin of the normal runs is that of x = -1, unless this column says otherwise.
    (1.0, 0.9, "pass", ()),
    (1.0, -0.1, "fail", ("out.minimum", "one-at-a-time-0001")),
    (1.0, ({"out": 0.9}, ["the MCU stops"]), "fail", ("the MCU stops", "one-at-a-time-0001")),
    (1.0, MISSING, "incomplete", ("out", "one-at-a-time-0001")),
    (1.0, UNMEASURED, "incomplete", ("measurement unavailable", "one-at-a-time-0001")),
    (1.0, REFUSED, "incomplete", (REFUSED, "one-at-a-time-0001")),
    (1.0, 0.5, "incomplete", ("out.minimum", "not resolved")),
    (1.0, 2.0, "incomplete", ("out.minimum", "not resolved")),
    (1.0, 1.9, "pass", ()),
    (-0.2, 1.0, "fail", ("out.minimum", "one-at-a-time-0001")),
    (0.0, 0.0, "incomplete", ("out.minimum", "not resolved")),
    (({"out": 1.0}, ["the MCU stops"]), 0.9, "fail", ("the MCU stops", "one-at-a-time-0001")),
    (({"out": 1.0}, ["out: looks odd"]), 0.9, "fail", ("looks odd",)),
    (({"out": -0.2}, ["out: too low"]), -0.2, "fail", ("out.minimum",)),
    (({"other": 1.0}, ["the MCU stops"]), 0.9, "fail", ("the MCU stops", "out was not measured")),
])
def test_every_outcome_has_one_verdict_that_names_its_reason(low, fine, status, named):
    report = study(partial(answer, coarse={0.0: 2.0, -1.0: low, 1.0: 3.0}, fine={-1.0: fine, 0.0: 2.0}), refinable=True)
    assert report.status == status
    reasons = "\n".join((*report.failures, *report.problems))
    assert all(name in reasons for name in named) and bool(reasons) == (status != "pass")
    assert report.summary().startswith(status.upper()) and json.loads(report.to_json())["status"] == status
    [line] = [line for line in report.summary().splitlines() if line.startswith(("  ok ", "  open", "  FAIL"))]
    is_broken = any("out.minimum: broken" in failure for failure in report.failures)
    assert line.split()[0] == ("FAIL" if is_broken else "open" if report.problems else "ok")


@pytest.mark.parametrize("entry, named", [
    (MISSING, "out"), (UNMEASURED, "measurement unavailable"), (REFUSED, REFUSED)])
def test_a_case_or_metric_that_is_missing_keeps_the_study_from_passing(entry, named):
    report = study(partial(answer, coarse={0.0: 2.0, -1.0: 1.0, 1.0: entry}, fine={-1.0: 1.0}), refinable=True)
    assert report.status == "incomplete"
    assert any("one-at-a-time-0002" in problem and named in problem for problem in report.problems)
    assert "  ok " not in report.summary()


@pytest.mark.parametrize("fine, status", [(0.9, 0), (-0.1, 1), (MISSING, 1), (0.5, 1)])
def test_only_a_study_that_passes_ends_the_command_with_zero(fine, status, capsys):
    plan = Plan.model_validate({"parameters": [parameter("x")], "one_at_a_time": {}})
    evaluate = partial(answer, coarse={0.0: 2.0, -1.0: 1.0, 1.0: 3.0}, fine={-1.0: fine})
    options = argparse.Namespace(workers=1, timeout=60.0, report=None, replay=None)
    assert execute(Problem("made-up", plan, (OUT,), evaluate, refinable=True), options) == status
    assert capsys.readouterr().out.startswith("PASS") == (status == 0)


@pytest.mark.parametrize("fine, lowest, case", [
    (0.875, 0.875, "refinement-one-at-a-time-0001"), (1.125, 1.0, "one-at-a-time-0001"), (1.5, 1.0, "one-at-a-time-0001")])
def test_the_headline_shows_the_lowest_margin_of_all_runs(fine, lowest, case):
    """In the last row another case is the worst one after the finer run. The first run stays the lowest margin seen."""
    report = study(partial(answer, coarse={0.0: 2.0, -1.0: 1.0, 1.0: 1.2}, fine={-1.0: fine}), refinable=True)
    finding = report.finding("out.minimum")
    assert (finding.lowest.margin, finding.lowest.case) == (lowest, case) and finding.numerical_change == abs(fine - 1.0)
    [headline] = [line for line in report.summary().splitlines() if "out.minimum" in line and "margin" in line and "+" in line]
    assert f"{lowest:+.4g}" in headline and "one-at-a-time-0001" in headline
    [change] = [line for line in report.summary().splitlines() if "finer solver settings" in line and "changed" in line]
    assert f"{abs(fine - 1.0):.3g}" in change
    assert json.loads(report.to_json())["findings"][0]["lowest"]["margin"] == lowest


def two_bounds(case):
    """`a` is worst at x = -1 and `b` at x = 1, where only finer steps show that `a` breaks its bound too."""
    x, fine = case.axes["x"], REFINEMENT in case.axes
    return {"a": -0.5 if fine and x == 1 else 2 + x, "b": 2 - x}, [], solved(case)


def test_a_finer_run_is_judged_by_every_bound():
    bounds = [Objective("a", "minimum", 0.0), Objective("b", "minimum", 0.0)]
    report = study(two_bounds, objectives=bounds, refinable=True)
    assert report.status == "fail" and any("a.minimum" in failure for failure in report.failures)
    assert report.finding("a.minimum").refined.margin == -0.5


def one_deck(case, digests=(None, None), value=1.0):
    """The same result every time, with the digest for normal or that for finer settings."""
    digest = digests[REFINEMENT in case.axes]
    return {"out": value}, [], SOLVER if digest is None else {**SOLVER, "compiled_sha256": digest}


@pytest.mark.parametrize("digests, is_shown", [
    (("deck", "finer deck"), True), (("deck", "deck"), False), ((None, None), False), (("deck", None), False)])
def test_a_finer_run_has_to_show_that_its_settings_differ(digests, is_shown):
    """An evaluator can promise finer settings and ignore them. Then both runs agree, which says nothing about the solver."""
    report = study(partial(one_deck, digests=digests), parameter("x", **UNIFORM), refinable=True, **DRAWN)
    named = [problem for problem in report.problems if "refinement-nominal-0001" in problem and "circuit" in problem]
    assert (report.status, len(named)) == (("pass", 0) if is_shown else ("incomplete", 1))
    assert (report.sampling.failing is not None) == (report.finding("out.minimum").numerical_change is not None) == is_shown
    assert study(partial(one_deck, digests=digests)).status == "pass"


def test_the_judge_misses_the_finer_run_of_a_worst_case():
    """The engine always solves it again. The judge does not take that for granted."""
    report = study(partial(answer, coarse={0.0: 2.0, -1.0: 1.0, 1.0: 3.0}, fine={-1.0: 1.0}), refinable=True)
    [refined] = [record for record in report.records if record.stage == "refinement"]
    evidence = Evidence((OUT,), (), report.records[:3], {"one-at-a-time-0001": refined}, {"one-at-a-time": 2})
    assert judge(evidence).status == "pass"
    for other in ({}, {"nominal-0001": refined}):
        verdict = judge(replace(evidence, refined=other))
        assert verdict.status == "incomplete" and "one-at-a-time-0001" in verdict.gaps[0]
    for nothing in ({"objectives": ()}, {"methods": {}}):
        assert judge(replace(evidence, **nothing)).status == "incomplete"


@pytest.mark.parametrize("refinable", [True, False])
def test_the_report_says_when_nothing_was_solved_again(refinable):
    evaluate = partial(answer, coarse={0.0: 2.0, -1.0: 1.0, 1.0: 3.0}, fine={-1.0: 1.0})
    assert ("Nothing was solved again" in study(evaluate, refinable=refinable).summary()) != refinable


def nothing_recorded(case):
    return {"out": 1.0 + case.axes["x"] / 4}, [], {}


def test_a_solver_that_nobody_recorded_is_missing_evidence():
    report = study(nothing_recorded)
    assert report.status == "incomplete" and all("solver" in problem for problem in report.problems)


def two_solvers(case):
    return {"out": 1.0}, [], {"solver": f"test-{2 if case.axes['x'] > 0 else 1}"}


def test_two_solvers_do_not_make_one_study():
    report = study(two_solvers)
    assert report.status == "incomplete" and any("solver differs" in problem for problem in report.problems)


def without_a_limit(case):
    return {"out": 1.0, "free": 1.0}, ["free: no acceptance bounds"], SOLVER


def test_an_assertion_without_a_bound_is_named_once():
    report = study(without_a_limit, unbounded=("free",))
    assert report.status == "incomplete" and not report.failures
    [problem] = report.problems
    assert "free" in problem


@pytest.mark.parametrize("finding, status", [("out: too noisy to read", "incomplete"), ("out", "fail"), ("outage: the rail is gone", "fail")])
def test_only_a_finding_that_names_its_assertion_and_a_colon_is_missing_evidence(finding, status):
    entry = ({"other": 1.0}, [finding])
    report = study(partial(answer, coarse={0.0: 2.0, -1.0: 1.0, 1.0: entry}, fine={}))
    assert report.status == status and bool(report.failures) == (status == "fail")


# What a Python caller hands over

WRONG_BOUNDS = [
    ("limit", math.nan), ("limit", math.inf), ("limit", -math.inf), ("limit", "0"), ("limit", None), ("limit", True), ("limit", 10 ** 400),
    ("bound", "min"), ("bound", ""), ("bound", None), ("assertion", ""), ("assertion", "out: low"), ("assertion", None), ("unit", None)]


@pytest.mark.parametrize("name, value", WRONG_BOUNDS)
def test_a_bound_that_nothing_can_break_is_refused(name, value):
    with pytest.raises((ValueError, TypeError)):
        replace(OUT, **{name: value})


def test_every_field_of_a_bound_is_checked():
    assert {name for name, _ in WRONG_BOUNDS} == {field.name for field in fields(Objective)}


def with_a_changed_plan(**changes):
    """A plan that was valid when it was read. Its fields can still be set afterwards."""
    plan = Plan.model_validate({"parameters": [parameter("x")], "one_at_a_time": {}})
    for name, value in changes.items():
        setattr(plan.parameters[0], name, value)
    return plan


@pytest.mark.parametrize("wrong, message", [
    ({"objectives": ()}, "bound"), ({"objectives": (OUT, replace(OUT, limit=1.0))}, "out.minimum"),
    ({"identity": {"design": 5}}, "identity"), ({"identity": {"solver": "mine"}}, "solver"),
    ({"plan": {"parameters": []}}, "Plan"), ({"plan": with_a_changed_plan(high=math.nan)}, "high"),
    ({"plan": with_a_changed_plan(nominal=5.0)}, "nominal"), ({"name": None}, "name")])
def test_a_problem_that_cannot_be_judged_is_refused_before_it_runs(wrong, message):
    right = {"name": "made-up", "plan": with_a_changed_plan(), "objectives": (OUT,), "evaluate": linear}
    assert run_study(Problem(**right)).status == "fail"
    with pytest.raises((ValueError, TypeError), match=message):
        Problem(**right | wrong)


@pytest.mark.parametrize("extra, message", [
    ({"parameters": [parameter("x", 0.0, -1.7e308, 1.7e308)]}, "x"), ({"parameters": [parameter("x", 1.0, 1e-300, 1e300, scale="log")]}, "x"),
    ({"parameters": [parameter("x")], "derived": [
        {"id": "far", "of": "x", "curve": [[-1.0, 1e300], [1.0, 1e300]], "times": "x", "plus": "x", **SOURCED},
        {"id": "beyond", "of": "x", "curve": [[-1.0, 1e300], [1.0, 1e300]], "times": "far", **SOURCED}]}, "beyond")])
def test_ranges_that_overflow_are_refused(extra, message):
    with pytest.raises(ValueError, match=message):
        Space(Plan.model_validate({"one_at_a_time": {}, **extra}))


def test_values_too_large_to_add_up_are_missing_evidence():
    """Each of them just meets its bound, but their sum does not fit into a float."""
    report = study(partial(one_deck, value=1.5e308), parameter("x", **UNIFORM), objectives=(replace(OUT, limit=1.5e308),), **DRAWN)
    assert report.status == "incomplete" and report.sampling.failing is None and json.loads(report.to_json())


def enormous(case, stage, value):
    """Every case has a margin of its own, except that those of one stage return this value."""
    return {"out": value if case.id.startswith(stage) else 2.0 + case.axes["x"]}, [], solved(case)


@pytest.mark.parametrize("stage", ["nominal", "one-at-a-time", "sampling", "search", "refinement"])
@pytest.mark.parametrize("value, limit", [(1e308, -1e308), (-1e308, 1e308), (1.5e308, 1.0), (1.5e308, 1.5e308)])
def test_a_margin_too_large_to_compare_is_missing_evidence(stage, value, limit):
    """Its size, or the sums that a report needs, do not fit into a float, so it shows nothing."""
    report = study(partial(enormous, stage=stage, value=value), parameter("x", **UNIFORM), objectives=(replace(OUT, limit=limit),),
                   refinable=True, one_at_a_time={}, sampling={"kind": "monte_carlo", "samples": 4, "seed": 1}, search={"max_runs": 8})
    named = stage if runs(report, stage) else "nominal"  # Without any usable margin there is no worst case to solve again.
    assert report.status != "pass" and any(named in problem and "out.minimum" in problem for problem in report.problems)
    assert "  ok " not in report.summary() and json.loads(report.to_json())["status"] == report.status
    assert stage != "sampling" or report.sampling.failing is None


# Random studies against a rule that shares no code with the engine

CHANCES = {"clean": (0.0, 0.0, 0.0), "broken": (0.03, 0.0, 0.0), "silent": (0.0, 0.05, 0.0), "refused": (0.0, 0.0, 0.05)}
LIMITS = {("a", "minimum"): 5.0, ("a", "maximum"): 8.4, ("b", "maximum"): 7.0}


def made_up(case, seed, kind, noise, seen):
    """A repeatable outcome for this case, noted in `seen` as it was before the engine could change it."""
    inputs = tuple(sorted((name, value) for name, value in case.axes.items() if name != REFINEMENT))
    fine = REFINEMENT in case.axes
    normal, draw = random.Random(f"{seed} {inputs}"), random.Random(f"{seed} {inputs} {fine}")
    beyond = 0.05 if kind == "broken" else -0.2
    metrics = {"a": normal.uniform(5.0 - beyond, 8.4 + beyond), "b": normal.uniform(4.0, 7.0 + beyond)}
    metrics = {name: value + (draw.gauss(0, noise) if fine else 0.0) for name, value in metrics.items()}
    rejects, silences, refuses = (draw.random() < chance for chance in CHANCES[kind])
    if silences:
        del metrics[draw.choice("ab")]
    findings = ["the evaluator objects"] if rejects else []
    seen.append((inputs, fine, None if refuses else dict(metrics), findings))
    if refuses:
        raise Unavailable("no licence")
    return metrics, findings, solved(case)


def slack(metrics):
    """How far each measured value stays inside its limits."""
    return {(name, side): limit - metrics[name] if side == "maximum" else metrics[name] - limit
            for (name, side), limit in LIMITS.items() if name in metrics}


def rightful(seen, refinable):
    """The verdict on what the evaluator really answered."""
    answers = {(inputs, fine): (metrics if metrics is None else slack(metrics), findings) for inputs, fine, metrics, findings in seen}
    assert len(answers) == len(seen), "a case ran twice"
    given = [(margins, findings) for margins, findings in answers.values() if margins is not None]
    if any(findings or min(margins.values(), default=1) < 0 for margins, findings in given):
        return "fail"
    if len(given) < len(answers) or any(len(margins) < len(LIMITS) for margins, _ in given):
        return "incomplete"
    if len({inputs for inputs, _ in answers}) == 1:
        return "incomplete"  # No method ran anything besides the nominal case.
    for name in LIMITS if refinable else ():
        coarse = {inputs: margins[name] for (inputs, fine), (margins, _) in answers.items() if not fine}
        finer = {inputs: margins[name] for (inputs, fine), (margins, _) in answers.items() if fine}
        assert min(coarse, key=coarse.get) in finer, "the worst case was not solved again"
        if max(abs(finer[inputs] - coarse[inputs]) for inputs in finer) >= min(*coarse.values(), *finer.values()):
            return "incomplete"
    return "pass"


def test_random_studies_get_the_verdict_of_an_independent_rule():
    bounds = [Objective(name, side, limit) for (name, side), limit in LIMITS.items()]
    methods = ({"one_at_a_time": {}}, {"extremes": {}}, {"sampling": {"kind": "monte_carlo", "samples": 5, "seed": 1}},
               {"extremes": {}, "search": {"max_runs": 12}})
    trapped = {"orderings": [{"lower": "x", "upper": "y"}, {"lower": "y", "upper": "x"}]}
    counted, seeds = Counter(), itertools.count()
    while counted.total() < 500:
        seed = next(seeds)
        draw = random.Random(seed)
        kind, noise, refinable = draw.choice(list(CHANCES)), draw.choice([0.001, 0.05, 0.3]), draw.random() < 0.7
        plan, seen = draw.choice(methods) | (trapped if draw.random() < 0.05 else {}), []
        evaluate = partial(made_up, seed=seed, kind=kind, noise=noise, seen=seen)
        try:
            report = study(evaluate, "x", "y", objectives=bounds, refinable=refinable, **plan)
        except ValueError:
            assert [metrics for _, _, metrics, _ in seen] == [None]  # Without a nominal result a study stops at once.
            continue
        assert report.status == rightful(seen, refinable), (seed, kind, noise, plan, report.summary())
        assert (report.status == "pass") == (not report.failures and not report.problems)
        assert (report.status == "fail") == bool(report.failures)
        counted[report.status] += 1
    assert min(counted[status] for status in ("pass", "fail", "incomplete")) > 80, counted


# What a method says it ran

def linear(case, weights=(), offset=0.0):
    """A weighted sum of the inputs; without weights each input counts once."""
    values = tuple(case.axes.values())
    return {"out": offset + sum(a * b for a, b in zip(weights or (1.0,) * len(values), values, strict=True))}, [], SOLVER


def test_corners_that_the_orderings_forbid_are_not_claimed():
    """The ordering forbids every corner. The input y = 0.5 alone is allowed and would break the bound."""
    valley = {"id": "d", "of": "x", "curve": [[0.0, 1.0], [0.25, 0.0], [1.0, 1.0]], **SOURCED}
    report = study(partial(linear, weights=(0.0, -1.0), offset=0.4), parameter("x", 0.25, 0.0, 1.0), parameter("y", 0.2, 0.2, 0.5),
                   derived=[valley], orderings=[{"lower": "d", "upper": "y"}], extremes={})
    corners = report.combination
    assert (corners.planned, corners.as_planned, corners.moved, corners.forbidden, corners.runs) == (4, 0, 0, 4, 0)
    assert "All" not in corners.statement and len(report.records) == 1
    assert report.status == "incomplete" and any("extremes" in problem for problem in report.problems)


def test_a_method_that_repeats_the_nominal_case_has_no_case_of_its_own():
    """Only x = 0 satisfies x <= x / 2. That is the nominal case and one of the two corners."""
    half = {"id": "half", "of": "x", "curve": [[0.0, 0.0], [1.0, 0.5]], **SOURCED}
    report = study(partial(linear, offset=1.0), parameter("x", 0.0, 0.0, 1.0), derived=[half],
                   orderings=[{"lower": "x", "upper": "half"}], extremes={})
    assert (report.combination.as_planned, report.combination.moved, report.combination.runs) == (1, 1, 0)
    assert report.status == "incomplete" and any("extremes" in problem for problem in report.problems)


def test_moved_corners_are_counted_and_stay_within_the_budget():
    """One of four corners is forbidden, and two allowed ones lie next to it, so one of these does not fit."""
    inputs = parameter("x", 0.5, 0.0, 2.0), parameter("y", 2.5, 1.0, 3.0)
    ordered = {"orderings": [{"lower": "x", "upper": "y"}]}
    tight, wide = (study(linear, *inputs, extremes={"max_runs": budget}, **ordered) for budget in (4, 5))
    for report, left_out in ((tight, 1), (wide, 0)):
        corners = report.combination
        assert (corners.planned, corners.as_planned, corners.moved, corners.forbidden) == (4, 3, 1, 0)
        assert corners.runs == runs(report, "extremes") == 5 - left_out
        assert (corners.replacements_found, corners.replacements_run) == (2, 2 - left_out)
        assert "All" not in corners.statement and "3 of 4" in corners.statement
        assert f"found 2 allowed inputs near them and ran {2 - left_out}" in corners.statement
        assert ("max_runs" in corners.statement) == bool(left_out)
        assert not report.finding("out.minimum").main_effects


def test_a_single_change_stays_single_where_an_ordering_ends_it():
    report = study(linear, parameter("x", 0.5, 0.0, 2.0), parameter("y", 1.5, 1.0, 3.0), one_at_a_time={},
                   orderings=[{"lower": "x", "upper": "y"}])
    singles = sorted(tuple(record.vector.values()) for record in report.records if record.stage == "one-at-a-time")
    assert singles == [(0.0, 1.5), (0.5, 1.0), (0.5, 3.0), (pytest.approx(1.5), 1.5)]
    assert (report.one_at_a_time.as_planned, report.one_at_a_time.moved) == (3, 1)


SIX = "abcdef"


def test_the_budget_of_a_screening_includes_the_corner_that_it_predicts():
    """Six inputs take 16 runs. A corner outside the design is worst, and only its prediction finds it."""
    weights = (1.0, 1.0, 1.0, 1.0, 1.0, -1.0)
    without, complete = (study(partial(linear, weights=weights, offset=5.5), *SIX, extremes={"max_runs": budget})
                         for budget in (16, 17))
    assert (without.combination.runs, runs(without, "extremes")) == (16, 16) and without.status == "pass"
    assert (complete.combination.runs, runs(complete, "extremes")) == (17, 17) and complete.status == "fail"
    assert "max_runs" in without.combination.statement and "max_runs" not in complete.combination.statement
    assert {effect.axis: effect.change for effect in complete.finding("out.minimum").main_effects} == {
        name: pytest.approx(2 * weight) for name, weight in zip(SIX, weights, strict=True)}


def test_a_screening_that_cannot_fit_is_refused_before_anything_runs():
    seen = []
    with pytest.raises(ValueError, match="16 runs"):
        study(lambda case: seen.append(case) or linear(case), *SIX, extremes={"max_runs": 15})
    assert not seen


def refuses_one_corner(case):
    if all(value == 1.0 for value in case.axes.values()):
        raise Unavailable("no licence")
    return linear(case, offset=10.0)


def test_a_screening_with_a_missing_row_gives_no_effects():
    report = study(refuses_one_corner, *SIX, extremes={"max_runs": 32})
    assert report.status == "incomplete" and not report.finding("out.minimum").main_effects
    assert "interactions" not in report.combination.statement


# Probabilities

def test_probabilities_name_the_draws_that_the_orderings_allow():
    inputs = parameter("x", 0.0, 0.0, 1.0, **UNIFORM), parameter("y", 0.5, 0.0, 1.0, **UNIFORM)
    report = study(partial(linear, weights=(-1.0, 1.0)), *inputs, orderings=[{"lower": "x", "upper": "y"}],
                   sampling={"kind": "monte_carlo", "samples": 30, "seed": 3})
    sampling = report.sampling
    assert 0 < sampling.samples < 30 == sampling.samples + sampling.rejected and sampling.failing.most == 0
    assert "orderings" in sampling.statement and f"{sampling.samples} of 30 draws" in sampling.statement


@pytest.mark.parametrize("distribution", [UNIFORM, {}])
def test_samples_that_are_all_rejected_show_nothing(distribution):
    report = study(linear, parameter("x", **distribution), parameter("y", **distribution),
                   orderings=[{"lower": "x", "upper": "y"}, {"lower": "y", "upper": "x"}],
                   sampling={"kind": "monte_carlo", "samples": 20, "seed": 3})
    assert (report.sampling.samples, report.sampling.rejected, report.sampling.failing) == (0, 20, None)
    assert "cover" not in report.sampling.statement and "all 20 draws" in report.sampling.statement
    assert report.status == "incomplete" and any("sampling" in problem for problem in report.problems)


def half_answered(case, otherwise):
    """Only inputs below their nominal value have a result."""
    if case.axes["x"] <= 0:
        return {"out": 1.0}, [], SOLVER
    if isinstance(otherwise, str):
        raise Unavailable(otherwise)
    return otherwise, [], SOLVER


@pytest.mark.parametrize("otherwise", [REFUSED, {"other": 1.0}, {"out": math.nan}])
def test_samples_without_a_result_give_no_probability(otherwise):
    report = study(partial(half_answered, otherwise=otherwise), parameter("x", **UNIFORM),
                   sampling={"kind": "monte_carlo", "samples": 8, "seed": 1})
    silent = sum(record.vector["x"] > 0 for record in report.records)
    assert 0 < silent < 8 and report.sampling.failing is None and report.sampling.unmeasured == silent
    assert report.status == "incomplete" and f"{silent} of them were not measured" in report.sampling.statement


def shifted(case, by, spare=()):
    """The margin is x. Finer settings move that of `out` by `by`, and may fail to show another assertion."""
    fine = REFINEMENT in case.axes
    metrics = {"out": case.axes["x"] + (by if fine else 0.0), "steady": case.axes["x"] + 0.5}
    return {name: value for name, value in metrics.items() if not (fine and name in spare)}, [], solved(case)


TWO_BOUNDS = (OUT, Objective("steady", "minimum", 0.0))


@pytest.mark.parametrize("by", [0.0, 0.25, -0.25, 3.0])
def test_a_probability_leaves_room_for_the_error_of_the_solver(by):
    """A sample whose margin is no larger than what the finer settings changed can count either way."""
    report = study(partial(shifted, by=by), parameter("x", **UNIFORM), refinable=True, objectives=TWO_BOUNDS, **DRAWN)
    margins = [record.vector["x"] for record in report.records if record.stage == "sampling"]
    failing, error = report.sampling.failing, abs(report.finding("out.minimum").refined.change)
    assert error == pytest.approx(abs(by)) and len(margins) == failing.samples == 40
    sure = sum(margin < -error or margin + 0.5 < 0 for margin in margins)
    possible = sum(margin <= error or margin + 0.5 <= 0 for margin in margins)
    assert (failing.least, failing.most) == (sure, possible) and failing.estimate == (sure / 40, possible / 40)
    assert (failing.low, failing.high) == (fraction(sure, sure, 40).low, fraction(possible, possible, 40).high)
    assert report.sampling.failing_by_assertion["steady"].least == report.sampling.failing_by_assertion["steady"].most
    says_so = f"{possible - sure} of these samples" in report.sampling.statement
    assert says_so == (possible > sure) == bool(by)


def test_a_probability_is_not_contradicted_by_a_finer_run():
    """All eight samples keep the bound by 0.1, and the finer run of the worst one breaks it by 0.1."""
    report = study(lambda case: ({"out": -0.1 if REFINEMENT in case.axes else 0.1}, [], solved(case)), parameter("x", **UNIFORM), refinable=True,
                   sampling={"kind": "monte_carlo", "samples": 8, "seed": 1})
    assert report.status == "fail" and (report.sampling.failing.least, report.sampling.failing.most) == (0, 8)
    assert (report.sampling.failing.low, report.sampling.failing.high) == (0.0, 1.0)


def stepped(case):
    """Four equally likely margins, and finer settings take 0.25 V away."""
    margin = (-0.5, -0.25, 0.25, 0.5)[int(2 * case.axes["x"] + 2)]
    return {"out": margin - (0.25 if REFINEMENT in case.axes else 0.0)}, [], solved(case)


def test_a_margin_as_large_as_the_error_can_count_either_way():
    report = study(stepped, parameter("x", **UNIFORM), refinable=True, **DRAWN)
    found = Counter(record.result.metrics["out"] for record in report.records if record.stage == "sampling")
    assert len(found) == 4 and (report.sampling.failing.least, report.sampling.failing.most) == (found[-0.5], 40 - found[0.5])


def test_a_margin_of_zero_is_not_broken():
    report = study(lambda case: ({"out": max(case.axes["x"], 0.0)}, [], SOLVER), parameter("x", **UNIFORM), **DRAWN)
    assert report.status == "pass" and (report.sampling.failing.least, report.sampling.failing.most) == (0, 0)


def test_without_finer_runs_a_probability_counts_the_samples_as_they_are():
    report = study(partial(shifted, by=0.25), parameter("x", **UNIFORM), **DRAWN)
    broken = sum(record.vector["x"] < 0 for record in report.records if record.stage == "sampling")
    assert (report.sampling.failing.least, report.sampling.failing.most) == (broken, broken)
    assert "either way" not in report.sampling.statement and "numerical error of the margins is not known" in report.summary()


def test_an_error_that_nobody_measured_leaves_no_probability():
    """The finer runs show `out` but not `steady`, so nobody knows how exact that bound's margins are."""
    report = study(partial(shifted, by=0.0, spare=("steady",)), parameter("x", **UNIFORM), refinable=True, objectives=TWO_BOUNDS, **DRAWN)
    assert report.status != "pass" and report.sampling.failing is None
    assert "steady.minimum" in report.sampling.statement and "%" not in report.sampling.statement


def test_a_latin_hypercube_claims_no_interval():
    """Its samples depend on each other, so neither the interval nor the error of independent samples holds."""
    report = study(linear, parameter("x", **UNIFORM), parameter("y", **UNIFORM),
                   sampling={"kind": "latin_hypercube", "samples": 40, "seed": 1})
    failing, moments = report.sampling.failing, report.sampling.metrics["out"]
    assert failing.estimate == (pytest.approx(0.5, abs=0.1),) * 2 and (failing.low, failing.high) == (None, None)
    assert moments.mean == pytest.approx(0, abs=0.05) and moments.mean_error is None and moments.deviation > 0
    assert "no interval" in report.sampling.statement and json.loads(report.to_json())["sampling"]["failing"]["low"] is None


# The search

def dip(case, centre=(0.25, 0.75), width=0.02):
    """Flat at +1 except for a dip to -1."""
    away = math.dist(tuple(case.axes.values()), centre)
    return {"out": min(1.0, 2 * (away / width) ** 2 - 1)}, [], SOLVER


HALVES = parameter("x", 0.5, 0.0, 1.0), parameter("y", 0.5, 0.0, 1.0)


def test_a_search_without_anything_to_follow_spends_its_budget_and_says_so():
    report = study(dip, *HALVES, search={"max_runs": 8})
    assert (runs(report, "search"), report.search.runs, report.search.descents) == (8, 8, 0)
    assert "nothing to follow" in report.search.statement
    assert "not a limit on how bad it can get" in report.summary()


def test_a_search_follows_a_dip_that_only_its_later_points_find():
    """The first two rounds of 50 points see nothing but +1. What the third leaves of the budget walks down into the dip."""
    report = study(partial(dip, width=0.08), *HALVES, search={"max_runs": 200, "seed": 3})
    margins = [record.result.metrics["out"] for record in report.records if record.stage == "search"]
    assert set(margins[:100]) == {1.0} and min(margins[100:150]) < 1
    assert report.status == "fail" and report.finding("out.minimum").worst.margin == pytest.approx(-1, abs=0.05)
    assert len(margins) == report.search.runs <= 200 and report.search.descents > 0


def bowl(case):
    x, y = case.axes["x"], case.axes["y"]
    return {"out": (x - 0.2) ** 2 + 2 * (y - 0.8) ** 2 - 0.004, "flat": 1.0}, [], SOLVER


def blind(case):
    """The bowl, but nothing that the search asks for has a result."""
    if case.id.startswith("search"):
        raise Unavailable("no licence")
    return bowl(case)


def half_blind(case, everywhere=False):
    """The bowl without its margin next to its lowest point, where the descents end, and with that of `flat`."""
    metrics, findings, provenance = bowl(case)
    if everywhere or 0 < metrics["out"] + 0.004 < 1e-3:
        del metrics["out"]
    return metrics, findings, provenance


def narrow(share, *names):
    """Only this share of the range of each input is allowed, around 0.5. From outside, nothing can be moved there."""
    depths = [{"id": f"depth-{name}", "of": name, "curve": [[0.0, 0.5], [0.5, 0.0], [1.0, 0.5]], **SOURCED} for name in names]
    window = {"id": "window", "of": names[0], "curve": [[0.0, share / 2], [1.0, share / 2]], **SOURCED}
    return {"derived": [*depths, window], "orderings": [{"lower": depth["id"], "upper": "window"} for depth in depths]}


def far_blind(case):
    """The bowl without a result at the upper bound of y, which is not next to the lowest point."""
    if case.axes["y"] == 1.0:
        raise Unavailable("no licence")
    return bowl(case)


def last_point(case):
    """Flat, except for the last point that a budget of eight runs pays for."""
    return {"out": 0.5 if case.id == "search-0008" else 1.0, "flat": 1.0}, [], SOLVER


FLAT = Objective("flat", "minimum", 0.0)
ENDINGS = [
    (bowl, {"search": {"max_runs": 50, "starts": 2}}, "budget used", "nothing to follow"),  # The better descent is done.
    (last_point, {"search": {"max_runs": 8}}, "budget used", "nothing to follow"),
    (far_blind, {"search": {"max_runs": 200}}, "nothing worse nearby", "nothing to follow"),
    (bowl, {"search": {"max_runs": 12}}, "budget used", "nothing to follow"),
    (bowl, {"search": {"max_runs": 200}}, "nothing worse nearby", "nothing to follow"),
    (blind, {"extremes": {}, "search": {"max_runs": 200}}, "a neighbour could not be measured", "nothing to follow"),
    (half_blind, {"search": {"max_runs": 200}}, "a neighbour could not be measured", "nothing to follow"),
    (partial(half_blind, everywhere=True), {"search": {"max_runs": 200}}, "no measured point", "nothing to follow"),
    (bowl, {"search": {"max_runs": 200}, **narrow(0.0, "x", "y")}, "no new admissible point", "no new admissible point")]


@pytest.mark.parametrize("evaluate, plan, ending, flat_ending", ENDINGS, ids=[f"{index} {row[2]}" for index, row in enumerate(ENDINGS)])
def test_a_search_names_why_it_ended_for_every_bound(evaluate, plan, ending, flat_ending):
    report = study(evaluate, *HALVES, objectives=(OUT, FLAT), **plan)
    assert report.search.endings == {"out.minimum": ending, "flat.minimum": flat_ending}
    assert runs(report, "search") == report.search.runs <= plan["search"]["max_runs"]
    assert all(f"{name}: {reason}" in report.search.statement for name, reason in report.search.endings.items())
    assert report.search.converged == report.search.descents > 0 or ending != "nothing worse nearby"
    assert report.search.converged == 0 or ending in ("nothing worse nearby", "budget used")


def test_every_ending_of_a_search_occurs():
    assert {ending for *_, first, second in ENDINGS for ending in (first, second)} == set(get_args(Ending))


@pytest.mark.parametrize("seed", range(4))
def test_a_batch_without_an_allowed_point_does_not_end_the_search(seed):
    """Five draws in six are forbidden, and a batch has two of them. So most batches are empty, and still the budget is used."""
    report = study(partial(linear, weights=(0.0,)), HALVES[0], search={"max_runs": 8, "seed": seed}, **narrow(1 / 6, "x"))
    assert report.search.runs == runs(report, "search") == 8 and report.search.endings == {"out.minimum": "nothing to follow"}


def test_a_search_that_finds_no_allowed_point_says_how_many_it_drew():
    report = study(partial(linear, weights=(0.0, 0.0)), *HALVES, search={"max_runs": 8}, **narrow(0.0, "x", "y"))
    assert report.search.runs == 0 and report.search.draws >= 1000
    assert f"in {report.search.draws} draws" in report.search.statement and report.status == "incomplete"


def test_all_allowed_neighbours_are_measured_before_a_descent_ends():
    """Where the ordering forbids more y, the study can take that back or give x more as well. Only the second way leads down."""
    report = study(partial(linear, weights=(-3.0, 1.0), offset=9.0), parameter("y", 0.5, 0.0, 1.0), parameter("x", 0.5, 0.0, 1.0),
                   orderings=[{"lower": "y", "upper": "x"}], search={"max_runs": 200})
    worst = report.record(report.finding("out.minimum").worst.case)
    assert worst.vector == {"y": 1.0, "x": 1.0} and report.search.endings == {"out.minimum": "nothing worse nearby"}


def rounding(case):
    return {"out": 0.3 if case.axes["x"] < 0.5 else 0.1 + 0.2}, [], SOLVER


def test_margins_that_differ_by_rounding_are_nothing_to_follow():
    report = study(rounding, *HALVES, search={"max_runs": 16})
    assert report.search.endings == {"out.minimum": "nothing to follow"} and runs(report, "search") == 16


def two_basins(case):
    """`a` has a wide basin that a descent finds first, and a deeper one near the corner to which `b` leads."""
    x, y = case.axes["x"], case.axes["y"]
    wide, deep = 4 * ((x - 0.2) ** 2 + (y - 0.2) ** 2) - 0.5, 40 * ((x - 0.9) ** 2 + (y - 0.9) ** 2) - 1.5
    return {"a": min(wide, deep), "b": 2.0 - x - y}, [], SOLVER


def test_a_bound_is_searched_again_where_another_one_finds_it_worse():
    bounds = [Objective("a", "minimum", 0.0), Objective("b", "minimum", -1.0)]
    report = study(two_basins, parameter("x", 0.3, 0.0, 1.0), parameter("y", 0.3, 0.0, 1.0), objectives=bounds,
                   search={"max_runs": 200, "starts": 1})
    assert report.search.endings["a.minimum"] == "nothing worse nearby"
    assert min(margin for record in report.records if record.stage == "search"
               for margin in [record.result.metrics["a"]]) == pytest.approx(-1.5, abs=0.01)


def test_the_margins_of_a_case_are_not_computed_again_at_every_step(monkeypatch):
    counted, margin = [], Objective.margin
    monkeypatch.setattr(Objective, "margin", lambda self, metrics: counted.append(self) or margin(self, metrics))
    report = study(bowl, *HALVES, extremes={}, search={"max_runs": 65})
    assert len(report.records) > 40 and len(counted) <= 6 * len(report.records)


# Explaining the worst case

INPUTS = 12


def study_of_a_sum(**methods):
    return study(linear, *(f"p{index}" for index in range(INPUTS)), objectives=(Objective("out", "minimum", -0.5),), **methods)


def test_moving_inputs_alone_does_not_turn_into_a_search():
    """Every pair of moves is worse than the worst single move, yet no pair was declared."""
    report = study_of_a_sum(one_at_a_time={})
    assert {record.stage for record in report.records} == {"nominal", "one-at-a-time"}
    assert len(report.records) == 1 + 2 * INPUTS and report.finding("out.minimum").worst.margin == -0.5


def test_explaining_a_worst_case_has_a_fixed_cost():
    """In a random sample most inputs can still move for the worse; following each of them would be a search."""
    report = study_of_a_sum(sampling={"kind": "latin_hypercube", "samples": 8, "seed": 1})
    assert INPUTS <= runs(report, "attribution") <= 2 * INPUTS
    finding = report.finding("out.minimum")
    explained = report.record(finding.explained)
    assert {effect.axis: effect.change for effect in finding.restored} == {
        axis: pytest.approx(-value) for axis, value in explained.vector.items() if value}
    assert finding.worst.case != finding.explained


def separate(case):
    return {"a": 2 + case.axes["x"], "b": 2 + case.axes["y"]}, [], SOLVER


def test_only_an_input_that_moves_no_margin_at_all_is_called_idle():
    report = study(separate, "x", "y", "z", objectives=(Objective("a", "minimum", 0.0), Objective("b", "minimum", 0.0)))
    assert report.without_effect == ("z",)


def product(case):
    return {"out": 2 + case.axes["x"] * case.axes["y"]}, [], SOLVER


@pytest.mark.parametrize("joint, idle", [({}, ("x", "y", "z")), ({"extremes": {}}, ("z",))])
def test_inputs_that_act_only_together_are_not_idle_in_a_joint_study(joint, idle):
    """Alone neither x nor y moves the margin. In the worst corner, putting either back to nominal does."""
    report = study(product, "x", "y", "z", one_at_a_time={}, **joint)
    assert report.without_effect == idle


def stairs(case):
    lowest = {(1.0, 1.0, 1.0): 4.0, (0.0, 1.0, 1.0): 3.0, (0.0, 0.0, 1.0): 2.0}
    return {"out": lowest.get(tuple(case.axes.values()), 10.0)}, [], SOLVER


def test_every_line_about_a_case_names_that_case():
    """Explaining the worst corner twice ends at a case that nothing explains, so the lines belong to another one."""
    report = study(stairs, "x", "y", "z", extremes={})
    finding, lines = report.finding("out.minimum"), report.summary().splitlines()
    assert (finding.worst.margin, report.record(finding.explained).vector) == (2.0, {"x": 0.0, "y": 1.0, "z": 1.0})
    assert finding.interior == ("x",) and finding.restored
    about = [line for line in lines if "regained" in line or "between the bounds" in line]
    assert len(about) == 2 and all(finding.explained in line for line in about)


def test_the_report_records_derived_values_too():
    volts = {"id": "volts", "of": "x", "curve": [[-1.0, 4.0], [1.0, 6.0]], **SOURCED}
    cases = json.loads(study(linear, "x", derived=[volts], one_at_a_time={}).to_json())["cases"]
    assert [(case["inputs"], case["derived"]) for case in cases] == [
        ({"x": 0.0}, {"volts": 5.0}), ({"x": -1.0}, {"volts": 4.0}), ({"x": 1.0}, {"volts": 6.0})]


# Replay

def replayable(case, waveform="wave"):
    return {"out": case.axes["x"] + 2}, [], {**SOLVER, "compiled_sha256": "deck", "waveform_sha256": waveform}


def problem_of(evaluate=replayable, *, name="made-up", identity="design", **extra):
    plan = Plan.model_validate({"parameters": [parameter("x", **extra)], "one_at_a_time": {}})
    return Problem(name, plan, (OUT,), evaluate, identity={"design_sha256": identity})


def replayed(problem, change=lambda report, case: None):
    """Replay the case x = -1 of an unchanged study, after `change` has edited its report."""
    report = json.loads(run_study(problem_of()).to_json())
    change(report, report["cases"][1])
    return replaying.replay(problem, replaying.recorded_case(json.dumps(report), "one-at-a-time-0001"))


def test_an_unchanged_case_replays_identically():
    again = replayed(problem_of())
    assert again.identical and not again.differences and "DIFFERENT" not in again.summary()


@pytest.mark.parametrize("problem, difference", [
    (problem_of(identity="other"), "design"), (problem_of(name="other"), "study"), (problem_of(high=2.0), "study"),
    (problem_of(partial(replayable, waveform="other")), "waveform"),
    (replace(problem_of(), identity={"design_sha256": "design", "settings": "new"}), "design"),
    (replace(problem_of(), objectives=(replace(OUT, limit=2.0),)), "bounds"),
    (replace(problem_of(), objectives=(replace(OUT, limit=math.nextafter(0.0, 1.0)),)), "bounds"),
    (replace(problem_of(), objectives=(replace(OUT, bound="maximum"),)), "bounds"),
    (replace(problem_of(), objectives=(replace(OUT, unit="mV"),)), "bounds"),
    (replace(problem_of(), objectives=(OUT, Objective("out", "maximum", 9.0, "V"))), "bounds"),
    (replace(problem_of(), unbounded=("free",)), "bounds"), (replace(problem_of(), refinable=True), "refinement")])
def test_a_replay_in_another_study_is_only_a_comparison(problem, difference):
    again = replayed(problem)
    assert not again.identical and again.differences == (difference,) and "DIFFERENT" in again.summary()


@pytest.mark.parametrize("change, difference", [
    (lambda report, case: case["provenance"].update(solver="ngspice-0"), "solver"),
    (lambda report, case: case["provenance"].update(waveform_sha256="fake"), "waveform"),
    (lambda report, case: case["provenance"].pop("compiled_sha256"), "circuit"),
    (lambda report, case: case["metrics"].update(out=7.0), "outcome"),
    (lambda report, case: case.update(status="fail"), "outcome"),
    (lambda report, case: case.update(findings=["out: too low"]), "outcome"),
    (lambda report, case: report["identity"].pop("design_sha256"), "design"),
    (lambda report, case: report["identity"].update(settings="12 V"), "design"),
    (lambda report, case: report["study"]["parameters"][0].update(source="another data sheet"), "study"),
])
def test_an_edited_report_does_not_replay_identically(change, difference):
    again = replayed(problem_of(), change)
    assert not again.identical and again.differences == (difference,)


def test_what_nobody_recorded_cannot_be_called_identical():
    bare = Problem("made-up", problem_of().plan, (OUT,), linear)
    report = run_study(bare).to_json()
    again = replaying.replay(bare, replaying.recorded_case(report, "one-at-a-time-0001"))
    assert not again.identical and again.differences == ("design", "circuit", "waveform")


@pytest.mark.parametrize("inputs", [{"y": 1.0}, {"x": 0.0, "y": 1.0}, {}, {"x": 0.0, REFINEMENT: 4}])
def test_inputs_of_another_study_are_refused(inputs):
    with pytest.raises(ValueError, match="other inputs"):
        replayed(problem_of(), lambda report, case: case.update(inputs=inputs))


@pytest.mark.parametrize("value", ["bad", "1.0", None, True, math.nan, math.inf, [1.0]])
def test_an_input_that_is_no_number_is_refused_by_name_before_anything_runs(value):
    seen = []
    with pytest.raises(ValueError, match="inputs.x"):
        replayed(problem_of(lambda case: seen.append(case) or replayable(case)), lambda report, case: case["inputs"].update(x=value))
    assert not seen


# Every key of a report belongs to one of these. The last ones speak about the whole study, for which one case cannot vouch.
OF_THE_CASE = {"id", "stage", "inputs", "derived", "position", "status", "metrics", "findings", "provenance"}
OF_THE_RULE = {"schema", "name", "study", "identity", "bounds", "unbounded", "refinement"}
OF_THE_STUDY = {"status", "failures", "problems", "axes", "findings", "one_at_a_time", "combination", "sampling", "search", "limitations"}
MOVING = {"elapsed_s", "environment"}  # How long it took and on which machine.


def leaves(value, path=()):
    """Every value inside nested JSON, with the keys that lead there."""
    inside = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for key, item in inside:
        yield from leaves(item, (*path, key))
    if not isinstance(value, dict | list):
        yield path, value


def changed(path, value):
    """The smallest change of a number, and another text. A position may move further, because its inputs are rounded."""
    if "position" in path and value is not None:
        return value - 1e-6 if value > 0 else value + 1e-6
    return math.nextafter(value, math.inf) if isinstance(value, float) else value + 1 if isinstance(value, int) else f"{value or ''}x"


def edited(data, path, value):
    data = json.loads(json.dumps(data))
    *way, last = path
    holder = data
    for key in way:
        holder = holder[key]
    holder[last] = value
    return data


def followed(case):
    """The derived values reach an evaluator only through the design, as they do on a bench."""
    x, y, z, w = (case.axes[name] for name in "xyzw")
    return {"out": x + 2 * y + z + w + 9, "free": x}, ["free: no acceptance bounds"], {
        **solved(case), "waveform_sha256": f"{x}, {y}, {z}, {w}", "samples": "7"}


def rich_problem(**extra):
    """Correlated and drawn inputs, derived values, both kinds of bounds and finer runs."""
    plan = {"parameters": [parameter("x", 0.5, 0.0, 1.0, **extra), parameter("y", 0.25, 0.0, 1.0, **extra),
                           parameter("z", **extra), parameter("w", **extra)],
            "correlations": [{"id": "lot", "together": ["x", "y"], "reason": "one reel"}],
            "derived": [{"id": "volts", "of": "x", "curve": [[0.0, 4.0], [1.0, 6.0]], "times": "y", **SOURCED}],
            "one_at_a_time": {"levels_per_side": 2}, "extremes": {}, "sampling": {"kind": "monte_carlo", "samples": 3, "seed": 2},
            "search": {"max_runs": 12}}
    return Problem("rich", Plan.model_validate(plan), (OUT, Objective("out", "maximum", 99.0, "V")), lambda case: followed(case),
                   identity={"design_sha256": "design", "settings": "12 V"}, refinable=True, unbounded=("free",))


def replays(problem, data, case):
    """Whether the case of this report replays identically; a refused report does not."""
    try:
        return replaying.replay(problem, replaying.recorded_case(json.dumps(data), case)).identical
    except ValueError:
        return False


@pytest.mark.parametrize("extra", [{}, UNIFORM], ids=["with positions", "drawn from distributions"])
def test_any_changed_value_that_makes_a_case_what_it_is_keeps_its_replay_from_being_identical(extra):
    problem = rich_problem(**extra)
    report = json.loads(run_study(problem).to_json())
    assert report.keys() == OF_THE_RULE | OF_THE_STUDY | {"cases"}
    first = {case["stage"]: index for index, case in reversed(list(enumerate(report["cases"])))}
    assert set(first) == {"nominal", "one-at-a-time", "extremes", "sampling", "search", "attribution", "refinement"}
    rule = list(leaves({key: report[key] for key in OF_THE_RULE}))
    assert len(rule) > 40
    for index in first.values():
        case = report["cases"][index]
        assert case.keys() == OF_THE_CASE | {"elapsed_s"} and replays(problem, report, case["id"])
        # This one gives its recorded answer to any input, so that no other result gives a changed input away.
        repeating = replace(problem, evaluate=lambda _, said=case: (said["metrics"], said["findings"], said["provenance"]))
        for path, value in [*rule, *leaves({key: case[key] for key in OF_THE_CASE}, ("cases", index))]:
            other = edited(report, path, changed(path, value))
            assert path[-1] in MOVING or not replays(repeating, other, other["cases"][index]["id"]), path
        rule = []  # What holds for every case is tried once.


@pytest.mark.parametrize("stage, divisor", [("refinement", 1), ("refinement", 8), ("refinement", None), ("one-at-a-time", 4)])
def test_a_finer_run_with_other_settings_is_not_identical(stage, divisor):
    """The evaluator tells finer runs from others, but not how much finer they are."""
    def evaluate(case):
        return {"out": 1.0}, [], {**SOLVER, "compiled_sha256": str(REFINEMENT in case.axes), "waveform_sha256": "wave"}

    problem = replace(problem_of(evaluate), refinable=True)
    report = json.loads(run_study(problem).to_json())
    case = next(case for case in report["cases"] if case["stage"] == stage)
    assert replays(problem, report, case["id"])
    case["inputs"].pop(REFINEMENT, None)
    case["inputs"] |= {} if divisor is None else {REFINEMENT: divisor}
    case["provenance"]["compiled_sha256"] = str(divisor is not None)
    assert replaying.replay(problem, replaying.recorded_case(json.dumps(report), case["id"])).differences == ("inputs",)


def test_a_point_that_the_orderings_forbid_is_not_identical_in_a_search_either():
    ordered = {"orderings": [{"lower": "x", "upper": "y"}], "search": {"max_runs": 8}}
    plan = Plan.model_validate({"parameters": [parameter("x", -0.5), parameter("y", 0.5)], **ordered})
    problem = Problem("made-up", plan, (OUT,), lambda case: ({"out": 1.0}, [], {**solved(case), "waveform_sha256": "wave"}), {"design": "d"})
    report = json.loads(run_study(problem).to_json())
    [case] = [case for case in report["cases"] if case["id"] == "search-0001"]
    assert replays(problem, report, "search-0001")
    case.update(inputs={"x": 1.0, "y": -1.0}, position={"x": 1.0, "y": -1.0})
    case["provenance"]["compiled_sha256"] = str([("x", 1.0), ("y", -1.0)])
    assert replaying.replay(problem, replaying.recorded_case(json.dumps(report), "search-0001")).differences == ("inputs",)


@pytest.mark.parametrize("path", [("name",), ("study",), ("identity",), ("bounds",), ("unbounded",), ("refinement",), ("cases",),
                                  *(("cases", 1, key) for key in sorted(OF_THE_CASE))], ids=lambda path: str(path[-1]))
def test_a_report_without_one_of_its_keys_is_refused(path):
    data = json.loads(run_study(problem_of()).to_json())
    holder = data
    for key in path[:-1]:
        holder = holder[key]
    del holder[path[-1]]
    with pytest.raises(ValueError, match="report"):
        replaying.recorded_case(json.dumps(data), "one-at-a-time-0001")


def test_a_case_that_the_report_has_twice_is_refused():
    data = json.loads(run_study(problem_of()).to_json())
    data["cases"].append({**data["cases"][1], "inputs": {"x": 0.5}})
    with pytest.raises(ValueError, match="2 cases"):
        replaying.recorded_case(json.dumps(data), "one-at-a-time-0001")


def moved_as_a_whole(stage, x):
    """A case whose inputs, position and derived values fit together, under the name of this stage."""
    def change(report, case):
        case.update(id=f"{stage}-0001", stage=stage, inputs={"x": x}, position={"x": x}, metrics={"out": x + 2})
    return change


@pytest.mark.parametrize("stage, x, chosen", [
    ("nominal", 0.0, True), ("nominal", 0.5, False), ("one-at-a-time", 1.0, True), ("one-at-a-time", 0.5, False), ("one-at-a-time", 0.0, False),
    ("extremes", 1.0, False), ("search", 0.5, False), ("sampling", 0.5, False), ("attribution", 0.5, False), ("made-up", 1.0, False)])
def test_a_case_that_the_study_would_not_run_is_not_identical(stage, x, chosen):
    """The study only moves its input alone, to both bounds."""
    report = json.loads(run_study(problem_of()).to_json())
    moved_as_a_whole(stage, x)(report, report["cases"][1])
    del report["cases"][0]
    again = replaying.replay(problem_of(), replaying.recorded_case(json.dumps(report), f"{stage}-0001"))
    assert again.identical == chosen and again.differences == (() if chosen else ("inputs",))


def test_inputs_outside_the_ranges_of_the_study_are_not_identical():
    again = replayed(problem_of(low=-0.5))
    assert not again.identical and set(again.differences) == {"study", "inputs"}


def test_inputs_that_an_ordering_forbids_are_not_identical():
    above = {"id": "limit", "of": "x", "curve": [[-1.0, 1.0], [1.0, 0.5]], **SOURCED}
    data = problem_of().plan.model_dump(exclude_none=True) | {"derived": [above], "orderings": [{"lower": "limit", "upper": "x"}]}
    data["parameters"][0]["nominal"] = 1.0
    again = replayed(replace(problem_of(), plan=Plan.model_validate(data)))
    assert "inputs" in again.differences


# Distributions

@pytest.mark.parametrize("deviation, evaluable", [(1e20, False), (1e12, False), (1e-30, False), (1e4, True), (0.1, True)])
def test_a_distribution_whose_quantiles_cannot_be_computed_is_refused(deviation, evaluable):
    """The normal law has 16 digits: cut to a tiny part of its width, or far narrower than its mean, it collapses."""
    plan = Plan.model_validate({"parameters": [parameter("x", 0.5, 0.0, 1.0, distribution={
        "kind": "normal", "deviation": deviation, "justification": "invented for this test"})], "one_at_a_time": {}})
    if not evaluable:
        with pytest.raises(ValueError, match="x: .*distribution"):
            Space(plan)
        return
    quarters = [Space(plan).vector_at_shares((share,))["x"] for share in (0.25, 0.5, 0.75)]
    assert quarters[0] < quarters[1] < quarters[2] and quarters[1] == pytest.approx(0.5)
