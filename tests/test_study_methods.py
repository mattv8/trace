"""Study inputs, designs and estimates against their mathematical definitions; no solver runs here."""

import itertools
import math
from statistics import NormalDist, fmean, pvariance

import pytest
from pydantic import ValidationError

from tracecad.sim.study import designs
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


def test_derived_values_follow_temperature_and_another_parameter():
    copper = {"id": "winding", "unit": "ohm", "of": "ambient", "times": "r20", "curve": [[-40.0, 0.764], [120.0, 1.393]],
              **SOURCED}
    space = Space(plan(parameter("ambient", 20.0, -40.0, 85.0, unit="C"), parameter("r20", 0.1, 0.09, 0.11, unit="ohm"),
                       derived=[copper]))
    values = space.values({"ambient": 85.0, "r20": 0.11})
    assert values["winding"] == pytest.approx(0.11 * (0.764 + (1.393 - 0.764) * 125 / 160))


def test_a_curve_must_cover_everything_its_condition_can_reach():
    short = {"id": "ratio", "unit": "", "of": "ambient", "curve": [[0.0, 1.0], [70.0, 0.9]], **SOURCED}
    with pytest.raises(ValueError, match="ratio.*-40"):
        Space(plan(parameter("ambient", 25.0, -40.0, 60.0, unit="C"), derived=[short]))


def test_orderings_replace_forbidden_corners_by_the_admissible_ones_next_to_them():
    space = Space(plan(parameter("falling", 3.3, 3.1, 3.7), parameter("rising", 3.8, 3.6, 4.0), parameter("other"),
                       orderings=[{"lower": "falling", "upper": "rising", "gap": 0.05}]))
    forbidden = (1.0, -1.0, 1.0)
    admitted = [space.vector(position) for position in space.admit(forbidden)]
    assert [(vector["falling"], vector["rising"]) for vector in admitted] == [
        (pytest.approx(3.55), 3.6), (3.7, pytest.approx(3.75))]
    assert all(vector["other"] == 1.0 and vector["falling"] + 0.05 <= vector["rising"] for vector in admitted)
    assert space.admit((-1.0, 1.0, -1.0)) == [(-1.0, 1.0, -1.0)]


def test_nominal_values_must_respect_the_orderings():
    with pytest.raises(ValueError, match="falling below rising"):
        Space(plan(parameter("falling", 1.0, 0.0, 2.0), parameter("rising", 1.0, 0.0, 2.0),
                   orderings=[{"lower": "falling", "upper": "rising", "gap": 0.1}]))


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
    assert [(a, b) for a, _, b in draw(three, 20, 3)] == draw(two, 20, 3)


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
    found = fraction(count, samples)
    assert (found.low, found.high) == (pytest.approx(low, abs=1e-9), pytest.approx(high, abs=1e-9))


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
    space = Space(plan(*(parameter(name) for name in "abc")))
    descent, _ = descend(space, lambda position: position[0] - 2 * position[1] + 0.5 * position[2], (0.0, 0.0, 0.0))
    assert descent.position == (-1.0, 1.0, -1.0) and descent.margin == -3.5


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
