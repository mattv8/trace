"""A random campaign of step-down converters against their guide, docs/buck-model.md, by a second author.

An ordinary run has a few circuits for each statement of the guide. TRACE_CONVERTER_CAMPAIGN=1 has more, with every
situation, and a higher number multiplies them. A case repeats by its name, with a number that has it.
"""

import math
import os
import random
from collections.abc import Callable, Sequence
from dataclasses import replace
from itertools import pairwise

import pytest
from converter_campaign import (
    AVERAGED,
    DIVIDER_BOTTOM_OHM,
    PROBES,
    SWITCHING,
    Converter,
    Waves,
    board_balance,
    dc,
    design,
    drawing,
    pulses,
    pwl,
    random_converter,
    random_solver,
    resistive,
    simulate,
    source_probe,
    trip_time,
)

SCALE = int(os.environ.get("TRACE_CONVERTER_CAMPAIGN", "0"))
LEVEL, THRESHOLD, TIME = 5e-4, 1e-3, 1e-2  # What the guide promises for a level, for a comparator and for a time.
ENABLED = dc("ENABLE", 5)


def seeds(first: int, count: int, ordinary: int = 1) -> range:
    return range(first, first + (count * SCALE or ordinary))


def cases(first: int, count: int, situations: Sequence, ordinary: Sequence) -> list[tuple]:
    """Every seed in every situation, and the first one in a few of them for an ordinary run."""
    return [(seed, situation) for seed in seeds(first, count) for situation in (situations if SCALE else ordinary)]


def run(converter: Converter, bench: dict, coarsest_s: float, rng: random.Random, parts: tuple = ()) -> Waves:
    """A run of the averaged form with a step of any size up to the coarsest."""
    settings = random_solver(rng, coarsest_s / 20, coarsest_s)
    print(f"solver {settings}")
    return simulate(design(converter, {**settings, **bench}, parts=parts))


def taken_w(waves: Waves) -> Callable[[int], float]:
    """What the converter itself takes at a sample: the power into its input less the power out of its switch pin."""
    volts, amperes, phase, coil = (waves[name] for name in ("input-voltage", "input", "phase", "coil"))
    return lambda index: volts[index] * amperes[index] - phase[index] * coil[index]


def expect_no_energy_from_nothing(converter: Converter, waves: Waves) -> None:
    """In any stretch of a run with coarse steps, which cannot tell when within a period the energy flowed.

    test_energy_is_paid_for_at_every_moment is strict.
    """
    window, first, last = 20 * converter.period, waves.times[0], waves.times[-1]
    in_a_period = 1.5 * converter.nominal_v * converter.peak_limit * converter.period
    starts = [first + (last - window - first) * share / 60 for share in range(61)]
    assert min(waves.integral(taken_w(waves), start, start + window) for start in starts) >= -in_a_period


def expect_a_reason_to_refuse(refusal: ValueError, converter: Converter, stands_v: float, pushing: dict | None = None) -> None:
    """The averaged form refuses, by name, forced PWM that would stay at its reverse limit for more than 100 periods.

    Another source pushes back more than that, or the output stands too far above its set point. Ripple, load and losses
    keep the average current below the limit, by less than 40 %.
    """
    assert any(name in str(refusal) for name in ("REVERSE_LIMIT", "OPERATING_POINT")), refusal
    least_a = 0.6 * converter.reverse_limit_a
    pushed_a = (pushing["value"] - converter.nominal_v) / pushing["resistance_ohm"] if pushing else 0
    excess_s = converter.output_f * (stands_v - converter.nominal_v) / least_a
    assert converter.controller.get("forced_pwm"), "refused without forced PWM"
    assert pushed_a > least_a or excess_s > 100 * converter.period, f"refused, with {pushed_a:.3g} A pushed back and {excess_s / converter.period:.0f} periods to go"


def divider_a(converter: Converter, output_v: float) -> float:
    return output_v / (DIVIDER_BOTTOM_OHM * converter.divider_ratio)


def dropout_load(converter: Converter, rng: random.Random) -> float:
    """A load that both limits allow at full duty."""
    return rng.uniform(0.1, 0.8) * min(converter.rated_a, converter.full_duty_a)


def spread(values: list[float]) -> float:
    return max(values) - min(values)


@pytest.mark.parametrize("seed", seeds(1000, 6))
def test_settled_at_rated_frequency(seed):
    rng, converter = random.Random(seed), random_converter(seed)
    supply, load = converter.input_v * rng.uniform(0.95, 1.25), converter.rated_a * rng.uniform(0.4, 1)
    bench = {"duration_s": 1e-3, "sources": [dc("BUS", supply), ENABLED], "loads": [drawing(load, 0.2 * converter.nominal_v)]}
    waves = run(converter, bench, 100e-6, rng)
    output = waves["output"][-1]
    coil = load + divider_a(converter, output)
    expected = converter.regulated(waves["input-voltage"][-1], coil)
    assert spread(waves["output"]) <= 1e-4 * converter.nominal_v
    assert output == pytest.approx(expected.output_v, rel=LEVEL)
    assert waves["coil"][-1] == pytest.approx(coil, rel=LEVEL)
    assert waves["input"][-1] == pytest.approx(expected.input_a, rel=3e-3)


@pytest.mark.parametrize("seed", seeds(2000, 4, 2))
def test_settled_in_dropout(seed):
    rng, converter = random.Random(seed), random_converter(seed)
    converter = converter.with_controller(uvlo_rising=0.5 * converter.nominal_v, uvlo_falling=0.45 * converter.nominal_v)
    supply, load = converter.nominal_v * rng.uniform(0.85, 1.0), dropout_load(converter, rng)
    bench = {"duration_s": 1e-3, "sources": [dc("BUS", supply), ENABLED], "loads": [drawing(load, 0.2 * converter.nominal_v)]}
    waves = run(converter, bench, 100e-6, rng)
    output = waves["output"][-1]
    assert spread(waves["output"]) <= 1e-4 * converter.nominal_v
    assert output == pytest.approx(converter.dropped_out_v(waves["input-voltage"][-1], load + divider_a(converter, output)), rel=LEVEL)


@pytest.mark.parametrize("seed", seeds(3000, 6))
def test_settled_while_pulses_are_skipped(seed):
    """The output rises with every pulse that is left out, and by light_load_rise when none is left."""
    rng, converter = random.Random(seed), random_converter(seed)
    share = rng.uniform(0, 0.9)
    load = max(share * converter.skipping_below_a - converter.divider_a, 0)
    bench = {"duration_s": 1e-3, "sources": [dc("BUS", converter.input_v), ENABLED],
             "loads": [drawing(load, 0.2 * converter.nominal_v)] if load else []}
    waves = run(converter, bench, 100e-6, rng)
    share = (load + converter.divider_a) / converter.skipping_below_a
    rise = waves["output"][-1] / converter.nominal_v - 1
    assert spread(waves["output"]) <= 1e-4 * converter.nominal_v
    assert rise == pytest.approx(converter.light_load_rise * (1 - share), abs=0.05 * converter.light_load_rise)
    assert waves["input"][-1] >= converter.quiescent


def passes(waves: Waves, converter: Converter, start: float) -> float:
    """When the converter's own supply current next changes between shut down and running."""
    return waves.crossing("input", (converter.shutdown + converter.quiescent) / 2, start)


@pytest.mark.parametrize(("seed", "pin"), cases(4000, 4, ["BUS", "ENABLE"], ["BUS", "ENABLE"]))
def test_thresholds_and_their_hysteresis(seed, pin):
    rng, converter = random.Random(seed), random_converter(seed)
    rising, falling = (converter.uvlo_rising, converter.uvlo_falling) if pin == "BUS" else (converter.enable_rising, converter.enable_falling)
    ramp, hold = rng.uniform(2e-3, 20e-3), 1.2 * converter.soft_start
    end = 2 * ramp + hold
    moving = pwl(pin, (0, 1.001 * falling), (ramp, 1.02 * rising), (ramp + hold, 1.02 * rising), (end, 0.98 * falling))
    steady = ENABLED if pin == "BUS" else dc("BUS", converter.input_v)
    waves = run(converter, {"duration_s": end, "initial_v": {"RAIL": 0}, "sources": [moving, steady],
                            "loads": [resistive(converter.nominal_v / (0.05 * converter.rated_a))]}, 500e-6, rng)
    on = passes(waves, converter, 0)
    off = passes(waves, converter, ramp + hold)
    level_on = 1.001 * falling + (1.02 * rising - 1.001 * falling) * on / ramp
    level_off = 1.02 * rising - (1.02 * rising - 0.98 * falling) * (off - ramp - hold) / ramp
    assert level_on == pytest.approx(rising, rel=THRESHOLD)
    assert level_off == pytest.approx(falling, rel=THRESHOLD)


@pytest.mark.parametrize("seed", seeds(5000, 5, 2))
def test_soft_start_follows_its_ramp(seed):
    """From where the output stands: a start at a share of the regulated voltage has that share of the ramp behind it."""
    rng, converter = random.Random(seed), random_converter(seed)
    converter = converter.with_controller(forced_pwm=rng.choice([0, 1]))
    rail, charged = converter.nominal_v, rng.choice([0, rng.uniform(0.1, 0.6)])
    load = resistive(rail / (rng.uniform(0.2, 0.9) * converter.rated_a))
    bench = {"duration_s": 1.6 * converter.soft_start, "initial_v": {"RAIL": charged * rail}, "loads": [load],
             "sources": [dc("BUS", converter.input_v), ENABLED]}
    waves = run(converter, bench, converter.soft_start / 20, rng)
    early, late = max(0.3, charged + 0.15), 0.9
    span = waves.crossing("output", late * rail) - waves.crossing("output", early * rail)
    lag = waves.crossing("output", late * rail) - (late - charged) * converter.soft_start
    assert span == pytest.approx((late - early) * converter.soft_start, rel=TIME)
    assert -TIME * converter.soft_start <= lag <= TIME * converter.soft_start + 1 / (2 * math.pi * converter.crossover)
    assert max(waves["output"]) <= 1.03 * rail
    assert waves["output"][-1] == pytest.approx(rail, rel=0.02)


@pytest.mark.parametrize(("seed", "forced"), cases(5500, 2, [0, 1], [0, 1]))
def test_a_start_leaves_a_charged_output_alone(seed, forced):
    """An output that still holds a charge loses it to its load only, until the ramp has reached it."""
    rng = random.Random(f"{seed} {forced}")
    converter = random_converter(rng.randrange(10**6)).with_controller(forced_pwm=forced)
    rail, charged, enabled = converter.nominal_v, rng.uniform(0.3, 1.0), 50e-6
    ohms = rail / (rng.uniform(0.001, 0.1) * converter.rated_a)
    sources = [dc("BUS", converter.input_v), pwl("ENABLE", (0, 0), (enabled, 0), (enabled + 1e-7, 5))]
    waves = run(converter, {"duration_s": enabled + 1.6 * converter.soft_start, "initial_v": {"RAIL": charged * rail}, "sources": sources,
                            "loads": [resistive(ohms)]}, converter.soft_start / 20, rng)
    decay = converter.output_f / (1 / ohms + converter.divider_a / rail)
    for time, output in zip(waves.times, waves["output"], strict=True):
        left = charged * math.exp(-time / decay)
        assert output >= 0.99 * left * rail, f"at {time:g} s the output is at {output / rail:.3f}, and its load leaves {left:.3f}"
    assert waves["output"][-1] == pytest.approx(rail, rel=0.02)


@pytest.mark.parametrize("seed", seeds(6000, 4))
def test_short_circuit_pauses_and_tries_again(seed):
    rng, converter = random.Random(seed), random_converter(seed)
    converter = converter.with_controller(short_circuit_voltage=0.4 * converter.reference, hiccup_delay=rng.uniform(0.2e-3, 1e-3),
                                          hiccup_on=converter.soft_start * rng.uniform(1.2, 2), hiccup_off=rng.uniform(3e-3, 10e-3))
    short, limit = 0.5e-3, converter.peak_limit
    ohms = 0.1 * converter.nominal_v / limit
    pull = {"id": "short", "net": "RAIL", "current": {"kind": "pwl", "value": 0, "points": [[0, 0], [short, 0], [short + 1e-6, 5 * limit], [1, 5 * limit]],
                                                       "knee_v": 5 * limit * ohms}}
    end = short + converter.hiccup_delay + 2 * converter.hiccup_off + 1.5 * converter.hiccup_on
    waves = run(converter, {"duration_s": end, "sources": [dc("BUS", converter.input_v), ENABLED],
                            "loads": [pull, {**resistive(converter.nominal_v / (0.5 * converter.rated_a)), "id": "rest"}]}, 50e-6, rng)
    # The timer counts while the limit holds the feedback down. The coil takes a while to reach the limit, and to empty.
    running = 0.02 * converter.rated_a
    below = waves.crossing("feedback", converter.short_circuit_voltage, short)
    plateau = waves.at("coil", below + 0.8 * converter.hiccup_delay)
    limited = max(below, waves.crossing("coil", 0.98 * plateau, short))
    first = waves.crossing("coil", 0.98 * plateau, limited + 0.5 * converter.hiccup_delay)
    again = waves.crossing("coil", running, first + 0.5 * converter.hiccup_off)
    second = waves.crossing("coil", 0.98 * plateau, again + 0.7 * converter.hiccup_on)
    assert first - below >= (1 - TIME) * converter.hiccup_delay
    assert first - limited <= (1 + TIME) * converter.hiccup_delay + 10e-6
    assert again - first == pytest.approx(converter.hiccup_off, rel=TIME, abs=0.02 * converter.soft_start)
    # It runs for hiccup_on at least, and longer if the limit has not held for hiccup_delay by then.
    limited = waves.crossing("coil", 0.98 * plateau, again)
    longest = max(converter.hiccup_on, limited - again + converter.hiccup_delay)
    assert (1 - TIME) * converter.hiccup_on <= second - again <= (1 + TIME) * longest + 10e-6


@pytest.mark.parametrize("seed", seeds(7000, 6))
def test_nothing_comes_from_nothing(seed):
    """Start, load steps, a dip of the supply and a disable: the pins never give more energy than they took."""
    rng, converter = random.Random(seed), random_converter(seed)
    unit = 2 * converter.soft_start
    moments = [unit * (1 + index) for index in range(6)]
    light, heavy = sorted(converter.rated_a * rng.uniform(0.02, 1.0) for _ in range(2))
    demand = [[0, light], *(point for moment, level in zip(moments, [heavy, light, heavy, light, heavy, light], strict=True)
                            for point in ([moment, light if level == heavy else heavy], [moment + 1e-6, level]))]
    dip = converter.input_v * rng.uniform(0.2, 0.9)
    supply = pwl("BUS", (0, 0), (100e-6, converter.input_v), (2.4 * unit, converter.input_v), (2.4 * unit + 50e-6, dip),
                 (2.7 * unit, dip), (2.7 * unit + 50e-6, converter.input_v))
    enable = pwl("ENABLE", (0, 5), (5.4 * unit, 5), (5.4 * unit + 1e-6, 0))
    load = {"id": "load", "net": "RAIL", "current": {"kind": "pwl", "value": light, "points": demand, "knee_v": 0.2 * converter.nominal_v}}
    end = 6.5 * unit
    waves = run(converter, {"duration_s": end, "initial_v": {"RAIL": 0}, "sources": [supply, enable], "loads": [load]}, end / 500, rng)
    expect_no_energy_from_nothing(converter, waves)
    volts, amperes, window = waves["input-voltage"], waves["input"], 20 * converter.period
    # Below the output, the high side lets current back into the supply.
    above = [start for start in (end * share / 60 for share in range(59)) if waves.at("input-voltage", start) > 1.05 * waves.at("output", start)
             and waves.at("input-voltage", start + window) > 1.05 * waves.at("output", start + window)]
    assert min(waves.mean("input", start, start + window) for start in above) >= -1e-4 * converter.rated_a
    assert max(waves["output"]) <= max(volts)
    assert waves.integral(taken_w(waves), 0, end) <= 0.5 * waves.integral(lambda index: volts[index] * amperes[index], 0, end)


def bench_of(converter: Converter, mode: str, rng: random.Random) -> tuple[Converter, dict]:
    """A converter and a bench that keep it in one mode for ever, and nothing about how it got there."""
    rail, rated = converter.nominal_v, converter.rated_a
    supply, enable = dc("BUS", converter.input_v), ENABLED
    loads = [drawing(rng.uniform(0.3, 1) * rated, 0.2 * rail)]
    extra = []
    if mode == "resistive":
        loads = [resistive(rail / (rng.uniform(0.3, 1) * rated))]
    elif mode == "no load":
        loads = []
    elif mode == "skipping":
        loads = [resistive(rail / (rng.uniform(0.1, 0.9) * converter.skipping_below_a))]
    elif mode == "dropout":
        converter = converter.with_controller(uvlo_rising=0.5 * rail, uvlo_falling=0.45 * rail)
        supply, loads = dc("BUS", rng.uniform(0.8, 1) * rail), [drawing(dropout_load(converter, rng), 0.2 * rail)]
    elif mode == "disabled":
        enable = dc("ENABLE", rng.uniform(0, 0.95) * converter.enable_falling)
        loads = [resistive(rail / rated)]
    elif mode == "locked out":
        supply = dc("BUS", rng.uniform(0.1, 0.95) * converter.uvlo_falling)
        loads = [resistive(rail / rated)]
    elif mode == "overload":
        loads = [resistive(rng.uniform(0.2, 0.7) * rail / converter.peak_limit)]
    elif mode == "held higher":
        supply = dc("BUS", max(converter.input_v, 1.3 * rail))
        extra = [{**dc("RAIL", rng.uniform(1.03, 1.2) * rail, 0.01), "id": "other"}]
        loads = []
    elif mode == "forced":
        converter = converter.with_controller(forced_pwm=1)
        loads = [resistive(rail / (rng.uniform(0.01, 1) * rated))]
    return converter, {"sources": [supply, enable, *extra], "loads": loads}


MODES = ["rated", "resistive", "no load", "skipping", "dropout", "disabled", "locked out", "overload", "held higher", "forced"]


@pytest.mark.parametrize(("seed", "mode"), cases(8000, 2, MODES, MODES[::2]))
def test_a_settled_start_lasts(seed, mode):
    """Without initial_v the run starts as if the supply had always been on, so nothing moves."""
    rng = random.Random(f"{seed} {mode}")
    converter, bench = bench_of(random_converter(seed), mode, rng)
    waves = run(converter, {**bench, "duration_s": rng.choice([1e-3, 5e-3])}, 100e-6, rng)
    assert spread(waves["output"]) <= 2e-4 * converter.nominal_v
    assert spread(waves["coil"]) <= 5e-3 * converter.rated_a
    assert spread(waves["input"]) <= 5e-3 * converter.rated_a


LEAKAGE_A = 1e-6  # More than a switch that is off lets through.
TURNS_ON_S = 0.2e-3


def off_at_first(converter: Converter, way: str) -> list[dict]:
    """The sources of a converter that is off at time zero, some of which turn it on later."""
    supply, enable = dc("BUS", converter.input_v), ENABLED
    if way == "disabled":
        enable = dc("ENABLE", 0)
    elif way == "enable just below":
        enable = dc("ENABLE", 0.95 * converter.enable_falling)
    elif way == "enabled later":
        enable = pwl("ENABLE", (0, 0), (TURNS_ON_S, 0), (TURNS_ON_S + 1e-6, 5))
    elif way == "locked out":
        supply = dc("BUS", 0.5 * converter.uvlo_falling)
    elif way == "unpowered":
        supply, enable = dc("BUS", 0), dc("ENABLE", 0)
    elif way == "powered later":
        supply = pwl("BUS", (0, 0), (TURNS_ON_S, 0), (TURNS_ON_S + 50e-6, converter.input_v))
    elif way == "plugged in later":
        supply = {**supply, "contact": {"closed_s": [[TURNS_ON_S, 1]], "closed_ohm": 1e-3, "open_ohm": 1e9, "transition_s": 1e-6}}
    elif way == "unplugged while disabled":
        supply = {**supply, "contact": {"closed_s": [[0, 8 * converter.period]], "closed_ohm": 1e-3, "open_ohm": 1e9, "transition_s": converter.period}}
        enable = dc("ENABLE", 0)
    return [supply, enable]


STATIC_OFF = ("disabled", "enable just below", "locked out", "unpowered", "powered later", "plugged in later")
OFF = [*STATIC_OFF, "enabled later", "unplugged while disabled"]
HANGING = ["nothing", "a light resistor", "a resistor", "a sink", "a small sink"]


def hanging_load(converter: Converter, name: str) -> list[dict]:
    rail, rated = converter.nominal_v, converter.rated_a
    return {"nothing": [], "a light resistor": [resistive(1e3 * rail / rated)], "a resistor": [resistive(rail / rated)],
            "a sink": [drawing(0.5 * rated, 0.2 * rail)], "a small sink": [drawing(1e-3 * rated, 0.2 * rail)]}[name]


OFF_AND_HANGING = [(way, load) for way in OFF for load in HANGING]
ORDINARY_OFF = [("disabled", "nothing"), ("disabled", "a resistor"), ("plugged in later", "a sink"),
                ("unplugged while disabled", "nothing"), ("unplugged while disabled", "a resistor")]


def off_cases() -> list[tuple[int, tuple[str, str], str]]:
    """Every off situation in tran, and only the distinct t=0 ones in op."""
    forms = ["averaged tran", "averaged op", *(["switching tran"] if SCALE else [])]
    chosen_seeds = [*seeds(9702, 1), *([139] if SCALE else [])]
    pairs = OFF_AND_HANGING if SCALE else ORDINARY_OFF
    return [(seed, pair, form) for seed in chosen_seeds for pair in pairs
            for form in forms if form != "averaged op" or pair[0] in STATIC_OFF]


@pytest.mark.parametrize(("seed", "off", "form"), off_cases(), ids=str)
def test_a_converter_that_is_off_leaves_the_board_alone(seed, off, form):
    """Nothing on the board can pull a net below ground, and what leaks into the output the divider takes away."""
    (way, load), rng = off, random.Random(f"{seed} {off}")
    converter = random_converter(seed).with_controller(forced_pwm=rng.choice([0, 1]))
    model, analysis = AVERAGED if form.startswith("averaged") else SWITCHING, form.split()[-1]
    turns_on = analysis == "tran" and model == AVERAGED and way in ("enabled later", "powered later")
    bench = {"analysis": analysis, "sources": off_at_first(converter, way), "loads": hanging_load(converter, load)}
    if turns_on:
        bench |= {"duration_s": TURNS_ON_S + 1.8 * converter.soft_start, "step_s": min(TURNS_ON_S / 10, converter.soft_start / 30)}
    elif analysis == "tran":
        bench |= {"duration_s": max(TURNS_ON_S, 30 * converter.period) if model == AVERAGED else 25 * converter.period,
                  "step_s": converter.period / (1 if model == AVERAGED else 50)}
    waves = simulate(design(converter, bench, model))
    off_until = 0.9 * TURNS_ON_S if turns_on else waves.times[-1]
    highest = 1e-3 + LEAKAGE_A * DIVIDER_BOTTOM_OHM * converter.divider_ratio
    for name in ("output", "phase"):
        seen = waves.window(name, 0, off_until)
        assert min(seen) >= -1e-3, f"{name} at {min(seen):.4f} V"
        assert max(seen) <= highest, f"{name} at {max(seen):.4f} V"
    for feedback, output in zip(waves.window("feedback", 0, off_until), waves.window("output", 0, off_until), strict=True):
        assert feedback == pytest.approx(output / converter.divider_ratio, abs=1e-4)
    bus, supply_a = waves.window("input-voltage", 0, off_until), waves.window("input", 0, off_until)
    assert -1e-3 <= min(bus) and max(bus) <= converter.input_v + 1e-3
    assert max(map(abs, waves.window("coil", 0, off_until))) <= 2 * LEAKAGE_A, "a current through the coil"
    assert -LEAKAGE_A <= min(supply_a) and max(supply_a) <= 1.05 * converter.shutdown + LEAKAGE_A
    if way == "unplugged while disabled":
        after_bus = waves.window("input-voltage", 12 * converter.period, waves.times[-1])
        after_supply = waves.window("input", 12 * converter.period, waves.times[-1])
        assert len(after_bus) >= 10 and -1e-3 <= min(after_bus) and max(after_bus) <= 0.1
        assert max(map(abs, after_supply)) <= LEAKAGE_A
    if turns_on:
        settled = waves.window("output", TURNS_ON_S + 1.4 * converter.soft_start, waves.times[-1])
        assert len(settled) >= 5 and 0.98 * converter.nominal_v <= min(settled) and max(settled) <= 1.02 * converter.nominal_v


@pytest.mark.parametrize("form", ["averaged tran", "averaged op", *(["switching tran"] if SCALE else [])])
@pytest.mark.parametrize("seed", [*seeds(9702, 2), *([139] if SCALE else [])])
def test_an_off_converter_passes_reverse_feed(seed, form):
    """Disabled, the high-side body diode still blocks forward and feeds an unplugged input from a powered output."""
    converter = random_converter(seed)
    rail_v = max(converter.nominal_v, 2.5)
    supply_v = max(converter.input_v, 1.3 * rail_v)
    model, analysis = AVERAGED if form.startswith("averaged") else SWITCHING, form.split()[-1]
    closed = [[1, 2]] if analysis == "op" else [[0, 8 * converter.period]]
    supply = {**dc("BUS", supply_v), "contact": {"closed_s": closed, "closed_ohm": 1e-3, "open_ohm": 1e9, "transition_s": converter.period}}
    bench = {"analysis": analysis, "sources": [supply, dc("ENABLE", 0), {**dc("RAIL", rail_v, 0.5), "id": "other"}],
             "loads": [{"id": "bus_load", "net": "BUS", "resistance_ohm": 100.0}]}
    if analysis == "tran":
        bench |= {"duration_s": 25 * converter.period, "step_s": converter.period / (2 if model == AVERAGED else 50)}
        if model == SWITCHING:
            bench["initial_v"] = {"RAIL": rail_v, "PHASE": rail_v}
    waves = simulate(design(converter, bench, model))
    if analysis == "tran":
        assert max(map(abs, waves.window("coil", 2 * converter.period, 7 * converter.period))) <= 2 * LEAKAGE_A
    from_s = 0.0 if analysis == "op" else 12 * converter.period
    bus, out, phase = (waves.window(name, from_s, waves.times[-1]) for name in ("input-voltage", "output", "phase"))
    coil, supply_a = (waves.window(name, from_s, waves.times[-1]) for name in ("coil", "input"))
    assert len(bus) >= (1 if analysis == "op" else 10)
    for u_bus, u_out, u_sw, i_coil, i_in in zip(bus, out, phase, coil, supply_a, strict=True):
        drop = abs(i_coil) * (converter.coil_ohm + converter.high_resistance)
        least_diode = max(0.5 * converter.diode_voltage,
                          converter.diode_voltage - 0.06 * math.log(max(converter.rated_a / max(abs(i_coil), 1e-9), 1)))
        pin_c_a = 0.0 if analysis == "op" else 2e-3 * abs(i_coil)
        assert u_out - 1.5 * converter.diode_voltage - drop <= u_bus <= u_out - least_diode
        assert i_coil < -1e-3 and -2 * LEAKAGE_A - pin_c_a <= i_in - i_coil <= 1.1 * converter.shutdown + 2 * LEAKAGE_A + pin_c_a
        assert u_bus * i_in - u_sw * i_coil >= -1e-6 - u_sw * pin_c_a


@pytest.mark.parametrize("seed", seeds(8400, 2))
def test_a_settled_start_against_a_stronger_source_lasts_or_is_refused(seed):
    """Forced PWM and an output held above its set point: at most the declared reverse current, or a refusal by name."""
    rng = random.Random(seed)
    converter, bench = bench_of(random_converter(seed).with_controller(forced_pwm=1), "held higher", rng)
    try:
        waves = run(converter, {**bench, "duration_s": 2e-3}, 50e-6, rng)
    except ValueError as refusal:
        expect_a_reason_to_refuse(refusal, converter, converter.nominal_v, bench["sources"][-1])
        return
    assert spread(waves["coil"]) <= 0.02 * converter.rated_a
    expect_what_forced_pwm_allows(converter, waves)


@pytest.mark.parametrize("seed", seeds(8500, 3))
def test_an_output_held_higher_is_left_alone(seed):
    """Another source holds the rail above regulation: without forced PWM nothing flows back."""
    rng = random.Random(seed)
    converter, bench = bench_of(random_converter(seed), "held higher", rng)
    held = bench["sources"][-1]["value"]
    waves = run(converter, {**bench, "duration_s": 1e-3, "initial_v": {"RAIL": held}}, 20e-6, rng)
    window = 20 * converter.period
    assert abs(waves.mean("coil", 0, window)) <= 0.01 * converter.rated_a
    assert max(abs(value) for value in waves.window("coil", window, 1e-3)) <= 1e-3 * converter.rated_a
    assert waves["input"][-1] == pytest.approx(converter.quiescent, rel=0.05)


def most_lost_w(converter: Converter, waves: Waves, start: float, end: float) -> float:
    """More than the declared losses of the converter itself can be at the currents of a stretch."""
    coil = max(abs(value) for value in waves.window("coil", start, end))
    volts = max(waves.window("input-voltage", start, end))
    drops = 1.2 * converter.diode_voltage + coil * (converter.high_resistance + converter.low_resistance)
    per_pulse = volts * coil * converter.overlap_time + (converter.switch_capacitance * volts + converter.gate_charge) * volts
    return coil * drops + per_pulse / converter.period + converter.quiescent * volts


STATES = ["running", "forced", "disabled", "locked out"]


@pytest.mark.parametrize(("seed", "state"), cases(8600, 2, STATES, STATES))
def test_power_is_neither_created_nor_lost(seed, state):
    """Another source holds the output anywhere from zero to twice the input. Settled, the losses are the declared ones."""
    rng = random.Random(f"{seed} {state}")
    converter = random_converter(rng.randrange(10**6)).with_controller(forced_pwm=int(state == "forced"))
    supply = converter.input_v if state != "locked out" else 0.9 * converter.uvlo_falling
    held = supply * rng.uniform(0, 2)
    other = {**dc("RAIL", held, 10 ** rng.uniform(-2, 1)), "id": "other"}
    enable = dc("ENABLE", 0) if state == "disabled" else ENABLED
    start = rng.choice([{}, {"initial_v": {"RAIL": held}}])
    end = 2e-3 + 2 * converter.soft_start
    try:
        waves = run(converter, {**start, "duration_s": end, "sources": [dc("BUS", supply), enable, other]}, 20e-6, rng)
    except ValueError as refusal:
        expect_a_reason_to_refuse(refusal, converter, converter.nominal_v, other)
        return
    window = 100 * converter.period
    taken = waves.integral(taken_w(waves), end - window, end) / window
    moved = abs(waves.mean("coil", end - window, end)) * held
    assert taken >= -1e-3 * moved - 1e-6, f"{-taken:.3g} W from nothing, {held / supply:.2f} of the input at the output"
    assert taken <= most_lost_w(converter, waves, end - window, end), f"{held / supply:.2f} of the input at the output"
    if not start:
        expect_no_energy_from_nothing(converter, waves)


def expect_energy_at_every_moment(converter: Converter, waves: Waves, pin_f: float, taken: list[float], moved: list[float]) -> None:
    """For every stretch from the beginning, and for 1, 3, 10 and 100 periods anywhere, the sources have paid what the board has.

    The capacitance behind the switch pin was paid for before, and may give back what it holds. It follows the pin with a
    lag of some periods, so nobody sees from outside how much that is, only how much it can be.
    """
    phase, lag_s = [abs(volts) for volts in waves["phase"]], 8 * converter.period
    most = waves.recent_highest(phase, lag_s)
    least = [-volts for volts in waves.recent_highest([-volts for volts in phase], lag_s)]

    def missing(stretch: tuple[int, int]) -> float:
        first, last = stretch
        measured = max(1e-3 * (moved[last] - moved[first]), 1e-9)
        given_back = max(pin_f * (most[first] ** 2 - least[last] ** 2) / 2, 0) if first else 0
        return (taken[first] - taken[last] - given_back) / measured

    stretches = [(0, last) for last in range(1, len(taken))]
    for periods in (1, 3, 10, 100):
        ends = ((first, waves.index(waves.times[first] + periods * converter.period)) for first in range(0, len(taken), max(1, len(taken) // 2000)))
        stretches += [(first, last) for first, last in ends if last < len(taken)]
    worst = max(stretches, key=missing)
    begin, end = (waves.times[index] for index in worst)
    assert missing(worst) <= 1, (f"{taken[worst[0]] - taken[worst[1]]:.3g} J from nowhere between {begin * 1e6:.2f} and {end * 1e6:.2f} us, "
                                 f"{missing(worst):.0f} times of what the measurement can miss")


CHANGES = ["start", "enable", "load", "supply", "reconnected input", "reconnected output"]


def changing_bench(converter: Converter, change: str, rng: random.Random, end: float) -> tuple[dict, list[dict], float, float]:
    """A board on which something changes twice while the output is charged to anything from zero to above the input.

    Returns the bench, its sources at the input and the output, the load and the input capacitor.
    """
    supply, unit = converter.input_v, converter.input_v / converter.rated_a
    first, second = rng.uniform(0.1, 0.4) * end, rng.uniform(0.5, 0.8) * end
    charged, load_ohm = rng.uniform(0, 1.3) * supply, converter.nominal_v / (converter.rated_a * 10 ** rng.uniform(-3, 0))
    contact = {"closed_ohm": 1e-3 * unit, "open_ohm": 1e9, "transition_s": 1e-6}
    stiffest = -2 if change in ("supply", "reconnected input") else -4  # So that the solver can follow the inrush.
    bus, enable, others = dc("BUS", supply, unit * 10 ** rng.uniform(stiffest, -0.5)), ENABLED, []
    if change == "enable":
        enable = pwl("ENABLE", (0, 0), (first, 0), (first + 1e-6, 5), (second, 5), (second + 1e-6, 0))
    elif change == "load":
        others = [{**dc("RAIL", 0, 0.05 * unit), "contact": contact | {"closed_ohm": rng.uniform(0.3, 1) * converter.nominal_v / converter.rated_a}}]
    elif change == "supply":
        lower = rng.uniform(0.3, 0.9) * supply
        bus = pwl("BUS", (0, supply), (first, supply), (first + 5e-6, lower), (second, lower), (second + 5e-6, supply), ohms=bus["resistance_ohm"])
    elif change == "reconnected input":
        bus["contact"] = contact | {"closed_s": [[0, first], [second, 1]]}
    elif change == "reconnected output":
        others = [{**dc("RAIL", rng.uniform(0, 1.3) * supply, unit * 10 ** rng.uniform(-3, 0)), "contact": contact}]
    for other in others:
        other["contact"] = other["contact"] | {"closed_s": [[first, second]]}
    sources = [bus, *others]
    bench = {"duration_s": end, "initial_v": {"BUS": supply, "RAIL": charged}, "sources": [*sources, enable], "loads": [resistive(load_ohm)],
             "probes": [*PROBES, *map(source_probe, sources)]}
    return bench, sources, load_ohm, converter.output_f * 10 ** rng.uniform(-1.5, 0.5)


@pytest.mark.parametrize("model", [AVERAGED, *([SWITCHING] if SCALE else [])])
@pytest.mark.parametrize(("seed", "change"), cases(8800, 2, CHANGES, ["load", "reconnected output"]))
def test_energy_is_paid_for_at_every_moment(seed, change, model):
    """While something changes, too, and not only over the whole run: at the converter's pins, and from outside.

    With gear an ideal capacitor of the board itself loses energy in an inrush, so only trap can be judged from outside.
    """
    rng = random.Random(f"{seed} {change}")
    converter = random_converter(rng.randrange(10**6)).with_controller(forced_pwm=rng.choice([0, 1]))
    end = 250 * converter.period
    bench, sources, load_ohm, input_f = changing_bench(converter, change, rng, end)
    solver = {"reltol": 1e-5, "method": rng.choice(["trap", "trap", "gear"])}
    print(f"{model}, solver {solver}")
    bench |= {"step_s": converter.period / 50, "solver": solver}
    try:
        waves = simulate(design(converter, bench, model, parts=(("C2", "capacitor", input_f, "BUS", "GND"),)))
    except ValueError as refusal:
        assert model == AVERAGED
        pushing = sources[-1] if change == "reconnected output" else None
        expect_a_reason_to_refuse(refusal, converter, bench["initial_v"]["RAIL"], pushing)
        return
    pin_f = converter.pin_f if model == AVERAGED else 0.0
    from_outside, moved = board_balance(converter, waves, sources, load_ohm, input_f)
    taken, given = waves.energy(waves["input-voltage"], waves["input"]), waves.energy(waves["phase"], waves["coil"])
    at_the_pins = [into - out for into, out in zip(taken, given, strict=True)]
    for balance in (at_the_pins, from_outside) if solver["method"] == "trap" else (at_the_pins,):
        expect_energy_at_every_moment(converter, waves, pin_f, balance, moved)


@pytest.mark.parametrize(("seed", "forced"), cases(8650, 2, [0, 1], [0, 1]))
def test_an_unplugged_board_only_loses_energy(seed, forced):
    """The input falls away under a charged output. From then on the parts have what they had, less what is used."""
    rng = random.Random(f"{seed} {forced}")
    converter = random_converter(rng.randrange(10**6))
    lock_out = rng.uniform(0.2, 0.9) * converter.nominal_v
    converter = converter.with_controller(forced_pwm=forced, uvlo_rising=1.1 * lock_out, uvlo_falling=lock_out)
    unplugged, storage = 0.5e-3, converter.output_f * rng.uniform(0.02, 2)
    lost = {**dc("BUS", converter.input_v, 0.01), "contact": {"closed_s": [[0, unplugged]], "closed_ohm": 1e-3, "open_ohm": 1e9, "transition_s": 1e-6}}
    at_input = converter.input_v / (converter.rated_a * 10 ** rng.uniform(-2, 0))
    at_output = converter.nominal_v / (converter.rated_a * 10 ** rng.uniform(-3, -1))
    loads = [{"id": "hanging", "net": "BUS", "resistance_ohm": at_input}, resistive(at_output)]
    end = unplugged + rng.uniform(1, 5) * storage * at_input
    waves = run(converter, {"duration_s": end, "sources": [lost, ENABLED], "loads": loads}, (end - unplugged) / 200, rng,
                parts=(("C2", "capacitor", storage, "BUS", "GND"),))
    volts, output, coil = waves["input-voltage"], waves["output"], waves["coil"]
    divider = DIVIDER_BOTTOM_OHM * converter.divider_ratio

    def stored(moment: float) -> float:
        parts = ((storage, "input-voltage"), (converter.output_f, "output"), (converter.inductance, "coil"))
        return sum(size * waves.at(name, moment) ** 2 / 2 for size, name in parts)

    def used(index: int) -> float:
        return volts[index] ** 2 / at_input + output[index] ** 2 * (1 / at_output + 1 / divider) + coil[index] ** 2 * converter.coil_ohm

    begin = unplugged + 20e-6
    had = stored(begin)
    for share in (0.1, 0.3, 0.6, 1.0):
        moment = begin + share * (end - begin)
        assert stored(moment) + waves.integral(used, begin, moment) <= 1.005 * had, f"after {moment - unplugged:g} s"


FORCED = ["charged below", "charged above", "charged above through a start", "held", "held through a start"]


def forced_bench(converter: Converter, situation: str, rng: random.Random) -> tuple[dict, float]:
    """An output that does not need the converter's current at first, and the share of its set point that it stands at."""
    rail = converter.nominal_v
    share = rng.uniform(0.96, 1) if situation == "charged below" else rng.uniform(1.005, 1.15)
    supply = max(converter.input_v, 1.25 * share * rail)
    sources, loads = [dc("BUS", supply), ENABLED], [resistive(rail / (rng.uniform(0.001, 0.3) * converter.rated_a))]
    if situation.startswith("held"):
        sources.append({**dc("RAIL", share * rail, rng.choice([0.01, 0.1, 1]) * rail / converter.rated_a), "id": "other"})
    return {"sources": sources, "loads": loads, "initial_v": {"RAIL": share * rail}}, share


def expect_what_forced_pwm_allows(converter: Converter, waves: Waves, beyond: float = 0.06) -> None:
    """No energy from nothing, and no more reverse current than declared at any moment. The averaged form does not stay there."""
    expect_no_energy_from_nothing(converter, waves)
    assert min(waves["coil"]) >= -(1 + beyond) * converter.reverse_limit_a
    if beyond == 0.06:
        inside = [time for time, coil in zip(waves.times, waves["coil"], strict=True) if coil > -0.95 * converter.reverse_limit_a]
        assert max(after - before for before, after in pairwise([waves.times[0], *inside, waves.times[-1]])) <= 150 * converter.period


@pytest.mark.parametrize(("seed", "situation"), cases(8600, 1, FORCED, FORCED))
def test_forced_pwm_with_an_output_that_stands_already(seed, situation):
    """The averaged form: it settles at the set point, or takes back no more than the declared reverse current."""
    rng = random.Random(f"{seed} {situation}")
    converter = random_converter(rng.randrange(10**6)).with_controller(forced_pwm=1)
    bench, share = forced_bench(converter, situation, rng)
    if situation.endswith("through a start"):
        bench["sources"][1] = pwl("ENABLE", (0, 0), (50e-6, 0), (50e-6 + 1e-7, 5))
        rising = run(converter, {**bench, "duration_s": 50e-6 + 0.995 * converter.soft_start}, 20e-6, rng)
        assert min(rising.window("coil", 50e-6 + 20 * converter.period, rising.times[-1])) >= -5e-3 * converter.rated_a, "reverse current before soft start is over"
    try:
        waves = run(converter, {**bench, "duration_s": 50e-6 + 1.3 * converter.soft_start + 1e-3}, 20e-6, rng)
    except ValueError as refusal:
        expect_a_reason_to_refuse(refusal, converter, share * converter.nominal_v, bench["sources"][-1] if situation.startswith("held") else None)
        return
    expect_what_forced_pwm_allows(converter, waves)
    if not situation.startswith("held"):
        settled = converter.regulated(waves["input-voltage"][-1], waves["coil"][-1])
        assert waves["output"][-1] == pytest.approx(settled.output_v, rel=LEVEL)
    if situation in ("charged below", "charged above"):
        assert min(waves["output"]) >= 0.95 * min(1, share) * converter.nominal_v


@pytest.mark.parametrize("seed", seeds(8700, 4))
def test_overload_is_limited_and_ends(seed):
    """Both limits hold the coil's current, and the output comes back when the overload ends."""
    rng, converter = random.Random(seed), random_converter(seed)
    rail, normal = converter.nominal_v, converter.rated_a * rng.uniform(0.3, 1)
    begins, ends, end = 0.5e-3, 3.5e-3, 6.5e-3 + 2 * converter.soft_start
    ohms = rng.uniform(0.3, 0.7) * rail / converter.peak_limit
    pull = 3 * converter.peak_limit
    points = [[0, 0], [begins, 0], [begins + 1e-6, pull], [ends, pull], [ends + 1e-6, 0]]
    loads = [resistive(rail / normal), {"id": "overload", "net": "RAIL", "current": {"kind": "pwl", "value": 0, "points": points, "knee_v": pull * ohms}}]
    waves = run(converter, {"duration_s": end, "sources": [dc("BUS", converter.input_v), ENABLED], "loads": loads}, 20e-6, rng)
    coil, output = waves.at("coil", ends - 1e-4), waves.at("output", ends - 1e-4)
    assert coil == pytest.approx(converter.limited_a(waves["input-voltage"][-1], output), rel=1e-2)
    settled = converter.regulated(waves["input-voltage"][-1], waves["coil"][-1])
    assert waves["output"][-1] == pytest.approx(settled.output_v, rel=LEVEL)
    assert max(waves["output"]) <= 1.25 * rail


@pytest.mark.parametrize(("seed", "pin"), cases(8901, 4, ["BUS", "ENABLE"], ["BUS", "ENABLE"]))
def test_a_stop_goes_unnoticed_or_restarts_the_whole_ramp(seed, pin):
    """Nothing in between: a stop that the comparator's filter lets through is over, and every other one begins at zero."""
    rng = random.Random(f"{seed} {pin}")
    converter = random_converter(rng.randrange(10**6))
    rail, high, falling = (converter.nominal_v, converter.input_v, converter.uvlo_falling) if pin == "BUS" else (converter.nominal_v, 5, converter.enable_falling)
    low = rng.uniform(0, 0.8) * falling
    noticed = trip_time(high, low, falling)
    stop = noticed * rng.choice([rng.uniform(0.3, 0.95), rng.uniform(1.03, 1.3), rng.uniform(1.03, 1.3), rng.uniform(1.3, 50)])
    begins = 0.3e-3
    back = begins + stop
    edge = 1e-9
    moving = pwl(pin, (0, high), (begins, high), (begins + edge, low), (back, low), (back + edge, high))
    steady = ENABLED if pin == "BUS" else dc("BUS", converter.input_v)
    waves = run(converter, {"duration_s": back + 1.5 * converter.soft_start, "sources": [moving, steady],
                            "loads": [resistive(rail / (rng.uniform(0.5, 0.9) * converter.rated_a))]}, 50e-6, rng)
    if stop < noticed:
        assert min(waves.window("output", back, waves.times[-1])) >= 0.9 * rail, f"a stop of {stop:g} s, noticed after {noticed:g} s"
        return
    reached = waves.crossing("output", 0.95 * rail, back + 0.2 * converter.soft_start) - back
    lag = 1 / (2 * math.pi * converter.crossover)
    assert (0.95 - TIME) * converter.soft_start - 1e-6 <= reached <= (0.95 + TIME) * converter.soft_start + lag, f"a stop of {stop:g} s"


def pulse_by_pulse(converter: Converter, bench: dict, periods: int, seen: int, rng: random.Random) -> tuple[Waves, float, float]:
    """A run of the switching form as the guide wants it, recorded over its last periods."""
    start, end = (periods - seen) * converter.period, periods * converter.period
    solver = {"record_from_s": start} | rng.choice([{}, {"reltol": 1e-4}, {"reltol": 1e-6}])
    print(f"switching, solver {solver}")
    bench = {**bench, "duration_s": end, "step_s": converter.period / 50, "solver": solver}
    return simulate(design(converter, bench, SWITCHING)), start, end


@pytest.mark.parametrize(("seed", "mode"), cases(9000, 1, ["rated", "skipping", "dropout", "overload", "forced"], ["skipping"]))
def test_both_forms_agree(seed, mode):
    """The settled output, the coil's average current and the input current, from a start beside the settled point."""
    rng = random.Random(f"{seed} {mode}")
    converter, bench = bench_of(random_converter(rng.randrange(10**6)), mode, rng)
    averaged = run(converter, {**bench, "duration_s": 2e-3}, 100e-6, rng)
    output, coil, supply = (averaged[name][-1] for name in ("output", "coil", "input"))
    beside = output if mode in ("dropout", "skipping") else output * rng.uniform(0.96, 1.04)
    waves, start, end = pulse_by_pulse(converter.with_controller(initial_load=coil), {**bench, "initial_v": {"RAIL": beside}}, 500, 200, rng)
    if mode == "overload":
        # The averaged form knows no shortest pulse. Where the limits would need a shorter one, its current is too low.
        supply_v, held_v = bench["sources"][0]["value"], waves.mean("output", start, end)
        limited = converter.limited_a(supply_v, held_v, converter.minimum_on)
        assert waves.mean("coil", start, end) == pytest.approx(limited, rel=2e-2)
        if limited != converter.limited_a(supply_v, held_v):
            return
    level = 5e-3 if mode in ("skipping", "dropout", "overload") else 1e-3
    assert waves.mean("output", start, end) == pytest.approx(output, rel=level)
    assert waves.mean("coil", start, end) == pytest.approx(coil, rel=2e-2, abs=1e-2 * converter.rated_a)
    assert waves.mean("input", start, end) == pytest.approx(supply, rel=2e-2, abs=1e-2 * converter.rated_a)


@pytest.mark.parametrize(("seed", "situation"), cases(9200, 1, FORCED, ["charged above"]))
def test_forced_pwm_pulse_by_pulse(seed, situation):
    """The switching form: a pulse in every period once soft start is over, and the same settled output as the averaged form."""
    rng = random.Random(f"{seed} {situation}")
    converter = random_converter(rng.randrange(10**6)).with_controller(forced_pwm=1)
    ramp, periods = 70 * converter.period, 240
    converter = converter.with_controller(soft_start=ramp)
    bench, _ = forced_bench(converter, situation, rng)
    enabled = 5 * converter.period
    if situation.endswith("through a start"):
        bench["sources"][1] = pwl("ENABLE", (0, 0), (enabled, 0), (enabled + 1e-9, 5))
    waves, _, end = pulse_by_pulse(converter, bench, periods, periods, rng)
    expect_what_forced_pwm_allows(converter, waves, beyond=0.02)
    late = end - 50 * converter.period
    if situation.endswith("through a start"):
        assert waves.mean("coil", enabled, enabled + 0.98 * ramp) >= -2e-3 * converter.rated_a, "reverse current during soft start"
    seen = [pulse for pulse in pulses(waves, bench["sources"][0]["value"] / 2) if pulse.start >= late]
    assert 48 <= len(seen) <= 52, "forced PWM has a pulse in every period"
    if not situation.startswith("held"):
        averaged = run(converter, {**bench, "duration_s": 3e-3}, 20e-6, rng)
        assert waves.mean("output", late, end) == pytest.approx(averaged["output"][-1], rel=1e-3)


@pytest.mark.parametrize(("seed", "forced"), cases(9400, 1, [0, 1], [1]))
def test_both_forms_start_alike(seed, forced):
    """The same ramp in both forms, from an empty or a half full output."""
    rng = random.Random(f"{seed} {forced}")
    converter = random_converter(rng.randrange(10**6))
    ramp = 200 * converter.period
    slower = converter.output_f * converter.nominal_v / ramp / (0.3 * converter.rated_a)
    converter = replace(converter, output_f=converter.output_f / max(1, slower)).with_controller(soft_start=ramp, forced_pwm=forced)
    rail, charged = converter.nominal_v, rng.choice([0, rng.uniform(0.1, 0.5)])
    bench = {"sources": [dc("BUS", converter.input_v), ENABLED], "initial_v": {"RAIL": charged * rail},
             "loads": [resistive(rail / (rng.uniform(0.1, 0.5) * converter.rated_a))]}
    waves, _, end = pulse_by_pulse(converter, bench, 250, 250, rng)
    averaged = run(converter, {**bench, "duration_s": end}, ramp / 100, rng)
    for level in (charged + 0.2, charged + 0.4, 0.95):
        due = (level - charged) * ramp
        assert waves.crossing("output", level * rail) == pytest.approx(due, abs=0.03 * ramp)
        # While the output is low the switching form sends its shortest pulses in bursts, some periods apart.
        assert waves.crossing("output", level * rail) == pytest.approx(averaged.crossing("output", level * rail), abs=0.01 * ramp + 3 * converter.period)


@pytest.mark.parametrize("seed", seeds(9450, 1))
def test_short_circuit_pulse_by_pulse(seed):
    """The switching form runs for hiccup_on, long enough for the limit to hold, and then pauses for hiccup_off."""
    rng, converter = random.Random(seed), random_converter(seed)
    period = converter.period
    converter = converter.with_controller(short_circuit_voltage=0.4 * converter.reference, soft_start=60 * period, hiccup_delay=40 * period,
                                          hiccup_on=rng.uniform(100, 130) * period, hiccup_off=rng.uniform(60, 90) * period)
    bench = {"sources": [dc("BUS", converter.input_v), ENABLED], "loads": [resistive(0.05 * converter.nominal_v / converter.peak_limit)],
             "initial_v": {"RAIL": 0}}
    waves, _, _ = pulse_by_pulse(converter, bench, 430, 430, rng)
    seen = [pulse.start for pulse in pulses(waves, converter.input_v / 2)]
    pauses = [(before, after) for before, after in pairwise(seen) if after - before > 40 * period]
    starts = [seen[0], *(after for _, after in pauses)]
    assert len(starts) >= 3
    # Under the limit a pulse waits for the current to fall, so the last one may come that much before the stop.
    waits = max(after - before for before, after in pairwise(seen) if after - before <= 40 * period)
    for start, (last, again) in zip(starts, pauses, strict=False):
        assert again - start == pytest.approx(converter.hiccup_on + converter.hiccup_off, rel=TIME, abs=1.5 * period)
        assert (1 - TIME) * converter.hiccup_on - waits - period <= last - start <= (1 + TIME) * converter.hiccup_on + period


@pytest.mark.parametrize(("seed", "mode"), cases(9500, 1, ["rated", "no load", "dropout", "overload", "forced", "start"], ["dropout"]))
def test_pulses_keep_their_declared_times(seed, mode):
    """At the switch pin no high or low time is shorter than its minimum, and no high time longer than its maximum."""
    rng = random.Random(f"{seed} {mode}")
    converter, bench = bench_of(random_converter(rng.randrange(10**6)), "rated" if mode == "start" else mode, rng)
    supply = bench["sources"][0]["value"]
    output = 0 if mode == "start" else min(converter.nominal_v, supply) * (0.5 if mode == "overload" else 0.98)
    waves, _, _ = pulse_by_pulse(converter, {**bench, "initial_v": {"RAIL": output}}, 400, 300, rng)
    # The times count at half of the input. At light load the pin rests at the output between two pulses, and that may be higher.
    highest = max(waves["output"])
    seen = pulses(waves, supply / 2 if mode in ("dropout", "forced") or highest < 0.45 * supply else (highest + supply) / 2)

    def slack(declared: float) -> float:
        return max(0.015 * declared, 0.0015 * converter.period)

    assert seen or mode == "no load"
    assert min((pulse.high_s for pulse in seen), default=math.inf) >= converter.minimum_on - slack(converter.minimum_on)
    assert min((pulse.low_s for pulse in seen), default=math.inf) >= converter.minimum_off - slack(converter.minimum_off)
    assert max((pulse.high_s for pulse in seen), default=0) <= converter.maximum_on + slack(converter.maximum_on)
    if mode == "forced":
        assert all(pulse.high_s + pulse.low_s == pytest.approx(converter.period, rel=0.01) for pulse in seen)
