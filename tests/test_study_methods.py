"""Study inputs, designs, estimates and descents against their mathematical definitions; no solver runs here."""

import itertools
import math
import random
import re
from statistics import NormalDist, fmean, pvariance

import pytest
from pydantic import ValidationError

from tracecad.sim.study import designs, reach
from tracecad.sim.study.reach import refuse_idle
from tracecad.sim.study.search import Descent, starting_points
from tracecad.sim.study.space import Space
from tracecad.sim.study.statistics import fraction, moments
from tracecad.sim.study_contracts import Plan, Study

SOURCED = {"provenance": "assumption", "source": "invented for this test"}


def parameter(name, nominal=0.0, low=-1.0, high=1.0, unit="V", **extra):
    return {"id": name, "unit": unit, "nominal": nominal, "low": low, "high": high, **SOURCED, **extra}


def plan(*parameters, **extra):
    return Plan.model_validate({"parameters": list(parameters), "one_at_a_time": {}, **extra})


def corner_vectors(space):
    return [space.vector(position) for position in designs.vertices(space.axes)]


def test_latin_estimate_matches_previous_report_without_confidence_bounds(monkeypatch):
    from dataclasses import asdict, replace
    from types import SimpleNamespace

    from tracecad.sim.study import engine, statistics
    from tracecad.sim.study.report import SampleSummary
    from tracecad.sim.study.verdict import Objective

    summary = SampleSummary("latin_hypercube", 7, 4, 0, False, 0, ())
    objective = Objective("voltage", "minimum", 0)
    samples = [{"voltage": value} for value in (-2, -1, 1, 2)]
    previous = statistics.fraction(2, 2, 4)
    bare = statistics.Fraction(previous.least, previous.most, previous.samples, previous.estimate)
    expected = replace(summary, failing=bare, failing_by_assertion={"voltage": bare},
                       metrics={"voltage": replace(statistics.moments([-2, -1, 1, 2]), mean_error=None)})
    monkeypatch.setattr(statistics, "_crossing", lambda *args: pytest.fail("confidence bound calculated"))
    result = engine._Exploration._estimate(SimpleNamespace(_problem=SimpleNamespace(refinable=False)),
                                           summary, samples, {objective: 0.0})
    assert asdict(result) == asdict(expected)
    assert result.statement == expected.statement


# Inputs and their dependencies

def test_position_maps_bounds_exactly_and_scales_between_them():
    space = Space(plan(parameter("a", 0.3, 0.1, 0.7), parameter("b", 1e-3, 1e-5, 1e-2, scale="log")))
    assert space.vector((0.0, 0.0)) == {"a": 0.3, "b": 1e-3}
    assert space.vector((1.0, -1.0)) == {"a": 0.7, "b": 1e-5}
    halfway = space.vector((-0.5, -0.5))
    assert halfway["a"] == pytest.approx(0.2) and halfway["b"] == pytest.approx(1e-4)


def test_an_input_that_is_nominal_at_a_bound_has_one_side_only():
    space = Space(plan(parameter("ageing", 1.0, 0.8, 1.0), parameter("other")))
    assert [(axis.low, axis.high) for axis in space.axes] == [(-1.0, 0.0), (-1.0, 1.0)]
    assert sorted({vector["ageing"] for vector in corner_vectors(space)}) == [0.8, 1.0]
    assert designs.one_at_a_time(space.axes, 1) == [(-1.0, 0.0), (0.0, -1.0), (0.0, 1.0)]


def test_correlated_and_opposed_parameters_share_one_axis():
    space = Space(plan(parameter("a"), parameter("b", 10.0, 9.0, 12.0), parameter("c"), correlations=[
        {"id": "lot", "together": ["a", "b"], "opposed": ["c"], "reason": "one reel"}]))
    assert [axis.id for axis in space.axes] == ["lot"]
    assert corner_vectors(space) == [{"a": -1.0, "b": 9.0, "c": 1.0}, {"a": 1.0, "b": 12.0, "c": -1.0}]
    assert space.vector((0.5,)) == {"a": 0.5, "b": 11.0, "c": -0.5}


def test_axes_behind_shared_and_independent_derived_inputs():
    derived = [
        {"id": "left", "unit": "", "of": "a", "times": "b", "curve": [[-1, 1], [1, 1]], **SOURCED},
        {"id": "right", "unit": "", "of": "a", "times": "c", "curve": [[-1, 1], [1, 1]], **SOURCED},
        {"id": "joined", "unit": "", "of": "left", "times": "right",
         "curve": [[-1, 1], [1, 1]], **SOURCED},
    ]
    space = Space(plan(parameter("c"), parameter("a"), parameter("b"), derived=derived))
    assert [axis.id for axis in space.axes] == ["a", "b", "c"]
    assert [space.axes_behind(name) for name in ("a", "left", "right", "joined")] == [
        {0}, {0, 1}, {0, 2}, {0, 1, 2}]
    space.axes_behind("joined").clear()
    assert space.axes_behind("joined") == {0, 1, 2}
    with pytest.raises(StopIteration):
        space.axes_behind("missing")


def test_axes_behind_visits_each_shared_definition_once(monkeypatch):
    from tracecad.sim.study_contracts import Derived

    derived = []
    previous = "a"
    for index in range(64):
        name = f"d{index}"
        derived.append({"id": name, "unit": "", "of": previous, "times": previous,
                        "curve": [[-1, 1], [1, 1]], **SOURCED})
        previous = name
    study_plan = plan(parameter("a"), derived=derived)
    visits = []
    original = Derived.inputs.fget

    def counted_inputs(item):
        visits.append(item.id)
        assert len(visits) <= 128, "shared dependencies were traversed repeatedly"
        return original(item)

    monkeypatch.setattr(Derived, "inputs", property(counted_inputs))
    space = Space(study_plan)
    assert space.axes_behind(previous) == {0}
    expected = [item.id for item in study_plan.derived]
    assert len(visits) == len(expected) == 64
    assert sorted(visits) == sorted(expected)


def test_derived_values_follow_temperature_and_another_parameter():
    copper = {"id": "winding", "unit": "ohm", "of": "ambient", "times": "r20", "curve": [[-40.0, 0.764], [120.0, 1.393]],
              **SOURCED}
    space = Space(plan(parameter("ambient", 20.0, -40.0, 85.0, unit="C"), parameter("r20", 0.1, 0.09, 0.11, unit="ohm"),
                       derived=[copper]))
    values = space.values({"ambient": 85.0, "r20": 0.11})
    assert values["winding"] == pytest.approx(0.11 * (0.764 + (1.393 - 0.764) * 125 / 160))


def test_derived_values_can_add_an_offset_and_feed_each_other():
    """A trip level: a drifting reference plus an offset, seen through a divider ratio."""
    trip = {"id": "trip", "unit": "V", "of": "ambient", "curve": [[0.0, 0.99], [25.0, 1.0], [70.0, 1.01]],
            "times": "reference", "plus": "offset", **SOURCED}
    seen = {"id": "seen", "unit": "V", "of": "trip", "curve": [[1.0, 10.0], [1.5, 15.0]], **SOURCED}
    space = Space(plan(parameter("ambient", 25.0, 0.0, 70.0, unit="C"), parameter("reference", 1.24, 1.22, 1.26),
                       parameter("offset", 0.0, -0.01, 0.01), derived=[trip, seen]))
    values = space.values({"ambient": 70.0, "reference": 1.26, "offset": -0.01})
    assert values["trip"] == pytest.approx(1.26 * 1.01 - 0.01) and values["seen"] == pytest.approx(10 * values["trip"])
    narrow = {**seen, "curve": [[1.2, 12.0], [1.28, 12.8]]}
    with pytest.raises(ValueError, match="seen.*trip from 1.1978 to 1.2826"):
        Space(plan(parameter("ambient", 25.0, 0.0, 70.0, unit="C"), parameter("reference", 1.24, 1.22, 1.26),
                   parameter("offset", 0.0, -0.01, 0.01), derived=[trip, narrow]))


def test_a_curve_must_cover_everything_its_condition_can_reach():
    short = {"id": "ratio", "unit": "", "of": "ambient", "curve": [[0.0, 1.0], [70.0, 0.9]], **SOURCED}
    with pytest.raises(ValueError, match="ratio.*-40"):
        Space(plan(parameter("ambient", 25.0, -40.0, 60.0, unit="C"), derived=[short]))


def test_orderings_replace_forbidden_corners_by_the_admissible_ones_next_to_them():
    space = Space(plan(parameter("falling", 3.3, 3.1, 3.7), parameter("rising", 3.8, 3.6, 4.0), parameter("other"),
                       orderings=[{"lower": "falling", "upper": "rising", "gap": 0.05}]))
    assert [axis.id for axis in space.axes] == ["falling", "other", "rising"]  # In the order of their names.
    forbidden = (1.0, 1.0, -1.0)
    admitted = [space.vector(position) for position in space.admit(forbidden)]
    assert [(vector["falling"], vector["rising"]) for vector in admitted] == [
        (pytest.approx(3.55), 3.6), (3.7, pytest.approx(3.75))]
    assert all(vector["other"] == 1.0 and vector["falling"] + 0.05 <= vector["rising"] for vector in admitted)
    assert space.admit((-1.0, -1.0, 1.0)) == [(-1.0, -1.0, 1.0)]


def test_nominal_values_must_respect_the_orderings():
    with pytest.raises(ValueError, match="falling below rising"):
        Space(plan(parameter("falling", 1.0, 0.0, 2.0), parameter("rising", 1.0, 0.0, 2.0),
                   orderings=[{"lower": "falling", "upper": "rising", "gap": 0.1}]))


# Inputs without an effect

NAMES = ("a", "b", "c")


@pytest.mark.parametrize("circuit, idle", [
    (lambda levels: levels, ()), (lambda levels: levels[:2], ("c",)), (lambda levels: math.prod(levels[:2]), ("c",)),
    (math.prod, ()), (lambda levels: max(levels), ()), (lambda levels: "refused" if levels[2] > 0 else levels[:2], ()),
    (lambda levels: "always refused", NAMES)],
    ids=["all alone", "one missing", "two only together", "all only together", "the largest", "refused at a bound", "no circuit"])
def test_every_input_has_to_change_the_circuit_somewhere(circuit, idle):
    assert idle_among(plan(*map(parameter, NAMES)), circuit, NAMES) == idle


def idle_among(declared, circuit, targets):
    """The targets, inputs and groups that are refused; each target is called after its value."""
    try:
        refuse_idle(Space(declared), [(name, f"target of {name}") for name in targets], circuit)
    except ValueError as refused:
        return tuple(re.findall(r"(\w+) changed nothing", str(refused)))
    return ()


def test_an_input_that_only_feeds_a_flat_curve_is_idle():
    flat = {"id": "result", "unit": "V", "of": "a", "curve": [[-1.0, 2.0], [1.0, 2.0]], "plus": "b", **SOURCED}
    assert idle_among(plan(parameter("a"), parameter("b"), derived=[flat]), lambda levels: levels, ["result"]) == ("a",)


def curve(name, of, points, **extra):
    return {"id": name, "unit": "V", "of": of, "curve": points, **SOURCED, **extra}


BUMP = [[-1.0, 5.0], [-0.6, 4.0], [0.0, 5.0], [1.0, 5.0]]


@pytest.mark.parametrize("derived, level", [
    ([curve("volts", "a", BUMP)], "4"), ([curve("volts", "a", [[-1.0, 5.0], [0.0, 5.0], [0.3, 5.1], [0.35, 5.0], [1.0, 5.0]])], "5.1"),
    # The second curve bends where the first one passes 7, which is at a = 0.4 and at no bend of the first.
    ([curve("way", "a", [[-1.0, 0.0], [1.0, 10.0]]), curve("volts", "way", [[0.0, 5.0], [6.5, 5.0], [7.0, 4.0], [7.5, 5.0], [10.0, 5.0]])], "4"),
    ([curve("volts", "a", BUMP, times="b")], "8")], ids=["one bend", "a narrow one", "bends of a second curve", "times another input"])
def test_an_input_that_acts_only_between_its_bounds_is_accepted(derived, level):
    others = [parameter("b", 1.0, 0.5, 2.0)] if derived[-1].get("times") else []
    declared = plan(parameter("a"), *others, derived=derived)
    assert idle_among(declared, lambda levels: levels, ["volts"]) == ()
    with pytest.raises(ValueError, match=rf"volts changed nothing through target of volts at .* tried: (.*, )?{level}(,|$)"):
        refuse_idle(Space(declared), [("volts", "target of volts")], lambda levels: 5.0)


@pytest.mark.parametrize("methods", [
    {"one_at_a_time": {"levels_per_side": 4}}, {"sampling": {"kind": "latin_hypercube", "samples": 40, "seed": 1}}, {"search": {"max_runs": 200}}])
def test_the_levels_that_the_study_visits_count_as_well(methods):
    """Between -0.6 and -0.4 the circuit differs, but no bound and no curve of the plan says so."""
    declared = plan(parameter("a"), parameter("b"), **{"one_at_a_time": None, **methods})
    assert idle_among(declared, lambda levels: (-0.6 < levels[0] < -0.4, levels[1]), ["a", "b"]) == ()
    assert idle_among(declared, lambda levels: levels[1], ["a", "b"]) == ("a",)


def test_a_bend_between_the_bounds_counts_with_declared_distributions_too():
    drawn = {"distribution": {"kind": "uniform", "justification": "invented for this test"}}
    declared = plan(parameter("a", **drawn), sampling={"kind": "monte_carlo", "samples": 50, "seed": 1}, one_at_a_time=None)
    assert idle_among(declared, lambda levels: -0.6 < levels[0] < -0.4, ["a"]) == ()


LOT = {"correlations": [{"id": "lot", "together": ["a"], "opposed": ["b"], "reason": "one set point"}]}


@pytest.mark.parametrize("circuit, idle", [
    (sum, ("lot",)), (lambda levels: levels, ()), (lambda levels: levels[0], ("b",)), (max, ()),
    (lambda levels: "always refused", ("a", "b"))],
    ids=["they cancel", "both act", "one acts", "the larger one acts", "none acts"])
def test_inputs_that_move_together_have_to_change_the_circuit_together(circuit, idle):
    assert idle_among(plan(parameter("a"), parameter("b"), **LOT), circuit, ["a", "b"]) == idle


def test_a_target_cannot_hide_behind_another_one_of_the_same_input():
    twin = curve("twin", "a", [[-1.0, 4.0], [1.0, 6.0]])
    declared = plan(parameter("a"), derived=[twin])
    assert idle_among(declared, lambda levels: levels, ["a", "twin"]) == ()
    assert idle_among(declared, lambda levels: levels[0], ["a", "twin"]) == ("twin",)


def test_a_member_of_a_group_that_only_feeds_a_flat_curve_is_idle():
    flat = curve("result", "a", [[-1.0, 2.0], [1.0, 2.0]], plus="b")
    assert idle_among(plan(parameter("a"), parameter("b"), derived=[flat], **LOT), lambda levels: levels, ["result"]) == ("a",)


@pytest.mark.parametrize("methods", [{}, {"search": {"max_runs": 200}}, {"sampling": {"kind": "latin_hypercube", "samples": 40, "seed": 1}}])
def test_only_allowed_inputs_show_that_something_acts(methods):
    """The falling threshold only decides whether the part refuses the pair, and the ordering rules that out."""
    declared = plan(parameter("falling", 3.3, 3.1, 3.7), parameter("rising", 3.8, 3.6, 4.0),
                    orderings=[{"lower": "falling", "upper": "rising", "gap": 0.05}], **methods)
    assert idle_among(declared, lambda levels: "refused" if levels[0] + 0.05 > levels[1] else levels[1],
                      ["falling", "rising"]) == ("falling",)


@pytest.mark.parametrize("methods", [{"sampling": {"kind": "monte_carlo", "samples": 64, "seed": 11}}, {"search": {"max_runs": 200}}])
def test_an_input_may_act_only_where_two_orderings_leave_it_a_narrow_band(methods):
    """x and y stay within 0.08 of each other. So x can move only a little from anywhere, and it acts only around 0.5."""
    above = [curve(f"above-{name}", name, [[-1.0, -0.92], [1.0, 1.08]]) for name in "xy"]
    bump = curve("bump", "x", [[-1.0, 0.0], [0.25, 0.0], [0.5, 1.0], [0.75, 0.0], [1.0, 0.0]])
    drawn = {"distribution": {"kind": "uniform", "justification": "invented for this test"}} if "sampling" in methods else {}
    declared = plan(parameter("x", **drawn), parameter("y", **drawn), derived=[*above, bump], one_at_a_time=None, **methods,
                    orderings=[{"lower": "x", "upper": "above-y"}, {"lower": "y", "upper": "above-x"}])
    assert idle_among(declared, lambda levels: levels, ["bump", "y"]) == ()
    assert idle_among(declared, lambda levels: levels[1], ["bump", "y"]) == ("bump",)


@pytest.mark.parametrize("drawn, follow", [
    ({}, lambda x: 2 ** x), ({"distribution": {"kind": "uniform", "justification": "invented for this test"}}, lambda x: 1.25 + 0.75 * x)],
    ids=["positions", "shares of distributions"])
def test_the_members_of_an_axis_stay_together_wherever_the_check_looks(drawn, follow):
    """x is linear and y logarithmic, and an ordering often ends their way. Drawn from distributions, both lie at the same share."""
    declared = plan(parameter("x", **drawn), parameter("y", 1.0, 0.5, 2.0, scale="log", **drawn), parameter("cap", 0.5, -0.2, 0.9, **drawn),
                    correlations=[{"id": "lot", "together": ["x", "y"], "reason": "one reel"}], orderings=[{"lower": "x", "upper": "cap"}],
                    one_at_a_time=None, sampling={"kind": "monte_carlo", "samples": 50, "seed": 1})
    space = Space(declared)
    moves = list(reach._moves(space, lambda index: True))
    from_samples = moves[-len([*reach._visited(space)]):]
    assert len(from_samples) > 10 and all(vector["x"] <= vector["cap"] for _, *pair in moves for vector in pair)
    assert all(vector["y"] == pytest.approx(follow(vector["x"])) for _, *pair in from_samples for vector in pair)
    assert all(vector["y"] == pytest.approx(2 ** vector["x"]) for _, *pair in moves[:4] for vector in pair)  # The first ones go to the bounds.


def test_an_input_may_act_only_at_its_nominal_value_while_another_one_is_away_from_its_own():
    declared = plan(parameter("a"), parameter("b"), one_at_a_time=None, search={"max_runs": 200})
    assert idle_among(declared, lambda levels: (levels[0] == 0 and levels[1] > 0.3, levels[1]), ["a", "b"]) == ()


def test_the_refusal_also_lists_how_far_an_ordering_lets_the_input_go():
    """From the single change of b to 0.75, a can go up to there."""
    declared = plan(parameter("a", -0.5), parameter("b", 0.5), orderings=[{"lower": "a", "upper": "b"}], one_at_a_time={"levels_per_side": 2})
    with pytest.raises(ValueError, match=r"a changed nothing through target of a at any of the \d+ levels tried: .*, 0\.75, "):
        refuse_idle(Space(declared), [("a", "target of a"), ("b", "target of b")], lambda levels: levels[1])


def test_the_refusal_counts_and_lists_the_levels_that_were_tried():
    declared = plan(parameter("a", 0.0, -2.0, 1.0), parameter("b"), one_at_a_time={"levels_per_side": 2})
    with pytest.raises(ValueError, match=r"a changed nothing through target of a at any of the 4 levels tried: -2, -1, 0\.5, 1$"):
        refuse_idle(Space(declared), [("a", "target of a"), ("b", "target of b")], lambda levels: levels[1])


# Designs

@pytest.mark.parametrize("factors", [1, 2, 3, 7, 11, 12, 23, 24, 30, 47, 64])
def test_screening_design_separates_main_effects_from_two_axis_interactions(factors):
    axes = Space(plan(*(parameter(f"p{index}") for index in range(factors)))).axes
    runs = designs.screening(axes)
    assert len(runs) == designs.screening_runs(factors) <= 2 * (2 * factors + 2)
    columns = list(zip(*runs, strict=True))
    assert all(sum(column) == 0 for column in columns)
    for first, second in itertools.combinations(range(factors), 2):
        assert sum(a * b for a, b in zip(columns[first], columns[second], strict=True)) == 0
    for main in range(min(factors, 6)):
        for first, second in itertools.combinations(range(min(factors, 12)), 2):
            assert sum(a * b * c for a, b, c in zip(columns[main], columns[first], columns[second], strict=True)) == 0


def test_two_level_screening_does_confound_interactions_with_each_other():
    """The report states this limit, so it must be true: some pairs of interactions cannot be told apart."""
    columns = list(zip(*designs.screening(Space(plan(*(parameter(f"p{index}") for index in range(7)))).axes), strict=True))
    products = [tuple(a * b for a, b in zip(columns[first], columns[second], strict=True))
                for first, second in itertools.combinations(range(7), 2)]
    assert any(sum(a * b for a, b in zip(one, other, strict=True)) for one, other in itertools.combinations(products, 2))


def test_latin_hypercube_uses_every_slice_of_every_axis_once():
    axes = Space(plan(parameter("a"), parameter("b"), parameter("c"))).axes
    points = designs.latin_hypercube(axes, 50, 7)
    for column in zip(*points, strict=True):
        assert sorted(int(share * 50) for share in column) == list(range(50))


@pytest.mark.parametrize("kind", list(designs.SAMPLERS))
def test_samples_repeat_by_seed_and_ignore_added_axes(kind):
    two = Space(plan(parameter("a"), parameter("b"))).axes
    three = Space(plan(parameter("a"), parameter("new"), parameter("b"))).axes
    draw = designs.SAMPLERS[kind]
    assert draw(two, 20, 3) == draw(two, 20, 3) != draw(two, 20, 4)
    assert [(a, b) for a, b, _ in draw(three, 20, 3)] == draw(two, 20, 3)  # The axes are in the order of their names.


# Distributions and estimates

@pytest.mark.parametrize("distribution, mean, variance", [
    ({"kind": "uniform"}, 1.0, 4 / 3),
    ({"kind": "triangular"}, (-1 + 0 + 3) / 3, (1 + 9 + 0 + 3 - 0 - 0) / 18),
    ({"kind": "quantiles", "quantiles": [[0.0, -1.0], [0.5, 1.0], [1.0, 3.0]]}, 1.0, 4 / 3),
])
def test_quantiles_reproduce_the_moments_of_the_declared_distribution(distribution, mean, variance):
    space = Space(plan(parameter("x", 0.0, -1.0, 3.0, distribution={"justification": "known moments", **distribution})))
    values = [space.vector_at_shares(((index + 0.5) / 4000,))["x"] for index in range(4000)]
    assert fmean(values) == pytest.approx(mean, abs=1e-3)
    assert pvariance(values) == pytest.approx(variance, rel=2e-3)


def test_normal_distribution_is_truncated_at_the_bounds():
    space = Space(plan(parameter("x", 0.0, -1.0, 2.0, distribution={
        "kind": "normal", "deviation": 1.0, "justification": "known moments"})))
    values = [space.vector_at_shares(((index + 0.5) / 4000,))["x"] for index in range(4000)]
    standard = NormalDist()
    inside = standard.cdf(2.0) - standard.cdf(-1.0)
    assert -1.0 <= min(values) < -0.99 and 1.98 < max(values) <= 2.0
    assert fmean(values) == pytest.approx((standard.pdf(-1.0) - standard.pdf(2.0)) / inside, abs=1e-3)


def test_opposed_parameters_take_mirrored_shares():
    uniform = {"kind": "uniform", "justification": "test"}
    space = Space(plan(parameter("a", distribution=uniform), parameter("b", distribution=uniform), correlations=[
        {"id": "die", "together": ["a"], "opposed": ["b"], "reason": "one bias current"}]))
    assert space.vector_at_shares((0.9,)) == {"a": pytest.approx(0.8), "b": pytest.approx(-0.8)}


@pytest.mark.parametrize("count, samples, low, high", [
    (0, 10, 0.0, 0.308497108), (10, 10, 0.691502892, 1.0), (5, 10, 0.187086028, 0.812913972),
    (1, 100, 0.000253146033, 0.0544593854), (30, 2000, 0.0101427183, 0.0213446675)])
def test_interval_of_a_fraction_matches_an_independent_implementation(count, samples, low, high):
    """References: SciPy 1.16.3, beta.ppf(0.025, k, n - k + 1) and beta.ppf(0.975, k + 1, n - k)."""
    found = fraction(count, count, samples)
    assert (found.low, found.high) == (pytest.approx(low, abs=1e-9), pytest.approx(high, abs=1e-9))
    assert (fraction(0, count, samples).high, fraction(count, samples, samples).low) == (found.high, found.low)


@pytest.mark.parametrize("least, most, samples", [(-1, 0, 5), (3, 2, 5), (0, 6, 5), (0, 0, 0)])
def test_a_fraction_of_impossible_counts_is_refused(least, most, samples):
    with pytest.raises(ValueError, match="hits"):
        fraction(least, most, samples)


def test_moments_carry_the_error_of_the_mean():
    found = moments([1.0, 2.0, 3.0, 4.0])
    assert (found.mean, found.deviation) == (2.5, pytest.approx(math.sqrt(5 / 3)))
    assert found.mean_error == pytest.approx(math.sqrt(5 / 3) / 2)


# Search

def descend(space, function, start, **options):
    descent = Descent(space, start, function(start), **{"finest_step": 1 / 256, "resolution": 1e-9, **options})
    runs = 0
    while not descent.converged:
        runs += len(descent.wanted)
        descent.learn({position: function(position) for position in descent.wanted})
    return descent, runs


def test_descent_follows_a_curved_ridge_to_its_end():
    """A resonance: detuning by one input is undone by another, and only the third says which end is worse."""
    space = Space(plan(*(parameter(name) for name in "abcd")))

    def resonance(position):
        a, b, c, d = position
        detuning = (1 + 0.2 * a) * (1 + 0.5 * b) * (1 + 0.1 * c) - 1.1
        return -1 / math.hypot(detuning, 0.05 * (1 - 0.3 * a + 0.1 * d))

    best = 1 / (0.05 * 0.6)
    # Moving one input at a time takes over 750 runs from the worst of these starts.
    for start in ((0.0, 0.0, 0.0, 0.0), (-1.0, 0.6, 0.2, 0.3), (0.1, -0.4, 0.9, 0.8)):
        descent, runs = descend(space, resonance, start, finest_step=1 / 64, resolution=1e-3)
        assert descent.margin < -0.99 * best and runs < 375
        assert descent.position[0] == 1.0 and descent.position[3] == -1.0


def test_descent_finds_an_inner_minimum_that_no_corner_shows():
    space = Space(plan(*(parameter(name) for name in "abcd")))
    target = (0.31, -0.62, 0.05, 0.9)

    def bowl(position):
        distances = [a - b for a, b in zip(position, target, strict=True)]
        return sum(distance ** 2 for distance in distances) + 0.8 * distances[0] * distances[1] - 1

    descent, runs = descend(space, bowl, (1.0, 1.0, 1.0, 1.0))
    assert descent.position == pytest.approx(target, abs=0.01)
    assert descent.margin == pytest.approx(-1, abs=1e-4) and runs < 200


def test_descent_stops_in_the_corner_that_is_worst():
    """A monotone circuit costs little: both bounds of every input, the joint move and the closing check."""
    space = Space(plan(*(parameter(name) for name in "abcd")))
    descent, runs = descend(space, lambda position: position[0] - 2 * position[1] + 0.5 * position[2], (0.0, 0.0, 0.0, 0.0))
    assert descent.position == (-1.0, 1.0, -1.0, 0.0) and descent.margin == -3.5
    assert runs <= 4 * 2 * len(space.axes)


def test_descent_slides_along_an_ordering():
    """The minimum lies on the forbidden side, so the best admissible point is on the ordering itself."""
    space = Space(plan(parameter("low", -0.5), parameter("high", 0.5),
                       orderings=[{"lower": "low", "upper": "high", "gap": 0.2}]))

    def distance(position):
        values = space.vector(position)
        return (values["low"] - 0.6) ** 2 + (values["high"] - 0.7) ** 2

    descent, _ = descend(space, distance, space.nominal)
    values = space.vector(descent.position)
    assert values["high"] - values["low"] == pytest.approx(0.2, abs=1e-3)
    assert descent.margin == pytest.approx(2 * 0.05 ** 2, rel=0.05)


@pytest.mark.parametrize("sign", [1, -1])
def test_a_descent_asks_for_every_allowed_neighbour(sign):
    """The orderings forbid either input to pass the other one, so it can stay behind or push it along. Only pushing helps."""
    space, step = Space(plan(parameter("low"), parameter("high"), orderings=[{"lower": "low", "upper": "high"}])), 1 / 16

    def one_step_along(position):
        return -1.0 if all(step / 2 < sign * coordinate < 2 * step for coordinate in position) else 0.0

    assert descend(space, one_step_along, space.nominal, finest_step=step)[0].margin == -1.0


@pytest.mark.parametrize("seed", range(40))
def test_a_descent_that_is_not_blind_ends_where_every_neighbour_was_measured(seed):
    """Rough ground with holes: whatever the way there was like, no neighbour of the end is lower by more than the resolution."""
    draw = random.Random(seed)
    space, step, resolution = Space(plan(parameter("a"), parameter("b"))), 1 / 16, draw.choice([1e-9, 0.02, 0.3])
    waves = [(draw.uniform(-6, 6), draw.uniform(-6, 6), draw.uniform(0, 6)) for _ in range(3)]
    known = {}

    def ground(position):
        if random.Random(f"{seed} {position}").random() < 0.1:
            return None
        return known.setdefault(position, sum(math.sin(a * position[0] + b * position[1] + c) for a, b, c in waves))

    descent = Descent(space, (0.0, 0.0), sum(math.sin(c) for *_, c in waves), finest_step=step, resolution=resolution)
    known[0.0, 0.0] = descent.margin
    while not descent.converged:
        rated = {position: ground(position) for position in descent.wanted}
        descent.learn({position: margin for position, margin in rated.items() if margin is not None})
    neighbours = {tuple(max(-1.0, min(1.0, value + change)) for value, change in zip(descent.position, moved, strict=True))
                  for moved in ((step, 0), (-step, 0), (0, step), (0, -step))} - {descent.position}
    assert descent.blind == any(position not in known for position in neighbours)
    assert all(known[position] >= known[descent.position] - resolution for position in neighbours & known.keys())
    assert descent.margin == min(known.values())


@pytest.mark.parametrize("start", [math.nextafter(0.5, 1), math.nextafter(0.5, 0), 0.5000000000000003])
def test_a_descent_that_only_repeats_itself_ends(start):
    """Steps finer than floating point never bring the points of the simplex together. The contract refuses such steps as well."""
    descent = Descent(Space(plan(parameter("a"))), (start,), 0.0, finest_step=1e-20, resolution=1e-3)
    for _ in range(400):
        descent.learn({position: float(position != (start,)) for position in descent.wanted})
    assert descent.converged


def test_descent_survives_cases_that_could_not_be_observed():
    space = Space(plan(parameter("a"), parameter("b")))
    descent = Descent(space, (0.0, 0.0), 0.0, finest_step=1 / 16, resolution=1e-9)
    while not descent.converged:
        descent.learn({position: sum(position) for position in descent.wanted if position[0] >= -0.5})
    assert descent.position == (-0.5, -1.0)


def test_starting_points_are_not_neighbours():
    margins = {(1.0, 1.0): 0.0, (0.9, 1.0): 0.1, (-1.0, 1.0): 0.2, (0.0, 0.0): 0.3}
    assert starting_points(margins, 3) == [(1.0, 1.0), (-1.0, 1.0), (0.0, 0.0)]


# Contract

@pytest.mark.parametrize("change, message", [
    ({"parameters": [parameter("a", 2.0)]}, "contains its nominal"),
    ({"parameters": [parameter("a", 0.0, 0.0, 0.0)]}, "contains its nominal"),
    ({"parameters": [parameter("a", math.nan)]}, "finite number"),
    ({"parameters": [parameter("a", scale="log")]}, "positive bounds"),
    ({"parameters": [parameter("a"), parameter("a")]}, "duplicate parameter"),
    ({"parameters": [parameter("a", source=" ")]}, "source"),
    ({"parameters": [parameter("a", distribution={"kind": "normal", "justification": "x"})]}, "deviation"),
    ({"parameters": [parameter("a", distribution={"kind": "uniform", "justification": ""})]}, "justification"),
    ({"parameters": [parameter("a", distribution={"kind": "quantiles", "justification": "x",
                                                  "quantiles": [[0.0, -2.0], [1.0, 0.0]]})]}, "within the bounds"),
    ({"derived": [{"id": "d", "unit": "", "of": "later", "curve": [[-1.0, 0.0], [1.0, 1.0]], **SOURCED}]}, "declared before"),
    ({"correlations": [{"id": "g", "together": ["a", "missing"], "reason": "x"}]}, "declared parameters"),
    ({"correlations": [{"id": "g", "together": ["a"], "reason": "x"}]}, "two different"),
    ({"orderings": [{"lower": "a", "upper": "missing"}]}, "two declared values"),
    ({"parameters": [parameter("a"), parameter("b", unit="A")], "orderings": [{"lower": "a", "upper": "b"}]}, "one unit"),
    ({"one_at_a_time": None}, "at least one method"),
    ({"search": {"finest_step": 1e-7}}, "finest_step"),
])
def test_contradictory_plans_are_refused(change, message):
    with pytest.raises(ValidationError, match=message):
        Plan.model_validate({"parameters": [parameter("a")], "one_at_a_time": {}, **change})


@pytest.mark.parametrize("targets, message", [
    ([{"kind": "source"}], "needs id"),
    ([{"kind": "temperature_c", "id": "x"}], "no address"),
    ([{"kind": "variation", "ref": "C1", "name": "colour"}], "unknown variation"),
    ([], "changes nothing"),
    ([{"kind": "source", "id": "s"}, {"kind": "source", "id": "s"}], "same target"),
])
def test_targets_name_exactly_one_corner_value(targets, message):
    with pytest.raises(ValidationError, match=message):
        Study.model_validate({"id": "s", "bench": "b", "parameters": [parameter("a", targets=targets)], "one_at_a_time": {}})
