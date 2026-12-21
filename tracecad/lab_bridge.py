"""Bounded ngspice coupling for a GPIO-driven LED."""

import bisect
import itertools
import math
import os
import re
import shutil
import subprocess
import tempfile

MAX_SAMPLES = 1001


def _number(value: object, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("expected a finite numeric value")  # noqa: TRY004 - invalid input
    try:
        number = float(value)
    except OverflowError:
        raise ValueError("value is out of range") from None
    if not math.isfinite(number) or not minimum <= number <= maximum:
        raise ValueError("value is out of range")
    return number


def solve_led(x: list[float], volts: list[float], resistance: float) -> list[float] | None:
    """Return LED current in mA at each input time in ms, or None if unavailable."""
    if not isinstance(x, list) or not isinstance(volts, list) or not 2 <= len(x) <= MAX_SAMPLES or len(x) != len(volts):
        raise ValueError("expected matching waveform lists with 2 to 1001 samples")
    times = [_number(value, 0, 1e6) for value in x]
    levels = [_number(value, 0, 30) for value in volts]
    ohms = _number(resistance, 1, 1e9)
    if any(b - a < 1e-6 for a, b in itertools.pairwise(times)):
        raise ValueError("times must increase by at least 1e-6 ms")
    executable = shutil.which("ngspice")
    if executable is None:
        return None
    seconds = [(time - times[0]) / 1000 for time in times]
    pwl = " ".join(f"{time:.17g} {level:.17g}" for time, level in zip(seconds, levels))
    step = seconds[-1] / 1000
    netlist = (
        "GPIO LED\n"
        f"Vgpio drive 0 PWL({pwl})\n"
        f"Rled drive led {ohms:.17g}\n"
        "Dled led 0 ledmodel\n"
        ".model ledmodel D(Is=8.3e-13 N=2)\n"
        ".control\nset noaskquit\nset numdgt=15\n"
        f"tran {step:.17g} {seconds[-1]:.17g} 0 {step:.17g}\n"
        "print i(Vgpio)\nquit\n.endc\n.end\n"
    )
    try:
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [executable, "-b"], input=netlist, text=True, capture_output=True,
                timeout=5, check=True, cwd=directory,
                env={"HOME": directory, "LC_ALL": "C", "PATH": os.defpath},
            )
    except (OSError, subprocess.SubprocessError):
        return None
    if re.search(r"(?i)\b(error|singular|failed)\b", result.stderr):
        return None
    points = []
    for line in result.stdout.splitlines():
        match = re.fullmatch(r"\s*\d+\s+([-+\d.eE]+)\s+([-+\d.eE]+)\s*", line)
        if match:
            time, current = map(float, match.groups())
            if not math.isfinite(time) or not math.isfinite(current):
                return None
            points.append((time, -current * 1000))
    if len(points) < 2 or any(b[0] <= a[0] for a, b in itertools.pairwise(points)):
        return None
    measured_times = [point[0] for point in points]
    currents = []
    for time in seconds:
        index = bisect.bisect_left(measured_times, time)
        if index == 0:
            if time != measured_times[0]:
                return None
            currents.append(points[0][1])
        elif index == len(points):
            if not math.isclose(time, measured_times[-1], rel_tol=1e-12):
                return None
            currents.append(points[-1][1])
        else:
            before, after = points[index - 1], points[index]
            fraction = (time - before[0]) / (after[0] - before[0])
            currents.append(before[1] + fraction * (after[1] - before[1]))
    return currents
