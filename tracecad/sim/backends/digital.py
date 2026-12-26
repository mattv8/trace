"""Bounded four-state, event-driven digital simulation."""

import heapq
import math
from collections import defaultdict
from collections.abc import Callable

LIMIT = 10_000
_REACH_EVERY = 256  # Moments between two reports of the place.
LEVELS = {"0", "1", "X", "Z"}
ENCODED = {"0": 0, "1": 1, "X": -1, "Z": -2}
ROLES = {
    "not": ("a", "out"), "and": ("a", "b", "out"),
    "or": ("a", "b", "out"), "xor": ("a", "b", "out"),
    "dff": ("d", "clk", "reset", "out"), "open_drain": ("a", "out"),
    "tristate": ("a", "b", "out"),
}


class TooLong(ValueError):
    """More steps or waiting events than a run may have that nobody watches."""


def _number(value, minimum=0, inclusive=True):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("Invalid digital number")
    if value < minimum or (not inclusive and value == minimum):
        raise ValueError("Invalid digital number")
    return float(value)


def _resolve(drivers):
    active = set(drivers) - {"Z"}
    return next(iter(active)) if len(active) == 1 else ("Z" if not active else "X")


def _logic(kind, a, b="X"):
    a = "X" if a == "Z" else a
    b = "X" if b == "Z" else b
    if kind == "not":
        return {"0": "1", "1": "0"}.get(a, "X")
    if kind == "open_drain":
        return {"0": "0", "1": "Z"}.get(a, "X")
    if kind == "tristate":
        return "Z" if b == "0" else (a if b == "1" else "X")
    if kind == "and":
        return "0" if "0" in (a, b) else ("1" if a == b == "1" else "X")
    if kind == "or":
        return "1" if "1" in (a, b) else ("0" if a == b == "0" else "X")
    return str(int(a != b)) if a in "01" and b in "01" else "X"


def _prepare(design, bench, corner):
    if (corner.get("faults") or corner.get("parameters") or corner.get("sources")
            or corner.get("temperature_c") is not None):
        raise ValueError("Digital corners with overrides are unsupported")
    spec = bench.get("digital")
    if not isinstance(spec, dict) or not isinstance(spec.get("gates"), list) or not isinstance(spec.get("events"), list):
        raise ValueError("Invalid digital specification")  # noqa: TRY004
    duration = _number(bench.get("duration_s"), inclusive=False)
    if len(spec["gates"]) > LIMIT or len(spec["events"]) > LIMIT:
        raise ValueError("Digital simulation limit exceeded")
    components = {c["ref"]: c for c in design.get("components", [])}
    bindings = design.get("simulation_spec", {}).get("bindings", {})
    gates = {}
    for gate in spec["gates"]:
        ref, kind = gate["ref"], gate["kind"]
        if not isinstance(ref, str) or not ref or ref.startswith("@") or ref in gates or kind not in ROLES:
            raise ValueError("Invalid digital gate")
        binding, component = bindings[ref], components[ref]
        if binding["model"] != "digital":
            raise ValueError("Digital gate requires a digital binding")
        if set(binding["pin_map"]) - set(ROLES[kind]) - {"vp", "vn"}:
            raise ValueError("Unsupported digital pin role")
        pins = {role: component["pins"][binding["pin_map"][role]] for role in ROLES[kind]}
        if any(not isinstance(net, str) or not net for net in pins.values()):
            raise ValueError("Invalid digital net")
        delay = _number(gate["delay_s"], inclusive=False)
        _number(gate["resistance_ohm"], inclusive=False)
        vil, vih = gate["vil"], gate["vih"]
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in (vil, vih)) or vil >= vih:
            raise ValueError("Invalid digital thresholds")
        gates[ref] = {"kind": kind, "pins": pins, "delay": delay,
                      "setup": _number(gate.get("setup_s", 0)),
                      "hold": _number(gate.get("hold_s", 0))}
    for probe in bench.get("probes", []):
        if probe.get("kind") != "logic" or not isinstance(probe.get("net"), str) or not probe["net"]:
            raise ValueError("Digital analysis requires logic probes")
        if not isinstance(probe["id"], str) or not probe["id"]:
            raise ValueError("Invalid digital probe")
    seen = set()
    for item in spec["events"]:
        time = _number(item["time_s"])
        net, level = item["net"], item["level"]
        if not isinstance(net, str) or not net or level not in LEVELS or time > duration:
            raise ValueError("Invalid digital event")
        if (net, time) in seen:
            raise ValueError("Duplicate digital stimulus")
        seen.add((net, time))
    return spec, duration, dict(sorted(gates.items()))


def validate(design: dict, bench: dict, corner: dict) -> None:
    """Validate a digital request without simulating it."""
    try:
        _prepare(design, bench, corner)
    except (KeyError, TypeError, OverflowError, AttributeError):
        raise ValueError("Invalid digital simulation request") from None


def run(design: dict, bench: dict, corner: dict, reach: Callable[[float], None] | None = None) -> dict:
    """Simulate logic levels; X and Z are encoded as -1 and -2.

    A run that tells `reach` its place may take any number of steps. It keeps the first events only.
    """
    try:
        return _run(design, bench, corner, reach)
    except (KeyError, TypeError, OverflowError, AttributeError):
        raise ValueError("Invalid digital simulation request") from None


def _run(design, bench, corner, reach):
    spec, duration, gates = _prepare(design, bench, corner)
    queue = []
    sequence = 0
    drivers = defaultdict(dict)
    state = {ref: {"last_d": -math.inf, "edge": -math.inf, "generation": 0}
             for ref in gates}

    def schedule(time, driver, net, level, generation=None):
        nonlocal sequence
        if not math.isfinite(time):
            raise ValueError("Invalid digital event time")
        if time > duration:
            return
        if len(queue) >= LIMIT and not reach:
            raise TooLong("Digital event queue limit exceeded")
        heapq.heappush(queue, (time, sequence, driver, net, level, generation))
        sequence += 1

    for ref, gate in gates.items():
        drivers[gate["pins"]["out"]][ref] = "X"
    for item in spec["events"]:
        schedule(item["time_s"], "@stimulus", item["net"], item["level"])
    schedule(0, "@clock", "", "Z")
    schedule(duration, "@clock", "", "Z")
    nets = {net for gate in gates.values() for net in gate["pins"].values()}
    nets.update(p["net"] for p in bench.get("probes", []))
    nets.update(e["net"] for e in spec["events"])
    resolved = {net: _resolve(drivers[net].values()) for net in nets}
    x, events, happened = [], [], 0
    probes = bench.get("probes", [])
    traces = [{"name": probe["id"], "unit": "", "values": []} for probe in probes]
    steps = 0
    while queue:
        time = queue[0][0]
        batch = []
        while queue and queue[0][0] == time:
            batch.append(heapq.heappop(queue))
        steps += len(batch)
        if steps > LIMIT and not reach:
            raise TooLong("Digital event step limit exceeded")
        if reach and len(x) % _REACH_EVERY == 0:
            reach(time)
        old = {}
        for _, _, driver, net, level, generation in batch:
            if driver == "@clock":
                continue
            if generation is not None and generation != state[driver]["generation"]:
                continue
            old.setdefault(net, resolved[net])
            drivers[net][driver] = level
        for net in old:
            resolved[net] = _resolve(drivers[net].values())
        changed = {net for net in old if old[net] != resolved[net]}
        happened += len(changed)
        for net in sorted(changed)[:max(0, LIMIT - len(events))]:
            events.append({"net": net, "time_s": time, "level": resolved[net]})
        for ref, gate in gates.items():
            pins, kind = gate["pins"], gate["kind"]
            if kind == "dff":
                if time != 0 and not any(pins[role] in changed for role in ("d", "clk", "reset")):
                    continue
                memory = state[ref]
                d, clk, reset = (resolved[pins[role]] for role in ("d", "clk", "reset"))
                if pins["d"] in changed:
                    memory["last_d"] = time
                rising = old.get(pins["clk"], clk) == "0" and clk == "1"
                hold_violation = pins["d"] in changed and 0 <= time - memory["edge"] < gate["hold"]
                if reset == "1":
                    if time != 0 and pins["reset"] not in changed:
                        continue
                    result = "0"
                elif reset != "0" or hold_violation:
                    if reset != "0" and time != 0 and pins["reset"] not in changed and not rising:
                        continue
                    result = "X"
                elif rising:
                    result = d if d in ("0", "1") and time - memory["last_d"] >= gate["setup"] else "X"
                else:
                    continue
                if rising:
                    memory["edge"] = time
                memory["generation"] += 1
                schedule(time + gate["delay"], ref, pins["out"], result, memory["generation"])
            elif time == 0 or any(pins[role] in changed for role in ROLES[kind] if role != "out"):
                result = _logic(kind, resolved[pins["a"]], resolved[pins["b"]] if "b" in pins else "X")
                schedule(time + gate["delay"], ref, pins["out"], result)
        x.append(time)
        for probe, trace in zip(probes, traces, strict=True):
            trace["values"].append(ENCODED[resolved[probe["net"]]])
    left_out = [f"This report keeps the first {LIMIT:,} of {happened:,} events. The checks use all of them."] if happened > LIMIT else []
    return {"axis": "s", "x": x, "traces": traces, "engine": "digital", "version": "1",
            "limitations": ["Four-state logic uses ideal event timing; analog effects are not simulated.",
                            "X and Z encode unknown and undriven levels as -1 and -2.", *left_out],
            "events": events}
