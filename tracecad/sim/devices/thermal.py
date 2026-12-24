"""A heat path for self-heating devices, driven by the dissipated power."""

from collections.abc import Iterable
from itertools import pairwise


def heat_path(hot: str, base: str, stages: Iterable[tuple[float, float]], suffix: str) -> list[str]:
    """Stages of a rise per unit of power and a time constant, in series from the hot node to the base node.

    This Foster chain represents any passive heat path between two points. The nodes between its stages
    are not temperatures of real places.
    """
    stages = list(stages)
    nodes = [hot, *(f"heat{number}{suffix}" for number in range(1, len(stages))), base]
    lines = []
    for number, ((warmer, cooler), (rise, time)) in enumerate(zip(pairwise(nodes), stages, strict=True), 1):
        lines += [f"rheat{number}{suffix} {warmer} {cooler} {rise:.17g}",
                  f"cheat{number}{suffix} {warmer} {cooler} {time / rise:.17g}"]
    return lines
