"""Small circuits and independent references shared by the power-transient tests.

The references share no code or formulas with the simulator: closed forms, and integrators written here.
"""

import math
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass
from itertools import pairwise

from tracecad.sim.models import inspect
from tracecad.sim.service import Solution, solve

# --- Circuits ---

def part(model: str, value: str = "", parameters: dict | None = None, digest: str | None = None, **nets: str) -> dict:
    """One component and its binding, from the net of each model terminal."""
    manifest = inspect(model)
    pads = manifest.get("pin_map") or {terminal: str(pad) for pad, terminal in enumerate(manifest["terminals"], 1)}
    component = {"value": value or model, "pins": {pads[terminal]: net for terminal, net in nets.items()}}
    component |= {key: manifest[key] for key in ("mpn", "footprint") if manifest.get(key)}
    binding = {"model": model, "pin_map": pads}
    binding |= {"parameters": parameters} if parameters else {}
    return {"component": component, "binding": binding | ({"digest": digest} if digest else {})}


def circuit(parts: dict[str, dict], bench: dict) -> dict:
    """A design with one transient bench. The nets are named by the parts; GND is the reference."""
    spec = {"version": 1, "ground": "GND", "bindings": {ref: item["binding"] for ref, item in parts.items()},
            "requirements": {"r": "test limit"}, "testbenches": [{"id": "b", "analysis": "tran", **bench}]}
    return {"name": "transient", "components": [{"ref": ref, **item["component"]} for ref, item in parts.items()],
            "simulation_spec": spec}


def voltage(name: str, net: str | None = None) -> dict:
    return {"id": name, "kind": "voltage", "net": net or name}


@dataclass(frozen=True)
class Run:
    """The full-resolution traces of one solved bench."""

    solution: Solution
    times: list[float]
    traces: dict[str, list[float]]

    def at(self, name: str, moment: float) -> float:
        values = self.traces[name]
        index = max(1, bisect_left(self.times, moment))
        fraction = (moment - self.times[index - 1]) / (self.times[index] - self.times[index - 1])
        return values[index - 1] + fraction * (values[index] - values[index - 1])

    def peak(self, name: str) -> tuple[float, float]:
        """The time and value of the largest sample."""
        values = self.traces[name]
        index = max(range(len(values)), key=values.__getitem__)
        return self.times[index], values[index]

    def integral(self, name: str, start: float = 0.0, stop: float = math.inf,
                 of: Callable[[float], float] = lambda value: value) -> float:
        """Trapezoidal integral over the native samples inside a window."""
        samples = [(time, of(value)) for time, value in zip(self.times, self.traces[name], strict=True)
                   if start <= time <= stop]
        return sum((later - earlier) * (before + after) / 2 for (earlier, before), (later, after) in pairwise(samples))

    def crossing(self, name: str, threshold: float, after: float = 0.0) -> float:
        """The first interpolated crossing of a threshold, in either direction."""
        samples = [(time, value - threshold) for time, value in zip(self.times, self.traces[name], strict=True)
                   if time >= after]
        for (earlier, before), (later, following) in pairwise(samples):
            if before == 0 or before * following < 0:
                return earlier + (later - earlier) * before / (before - following)
        raise AssertionError(f"{name} never crosses {threshold}")


def run(design: dict, corner: str | None = None) -> Run:
    solution = solve(design, {"corner": corner} if corner else {})
    return Run(solution, solution.wave["x"], {trace["name"]: trace["values"] for trace in solution.wave["traces"]})


# --- Closed form: a voltage step into a series R, L and C ---

@dataclass(frozen=True)
class SeriesRlc:
    """Response to a step of `source_v` when the capacitor starts at `initial_v` and no current flows."""

    source_v: float
    ohm: float
    henry: float
    farad: float
    initial_v: float = 0.0

    @property
    def damping(self) -> float:
        return self.ohm / (2 * self.henry)

    @property
    def split(self) -> float:
        """Square of the ring frequency when positive, of the decay split when negative."""
        return 1 / (self.henry * self.farad) - self.damping**2

    def _shapes(self, time: float) -> tuple[float, float]:
        """The sine-like and cosine-like solutions, each multiplied by the common decay."""
        decay, rate = math.exp(-self.damping * time), math.sqrt(abs(self.split))
        if rate * time < 1e-9:
            return decay * time, decay
        sine, cosine = (math.sin, math.cos) if self.split > 0 else (math.sinh, math.cosh)
        return decay * sine(rate * time) / rate, decay * cosine(rate * time)

    def current(self, time: float) -> float:
        return (self.source_v - self.initial_v) / self.henry * self._shapes(time)[0]

    def voltage(self, time: float) -> float:
        sine, cosine = self._shapes(time)
        return self.source_v - (self.source_v - self.initial_v) * (cosine + self.damping * sine)

    def peak_current(self) -> tuple[float, float]:
        rate = math.sqrt(abs(self.split))
        if rate < 1e-6 * self.damping:
            time = 1 / self.damping
        elif self.split > 0:
            time = math.atan2(rate, self.damping) / rate
        else:
            time = math.atanh(rate / self.damping) / rate
        return time, self.current(time)

    def peak_voltage(self) -> tuple[float, float]:
        """The first overshoot; only an underdamped circuit has one."""
        time = math.pi / math.sqrt(self.split)
        return time, self.voltage(time)


# --- A fixed-step integrator for circuits without a closed form ---

def integrate(derivative: Callable[[float, tuple[float, ...]], tuple[float, ...]], state: tuple[float, ...],
              stop: float, step: float) -> list[tuple[float, tuple[float, ...]]]:
    """Classical fourth-order Runge-Kutta with a fixed step."""
    history, time = [(0.0, state)], 0.0
    for _ in range(round(stop / step)):
        first = derivative(time, state)
        second = derivative(time + step / 2, tuple(s + step / 2 * d for s, d in zip(state, first, strict=True)))
        third = derivative(time + step / 2, tuple(s + step / 2 * d for s, d in zip(state, second, strict=True)))
        fourth = derivative(time + step, tuple(s + step * d for s, d in zip(state, third, strict=True)))
        state = tuple(s + step / 6 * (a + 2 * b + 2 * c + d)
                      for s, a, b, c, d in zip(state, first, second, third, fourth, strict=True))
        time += step
        history.append((time, state))
    return history


# --- Electro-thermal fuse, as ordinary differential equations ---

@dataclass(frozen=True)
class FuseReference:
    """Heat flow from a fuse element into its body and board, scaled so that the element melts at 1.

    A steady `fusing_a` just reaches 1. The element warms at once, so its share responds with the time
    constant that makes a short pulse melt it at `melting_i2t`; `slow` lists the other (share, time) pairs.
    """

    cold_ohm: float
    hot_ratio: float
    melting_i2t: float
    fusing_a: float
    slow: tuple[tuple[float, float], ...]

    def resistance(self, melting: float) -> float:
        return self.cold_ohm * (1 + (self.hot_ratio - 1) * melting)

    def _stages(self) -> list[tuple[float, float]]:
        # Without heat loss d(melting)/dt = rate * i^2 R(melting) / (fusing_a^2 R(1)), which integrates to a logarithm.
        rate = (self.fusing_a**2 * self.hot_ratio * math.log(self.hot_ratio)
                / ((self.hot_ratio - 1) * self.melting_i2t))
        share = 1 - sum(share for share, _ in self.slow)
        return [(share, share / (rate - sum(share / time for share, time in self.slow))), *self.slow]

    def melting(self, amps: Callable[[float], float], stop: float, step: float) -> list[tuple[float, float]]:
        """The melting fraction over time for a prescribed current."""
        stages = self._stages()
        full_power = self.fusing_a**2 * self.resistance(1)

        def derivative(time, state):
            power = amps(time)**2 * self.resistance(sum(state)) / full_power
            return tuple((share * power - level) / constant
                         for (share, constant), level in zip(stages, state, strict=True))

        return [(time, sum(state)) for time, state in integrate(derivative, (0.0,) * len(stages), stop, step)]
