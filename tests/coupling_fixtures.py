"""Declared chips, small circuits and deterministic stand-in guests for the coupling tests."""

import math

from tracecad.sim.firmware.coupling_contracts import Coupling
from tracecad.sim.firmware.history import ENABLE, GuestRun, PadChange, gpio_channel

# A Schmitt input whose switching points are guaranteed, and one that only guarantees wide levels.
LEVELS = {"low": {"supply_fraction": 0.4}, "high": {"supply_fraction": 0.6},
          "rising": {"supply_fraction": 0.6}, "falling": {"supply_fraction": 0.4}}
WIDE_LEVELS = {**LEVELS, "low": {"supply_fraction": 0.25}, "high": {"supply_fraction": 0.75}}
SUPPLY = {"pad": "3", "on_v": 2.0, "off_v": 1.8, "operating_v": [3.0, 3.6], "settle_s": 0.0}
DRIVE = {"high_ohm": 30.0, "low_ohm": 20.0}


def coupling(**changes) -> dict:
    """A chip with GPIO18 out and GPIO34 in, on a constant 3.3 V supply."""
    raw = {"id": "loop", "bench": "b", "ref": "U1", "target": "stand-in", "tolerance_s": 1e-6,
           "supply": SUPPLY, "readings": ["declared"],
           "pins": [{"gpio": 18, "pad": "30", "output": DRIVE}, {"gpio": 34, "pad": "9", "input": LEVELS}], **changes}
    return Coupling.model_validate(raw).model_dump(exclude_none=True)


def rc_design(resistance="10k", capacitance="100nF", *, duration_s=0.02, step_s=2e-6, **bench) -> dict:
    """The output charges a capacitor through a resistor; the input watches the capacitor."""
    ends = {"p": "1", "n": "2"}
    return {"name": "rc-oscillator", "components": [
        {"ref": "U1", "value": "chip", "pins": {"1": "GND", "3": "3V3", "30": "OUT", "9": "SENSE"}},
        {"ref": "R1", "value": resistance, "pins": {"1": "OUT", "2": "SENSE"}},
        {"ref": "C1", "value": capacitance, "pins": {"1": "SENSE", "2": "GND"}},
    ], "simulation_spec": {"version": 1, "ground": "GND", "bindings": {
        "U1": {"model": "port", "pin_map": {f"pad{pad}": pad for pad in ("1", "3", "30", "9")}},
        "R1": {"model": "resistor", "pin_map": ends}, "C1": {"model": "capacitor", "pin_map": ends},
    }, "testbenches": [{
        "id": "b", "analysis": "tran", "duration_s": duration_s, "step_s": step_s,
        "sources": [{"id": "supply", "net": "3V3", "kind": "dc", "value": 3.3}],
        "probes": [{"id": "sense", "kind": "voltage", "net": "SENSE"}], **bench}]}}


def initial_block(states: dict[int, str], sources: dict[int, str]) -> str:
    """The tap's state of all 40 pads at time zero; the others float."""
    return "".join(f"P 0 {gpio} {states.get(gpio, 'Z N')} {sources.get(gpio, 'gpio')} c\n" for gpio in range(40))


class InvertingGuest:
    """Boots, drives low, then drives the opposite of its input a fixed latency after each input event."""

    idle = GuestRun(pads=(PadChange(0, 18, "Z", "N"),))

    def __init__(self, *, boot_ns=10_000, latency_ns=2_000, horizon_ns=20_000_000, output=18, read=34):
        self.boot_ns, self.latency_ns, self.horizon_ns = boot_ns, latency_ns, horizon_ns
        self.output, self.channel = output, gpio_channel(read)
        self.idle = GuestRun(pads=(PadChange(0, output, "Z", "N"),))
        self.histories = []

    def run(self, inputs) -> GuestRun:
        self.histories.append(inputs)
        pads, on, level, ready_ns = [PadChange(0, self.output, "Z", "N")], 0, 0, math.inf
        for event in inputs:
            if event.channel == ENABLE:
                if event.value and not on:
                    ready_ns = event.at_ns + self.boot_ns
                    pads.append(PadChange(ready_ns, self.output, str(1 - level), "N"))
                elif not event.value and on:
                    ready_ns = math.inf
                    pads = [pad for pad in pads if pad.at_ns <= event.at_ns]
                    pads.append(PadChange(event.at_ns, self.output, "Z", "N"))
                on = event.value
            elif event.channel == self.channel:
                level = event.value
                if event.at_ns >= ready_ns:
                    pads.append(PadChange(event.at_ns + self.latency_ns, self.output, str(1 - level), "N"))
        return GuestRun(pads=tuple(pad for pad in pads if pad.at_ns < self.horizon_ns))


# An oscillator whose switching points are those of an external comparator with hysteresis, not of the chip.
R, C, RI, RH, V = 10e3, 1e-6, 100e3, 300e3, 3.3
GAIN = 1e5  # Of the ideal comparator in the model library.


def schmitt_design(step_s, duration_s=0.15) -> dict:
    """The output charges a capacitor; a comparator with positive feedback squares it for the input."""
    parts = {"R1": ("resistor", "10k", "OUT", "CAP"), "C1": ("capacitor", "1uF", "CAP", "GND"),
             "R2": ("resistor", "100k", "CAP", "PLUS"), "R3": ("resistor", "300k", "SENSE", "PLUS"),
             "R4": ("resistor", "10k", "3V3", "HALF"), "R5": ("resistor", "10k", "HALF", "GND"),
             # Too small to delay the edge, but without it the loop through the comparator has no state at all.
             "C2": ("capacitor", "1pF", "PLUS", "GND")}
    components = [{"ref": ref, "value": value, "pins": {"1": first, "2": second}} for ref, (_, value, first, second) in parts.items()]
    components += [{"ref": "U1", "value": "chip", "pins": {"1": "GND", "3": "3V3", "30": "OUT", "9": "SENSE"}},
                   {"ref": "U2", "value": "comparator", "pins": {"1": "SENSE", "2": "GND", "3": "PLUS", "4": "HALF", "5": "3V3"}}]
    bindings = {ref: {"model": model, "pin_map": {"p": "1", "n": "2"}} for ref, (model, *_) in parts.items()}
    bindings["U1"] = {"model": "port", "pin_map": {f"pad{pad}": pad for pad in ("1", "3", "30", "9")}}
    bindings["U2"] = {"model": "comparator", "pin_map": {"out": "1", "vn": "2", "plus": "3", "minus": "4", "vp": "5"}}
    return {"name": "schmitt", "components": components, "simulation_spec": {
        "version": 1, "ground": "GND", "bindings": bindings, "testbenches": [{
            "id": "b", "analysis": "tran", "duration_s": duration_s, "step_s": step_s,
            "sources": [{"id": "supply", "net": "3V3", "kind": "dc", "value": V}],
            "probes": [{"id": "cap", "kind": "voltage", "net": "CAP"}]}]}}


def network(drive, sense):
    """Where the capacitor goes, and its time constant: between two events the network is of first order."""
    series, load = R + (DRIVE["high_ohm"] if drive else DRIVE["low_ohm"]), RI + RH
    return V * (drive * load + sense * series) / (series + load), C * series * load / (series + load)


def flipping_level(sense):
    """The capacitor voltage at which the comparator leaves this output. A high one falls V / GAIN above the balance."""
    balance = V / 2 + (V / GAIN if sense else 0)
    return (balance * (RI + RH) - V * sense * RI) / RH


def later_edges(first_s, answers):
    """The comparator edges that follow the first rising one when the drive turns around at these times."""
    time, cap, drive, sense, found = first_s, flipping_level(0), 1, 1, []
    for answer in answers:
        final, tau = network(drive, sense)
        cap = final + (cap - final) * math.exp((time - answer) / tau)
        drive = 1 - drive
        final, tau = network(drive, sense)
        time = answer + tau * math.log((cap - final) / (flipping_level(sense) - final))
        cap, sense = flipping_level(sense), 1 - sense
        found.append(time)
    return found
