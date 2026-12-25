"""The averaged form gives nothing away: over any stretch of time its input pays for what its switch pin delivers.

It serves starts, unplugged supplies and reconnections, where somebody adds up energies. A balance of settled points or of
whole runs would hide what appears for a few microseconds, so every run is judged in windows from its beginning and in
windows of 1, 3, 10 and 100 periods anywhere. Only the capacitance that stands for the sampling of the current loop may
return what it has taken before. Its exchange takes about a period, so the steps are a twentieth of one: with coarse steps
the sum over the samples would show the error of the integration and not that of the model.
"""

import math
import random
import shutil
from dataclasses import replace

import numpy as np
import pytest
from converter_designs import (
    PROBES,
    REGULATOR,
    Converter,
    design,
    inner_states,
    passive,
    random_converter,
    resistive,
    with_parts,
)

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
EVENTS = ["start", "reconnected", "lifted", "disabled"]


def created(converter: Converter, circuit: dict, folder) -> tuple[float, str]:
    """The most energy that came from nowhere in one window, as a multiple of what is allowed there, and where."""
    inside = inner_states(circuit, ("in", "sw", "swx"), folder, currents=("input", "inductor"))
    time, taken, given = inside["x"], inside["in"] * inside["input"], inside["sw"] * inside["inductor"]
    sampling = converter.period**2 / (math.pi**2 * converter.inductance)

    def total(power: np.ndarray) -> np.ndarray:
        return np.concatenate([[0.0], np.cumsum(np.diff(time) * (power[1:] + power[:-1]) / 2)])

    paid, moved = total(taken - given) - sampling * inside["swx"]**2 / 2, total(abs(taken) + abs(given))
    worst = (0.0, "")
    for periods in (None, 1, 3, 10, 100):
        ends = time if periods is None else time[time > periods * converter.period]
        begins = np.zeros(len(ends)) if periods is None else ends - periods * converter.period
        missing = np.interp(begins, time, paid) - np.interp(ends, time, paid)
        excess = missing / (1e-3 * (np.interp(ends, time, moved) - np.interp(begins, time, moved)) + 1e-9)
        place = int(np.argmax(excess))
        worst = max(worst, (float(excess[place]), f"{missing[place]:.3g} J from {begins[place]:.6g} to {ends[place]:.6g} s"))
    return worst


def board(converter: Converter, event: str, rng: random.Random) -> dict:
    """A supply with a resistance and a capacitor, an output charged to anything, and one event."""
    period = converter.period
    begins, ends = 60 * period, (60 + rng.uniform(5, 100)) * period
    feed_ohm = rng.choice([0.01, 0.1, 1.0]) * converter.output_v / converter.rated_a
    charged = rng.choice([0.0, rng.uniform(0, 1), 1.0, rng.uniform(1, 1.3) * converter.vin / converter.output_v]) * converter.output_v
    supply = converter.supply(resistance_ohm=feed_ohm)
    sources, loads, start = [supply], [resistive(converter.output_v / (rng.choice([1e-3, 0.1, 0.7]) * converter.rated_a))], {"RAIL": charged}
    if event == "start":
        start["FEED"] = rng.choice([0.0, rng.uniform(0, 1), 1.0]) * converter.vin
    elif event == "reconnected":
        supply["contact"] = {"closed_s": [[0, begins], [ends, 1.0]], "closed_ohm": 1e-3, "open_ohm": 1e9, "transition_s": 1e-6}
        loads.append({"net": "FEED", "id": "hanging", "resistance_ohm": rng.uniform(3, 30) * converter.vin / converter.rated_a})
    elif event == "lifted":
        above = rng.uniform(0.9, 1.4) * converter.vin
        sources.append({"id": "other", "net": "RAIL", "kind": "pwl", "value": charged, "resistance_ohm": 3 * feed_ohm, "points": [
            [0, charged], [begins, charged], [begins + 1e-6, above], [ends, above], [ends + 1e-6, charged]]})
    else:
        sources.append({"id": "command", "net": "START", "kind": "pwl", "value": 5.0, "points": [
            [0, 5.0], [begins, 5.0], [begins + 1e-7, 0.0], [ends, 0.0], [ends + 1e-7, 5.0]]})
    step = period / 20
    bench = {"analysis": "tran", "duration_s": 260 * period, "step_s": step, "sources": sources, "loads": loads, "probes": PROBES,
             "solver": {"method": rng.choice(["trap", "gear"]), "max_step_s": step}, "initial_v": start}
    storage = rng.choice([0.03, 0.3, 1.0]) * converter.capacitance
    return with_parts(design(converter, bench), passive("C5", "capacitor", "FEED", "RETURN", storage))


def test_a_charged_output_behind_a_discharged_coil(tmp_path):
    """6.5 V behind 0.1 ohm. In the first 3 us the pin rises faster than the sampled voltage that the duty cycle follows."""
    converter = replace(REGULATOR, vin=6.5, parameters={"soft_start": 80e-6})
    bench = {"analysis": "tran", "duration_s": 0.4e-3, "step_s": converter.period, "loads": [resistive(3e3)], "probes": PROBES,
             "sources": [converter.supply(resistance_ohm=0.1)], "initial_v": {"RAIL": 5.0205, "FEED": 6.5}}
    circuit = with_parts(design(converter, bench), passive("C5", "capacitor", "FEED", "RETURN", 4.7e-6))
    assert created(converter, circuit, tmp_path)[0] < 1


@pytest.mark.parametrize("event", EVENTS)
@pytest.mark.parametrize("seed", range(5))
def test_no_window_of_an_unrelated_board_gains_energy(tmp_path, seed, event):
    rng = random.Random(f"{seed} {event}")
    base = random_converter(rng) if seed % 3 else replace(REGULATOR, vin=rng.uniform(6, 40))
    converter = replace(base, parameters={**base.parameters, "soft_start": max(rng.uniform(20, 120) * base.period, 1e-5),
                                          "forced_pwm": float(rng.random() < 0.3)})
    excess, where = created(converter, board(converter, event, rng), tmp_path)
    assert excess < 1, where
