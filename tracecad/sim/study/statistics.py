"""Estimates from samples whose distributions the study declares."""

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from statistics import fmean, stdev

CONFIDENCE = 0.95
_BISECTIONS = 60


@dataclass(frozen=True)
class Fraction:
    """A share of samples with its two-sided Clopper-Pearson interval."""

    count: int
    samples: int
    estimate: float
    low: float
    high: float
    confidence: float = CONFIDENCE


@dataclass(frozen=True)
class Moments:
    mean: float
    mean_error: float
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


def fraction(count: int, samples: int) -> Fraction:
    """Estimate a probability from independent samples without assuming a normal error."""
    if not 0 <= count <= samples or samples < 1:
        raise ValueError("a fraction needs samples and at most that many hits")
    tail = (1 - CONFIDENCE) / 2
    low = 0.0 if count == 0 else _crossing(lambda p: _share_at_most(count - 1, samples, p), 1 - tail)
    high = 1.0 if count == samples else _crossing(lambda p: _share_at_most(count, samples, p), tail)
    return Fraction(count, samples, count / samples, low, high)


def moments(values: Sequence[float]) -> Moments:
    deviation = stdev(values)
    return Moments(fmean(values), deviation / math.sqrt(len(values)), deviation)
