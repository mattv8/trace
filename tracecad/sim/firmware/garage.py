"""Experimental sampled coupling of trusted ESP32 firmware to the garage model."""

import bisect
import itertools
import math
from copy import deepcopy

from tracecad.lab_garage import GarageSettings, _parameters, solve_pads
from tracecad.sim.firmware.protocol import FEEDBACK_CAPABILITIES, couple

_PINS = ("25", "27", "32")
_MAX_STEPS = 16
_MAX_REPLAY_SECONDS = 59.0


def _at(times: list, values: list, moment: float) -> float:
    index = bisect.bisect_left(times, moment)
    if index == 0:
        return values[0]
    if index == len(times):
        return values[-1]
    lo, hi = times[index - 1], times[index]
    return values[index - 1] + (values[index] - values[index - 1]) * (moment - lo) / (hi - lo)


class _GarageElectrical:
    def __init__(self, design: dict, settings: dict, duration: float, command: float | None):
        self.capabilities = set(FEEDBACK_CAPABILITIES)
        self.design, self.settings, self.duration, self.command = deepcopy(design), settings, duration, command
        self.parameters = _parameters(design, settings, "nominal")
        self.drives = {pin: "Z" for pin in _PINS}
        self.output_pins = {"25"} if command is not None else set(_PINS)
        self.events = [{"pin": pin, "time_s": 0.0, "level": "Z"} for pin in _PINS]
        self.previous = None
        self.last_time = 0.0
        self.limitations = []

    def _uncertain(self, text: str) -> None:
        if text not in self.limitations:
            self.limitations.append(text)

    def advance_until(self, time_s: float, events: list[dict]) -> dict:
        if time_s == 0 and {event["pin"] for event in events} != self.output_pins:
            self._uncertain("Unknown boot pad assumed undriven in the fixture; result is inconclusive.")
        for event in events:
            pin, moment, level = event["pin"], event["time_s"], event["level"]
            if self.command is not None and pin != "25":
                raise ValueError("Fixture input GPIO cannot drive a relay pad")
            if level == "X":
                if self.drives[pin] != "Z":
                    raise ValueError("Unknown drive after a known pad state")
                self._uncertain("Unknown boot pad assumed undriven in the fixture; result is inconclusive.")
                continue
            if moment == 0:
                self.events[_PINS.index(pin)]["level"] = level
            elif level != self.drives[pin]:
                self.events.append(dict(event))
            self.drives[pin] = level
        data = solve_pads(self.design, self.settings, "nominal", self.events, self.duration)
        times = data["time"]
        keys = ("v(3V3)", "v(EN)", "i(Vloop_door)")
        if (len(times) < 2 or any(not math.isfinite(t) for t in times)
                or any(a >= b for a, b in itertools.pairwise(times))
                or times[0] > 1e-8 or times[-1] < self.duration - 1e-8
                or any(len(data[key]) != len(times) or any(not math.isfinite(v) for v in data[key])
                       for key in keys)):
            raise ValueError("Invalid or incomplete electrical vectors")
        if self.previous is not None:
            prior = self.previous
            for key in keys:
                old_changed = any(
                    not math.isclose(value, _at(times, data[key], t), rel_tol=0.005, abs_tol=1e-5)
                    for t, value in zip(prior["time"], prior[key]) if t <= self.last_time
                )
                new_changed = any(
                    not math.isclose(value, _at(prior["time"], prior[key], t), rel_tol=0.005, abs_tol=1e-5)
                    for t, value in zip(times, data[key]) if t <= self.last_time
                )
                if old_changed or new_changed:
                    self._uncertain("Electrical replay prefix changed; timing is inconclusive.")
                    break
        p = self.parameters

        def states(moment):
            rail = _at(times, data["v(3V3)"], moment)
            en = _at(times, data["v(EN)"], moment)
            power = rail >= p["brownout"]
            return power, not power or en < p["enable_high"] * rail

        power, reset = states(time_s)
        moments = [self.last_time, *(t for t in times if self.last_time < t < time_s), time_s]
        states_in_interval = [states(moment) for moment in moments]
        if any(sum(a[index] != b[index] for a, b in itertools.pairwise(states_in_interval)) > 1
               for index in (0, 1)):
            self._uncertain("Power or EN excursion occurred between samples; timing is inconclusive.")
            power, reset = False, True
        pins = dict(self.drives)
        if self.command is not None:
            pins["27"] = int(time_s >= self.command)
            current = abs(_at(times, data["i(Vloop_door)"], time_s))
            pins["32"] = int(current >= p["fixture_v"] / (2 * (p["fixture_r"] + p["contact_r"])))
        self.previous, self.last_time = data, time_s
        return {"time_s": time_s, "pins": pins, "power": power, "reset": reset}


def run_coupled(design: dict, settings: dict, firmware, *, duration_s: float, step_s: float,
                command_s: float | None = None) -> dict:
    """Run a bounded nominal-corner simulation, never a hardware qualification."""
    for value in (duration_s, step_s):
        if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
            raise ValueError("Invalid coupling time budget")
    if step_s > duration_s or duration_s >= 60 or step_s < 1e-9:
        raise ValueError("Coupling time or replay budget exceeded")
    duration_ns, step_ns = round(duration_s * 1e9), round(step_s * 1e9)
    steps = (duration_ns + step_ns - 1) // step_ns
    if (steps > _MAX_STEPS or duration_s * steps > _MAX_REPLAY_SECONDS
            or any(abs(value * 1e9 - round(value * 1e9)) > 1e-5 for value in (duration_s, step_s))):
        raise ValueError("Coupling time or replay budget exceeded")
    if command_s is not None and (type(command_s) not in (float, int) or not math.isfinite(command_s)
                                  or not 0 <= command_s <= duration_s):
        raise ValueError("Invalid fixture command time")
    expected_inputs = {27, 32} if command_s is not None else set()
    if firmware.inputs != expected_inputs or firmware.outputs != set(map(int, _PINS)) - expected_inputs:
        raise ValueError("Firmware GPIO directions do not match fixture mapping")
    from tracecad import lab

    if lab.circuit_model(design) is not lab.GARAGE:
        raise ValueError("Garage circuit or pad mapping does not match the model")
    settings = GarageSettings.model_validate(settings).model_dump()
    if settings["scenario"] in ("sweep", "crash") or settings["fault"] != "none":
        raise ValueError("Unsupported garage coupling scenario or fault")
    electrical = _GarageElectrical(design, settings, duration_s, command_s)
    initial_pins = {pin: (0 if int(pin) in expected_inputs else "X") for pin in _PINS}
    scenario = {
        "target": firmware.target, "image_sha256": firmware.image_sha256,
        "pins": list(_PINS), "duration_s": duration_s, "step_s": step_s,
        "initial_inputs": {"pins": initial_pins, "power": False, "reset": True},
        "required_capabilities": {"firmware": [], "electrical": []},
    }
    result = couple(firmware, electrical, scenario)
    result["qualifying"] = False
    result["target"] = firmware.target
    result["image_sha256"] = firmware.image_sha256
    result["boot_resets_ns"] = list(getattr(firmware, "boot_resets", ()))
    skew = getattr(firmware, "max_boot_skew_ns", 0)
    if skew:
        electrical._uncertain(f"Guest timings shifted by up to {skew} ns from boot reset; timing is inconclusive.")
    result["limitations"].extend([
        "Nominal-corner behavioral simulation is nonqualifying, not a physical measurement.",
        f"Feedback is sampled with up to {step_s:g} s plus emulator scheduling latency.",
        "GPIO27 command and GPIO32 door-contact feedback, when enabled, are fixture-only and not board wiring.",
        "Contact feedback uses an assumed midpoint fixture-current threshold.",
        "Power and EN feedback use simplified nominal thresholds, without hysteresis or brownout timing.",
    ])
    result["limitations"].extend(electrical.limitations)
    result["status"] = "inconclusive" if electrical.limitations else "simulated"
    return result
