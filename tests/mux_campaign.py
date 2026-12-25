"""Random circuits around the two-input supply switch, and what physics and docs/power-mux.md say about them.

Written by someone who knows the guide, the contract and the parameters, but not the model.
"""

import math
import random
from bisect import bisect_right
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace

from tracecad.sim import service
from tracecad.sim.backends import ngspice

Points = tuple[tuple[float, float], ...]
CLOSED_OHM, OPEN_OHM = 0.01, 1e7  # Of a contact in a supply line.
DEFAULTS = {  # The table of the guide, for the generic part.
    "on_resistance": 0.04, "priority_reference": 1.0, "priority_hysteresis": 0.004, "uvlo": 1.6, "uvlo_hysteresis": 0.05,
    "mode_low": 0.35, "mode_high": 1.0, "input1_margin": 0.1, "input2_margin": 0.2, "switchover_delay": 6.2e-6,
    "reverse_blocking": 0.042, "reverse_release": 0.017, "reverse_response": 2e-6, "startup_delay": 1.2e-3,
    "startup_rise": 1.3e-3, "restart_voltage": 1.0}
PUBLISHED_S = {1.8: 17.7e-6, 3.3: 6.2e-6, 5.0: 8e-6}  # The switchover delay of the TPS2116 at three input voltages.
PADS = {"power_mux": {"gnd": "1", "out": "2", "in1": "3", "pr1": "4", "mode": "5", "in2": "6"},
        "tps2116": {"gnd": "1", "out1": "2", "in1": "3", "pr1": "4", "mode": "5", "in2": "6", "out2": "7"}}
NETS = {"1": "GND", "2": "OUT", "3": "IN1", "4": "PR1", "5": "MODE", "6": "IN2", "7": "OUT"}


@dataclass(frozen=True)
class Circuit:
    """Two supplies behind resistors, the part, an output capacitor and a load. Nothing else can store or give energy.

    A supply or control level is a number or a list of points in time. The load is a resistor or a current, which may change too.
    A source with a resistance of 0 is ideal.
    """

    supply: tuple[float | Points, float | Points]
    ohm: tuple[float, float]
    farad: float
    load_ohm: float | None = None
    load_a: float | Points | None = None
    mode: float | Points = 0.0
    pr1: float | Points = 0.0
    kind: str = "power_mux"
    declared: dict[str, float] = field(default_factory=dict)
    duration_s: float = 1e-3
    step_s: float = 1e-5
    solver: dict = field(default_factory=dict)
    initial_v: dict[str, float] | None = None
    held: tuple[float | Points, float] | None = None  # Something else that drives the output, with its resistance.
    contacts: tuple[Points | None, Points | None] = (None, None)  # From when until when a contact in the supply line is closed.
    input_farad: tuple[float, float] = (0.0, 0.0)
    esr_ohm: float = 0.0  # Of the output capacitor.

    @property
    def parameters(self) -> dict[str, float]:
        return DEFAULTS | self.declared

    @property
    def input_levels(self) -> tuple[float, float]:
        """What both supplies stand at when the run begins."""
        return tuple(at(given, 0.0) for given in self.supply)

    def taken(self, out: float, time: float) -> float:
        """What the load draws from a rail."""
        return out / self.load_ohm if self.load_ohm else at(self.load_a, time)

    def design(self) -> dict:
        def shape(given: float | Points) -> dict:
            return {"kind": "dc", "value": given} if isinstance(given, int | float) else {
                "kind": "pwl", "value": given[0][1], "points": [list(point) for point in given]}

        def source(net: str, given: float | Points, ohm: float, closed: Points | None = None) -> dict:
            contact = {"closed_s": [list(span) for span in closed], "closed_ohm": CLOSED_OHM, "open_ohm": OPEN_OHM, "transition_s": 1e-7} if closed else None
            return {"id": net.lower(), "net": net, **shape(given), **({"resistance_ohm": ohm} if ohm else {}), **({"contact": contact} if contact else {})}

        load = {"id": "load", "net": "OUT", **({"resistance_ohm": self.load_ohm} if self.load_ohm else {
            "current": {**shape(self.load_a), "knee_v": 0.05}})}
        pads = PADS[self.kind]
        bench = {
            "id": "bench", "analysis": "tran", "duration_s": self.duration_s, "step_s": self.step_s, "loads": [load],
            "sources": [source("IN1", self.supply[0], self.ohm[0], self.contacts[0]), source("IN2", self.supply[1], self.ohm[1], self.contacts[1]),
                        source("PR1", self.pr1, 1.0), source("MODE", self.mode, 1.0),
                        *([{**source("OUT", *self.held), "id": "held"}] if self.held else [])],
            "probes": [*({"id": net.lower(), "kind": "voltage", "net": net} for net in ("OUT", "IN1", "IN2", "PR1", "MODE")),
                       {"id": "primary", "kind": "device_current", "ref": "U1", "observable": "primary"},
                       {"id": "secondary", "kind": "device_current", "ref": "U1", "observable": "secondary"}],
            "corners": [{"id": "only", **({"parameters": {"U1": self.declared}} if self.declared else {}),
                         **({"variations": {"C1": {"esr_ohm": self.esr_ohm}}} if self.esr_ohm else {})}],
            "solver": self.solver, **({"initial_v": self.initial_v} if self.initial_v else {})}
        storage = {"C1": ("OUT", self.farad), "C2": ("IN1", self.input_farad[0]), "C3": ("IN2", self.input_farad[1])}
        storage = {ref: (net, farad) for ref, (net, farad) in storage.items() if farad}
        return {"name": "mux-campaign", "components": [
                    {"ref": "U1", "value": self.kind, "pins": {pad: NETS[pad] for pad in pads.values()},
                     **({"mpn": "TPS2116DRLR", "footprint": "Package_TO_SOT_SMD:SOT-583-8"} if self.kind == "tps2116" else {})},
                    *({"ref": ref, "value": f"{farad:.12g}", "pins": {"1": net, "2": "GND"}} for ref, (net, farad) in storage.items())],
                "simulation_spec": {"version": 1, "ground": "GND", "requirements": {"r": "campaign"}, "testbenches": [bench], "bindings": {
                    "U1": {"model": self.kind, "pin_map": pads}, **{ref: {"model": "capacitor", "pin_map": {"p": "1", "n": "2"}} for ref in storage}}}}


@dataclass(frozen=True)
class Wave:
    """What the solver returned: the time of every sample and all probes."""

    time: Sequence[float]
    out: Sequence[float]
    inputs: tuple[Sequence[float], Sequence[float]]
    currents: tuple[Sequence[float], Sequence[float]]
    pr1: Sequence[float]
    mode: Sequence[float]


def solve(circuit: Circuit) -> Wave:
    """Run a circuit; a ValueError tells why it was refused."""
    wave = service.solve(circuit.design(), {}, ngspice.MAX_TIMEOUT_SECONDS).wave
    trace = {item["name"]: item["values"] for item in wave["traces"]}
    return Wave(wave["x"], trace["out"], (trace["in1"], trace["in2"]), (trace["primary"], trace["secondary"]), trace["pr1"], trace["mode"])


def at(points: float | Sequence[Sequence[float]], time: float) -> float:
    """Read a level, or points in time with straight lines between them."""
    if isinstance(points, int | float):
        return points
    index = bisect_right(points, time, key=lambda point: point[0])
    if index == 0 or index == len(points):
        return points[min(index, len(points) - 1)][1]
    (start, first), (end, second) = points[index - 1], points[index]
    return first + (second - first) * (time - start) / (end - start)


def times(p: dict[str, float]) -> list[float]:
    """All that the part declares to take time."""
    return [p[name] for name in ("switchover_delay", "reverse_response", "startup_delay", "startup_rise")]


def moving(p: dict[str, float]) -> float:
    """How long a path may take to open or close: the guide gives a decision 0.5 % and its gate 2 % of the shortest time."""
    return 0.03 * min(times(p))


def overlooked(p: dict[str, float]) -> float:
    """The guide lets the part miss what is over sooner than this."""
    return min(0.01 * min(times(p)), 1e-7)


# Physics: true for every circuit of this kind, whatever the part does

OPEN_A = 1e-6  # An open path carries no more.
LIFT_V, LIFT_A = 1e-4, 1e-3
LOST_SHARE = 0.02


def physics(circuit: Circuit, wave: Wave) -> Iterator[str]:
    """Current follows voltage, and nothing is won. No error of the solver excuses anything here."""
    for source in (0, 1):
        wrong = [(abs(current), time) for time, current, given, out in zip(wave.time, wave.currents[source], wave.inputs[source], wave.out, strict=True)
                 if abs(current) > 1e-3 and current * (given - out) < 0 and abs(given - out) > 1e-6 * max(1.0, abs(out))]
        if wrong:
            yield f"IN{source + 1} carries {max(wrong)[0]:.3g} A against its voltage at {max(wrong)[1] * 1e6:.6g} us"
    yield from balance(circuit, wave)


@dataclass(frozen=True)
class Lift:
    """How far a rail rises above its supplies, how much flows back into the highest one, when that begins and when it is at its worst."""

    volt: float
    ampere: float
    first: float
    worst: float

    def __str__(self) -> str:
        return f"{self.volt * 1e3:.3g} mV above every supply and {self.ampere:.3g} A back into the highest one by {self.worst * 1e6:.6g} us"


def lift(circuit: Circuit, wave: Wave) -> Lift | None:
    """Without a coil and without a drive at the output, no rail rises above its supplies."""
    ceiling, volt, ampere, first = (circuit.initial_v or {}).get("OUT", 0.0), (0.0, 0.0), (0.0, 0.0), None
    for index, time in enumerate(wave.time):
        ceiling = max(ceiling, *(highest(given, time) for given in circuit.supply))
        volt = max(volt, (wave.out[index] - ceiling, time))
        for source in (0, 1):
            # A supply that stands as high as any voltage so far has nothing above it that could feed it. One that still
            # charges a capacitor at the input does not stand there yet.
            if at(circuit.supply[source], time) >= ceiling and not circuit.input_farad[source]:
                ampere = max(ampere, (-wave.currents[source][index], time))
        if first is None and (volt[0] > LIFT_V or ampere[0] > LIFT_A):
            first = time
    return None if first is None else Lift(volt[0], ampere[0], first, max(volt[1], ampere[1]))


def confirmed_lift(circuit: Circuit, wave: Wave) -> Iterator[str]:
    """A rise that is faster than the solver's step overshoots, in a bare resistor and capacitor too. A real lift stays with finer steps.

    With the trapezoidal rule the error then alternates from step to step until the run ends.
    """
    if not (found := lift(circuit, wave)):
        return
    time_constant = (min(ohm + circuit.parameters["on_resistance"] for ohm in circuit.ohm) + circuit.esr_ohm) * circuit.farad
    moment = found.worst if found.worst / 60_000 <= time_constant / 4 else found.first  # The fewer steps before it, the finer they can be.
    finest = max(time_constant / 4, moment / 60_000)
    if finest > time_constant / 2:
        return  # No run has enough steps to tell.
    settings = circuit.solver | {"reltol": min(1e-5, circuit.solver.get("reltol", 1e-3)), "max_step_s": finest}
    finer = replace(circuit, duration_s=min(circuit.duration_s, moment + 100 * finest), step_s=finest, solver=settings)
    again = lift(finer, solve(finer))
    if again and (again.volt > max(found.volt / 3, LIFT_V) or again.ampere > max(found.ampere / 3, LIFT_A)):
        yield f"{found}; with steps of {finest * 1e9:.3g} ns still {again}"


def highest(given: float | Points, time: float) -> float:
    """The highest level of a source up to a time."""
    return given if isinstance(given, int | float) else max([level for start, level in given if start <= time] + [at(given, time)])


def integral(time: Sequence[float], values: Sequence[float]) -> float:
    return sum((later - earlier) * (first + second) / 2 for earlier, later, first, second in zip(time, time[1:], values, values[1:], strict=False))


def doubt(time: Sequence[float], values: Sequence[float]) -> float:
    """How far an integral can be off, because nobody knows what a value did between two samples."""
    return sum((later - earlier) * abs(second - first) / 2 for earlier, later, first, second in zip(time, time[1:], values, values[1:], strict=False))


def balance(circuit: Circuit, wave: Wave) -> Iterator[str]:
    """What the inputs deliver is what the load takes and the capacitor keeps; the energy besides that is heat."""
    fed = [first + second for first, second in zip(*wave.currents, strict=True)]
    taken = [circuit.taken(out, time) for time, out in zip(wave.time, wave.out, strict=True)]
    first, last = (wave.out[index] - circuit.esr_ohm * (fed[index] - taken[index]) for index in (0, -1))  # Inside the capacitor.
    kept = circuit.farad * (last - first)
    moved = integral(wave.time, list(map(abs, fed))) + integral(wave.time, taken) + circuit.farad * (max(wave.out) - min(wave.out))
    missing = integral(wave.time, fed) - integral(wave.time, taken) - kept
    unknown = doubt(wave.time, fed) + doubt(wave.time, taken)
    if min(wave.out) > 0.1 and abs(missing) > LOST_SHARE * moved + unknown + 1e-12:  # Below that a constant current load fades.
        yield f"{missing:.3g} C of {moved:.3g} C are {'lost' if missing > 0 else 'won'}"
    powers = [sum(volt * ampere for volt, ampere in zip(volts, amperes, strict=True)) for volts, amperes in
              zip(zip(*wave.inputs, strict=True), zip(*wave.currents, strict=True), strict=True)]
    loads = [out * current for out, current in zip(wave.out, taken, strict=True)]
    given, used, stored = integral(wave.time, powers), integral(wave.time, loads), circuit.farad * (last ** 2 - first ** 2) / 2
    unknown = doubt(wave.time, powers) + doubt(wave.time, loads)
    if min(wave.out) > 0.1 and used + stored - given > LOST_SHARE * (abs(given) + used + abs(stored)) + unknown + 1e-12:
        yield f"{used + stored - given:.3g} J come from nothing, {given:.3g} J went in"


# At rest: the states that the guide lets a circuit stay in

GUARD = 0.004  # Relative distance to a threshold within which the guide does not say which side counts.


@dataclass(frozen=True)
class Rest:
    """A state that lasts: the input that feeds (0 for none) and the voltage of the rail."""

    feeds: int
    out: float


def fed_by(circuit: Circuit, source: int) -> tuple[float, float]:
    """The voltages of an input and of the rail while this input carries the load, from Ohm's law."""
    volt, series, on = circuit.input_levels[source], circuit.ohm[source], circuit.parameters["on_resistance"]
    if closed := circuit.contacts[source]:
        series += CLOSED_OHM if closed[0][0] == 0 else OPEN_OHM
    current = volt / (series + on + circuit.load_ohm) if circuit.load_ohm else circuit.taken(0.0, 0.0)
    return volt - series * current, volt - (series + on) * current


def rests(circuit: Circuit) -> tuple[list[Rest], list[Rest]]:
    """The states that surely last, and those that may, because a voltage stands close to a threshold."""
    p, sure, possible = circuit.parameters, [], []
    # Between two thresholds a level starts as above the upper one.
    mode = counts_high(True, at(circuit.mode, 0.0), p["mode_low"], p["mode_high"])
    pr1 = counts_high(True, at(circuit.pr1, 0.0), p["priority_reference"] - p["priority_hysteresis"], p["priority_reference"])
    readings = [(is_priority, is_high) for is_priority in both_if_open(mode) for is_high in both_if_open(pr1)]
    for is_priority, is_high in readings:
        for rest, distance in rests_with(circuit, is_priority, is_high):
            if distance > GUARD and len(readings) == 1:
                sure.append(rest)
            elif distance > -GUARD:
                possible.append(rest)
    return sure, possible


def both_if_open(state: bool | None) -> tuple[bool, ...]:
    return (True, False) if state is None else (state,)


def rests_with(circuit: Circuit, is_priority: bool, is_high: bool) -> Iterator[tuple[Rest, float]]:
    """All states for one reading of MODE and PR1, with the relative distance to the nearest threshold that would end them."""
    if not is_priority and is_high:
        yield Rest(0, 0.0), 1.0
        return
    p = circuit.parameters
    lockout = p["uvlo"] - p["uvlo_hysteresis"]  # Inside the band above it a voltage counts, at the start as well as under load.
    open_v = circuit.input_levels
    counts = [volt / lockout - 1 for volt in open_v]
    selected = [0 if is_high else 1] if is_priority else [0, 1]
    for source in selected:
        given, out = fed_by(circuit, source)
        distance = min(counts[source], given / lockout - 1)
        if not is_priority:  # The other input does not lead by the margin, or does not count.
            margin = p["input2_margin"] if source == 0 else p["input1_margin"]
            distance = min(distance, max((given + margin - open_v[1 - source]) / lockout, -counts[1 - source]))
        yield Rest(source + 1, out), distance
    yield Rest(0, 0.0), min(-counts[source] for source in selected)


def rest_trouble(circuit: Circuit) -> Iterator[str]:
    """What is wrong with a run in which nothing outside ever changes and nobody declares how it starts."""
    sure, possible = rests(circuit)
    try:
        wave = solve(circuit)
    except ValueError as refused:
        if sure:
            yield f"refused although {describe(sure)}: {str(refused)[:120]}"
        elif not is_named(refused):
            yield f"refused without a name: {str(refused)[:120]}"
        return
    yield from physics(circuit, wave)
    if found := lift(circuit, wave):
        yield str(found)
    if max(wave.out) - min(wave.out) > 1e-4:
        yield f"the rail does not stay: {min(wave.out):.4f} to {max(wave.out):.4f} V, {wave.out[0]:.4f} V at the start"
    scale = max(circuit.taken(max(wave.out), 0.0), 1e-6)
    for source in (0, 1):
        amperes = wave.currents[source]
        if max(amperes) - min(amperes) > 1e-3 * scale + 2e-6:
            yield f"the path of IN{source + 1} changes: {min(amperes):.4g} to {max(amperes):.4g} A, {amperes[0]:.4g} A at the start"
    chosen = first_choice(sure, possible)
    if chosen and not any(math.isclose(wave.out[-1], rest.out, rel_tol=1e-4, abs_tol=1e-4) and is_fed(wave, rest) for rest in chosen):
        yield f"the rail ends at {wave.out[-1]:.4f} V with {wave.currents[0][-1]:.4g} and {wave.currents[1][-1]:.4g} A, but {describe(chosen)}"


def is_named(refused: ValueError) -> bool:
    return str(refused).startswith(("THRESHOLD", "OPERATING_POINT"))


def first_choice(sure: list[Rest], possible: list[Rest]) -> list[Rest]:
    """What may be chosen for the start: IN1 if it can keep the load, and IN2 only otherwise."""
    states = sorted((*sure, *possible), key=lambda rest: rest.feeds or 3)
    first_sure = next((index for index, rest in enumerate(states) if rest in sure), len(states))
    return states[:first_sure + 1]


def is_fed(wave: Wave, rest: Rest) -> bool:
    """Whether the input of this state feeds the rail at the end, and the other one does not."""
    amperes = [abs(current[-1]) for current in wave.currents]
    if not rest.feeds:
        return max(amperes) < 2e-6
    return amperes[2 - rest.feeds] <= 0.01 * amperes[rest.feeds - 1] + 2e-6


def describe(states: Sequence[Rest]) -> str:
    return " or ".join(f"IN{rest.feeds} can keep it at {rest.out:.4f} V" if rest.feeds else "it can stay off" for rest in states)


def random_rest(draw: random.Random) -> Circuit:
    """Supplies around the lockout and around the margins of the two inputs, some with other declared values."""
    declared = random_part(draw) if draw.random() < 0.4 else {}
    p = DEFAULTS | declared
    low = p["uvlo"]
    first = draw.choice([draw.uniform(0.97, 1.2) * low, draw.uniform(1.2, 3.2) * low])
    gap = draw.choice([draw.uniform(-0.03, 0.03), draw.uniform(-1.3, 1.3) * p["input1_margin"], draw.uniform(-1.3, 1.3) * p["input2_margin"]])
    second = draw.choice([first + gap, draw.uniform(0.97, 1.2) * low, 0.0])
    supply = (first, max(second, 0.0)) if draw.random() < 0.5 else (max(second, 0.0), first)
    load = {"load_ohm": 10 ** draw.uniform(0.3, 3)} if draw.random() < 0.7 else {"load_a": 10 ** draw.uniform(-3, 0.3)}
    duration = 3 * max(times(p))
    is_priority = draw.random() < 0.35
    kind = "power_mux" if declared or draw.random() < 0.7 else "tps2116"
    circuit = Circuit(supply, (10 ** draw.uniform(-3, 0.5), 10 ** draw.uniform(-3, 0.5)), 10 ** draw.uniform(-7, -3.3), **load, kind=kind,
                      mode=3.3 if is_priority else 0.0, pr1=draw.choice([0.0, 2.0]) if is_priority or draw.random() < 0.1 else 0.0,
                      declared=declared, duration_s=duration, step_s=duration / 10 ** draw.uniform(1, 2.7), solver=random_solver(draw))
    if circuit.load_a and min(fed_by(circuit, source)[1] for source in (0, 1) if circuit.supply[source]) < 0.3:
        circuit = replace(circuit, load_a=None, load_ohm=30.0)  # A constant current would pull the rail below its own knee.
    return replace(circuit, **random_storage(draw))


EDGES = ("input1_margin", "input1_margin, IN2 feeds", "input2_margin", "priority_reference", "priority_hysteresis", "mode_low", "mode_high",
         "uvlo", "uvlo_hysteresis", "reverse_release", "reverse_blocking")


def start_at(edge: str, offset: float, draw: random.Random) -> Circuit:
    """One voltage stands exactly at a threshold, or a share of it to either side. If the source sags under the load, the hit is under load."""
    declared = random_part(draw) if draw.random() < 0.5 else {}
    p = DEFAULTS | declared
    ampere, ohm = draw.choice([0.01, 0.1, 0.5]), draw.choice([0.0, 0.05, 0.1])
    sag, volt, near = ampere * ohm, 1.5 * p["uvlo"], 1 + offset
    span, reference, fed = 3 * max(times(p)), p["priority_reference"], volt + sag
    circuit = Circuit((fed, 0.9 * volt), (ohm, 0.0), 1e-6, load_a=ampere, declared=declared, solver=random_solver(draw), duration_s=span, step_s=span / 30)
    parts = {
        "input1_margin": {"supply": (fed, volt - p["input1_margin"] * near)},
        "input1_margin, IN2 feeds": {"supply": (volt + p["input1_margin"] * near, fed), "ohm": (volt / ampere, ohm)},  # IN1 is too weak to feed.
        "input2_margin": {"supply": (fed, volt + p["input2_margin"] * near)},
        "priority_reference": {"mode": 3.3, "pr1": reference * near},
        "priority_hysteresis": {"mode": 3.3, "pr1": (reference - p["priority_hysteresis"]) * near},
        "mode_low": {"mode": p["mode_low"] * near, "pr1": 2 * reference},
        "mode_high": {"mode": p["mode_high"] * near, "pr1": 2 * reference},
        "uvlo": {"supply": (p["uvlo"] * near + sag, 0.0)},
        "uvlo_hysteresis": {"supply": ((p["uvlo"] - p["uvlo_hysteresis"]) * near + sag, 0.0)},
        "reverse_release": {"held": (fed + p["reverse_release"] * near, 0.0)},
        "reverse_blocking": {"held": (fed + p["reverse_blocking"] * near, 0.0)}}
    return replace(circuit, **parts[edge])


def round_start(draw: random.Random) -> Circuit:
    """What people type: tenths of a volt, margins in steps of 25 mV. Such numbers meet thresholds by themselves."""
    declared = {"input1_margin": 0.025 * draw.randint(1, 10), "input2_margin": 0.025 * draw.randint(1, 10), "uvlo": draw.choice([1.6, 1.8, 2.0, 2.5]),
                "uvlo_hysteresis": draw.choice([0.05, 0.1, 0.2]), "priority_reference": draw.choice([1.0, 1.2]), "priority_hysteresis": draw.choice([0.01, 0.05, 0.1])}
    first = draw.randint(15, 36) / 10
    second = round(first + draw.choice([declared["input2_margin"], -declared["input1_margin"], 0.1 * draw.randint(-4, 4), 0.025 * draw.randint(-10, 10), -first]), 3)
    load = {"load_a": draw.choice([0.01, 0.1, 0.25, 0.5, 1.0])} if draw.random() < 0.6 else {"load_ohm": draw.choice([10.0, 33.0, 100.0, 1000.0])}
    return Circuit((first, second), (draw.choice([0.0, 0.05, 0.1, 0.2, 0.5]), draw.choice([0.0, 0.05, 0.1, 0.2, 0.5])), draw.choice([1e-7, 1e-6, 1e-5]), **load, declared=declared,
                   mode=draw.choice([0.0, 0.0, 0.0, 0.35, 1.0, 3.3]), pr1=draw.choice([0.0, 0.0, 0.0, 0.9, 0.95, 0.99, 1.0, 1.1, 1.15, 1.19, 1.2]),
                   duration_s=3.9e-3, step_s=draw.choice([1e-5, 1e-4]), solver=random_solver(draw))


def nothing_moves(circuit: Circuit) -> Iterator[str]:
    """Nothing changes outside, so nothing may change inside. A reverse current that a held output drives begins only after time zero."""
    if circuit.held is None:
        yield from rest_trouble(circuit)
        return
    try:
        wave = solve(circuit)
    except ValueError as refused:
        if not is_named(refused):
            yield f"refused without a name: {str(refused)[:120]}"
        return
    for source in (0, 1):
        amperes = wave.currents[source][1:]
        if max(amperes) - min(amperes) > 1e-6 + 1e-3 * max(map(abs, amperes)):
            yield f"the path of IN{source + 1} changes: {min(amperes):.4g} to {max(amperes):.4g} A"


def random_storage(draw: random.Random) -> dict:
    """Capacitors at the inputs and a series resistance in the one at the output, in every other circuit."""
    if draw.random() < 0.5:
        return {}
    return {"input_farad": tuple(draw.choice([0.0, 10 ** draw.uniform(-7, -4)]) for _ in range(2)), "esr_ohm": draw.choice([0.0, 10 ** draw.uniform(-3, -0.7)])}


def random_part(draw: random.Random) -> dict[str, float]:
    """Declared values far from the defaults, extreme ratios included, but in the order that the guide needs."""
    blocking, lockout, rise = min(5.0, 10 ** draw.uniform(-2.5, 0.7)), draw.uniform(1.0, 4.0), 10 ** draw.uniform(-5, -3)
    return {"on_resistance": 10 ** draw.uniform(-3, 0), "uvlo": lockout, "uvlo_hysteresis": lockout * 10 ** draw.uniform(-3, -1),
            "input1_margin": 10 ** draw.uniform(-2, 0), "input2_margin": 10 ** draw.uniform(-2, 0),
            "reverse_blocking": blocking, "reverse_release": max(1e-4, blocking * 10 ** draw.uniform(-3.5, -0.1)),
            "switchover_delay": 10 ** draw.uniform(-6, -4), "reverse_response": 10 ** draw.uniform(-6.3, -4.5),
            "startup_delay": rise * 10 ** draw.uniform(-0.8, 1), "startup_rise": rise}


def random_solver(draw: random.Random) -> dict:
    method = draw.choice([None, "trap", "gear"])
    reltol = draw.choice([None, 10 ** draw.uniform(-6, -2)])
    return {key: value for key, value in (("method", method), ("reltol", reltol)) if value is not None}


# Changes: transfers in both directions, broken-off ones, and inputs that collapse

def random_change(draw: random.Random) -> Circuit:
    """A circuit at rest in which one thing changes, at least three delays before the end."""
    declared = random_part(draw) if draw.random() < 0.3 else {}
    p = DEFAULTS | declared
    lower = draw.uniform(1.15, 2.0) * p["uvlo"]
    higher = lower + draw.choice([10 ** draw.uniform(-2, 0), draw.uniform(0.1, 0.6) * lower])
    ohm = 10 ** draw.uniform(-3, -0.7)
    delay, start = p["switchover_delay"], 10 ** draw.uniform(-5, -3.3)
    duration = start + max(30 * delay, 10 ** draw.uniform(-4, -2.5))
    edge = start + 10 ** draw.uniform(-7, -5)
    what = draw.choice(["up", "down", "broken off", "collapse", "step"])
    supply, pr1, mode = (higher, lower), 2.0, 3.3
    if what in ("up", "down"):
        supply = (lower, higher) if what == "up" else (higher, lower)
        pr1 = ((0.0, 2.0), (start, 2.0), (edge, 0.0))
    elif what == "broken off":
        supply = draw.choice([(lower, higher), (higher, lower)])
        back = edge + draw.uniform(0.2, 0.9) * delay
        pr1 = ((0.0, 2.0), (start, 2.0), (edge, 0.0), (back, 0.0), (back + 1e-7, 2.0))
    elif what == "collapse":
        fall = start + 10 ** draw.uniform(-6, -4)
        supply, pr1, mode = (((0.0, higher), (start, higher), (fall, draw.choice([0.0, 0.5 * p["uvlo"]]))), lower), 0.0, 0.0
    else:
        supply = (((0.0, lower), (start, lower), (edge, higher)), 0.0)
    kind = "power_mux" if declared or draw.random() < 0.7 else "tps2116"
    circuit = Circuit(supply, (ohm, 10 ** draw.uniform(-3, -0.7)), 10 ** draw.uniform(-6, -3.3), load_ohm=10 ** draw.uniform(0.7, 3), mode=mode, pr1=pr1, kind=kind,
                      declared=declared, duration_s=duration, step_s=min(duration / 10, 10 ** draw.uniform(-6, -3)), solver=random_solver(draw))
    return replace(circuit, **random_storage(draw))


def random_storm(draw: random.Random) -> Circuit:
    """Supplies, controls and the load change several times, in any order and sometimes faster than the part can follow."""
    declared = random_part(draw) if draw.random() < 0.7 else {}
    p = DEFAULTS | declared
    delay, lockout, reference = p["switchover_delay"], p["uvlo"], p["priority_reference"]

    def supply() -> float:
        near = draw.choice([-p["input1_margin"], p["input2_margin"]]) * draw.uniform(0.5, 1.5)
        return max(0.0, draw.choice([draw.uniform(1.1, 2.0) * lockout, draw.uniform(1.1, 2.0) * lockout, now["IN1"] + near, draw.uniform(0.6, 1.05) * lockout, 0.0]))

    new_level = {
        "IN1": supply, "IN2": supply, "MODE": lambda: draw.choice([0.0, 3.3, 0.7]), "LOAD": lambda: 10 ** draw.uniform(-3, 0),
        "PR1": lambda: draw.choice([0.0, 0.0, 2.0 * reference, 2.0 * reference, reference + draw.uniform(-3, 3) * p["priority_hysteresis"]])}
    now = {"IN1": draw.uniform(1.3, 2.0) * lockout, "IN2": draw.uniform(1.3, 2.0) * lockout, "MODE": draw.choice([0.0, 3.3]), "PR1": 0.0, "LOAD": 10 ** draw.uniform(-3, 0)}
    points = {net: [(0.0, level)] for net, level in now.items()}
    time = 2 * delay
    for _ in range(draw.randint(2, 9)):
        net = draw.choice(["IN1", "IN2", "PR1", "PR1", "MODE", "LOAD"])
        steps = [new_level[net](), now[net]] if draw.random() < 0.4 else [new_level[net]()]  # Some changes are taken back.
        for level in steps:
            edge = delay * 10 ** draw.uniform(-3, 0.5)
            points[net] += [(time, now[net]), (time + edge, level)]
            now[net] = level
            time += edge + delay * 10 ** draw.uniform(-2.5, 1)
    duration = time + 5 * delay + draw.choice([0.0, 1.5 * (p["startup_delay"] + p["startup_rise"])])
    farad = max(1e-7, now["LOAD"] * delay / 10 ** draw.uniform(-3, 0))
    course = {net: tuple(given) if len(given) > 1 else given[0][1] for net, given in points.items()}
    load = {"load_a": course["LOAD"]} if draw.random() < 0.5 else {"load_ohm": 10 ** draw.uniform(0.7, 3)}
    circuit = Circuit((course["IN1"], course["IN2"]), (10 ** draw.uniform(-3, 0), 10 ** draw.uniform(-3, 0)), farad, **load, mode=course["MODE"], pr1=course["PR1"],
                      kind="power_mux" if declared or draw.random() < 0.3 else "tps2116",
                      declared=declared, duration_s=duration, step_s=min(duration / 10, 10 ** draw.uniform(-6, -3)), solver=random_solver(draw))
    circuit = replace(circuit, **random_storage(draw))
    return unplugged(draw, circuit, 2 * delay, time) if draw.random() < 0.4 else circuit


def unplugged(draw: random.Random, circuit: Circuit, begin: float, end: float) -> Circuit:
    """One supply is pulled out while the rest goes on, for good or with a bouncing contact. Its input keeps a capacitor, as TI recommends."""
    source, delay = draw.randrange(2), circuit.parameters["switchover_delay"]
    opens = draw.uniform(begin, end)
    closed = [(0.0, opens)]
    for _ in range(draw.choice([0, 1, 1, 4])):
        closes = closed[-1][1] + 2e-7 + delay * 10 ** draw.uniform(-2, 1)
        closed.append((closes, closes + 2e-7 + delay * 10 ** draw.uniform(-2, 1.5)))
    both = [None, None]
    both[source] = tuple(closed)
    farad = list(circuit.input_farad)
    farad[source] = 10 ** draw.uniform(-7, -4)
    return replace(circuit, contacts=tuple(both), input_farad=tuple(farad))


def change_trouble(circuit: Circuit) -> Iterator[str]:
    try:
        wave = solve(circuit)
    except ValueError as refused:
        if "exceeded its limits" in str(refused) and circuit.duration_s > 10 * circuit.parameters["switchover_delay"]:
            # A part that chatters some hundred times takes longer than a run may. Then the beginning is judged.
            yield from change_trouble(replace(circuit, duration_s=circuit.duration_s / 4, step_s=circuit.step_s / 4))
        elif rests(circuit)[0]:
            yield f"refused: {str(refused)[:140]}"
        return
    yield from physics(circuit, wave)
    yield from confirmed_lift(circuit, wave)
    yield from rule_at_every_sample(circuit, wave)


# The declared rule at every sample of any run. A state is True, False, or None where the guide or the samples leave it open.

THRESHOLD_SHARE, THRESHOLD_V = 5e-4, 5e-6


def slack(level: float) -> float:
    """How far a threshold may lie from its declared level."""
    return THRESHOLD_SHARE * abs(level) + THRESHOLD_V


def counts_high(last: bool | None, value: float, low: float, high: float) -> bool | None:
    """Whether a voltage with two thresholds counts as high."""
    if value >= high + slack(high) or last is True and value > low + slack(low):
        return True
    if value <= low - slack(low) or last is False and value < high - slack(high):
        return False
    return None


def every(*states: bool | None) -> bool | None:
    return False if False in states else None if None in states else True


def negated(state: bool | None) -> bool | None:
    return None if state is None else not state


@dataclass
class Selection:
    """Which input the part may want at a sample: lockouts, MODE, PR1 and the margins, each with its memory."""

    p: dict[str, float]
    second_leads: bool | None = False  # IN1 counts as the last choice of a run that has made none.
    counts: tuple[bool | None, bool | None] = (True, True)  # A voltage between two thresholds starts as above the upper one.
    is_priority: bool | None = True
    pr1: bool | None = True

    def follow(self, volts: tuple[float, float], mode: float, pr1: float) -> tuple[bool | None, bool | None]:
        p = self.p
        self.counts = tuple(counts_high(last, volt, p["uvlo"] - p["uvlo_hysteresis"], p["uvlo"]) for last, volt in zip(self.counts, volts, strict=True))
        self.is_priority = counts_high(self.is_priority, mode, p["mode_low"], p["mode_high"])
        self.pr1 = counts_high(self.pr1, pr1, p["priority_reference"] - p["priority_hysteresis"], p["priority_reference"])
        if self.counts == (True, True):
            # The part compares all the time, also while MODE or PR1 decide.
            self.second_leads = counts_high(self.second_leads, volts[1] - volts[0], -p["input1_margin"], p["input2_margin"])
        else:
            self.second_leads = {(True, False): False, (False, True): True}.get(self.counts)
        if self.is_priority is None or self.is_priority is False and self.pr1 is not False:
            wants_any = None if self.is_priority is None or self.pr1 is None else False
            return wants_any, wants_any
        second = negated(self.pr1) if self.is_priority else self.second_leads
        return every(self.counts[0], negated(second)), every(self.counts[1], second)


@dataclass
class Path:
    """What the guide says about one path: whether it is ready, since when, and between which moments it has to be open."""

    ready: bool | None = None
    since: float = -math.inf
    above: float | None = None
    open_from: float = math.inf
    open_until: float = -math.inf


def rule_at_every_sample(circuit: Circuit, wave: Wave) -> Iterator[str]:
    """Who has to feed and who must not. A path takes the whole delay from the moment on at which nothing stands against it."""
    p = circuit.parameters
    response, blocking, release = (p[name] for name in ("reverse_response", "reverse_blocking", "reverse_release"))
    # The TPS2116 has another delay at every voltage, and the guide says only what it is at three of them.
    shortest, longest = (p["switchover_delay"],) * 2 if circuit.kind == "power_mux" else (min(PUBLISHED_S.values()), max(PUBLISHED_S.values()))
    gate = moving(p)
    cold_start = 1.02 * longest + 1.1 * (p["startup_delay"] + 1.5 * p["startup_rise"])
    warm_from = -math.inf
    compares = counts_high(True, at(circuit.mode, 0.0), p["mode_low"], p["mode_high"]) is False
    selection, paths = Selection(p, bool(compares and is_on(circuit, wave, 1, 0))), (Path(), Path())
    told = set()
    for index, time in enumerate(wave.time):
        wanted = selection.follow((wave.inputs[0][index], wave.inputs[1][index]), wave.mode[index], wave.pr1[index])
        on = [is_on(circuit, wave, source, index) for source in (0, 1)]
        if wave.out[index] < p["restart_voltage"] + slack(p["restart_voltage"]):
            warm_from = time + cold_start
        if min(abs(current[index]) for current in wave.currents) > 2 * OPEN_A and "both" not in told:
            told.add("both")
            yield f"both paths conduct at {time * 1e6:.6g} us"
        for source, path in enumerate(paths):
            rise = wave.out[index] - wave.inputs[source][index]
            if rise < blocking + slack(blocking):
                path.above = None
            elif path.above is None:
                path.above = time
            nothing_against = every(wanted[source], negated(on[1 - source]))
            if nothing_against is False or path.above is not None and time - path.above > 1.01 * response + gate:
                ready = False
            elif nothing_against is None:
                ready = None
            elif rise <= release - slack(release) or path.ready is True and rise < blocking - slack(blocking):
                ready = True
            elif path.ready is False and rise > release + slack(release):
                ready = False
            else:
                ready = path.ready if index == 0 else None
            if index == 0 and on[source]:
                ready = True  # Settled: it conducts for as long as anyone knows.
            if ready is not path.ready:
                path.ready, path.since = ready, time if index else -math.inf
            if ready is False and time - path.since >= overlooked(p):
                if path.since >= path.open_until:
                    path.open_from = path.since + gate
                path.open_until = time + shortest
            name, ampere = f"IN{source + 1}", wave.currents[source][index]
            if path.open_from <= time < path.open_until and abs(ampere) > OPEN_A and (name, "early") not in told:
                told.add((name, "early"))
                yield f"{name} conducts {ampere:.3g} A at {time * 1e6:.6g} us, but has to stay open until {path.open_until * 1e6:.6g} us at least"
            if ready and time - path.since > 1.01 * longest + gate and time > warm_from and on[source] is False and (name, "late") not in told:
                told.add((name, "late"))
                yield f"{name} is open at {time * 1e6:.6g} us, but nothing has stood against it since {path.since * 1e6:.6g} us"


def is_on(circuit: Circuit, wave: Wave, source: int, index: int) -> bool | None:
    """Whether a path conducts at a sample. Without a voltage across it nobody can tell."""
    ampere = abs(wave.currents[source][index])
    could = abs(wave.inputs[source][index] - wave.out[index]) / circuit.parameters["on_resistance"]
    if could < 1e-5:
        return None
    return True if ampere >= 0.5 * could else False if ampere <= min(OPEN_A, 0.1 * could) else None


# The declared rule: each threshold measured with a slow ramp, each time with a fast edge

TIME_SHARE = 0.01
NONE = 0.01  # Of the current that the on-resistance would let through. With less, a path is open.


Span = tuple[float, float]


@dataclass(frozen=True)
class Measured:
    """One declared value and the span in which the samples of the waveform place it. The two have to meet."""

    name: str
    declared: float
    shown: Span | None
    least: float
    most: float

    @property
    def trouble(self) -> str | None:
        if self.shown is None:
            return f"{self.name}: declared {self.declared:.6g}, but it never happens"
        low, high = sorted(self.shown)
        if high >= self.least and low <= self.most:
            return None
        nearest = low if low > self.most else high
        return f"{self.name}: declared {self.declared:.6g}, shown {nearest:.6g}, allowed {self.least:.6g} to {self.most:.6g}"


def threshold(name: str, declared: float, shown: Span | None) -> Measured:
    return Measured(name, declared, shown, declared - slack(declared), declared + slack(declared))


def duration(name: str, declared: float, shown: Span | None) -> Measured:
    """A change may take up to 1 % longer than declared, but never less."""
    return Measured(name, declared, shown, declared * (1 - 1e-6), declared * (1 + TIME_SHARE))


def conducts(circuit: Circuit, wave: Wave, source: int, share: float) -> list[bool]:
    """Whether a path carries more than this share of what its on-resistance would let through."""
    on = circuit.parameters["on_resistance"]
    return [abs(current) > share * abs(given - out) / on and abs(current) > 1e-9
            for current, given, out in zip(wave.currents[source], wave.inputs[source], wave.out, strict=True)]


def change_of(circuit: Circuit, wave: Wave, source: int, to: bool, after: float, share: float = 0.5) -> Span | None:
    """When a path starts or stops to conduct for the first time after a moment: between these two samples.

    With a share of 1 % this is where a current begins, or where it has ended.
    """
    state = conducts(circuit, wave, source, share)
    for index in range(1, len(wave.time)):
        if wave.time[index] > after and state[index] == to and state[index - 1] != to:
            return wave.time[index - 1], wave.time[index]
    return None


def before(circuit: Circuit, wave: Wave, values: Sequence[float], change: Span | None, earlier: float = 0.0) -> Span | None:
    """What a slowly moving voltage was when the part decided on a change, or some time earlier.

    The guide lets a path take 2 % of the shortest declared time to open or close. Meanwhile the current moves the
    voltages, so they are read before that and drawn out in a straight line.
    """
    if change is None:
        return None
    gate = moving(circuit.parameters)
    end = change[0] - gate - earlier
    slope = (read(wave.time, values, end) - read(wave.time, values, end - 20 * gate)) / (20 * gate)
    return read(wave.time, values, end), read(wave.time, values, end) + slope * (change[1] - change[0] + gate)


def between(first: Span | None, second: Span | None) -> Span | None:
    """The time from one change to another."""
    return first and second and (second[0] - first[1], second[1] - first[0])


def read(time: Sequence[float], values: Sequence[float], moment: float) -> float:
    index = min(max(bisect_right(time, moment), 1), len(time) - 1)
    start, end = time[index - 1], time[index]
    return values[index - 1] + (values[index] - values[index - 1]) * (moment - start) / (end - start)


def crossing(time: Sequence[float], values: Sequence[float], level: float, after: float = 0.0) -> Span | None:
    """When a voltage first reaches a level after a moment."""
    for index in range(1, len(time)):
        if time[index] > after and (values[index - 1] - level) * (values[index] - level) <= 0 and values[index] != values[index - 1]:
            moment = time[index - 1] + (time[index] - time[index - 1]) * (level - values[index - 1]) / (values[index] - values[index - 1])
            return moment, moment
    return None


def random_rule(draw: random.Random) -> dict[str, float]:
    """Declared values for a measurement. The two reverse levels and all times take extreme ratios."""
    declared = random_part(draw)
    if draw.random() < 0.3:
        declared |= {"reverse_blocking": draw.choice([0.005, 0.5, 5.0]), "reverse_release": 1e-4}
    declared["on_resistance"] = 10 ** draw.uniform(-2.5, -0.5)
    return declared | {"priority_reference": draw.uniform(0.5, 2.0), "priority_hysteresis": 10 ** draw.uniform(-3, -1)}


def pr1_levels(draw: random.Random) -> Iterator[Measured]:
    """PR1 falls and rises slowly between two healthy inputs. The feeding path opens where it passes the reference."""
    declared = random_rule(draw)
    p = DEFAULTS | declared
    volt, delay = 1.4 * p["uvlo"], p["switchover_delay"]
    reference, band = p["priority_reference"], p["priority_hysteresis"]
    span, slope = 2000 * delay, 4 * band
    top, bottom = reference + slope / 2, reference - slope / 2 - band
    circuit = Circuit((volt, volt), (0.01, 0.01), 1e-5, load_ohm=20.0, mode=5.0, declared=declared, solver=random_solver(draw),
                      pr1=((0.0, top), (span, bottom), (2 * span, top)), duration_s=2 * span, step_s=span / 100)
    wave = solve(circuit)
    falls, rises = change_of(circuit, wave, 0, False, 0.0), change_of(circuit, wave, 1, False, span)
    yield threshold("PR1 selects IN2 at the reference less its hysteresis", reference - band, before(circuit, wave, wave.pr1, falls))
    yield threshold("PR1 selects IN1 at the reference", reference, before(circuit, wave, wave.pr1, rises))


def lockout_levels(draw: random.Random) -> Iterator[Measured]:
    """The only input falls slowly through its lockout and comes back."""
    declared = random_rule(draw)
    p = DEFAULTS | declared
    band, low = p["uvlo_hysteresis"], p["uvlo"] - p["uvlo_hysteresis"]
    span = 2000 * p["switchover_delay"]
    top, bottom = p["uvlo"] + 2 * band, low - 2 * band
    circuit = Circuit((((0.0, top), (span, bottom)), 0.0), (1e-3, 1.0), 1e-6, load_ohm=100.0, mode=5.0, pr1=5.0,
                      declared=declared, solver=random_solver(draw), duration_s=1.2 * span, step_s=span / 100)
    wave = solve(circuit)
    opens = change_of(circuit, wave, 0, False, 0.0)
    yield threshold("an input drops out at its lockout less the hysteresis", low, before(circuit, wave, wave.inputs[0], opens))


def margin_levels(draw: random.Random) -> Iterator[Measured]:
    """In highest-input mode IN2 rises slowly above IN1 and falls below it again."""
    declared = random_rule(draw)
    p = DEFAULTS | declared
    one, two = p["input1_margin"], p["input2_margin"]
    volt, span = 1.3 * p["uvlo"] + one, 2000 * p["switchover_delay"]
    circuit = Circuit((volt, ((0.0, volt - 0.5 * one), (span, volt + 1.5 * two), (2 * span, volt - 1.5 * one))), (1e-3, 1e-3), 1e-5, load_ohm=50.0,
                      declared=declared, solver=random_solver(draw), duration_s=2 * span, step_s=span / 100)
    wave = solve(circuit)
    first, second = change_of(circuit, wave, 0, False, 0.0), change_of(circuit, wave, 1, False, span)
    lead = [other - own for own, other in zip(*wave.inputs, strict=True)]
    yield threshold("IN2 wins above IN1 by its margin", two, before(circuit, wave, lead, first))
    yield threshold("IN2 gives way below IN1 by the other margin", -one, before(circuit, wave, lead, second))


def remembered_choice(draw: random.Random) -> Iterator[Measured]:
    """While MODE and PR1 decide, one input takes the lead or comes later, and then both stand within the margins. MODE and PR1 go low: the last
    lead counts, whichever path conducted before. If nothing has happened until then, IN1 counts as the last one.
    """
    declared = random_rule(draw) | {"input1_margin": 10 ** draw.uniform(-1.5, -0.3), "input2_margin": 10 ** draw.uniform(-1.5, -0.3)}
    p = DEFAULTS | declared
    one, two, delay = p["input1_margin"], p["input2_margin"], p["switchover_delay"]
    volt, wait = 1.5 * p["uvlo"] + one, 3 * delay

    def within() -> float:
        return volt + draw.uniform(-0.8 * one, 0.8 * two)

    first, second, last = [(0.0, volt)], [(0.0, within())], 1
    for step in range(1, draw.randint(1, 4)):
        event, time = draw.choice(["IN2 leads", "IN1 leads", "IN1 comes later", "IN2 comes later"]), step * 4 * wait
        course, away, last = {"IN2 leads": (second, volt + 1.3 * two, 2), "IN1 leads": (second, volt - 1.3 * one, 1),
                              "IN1 comes later": (first, 0.0, 2), "IN2 comes later": (second, 0.0, 1)}[event]
        back = volt if course is first else within()
        course += [(time, course[-1][1]), (time + 0.1 * wait, away), (time + wait, away), (time + 1.1 * wait, back)]
    ends = 20 * wait
    reference, band = p["priority_reference"], p["priority_hysteresis"]
    # A level inside its band counts as high at the start, and so does one exactly at the threshold.
    high_mode = draw.choice([2 * p["mode_high"], p["mode_high"], draw.uniform(1.05 * p["mode_low"], 0.95 * p["mode_high"])])
    high_pr1 = draw.choice([2 * reference, reference, reference - draw.uniform(0.05, 0.95) * band])
    mode, pr1 = draw.choice([(high_mode, 0.0), (high_mode, high_pr1), (0.0, high_pr1)])  # IN2, IN1 or none.

    def falls(level: float) -> float | Points:
        return ((0.0, level), (ends, level), (ends + 0.01 * delay, 0.0)) if level else 0.0

    duration = ends + 3 * wait + 3 * (p["startup_delay"] + p["startup_rise"])
    circuit = Circuit((tuple(first) if len(first) > 1 else volt, tuple(second) if len(second) > 1 else second[0][1]), (1e-3, 1e-3), 1e-6, load_ohm=1e3,
                      mode=falls(mode), pr1=falls(pr1), declared=declared,
                      duration_s=duration, step_s=max(delay, duration / 1000), solver=random_solver(draw))
    wave = solve(circuit)
    amperes = [max(map(abs, current[-10:])) for current in wave.currents]  # The sign can alternate until the end, see `confirmed_lift`.
    feeds = 0 if max(amperes) < 1e-4 else amperes.index(max(amperes)) + 1
    yield Measured("the input that led last while MODE and PR1 decided feeds after it", last, (feeds, feeds), last, last)


def reverse_levels(draw: random.Random, fixed: dict[str, float] | None = None) -> Iterator[Measured]:
    """Something else lifts the output slowly above the feeding input, and lets it down again."""
    declared = random_rule(draw) | (fixed or {})
    p = DEFAULTS | declared
    blocking, release, delay, response = (p[name] for name in ("reverse_blocking", "reverse_release", "switchover_delay", "reverse_response"))
    volt, span = 1.5 * p["uvlo"], 3000 * max(delay, response)
    rises = ((0.0, volt), (span, volt + 1.5 * blocking))
    falls = ((0.0, volt + 1.5 * blocking), (span / 10, volt + 3 * release), (span, volt - release), (1.1 * span, volt - release))
    shared = {"declared": declared, "mode": 5.0, "pr1": 5.0, "load_ohm": 1e5, "duration_s": 1.1 * span, "step_s": span / 200, "solver": random_solver(draw)}
    circuit = Circuit((volt, 0.0), (1e-4, 1.0), 1e-7, held=(rises, 1e-4), **shared)
    wave = solve(circuit)
    opens = change_of(circuit, wave, 0, False, span / 5)  # Not at the start, where the current passes through zero.
    above = [out - given for out, given in zip(wave.out, wave.inputs[0], strict=True)]
    yield threshold("a path opens on reverse current at the blocking level", blocking, before(circuit, wave, above, opens, response))
    circuit = Circuit((volt, 0.0), (1e-4, 1.0), 1e-7, held=(falls, 1e-4), **shared)
    wave = solve(circuit)
    above = [out - given for out, given in zip(wave.out, wave.inputs[0], strict=True)]
    closes = change_of(circuit, wave, 0, True, 0.0)
    yield threshold("a path may close once the output is down at the release level", release, before(circuit, wave, above, closes, delay))


def transfer_times(draw: random.Random) -> Iterator[Measured]:
    """PR1 selects the other input in no time. Upward the gap is the delay; downward it starts where the output passes the release level."""
    declared = random_rule(draw)
    p = DEFAULTS | declared
    delay, release = p["switchover_delay"], p["reverse_release"]
    lower = 1.4 * p["uvlo"]
    higher = lower + draw.uniform(0.05, 1.0)
    start, edge = 5 * delay, 1e-3 * delay
    level = p["priority_reference"]
    for is_up in (True, False):
        supply = (lower, higher) if is_up else (higher, lower)
        ampere = 10 ** draw.uniform(-1.5, 0)
        farad = max(ampere * delay / 0.2, 1e-7)  # The gap costs 0.2 V.
        fall = 0.0 if is_up else (higher - lower) * farad / ampere
        circuit = Circuit(supply, (1e-3, 1e-3), farad, load_a=ampere, mode=5.0, pr1=((0.0, 2 * level), (start, 2 * level), (start + edge, 0.0)),
                          declared=declared, duration_s=start + fall + 10 * delay, step_s=delay, solver=random_solver(draw))
        wave = solve(circuit)
        opens, closes = change_of(circuit, wave, 0, False, 0.0, NONE), change_of(circuit, wave, 1, True, start, NONE)
        selected = crossing(wave.time, wave.pr1, level - p["priority_hysteresis"])
        yield Measured("an input that is no longer selected opens within the time of a decision and a gate", 0.0, between(selected, opens), 0.0, moving(p) + edge)
        above = [out - given for out, given in zip(wave.out, wave.inputs[1], strict=True)]
        passed = [crossing(wave.time, above, release + offset, start) for offset in (slack(release), -slack(release))]
        needs_no_wait = is_up or opens and read(wave.time, above, opens[1]) <= release
        ready = opens if needs_no_wait else passed[0] and passed[1] and (passed[0][0], passed[1][1])
        way = "up" if is_up else "down"
        yield duration(f"the gap of a transfer {way}", delay, between(ready, closes))


def reverse_times(draw: random.Random) -> Iterator[Measured]:
    """The feeding input drops at once, and a large capacitor feeds back into it until the path opens."""
    declared = random_rule(draw)
    declared["reverse_blocking"] = min(DEFAULTS["reverse_blocking"] * 10 ** draw.uniform(-1, 1), 0.3)
    declared["reverse_release"] = max(1e-4, declared["reverse_blocking"] * 10 ** draw.uniform(-2, -0.1))
    p = DEFAULTS | declared
    response, blocking = p["reverse_response"], p["reverse_blocking"]
    volt = 2 * p["uvlo"]
    drop, start = draw.uniform(4, 8) * blocking, 20 * response
    drop = min(drop, 0.45 * volt)
    farad = 200 * response / p["on_resistance"]  # It hardly discharges within the response time.
    circuit = Circuit((((0.0, volt), (start, volt), (start + 1e-3 * response, volt - drop)), 0.0), (1e-4 * p["on_resistance"], 1.0), farad,
                      load_ohm=1e3, mode=5.0, pr1=5.0, declared=declared, duration_s=start + 20 * response, step_s=response, solver=random_solver(draw))
    wave = solve(circuit)
    above = [out - given for out, given in zip(wave.out, wave.inputs[0], strict=True)]
    reached = crossing(wave.time, above, blocking, start)
    opens = change_of(circuit, wave, 0, False, start, NONE)
    yield duration("the current ends after the reverse response", response, between(reached, opens))


def return_level(draw: random.Random) -> Iterator[Measured]:
    """An input rises slowly through its lockout while something else keeps the output just below it, so no soft start is due."""
    declared = random_rule(draw) | {"uvlo": draw.uniform(1.6, 4.0)}
    declared["uvlo_hysteresis"] = declared["uvlo"] * 10 ** draw.uniform(-3, -1.3)
    p = DEFAULTS | declared
    level, delay, span = p["uvlo"], p["switchover_delay"], 3000 * p["switchover_delay"]
    rises = ((0.0, 0.9 * level), (span, 1.05 * level))
    circuit = Circuit((rises, 0.0), (1e-3, 1.0), 1e-7, load_ohm=1e4, mode=5.0, pr1=5.0, held=(0.85 * level, 10.0), declared=declared,
                      solver=random_solver(draw), duration_s=span, step_s=span / 200)
    wave = solve(circuit)
    closes = change_of(circuit, wave, 0, True, 0.0, NONE)
    yield threshold("an input counts again from uvlo on", level, before(circuit, wave, wave.inputs[0], closes, delay))


def mode_levels(draw: random.Random) -> Iterator[Measured]:
    """With PR1 high, a high MODE selects IN1 and a low one turns the output off. In between the last mode holds."""
    declared = random_rule(draw) | {"mode_low": draw.uniform(0.2, 0.6), "mode_high": draw.uniform(0.8, 1.6)}
    p = DEFAULTS | declared
    volt, delay, span = 1.5 * p["uvlo"], p["switchover_delay"], 3000 * p["switchover_delay"]
    top, bottom = 1.2 * p["mode_high"], 0.5 * p["mode_low"]
    circuit = Circuit((volt, 0.0), (1e-3, 1.0), 1e-7, load_ohm=1e3, mode=((0.0, top), (span, bottom), (2 * span, top)), pr1=5.0,
                      held=(0.9 * volt, 10.0), declared=declared | {"restart_voltage": min(1.0, 0.5 * volt)}, solver=random_solver(draw),
                      duration_s=2 * span, step_s=span / 200)
    wave = solve(circuit)
    opens, closes = change_of(circuit, wave, 0, False, 0.0), change_of(circuit, wave, 0, True, span, NONE)
    yield threshold("MODE counts as low from mode_low on", p["mode_low"], before(circuit, wave, wave.mode, opens))
    yield threshold("MODE counts as high from mode_high on", p["mode_high"], before(circuit, wave, wave.mode, closes, delay))


def broken_off_times(draw: random.Random) -> Iterator[Measured]:
    """PR1 selects the other input for less than the delay. That one never conducts, and the first one takes a whole new delay."""
    declared = random_rule(draw)
    p = DEFAULTS | declared
    delay, level = p["switchover_delay"], p["priority_reference"]
    first, second = (draw.uniform(1.4, 2.0) * p["uvlo"] for _ in range(2))
    start, edge = 5 * delay, 1e-3 * delay
    back = start + draw.uniform(0.2, 0.95) * delay
    ampere = 10 ** draw.uniform(-1.5, 0)
    farad = max(ampere * delay / 0.1, 1e-7)
    pr1 = ((0.0, 2 * level), (start, 2 * level), (start + edge, 0.0), (back, 0.0), (back + edge, 2 * level))
    circuit = Circuit((first, second), (1e-3, 1e-3), farad, load_a=ampere, mode=5.0, pr1=pr1, declared=declared, duration_s=back + 5 * delay,
                      step_s=delay, solver=random_solver(draw))
    wave = solve(circuit)
    crossed = max(map(abs, wave.currents[1]))
    yield Measured("the other input of a broken-off transfer stays open (A)", 0.0, (crossed, crossed), 0.0, 2e-6)
    closes = change_of(circuit, wave, 0, True, back, NONE)
    yield duration("the delay after a broken-off transfer", delay, between(crossing(wave.time, wave.pr1, level, back), closes))


def interrupted_times(draw: random.Random) -> Iterator[Measured]:
    """During the delay something stands against the new path for a moment, and the whole delay starts again.

    PR1 takes its choice back, the input dips below its lockout, or something lifts the output above the blocking level.
    In every other run it stays within the two thresholds, and then the delay goes on.
    """
    declared = random_rule(draw) | {"uvlo": draw.uniform(1.6, 4.0)}
    p = DEFAULTS | declared
    delay, level, blocking = p["switchover_delay"], p["priority_reference"], p["reverse_blocking"]
    moment = overlooked(p) * 10 ** draw.uniform(0.05, 2)
    lower = 1.4 * p["uvlo"]
    higher = lower + draw.uniform(0.05, 1.0)
    start = 5 * delay
    begin, edge = start + draw.uniform(0.2, 0.9) * delay, 0.02 * moment

    def blip(usual: float, other: float) -> Points:
        return (begin, usual), (begin + edge, other), (begin + edge + moment, other), (begin + 2 * edge + moment, usual)

    selects = ((0.0, 2 * level), (start, 2 * level), (start + 1e-3 * delay, 0.0))
    what, counts = draw.choice(["PR1 takes its choice back", "the input dips below its lockout", "the output is lifted"]), draw.random() < 0.5
    within = p["reverse_release"] + 0.6 * (blocking - p["reverse_release"])
    parts = {"PR1 takes its choice back": {"pr1": (*selects, *blip(0.0, 2 * level if counts else level - 0.3 * p["priority_hysteresis"]))},
             "the input dips below its lockout": {"held": (0.9 * (p["uvlo"] - p["uvlo_hysteresis"]), 1.0),  # Low enough to block neither input.
                                                  "supply": (lower, ((0.0, higher), *blip(higher, 0.5 * p["uvlo"] if counts else p["uvlo"] - 0.3 * p["uvlo_hysteresis"])))},
             "the output is lifted": {"held": (((0.0, lower), *blip(lower, higher + (2 * blocking if counts else within))), 1e-4)}}[what]
    circuit = Circuit(**{"supply": (lower, higher), "pr1": selects, **parts}, ohm=(1e-3, 1e-3), farad=1e-7, load_ohm=1e5, mode=5.0, declared=declared,
                      duration_s=begin + moment + 5 * delay, step_s=delay, solver=random_solver(draw))
    wave = solve(circuit)
    rise = [out - given for out, given in zip(wave.out, wave.inputs[1], strict=True)]
    values, threshold_v = {"PR1 takes its choice back": (wave.pr1, level - p["priority_hysteresis"]), "the input dips below its lockout": (wave.inputs[1], p["uvlo"]),
                           "the output is lifted": (rise, p["reverse_release"])}[what]
    closes = change_of(circuit, wave, 1, True, start, NONE)
    if counts:
        yield duration(f"the delay after {what} for {moment:.3g} s", delay, between(crossing(wave.time, values, threshold_v, begin + edge + moment / 2), closes))
    else:
        yield duration(f"the delay although {what} for {moment:.3g} s, but not enough", delay, between(change_of(circuit, wave, 0, False, 0.0, NONE), closes))


def restart_levels(draw: random.Random) -> Iterator[Measured]:
    """The output is switched on while something holds it just above or just below restart_voltage. Above, only the delay passes."""
    declared = random_rule(draw) | {"uvlo": draw.uniform(1.6, 4.0), "restart_voltage": draw.uniform(0.3, 1.5)}
    delay, level = declared["switchover_delay"], declared["priority_reference"]
    begin = declared["startup_delay"] = delay * 10 ** draw.uniform(0.7, 1.5)
    declared["startup_rise"] = begin * draw.uniform(0.3, 1.0)
    volt, start, edge = 1.5 * declared["uvlo"], 5 * delay, 1e-3 * delay
    for is_above in (True, False):
        held = declared["restart_voltage"] * (1 + THRESHOLD_SHARE if is_above else 1 - THRESHOLD_SHARE)
        circuit = Circuit((volt, 0.0), (1e-3, 1.0), 1e-7, load_ohm=1e6, pr1=((0.0, 2 * level), (start, 2 * level), (start + edge, 0.0)), held=(held, 10.0),
                          declared=declared, duration_s=start + 2 * (begin + delay), step_s=delay, solver=random_solver(draw))
        wave = solve(circuit)
        taken = between(crossing(wave.time, wave.pr1, level - declared["priority_hysteresis"]), change_of(circuit, wave, 0, True, start, NONE))
        yield duration("from restart_voltage on a change takes only the delay", delay, taken) if is_above else Measured(
            "below restart_voltage a change takes a whole start", begin, taken, 0.7 * begin, math.inf)


def declared_start_times(draw: random.Random) -> Iterator[Measured]:
    """The output starts at a declared share of the input. The soft start goes on from there at the same slew."""
    declared = random_rule(draw)
    p = DEFAULTS | declared
    volt, rise, share = 1.5 * p["uvlo"], p["startup_rise"], draw.uniform(0.02, 0.8)
    circuit = Circuit((volt, 0.0), (1e-4 * p["on_resistance"], 1.0), 1e-3 * rise / p["on_resistance"], load_ohm=1e4 * p["on_resistance"], mode=5.0, pr1=5.0,
                      declared=declared, initial_v={"OUT": share * volt}, duration_s=2 * rise, step_s=rise / 20, solver=random_solver(draw))
    wave = solve(circuit)
    yield Measured("no current at time zero (A)", 0.0, (abs(wave.currents[0][0]),) * 2, 0.0, OPEN_A)
    left = (0.9 - share) / 0.8 * rise
    yield Measured("a start goes on where the output stands", left, crossing(wave.time, wave.out, 0.9 * wave.out[-1]), left - 0.05 * rise, left + 0.05 * rise)


def held_starts(draw: random.Random) -> Iterator[Measured]:
    """Something holds the output above the only input from the start. Up to the release level the path conducts, above it stays open."""
    declared = random_rule(draw)
    p = DEFAULTS | declared
    volt, on, release = 1.5 * p["uvlo"], p["on_resistance"], p["reverse_release"]
    for lift in (draw.uniform(0.1, 0.99) * release, draw.uniform(1.01, 1.5) * release, draw.uniform(0.5, 3) * p["reverse_blocking"]):
        circuit = Circuit((volt, 0.0), (1e-4 * on, 1.0), 1e-7, load_ohm=1e6, mode=5.0, pr1=5.0, held=(volt + lift, 1e-4 * on), declared=declared,
                          duration_s=3 * p["switchover_delay"], step_s=p["switchover_delay"], solver=random_solver(draw))
        wave = solve(circuit)
        back = lift / (1.0002 * on) if lift < release else 0.0
        farthest = max((-ampere for ampere in wave.currents[0][1:]), key=lambda ampere: abs(ampere - back))  # The operating point knows no reverse current.
        yield Measured(f"current back into an input {lift:.6g} V below a held output (A)", back, (farthest, farthest), 0.999 * back - OPEN_A, 1.001 * back + OPEN_A)


def cold_start_times(draw: random.Random) -> Iterator[Measured]:
    """From an empty output: the time to a tenth of the final voltage, and from there to nine tenths. The guide allows 5 %."""
    declared = random_rule(draw)
    p = DEFAULTS | declared
    volt, begin, rise = 1.5 * p["uvlo"], p["startup_delay"], p["startup_rise"]
    farad = 1e-3 * rise / p["on_resistance"]  # The inrush hardly loads the path.
    circuit = Circuit((volt, 0.0), (1e-4 * p["on_resistance"], 1.0), farad, load_ohm=1e4 * p["on_resistance"], mode=5.0, pr1=5.0, declared=declared,
                      initial_v={"OUT": 0.0}, duration_s=1.5 * begin + 2 * rise, step_s=min(begin, rise) / 20, solver=random_solver(draw))
    wave = solve(circuit)
    tenth, most = (crossing(wave.time, wave.out, share * wave.out[-1]) for share in (0.1, 0.9))
    yield Measured("a cold start takes startup_delay to 10 %", begin, tenth, 0.95 * begin, 1.05 * begin)
    yield Measured("a cold start takes startup_rise from 10 to 90 %", rise, between(tenth, most), 0.95 * rise, 1.05 * rise)


def published_delay(volt: float, settings: dict) -> Measured:
    """The TPS2116 at one of the three inputs for which its datasheet names a delay."""
    delay = PUBLISHED_S[volt]
    circuit = Circuit((volt, volt), (1e-3, 1e-3), 1e-4, load_a=0.2, kind="tps2116", mode=5.0, pr1=((0.0, 2.0), (1e-4, 2.0), (1.0001e-4, 0.0)),
                      duration_s=2e-4, step_s=5e-6, solver=settings)
    wave = solve(circuit)
    opens, closes = change_of(circuit, wave, 0, False, 0.0, NONE), change_of(circuit, wave, 1, True, 1e-4, NONE)
    return duration(f"the published delay at {volt} V", delay, between(opens, closes))


RULES = (pr1_levels, lockout_levels, return_level, mode_levels, margin_levels, remembered_choice, reverse_levels, restart_levels,
         transfer_times, broken_off_times, interrupted_times, reverse_times, cold_start_times, declared_start_times, held_starts)


def rule_trouble(rule: Callable[[random.Random], Iterator[Measured]], seed: object) -> Iterator[str]:
    try:
        yield from (measured.trouble for measured in rule(random.Random(f"{rule.__name__} {seed}")) if measured.trouble)
    except ValueError as refused:
        yield f"refused: {str(refused)[:160]}"
