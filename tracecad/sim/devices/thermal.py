"""A heat path for self-heating devices, driven by the dissipated power.

Heat is stated as the rise above the ambient, so a cold part starts at zero and no source sits in the path. The solver
accepts the current of a source only when it is exact to 1 pA. A heat capacitance of some farads turns the rounding of
its voltage into microamperes at a short step, and a source in series would stop the run.
"""

from collections.abc import Iterable
from itertools import pairwise

# A time step overestimates the heat of a decaying surge by about the square of its length, and the solver chooses
# that length from its tolerance. With these the peak of a heat state stays within PEAK_ERROR of a refined run.
RELTOL = {"trap": 1e-5, "gear": 1e-6}
PEAK_ERROR = 0.005
_MEMORIES = (1 / 30, 1 / 1000, 1 / 30000)


def heat_source(hot: str, power: str, suffix: str, *, starts_cold: bool) -> str:
    """Feed a heat path. A part that starts cold has dissipated nothing before time zero."""
    return f"bheat{suffix} 0 {hot} i=" + (f"(time>0) ? {power} : 0" if starts_cold else power)


def heat_path(hot: str, stages: Iterable[tuple[float, float]], suffix: str) -> list[str]:
    """Stages of a rise per unit of power and a time constant, in series from the hot node to the surroundings.

    This Foster chain represents any passive heat path between two points. The nodes between its stages
    are not temperatures of real places.
    """
    stages = list(stages)
    nodes = [hot, *(f"heat{number}{suffix}" for number in range(1, len(stages))), "0"]
    lines = []
    for number, ((warmer, cooler), (rise, time)) in enumerate(zip(pairwise(nodes), stages, strict=True), 1):
        lines += [f"rheat{number}{suffix} {warmer} {cooler} {rise:.17g}",
                  f"cheat{number}{suffix} {warmer} {cooler} {time / rise:.17g}"]
    return lines


def short_memories(power: str, fastest_s: float, suffix: str) -> list[str]:
    """Watch the power with states that forget it sooner than the fastest stage of a heat path does.

    They change nothing in the circuit. The solver allows a state an error in proportion to all that it holds. In a
    long train of short pulses a heat stage holds many of them, and the error of each could add up to per cents. A
    state that only remembers the last pulse makes every pulse count for itself. Each node carries one volt more than
    its state, so that a power far below the melting power does not shorten the steps.
    """
    lines = [f"bpower{suffix} 0 power{suffix} i=1+{power}", f"rpower{suffix} power{suffix} 0 1"]
    for number, share in enumerate(_MEMORIES, 1):
        node = f"memory{number}{suffix}"
        lines += [f"r{node} power{suffix} {node} 1k", f"c{node} {node} 0 {share * fastest_s / 1e3:.17g}"]
    return lines
