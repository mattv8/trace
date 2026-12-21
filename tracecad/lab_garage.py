"""Bounded, illustrative behavioral model of the garage controller.

The caller is responsible for validating both the design and settings.
This is not an electrical simulation or a hardware safety assessment.
"""

import math
import shutil

from tracecad import lab_bridge

_CHANNELS = ("door", "light", "lock")
_PULSE_SPEC_MS = {"door": 250.0, "light": 250.0, "lock": 2200.0}
_BOOT_MS = 50.0
_COMMAND_MS = 100.0
_DISTURBANCE_START_MS = 200.0
_DISTURBANCE_END_MS = 350.0
_RESET_END_MS = 250.0


def _sample_times(pulses: dict[str, float]) -> list[float]:
    duration = max(500.0, _COMMAND_MS + max(pulses.values(), default=0) + 100)
    # A finite execution bound protects the synchronous API from long pulses.
    duration = min(duration, 60_000.0)
    points = {duration * index / 500 for index in range(501)}
    points.update((0.0, _BOOT_MS, _COMMAND_MS, _DISTURBANCE_START_MS,
                   _RESET_END_MS, _DISTURBANCE_END_MS))
    for length in pulses.values():
        end = _COMMAND_MS + length
        if 0 <= end <= duration:
            points.add(end)
            if length > 0:
                points.add(_COMMAND_MS + length / 2)
    return sorted(points)


def _power(accessory: float, usb: float, load_ma: float, settings: dict) -> dict:
    tolerance = settings["tolerance_pct"] / 100
    temperature = settings["temperature_c"]
    # Illustrative worst-direction parameter changes, not component limits.
    factor = max(0.0, 1 - 0.2 * tolerance - 0.0002 * abs(temperature - 25))
    fused = accessory if settings["fault"] != "open_fuse" else 0.0
    protected = max(0.0, fused - 0.3)
    buck = min(3.3 * factor, max(0.0, protected - 0.5)) if protected >= 4.2 else 0.0
    usb_rail = min(3.3 * factor, max(0.0, usb - 0.3))
    buck_selected = buck >= 3.0
    source = buck if buck_selected else usb_rail
    # Model output resistance and soft current limit; neither is a datasheet fit.
    limit = 1000.0 if buck_selected else 600.0
    rail = max(0.0, source - 0.0002 * load_ma - 0.003 * max(0.0, load_ma - limit))
    return {
        "ACC_IN": accessory, "ACC_FUSED": fused, "ACC_PROTECTED": protected,
        "BUCK_3V3": buck, "MUX_PR1": buck / 3,
        "USB_5V": usb, "USB_3V3": usb_rail, "3V3": rail,
        "BUCK selected": float(buck_selected), "Load current demand": load_ma,
    }


def _sample(settings: dict, accessory: float, usb: float,
            running: bool, active: str | None, solved_current: float | None = None) -> dict:
    base_load = settings["load_ma"]
    # Iterate supply and LED draw together rather than treating power as independent.
    current = 0.0
    for _ in range(12):
        power = _power(accessory, usb, base_load + current, settings)
        gpio = power["3V3"] if running and active else 0.0
        current = (solved_current if solved_current is not None and gpio else
                   max(0.0, (gpio - 1.2) / (220 * (1 + settings["tolerance_pct"] / 100)) * 1000))
        if settings["fault"] == "open_led":
            current = 0.0
    power = _power(accessory, usb, base_load + current, settings)
    power["MCU running"] = float(running)
    power["EN"] = power["3V3"]
    power["BOOT"] = power["3V3"]
    for channel in _CHANNELS:
        asserted = running and channel == active
        power[f"{channel.upper()} GPIO"] = power["3V3"] if asserted else 0.0
        power[f"{channel.upper()} LED current"] = current if asserted else 0.0
        power[f"{channel.upper()} contact"] = float(asserted and current >= 3.0)
    return power


def _simulate(settings: dict, pulses: dict[str, float], x: list[float],
              currents: list[float] | None) -> tuple[list[dict], list[dict]]:
    scenario = settings["scenario"]
    sweep = scenario == "sweep"
    records = []
    events = []
    last_state = None
    boot_since = None
    interrupted = False
    channel = scenario if scenario in _CHANNELS else "door" if scenario in ("crash", "reset", "brownout") else None
    for index, value in enumerate(x):
        time_ms = 500.0 if sweep else value
        accessory = value if sweep else settings["voltage"]
        usb = settings["usb_voltage"] if scenario in ("usb", "both") else 0.0
        if scenario == "usb" or (scenario == "brownout" and
                                  _DISTURBANCE_START_MS <= time_ms < _DISTURBANCE_END_MS):
            accessory = 0.0
        preliminary = _power(accessory, usb, settings["load_ma"], settings)
        held_reset = scenario == "reset" and _DISTURBANCE_START_MS <= time_ms < _RESET_END_MS
        crashed = scenario == "crash" and time_ms >= _DISTURBANCE_START_MS
        powered = preliminary["3V3"] >= 2.7 and not held_reset and not crashed
        if sweep:
            running = powered
        else:
            if not powered:
                boot_since = None
            elif boot_since is None:
                boot_since = time_ms
            running = boot_since is not None and time_ms - boot_since >= _BOOT_MS
        if not running and time_ms >= _COMMAND_MS:
            interrupted = True
        active = (channel if channel and not interrupted and _COMMAND_MS <= time_ms <
                  _COMMAND_MS + pulses.get(channel, 0.0) else None)
        record = _sample(settings, accessory, usb, running, active,
                         currents[index] if currents is not None else None)
        # Include LED load in the brownout decision and drop GPIO immediately.
        if running and record["3V3"] < 2.7:
            running = False
            boot_since = None
            interrupted = True
            record = _sample(settings, accessory, usb, False, None)
        if held_reset:
            record["EN"] = 0.0
        records.append(record)
        if not sweep and running != last_state:
            events.append({"time_ms": time_ms, "message": "MCU running" if running else "MCU reset or unavailable"})
            last_state = running
        if not sweep and index:
            for name in _CHANNELS:
                for kind in ("GPIO", "contact"):
                    key = f"{name.upper()} {kind}"
                    if bool(records[-2][key]) != bool(record[key]):
                        events.append({"time_ms": time_ms, "message": f"{key} {'on' if record[key] else 'off'}"})
    return records, events


def run_garage(design: dict, settings: dict, pulses: dict[str, float]) -> dict:
    """Return a bounded illustrative report for a caller-validated garage design."""
    scenario = settings["scenario"]
    sweep = scenario == "sweep"
    if sweep:
        voltage = settings["voltage"]
        x = [voltage * index / 200 for index in range(201)] if voltage else [0.0]
    else:
        x = _sample_times(pulses)
    channel = scenario if scenario in _CHANNELS else "door" if scenario in ("crash", "reset", "brownout") else None
    records, events = _simulate(settings, pulses, x, None)
    solver = "not attempted"
    gap = None
    if not sweep and channel and settings["fault"] != "open_led":
        if not shutil.which("ngspice"):
            solver = "unavailable"
        else:
            solver = "not converged"
            previous = [r[f"{channel.upper()} LED current"] for r in records]
            for _ in range(4):
                volts = [r[f"{channel.upper()} GPIO"] for r in records]
                try:
                    currents = lab_bridge.solve_led(x, volts, 220 * (1 + settings["tolerance_pct"] / 100))
                except ValueError:
                    currents = None
                if currents is None or len(currents) != len(x) or not all(map(math.isfinite, currents)):
                    solver = "failed"
                    break
                currents = [max(0.0, value) for value in currents]
                records, events = _simulate(settings, pulses, x, currents)
                gap = max(abs(a - b) for a, b in zip(currents, previous, strict=True))
                if gap < 0.01:
                    solver = "converged"
                    break
                previous = currents
    units = {name: ("mA" if "current" in name else "state" if
                    name.endswith("contact") or name in ("MCU running", "BUCK selected") else "V")
             for name in records[0]}
    checks = [
        {"name": "Physical operation and safety", "status": "unknown",
         "detail": "Relay contacts, real power sequencing, firmware and external load require measurement."},
        {"name": "Modeled supply", "status": "unknown",
         "detail": "Thresholds and load response are assumed, not component specifications."},
    ]
    if channel:
        closed = any(record[f"{channel.upper()} contact"] for record in records)
        checks.append({
            "name": "Modeled commanded contact",
            "status": "unknown" if solver in ("failed", "not converged") else "pass" if closed else "fail",
            "detail": "Behavioral threshold only; this does not establish physical contact operation.",
        })
        levels = [bool(record[f"{channel.upper()} GPIO"]) for record in records]
        starts = [x[i] for i in range(1, len(x)) if levels[i] and not levels[i - 1]]
        ends = [x[i] for i in range(1, len(x)) if levels[i - 1] and not levels[i]]
        width = ends[0] - starts[0] if len(starts) == len(ends) == 1 else None
        checks.append({
            "name": "Command pulse width",
            "status": "pass" if width == _PULSE_SPEC_MS[channel] else "fail",
            "detail": f"Observed {width} ms; supplied {pulses.get(channel, 0.0):g} ms; independent specification {_PULSE_SPEC_MS[channel]:g} ms.",
        })
    inactive_ok = all(
        not record[f"{name.upper()} GPIO"] and not record[f"{name.upper()} contact"]
        for record in records for name in _CHANNELS
        if name != channel or not record["MCU running"]
    )
    checks.append({"name": "Inactive outputs", "status": "pass" if inactive_ok else "fail",
                   "detail": "Behavioral GPIO and contacts only; not a physical safety assertion."})
    checks.append({"name": "LED solver convergence", "status": "unknown",
                   "detail": f"ngspice coupling: {solver}; last current iteration gap: {gap} mA (limit 0.01 mA). Behavioral coupling is not physical validation."})
    if not sweep and channel:
        events.append({"time_ms": x[-1], "message": f"LED solver {solver}; iteration gap {gap} mA"})
    return {
        "status": "partial", "engine": f"behavioral approximation; ngspice {solver}",
        "axis": "V" if sweep else "ms", "x": x,
        "traces": [{"name": name, "unit": units[name],
                    "values": [record[name] for record in records]} for name in records[0]],
        "checks": checks,
        "limitations": [
            "Behavioral power and contact estimates; no firmware execution or hardware validation. LED SPICE coupling is approximate when available.",
            (f"Illustrative worst-direction tolerance {settings['tolerance_pct']}% and temperature "
            f"{settings['temperature_c']} °C; 0.3 V diode/LDO drop, 1.2 V LED, "
            "220 ohm resistor, 3 mA contact threshold, 2.7 V reset and 50 ms boot are assumptions."),
            ("Buck input cutoff 4.2 V, priority threshold 3.0 V, output resistance and current limits "
            "are simplified; thermal, inrush, switching, hysteresis and backfeeding are not modeled."),
            "Load current demand is the configured constant load plus LED draw, not measured source current.",
            ("open_led applies to the commanded channel; crash forces GPIO low as an assumption, "
            "not a guarantee of firmware or hardware fail safety."),
            ("Time runs are limited to 60 s and 501 uniform samples plus transition points; "
            "short transients may be missed. Sweep is steady-state, not a dynamic ramp."),
        ],
        "events": events,
    }
