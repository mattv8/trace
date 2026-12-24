"""Estimates from samples whose distributions the study declares."""

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from statistics import fmean, stdev

CONFIDENCE = 0.95
_BISECTIONS = 60


@dataclass(frozen=True)
class Fraction:
    """A share of samples, from the fewest to the most hits among them.

    Independent samples also have a two-sided interval, after Clopper and Pearson.
    """

    least: int
    most: int
    samples: int
    estimate: tuple[float, float]
    low: float | None = None
    high: float | None = None
    confidence: float | None = None


@dataclass(frozen=True)
class Moments:
    """The standard error of the mean holds for independent samples only."""

    mean: float
    mean_error: float | None
    deviation: float


def _share_at_most(count: int, samples: int, probability: float) -> float:
    """The binomial probability of at most `count` hits, summed in logarithms for large samples."""
    if probability <= 0:
        return 1.0
    if probability >= 1:
        return float(count >= samples)
    hit, miss = math.log(probability), math.log1p(-probability)
    return math.fsum(math.exp(math.lgamma(samples + 1) - math.lgamma(hits + 1) - math.lgamma(samples - hits + 1)
                              + hits * hit + (samples - hits) * miss) for hits in range(count + 1))


def _crossing(falling: Callable[[float], float], level: float) -> float:
    low, high = 0.0, 1.0
    for _ in range(_BISECTIONS):
        middle = (low + high) / 2
        low, high = (middle, high) if falling(middle) > level else (low, middle)
    return (low + high) / 2


def fraction(least: int, most: int, samples: int) -> Fraction:
    """Estimate a probability from independent samples without assuming a normal error.

    The interval holds for every number of hits from `least` to `most`.
    """
    if not 0 <= least <= most <= samples or samples < 1:
        raise ValueError("a fraction needs samples and at most that many hits")
    tail = (1 - CONFIDENCE) / 2
    low = 0.0 if least == 0 else _crossing(lambda p: _share_at_most(least - 1, samples, p), 1 - tail)
    high = 1.0 if most == samples else _crossing(lambda p: _share_at_most(most, samples, p), tail)
    return Fraction(least, most, samples, (least / samples, most / samples), low, high, CONFIDENCE)


def moments(values: Sequence[float]) -> Moments:
    deviation = stdev(values)
    return Moments(fmean(values), deviation / math.sqrt(len(values)), deviation)
