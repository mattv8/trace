"""Compile validated bench stimuli without embedding user-provided identifiers."""

import math
import re
from collections.abc import Iterator

from ..connectivity import Element
from ..devices import DEVICES

# The least voltage that breaks down an air gap of any width: Paschen minimum, NASA-HDBK-4007A table 1.
AIR_BREAKDOWN_V = 327
_BREAKDOWN_SLOPE_OHM = 1  # Numerical: how far the gap voltage rises with the current above the onset.
_DEFAULT_RELTOL = 1e-3  # Of ngspice, when a bench does not ask for another one.
# The solver stops when it needs a step below 1e-11 of the longest one. Single short events solved up to ten times this ratio.
_LONGEST_STEP = 5e8  # In units of the time in which a part decides.


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("invalid numeric stimulus value")
    return repr(value).removesuffix(".0")


def _positive(value):
    formatted = _number(value)
    if value <= 0:
        raise ValueError("expected positive stimulus value")
    return formatted


def _node(net, nodes):
    try:
        node = nodes[net]
    except (KeyError, TypeError):
        raise ValueError("unknown stimulus net") from None
    if not isinstance(node, str) or not re.fullmatch(r"[0-9]+", node):
        raise ValueError("invalid compiled node")
    return node


def _terminals(item, nodes):
    return _node(item["net"], nodes), _node(item["return_net"], nodes) if item.get("return_net") is not None else "0"


def _source_expression(source, value):
    kind = source["kind"]
    options = {"low", "delay_s", "rise_s", "fall_s", "width_s", "period_s", "frequency_hz", "amplitude", "points"}
    allowed = {
        "dc": set(), "current": set(),
        "pulse": {"low", "delay_s", "rise_s", "fall_s", "width_s", "period_s"},
        "sine": {"frequency_hz", "amplitude", "delay_s"},
        "pwl": {"points"},
    }
    if kind not in allowed or any(source.get(key) is not None for key in options - allowed[kind]):
        raise ValueError("unsupported source option")
    expression = "DC " + _number(value)
    if source.get("ac") is not None:
        expression += " AC " + _number(source["ac"])
    if kind == "pulse":
        try:
            low = _number(source["low"])
            delay, rise, fall = (source.get(key) or 0 for key in ("delay_s", "rise_s", "fall_s"))
            if min(delay, rise, fall) < 0:
                raise ValueError("negative pulse timing")
            width, period = source["width_s"], source["period_s"]
            _positive(width)
            _positive(period)
            if width + rise + fall > period:
                raise ValueError("pulse exceeds period")
            values = [low, _number(value), _number(delay), _number(rise), _number(fall),
                      _number(width), _number(period)]
        except (KeyError, TypeError):
            raise ValueError("invalid pulse") from None
        expression += " PULSE(" + " ".join(values) + ")"
    elif kind == "sine":
        try:
            delay = f" {_number(source['delay_s'])}" if source.get("delay_s") else ""
            expression += f" SIN({_number(value)} {_number(source['amplitude'])} {_positive(source['frequency_hz'])}{delay})"
        except KeyError:
            raise ValueError("sine requires amplitude and frequency") from None
    elif kind == "pwl":
        points = source.get("points")
        if not isinstance(points, list) or len(points) < 2:
            raise ValueError("pwl requires points")
        flattened = []
        previous = -1
        for point in points:
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                raise ValueError("invalid pwl point")
            time, level = point
            formatted_time = _number(time)
            if time < 0 or time <= previous:
                raise ValueError("pwl times must increase")
            previous = time
            flattened.extend((formatted_time, _number(level)))
        expression += " PWL(" + " ".join(flattened) + ")"
    return expression


def _closed_share(contact):
    """How closed the contact is over time: 0 open, 1 closed, linear during a transition."""
    transition = contact["transition_s"]
    levels = {0: 0}
    for closes, opens in contact["closed_s"]:
        # A contact that is closed from the start has no closing transition.
        levels |= {closes: 0, closes + transition: 1} if closes > 0 else {0: 1}
        levels |= {opens: 1, opens + transition: 0}
    return sorted(levels.items())


def _contact(index, contact, first, second):
    """A conductance that moves exponentially between open and closed.

    An open gap also breaks down. That path has the share of the conductance that the contact has lost, so a closed
    contact has none, and the current changes over without a dip.
    """
    gap = f"v({first},{second})"
    breakdown = _positive(contact.get("breakdown_v", AIR_BREAKDOWN_V))
    waveform = " ".join(f"{_number(time)} {level}" for time, level in _closed_share(contact))
    span = _number(math.log(contact["open_ohm"] / contact["closed_ohm"]))
    return [f"vcontact{index} contact{index} 0 PWL({waveform})",
            (f"bcontact{index} {first} {second} i={gap}*exp({span}*v(contact{index}))/{_positive(contact['open_ohm'])}"
             f"+(1-exp({span}*(v(contact{index})-1)))"
             f"*(max({gap}-{breakdown},0)-max(-{gap}-{breakdown},0))/{_BREAKDOWN_SLOPE_OHM}")]


def in_corner(source, corner):
    """The source with the lead impedance of this corner."""
    leads = {key: corner.get(f"source_{key}", {}) for key in ("resistance_ohm", "inductance_h")}
    return source | {key: values[source["id"]] for key, values in leads.items() if source["id"] in values}


def _lead(index, source, net):
    """The node a voltage source connects to, and the elements from there to its net.

    The order is resistance, inductance with its damping, contact.
    """
    node, lines = net, []
    if source.get("contact") is not None:
        lines = _contact(index, source["contact"], f"gap{index}", node)
        node = f"gap{index}"
    if source.get("inductance_h") is not None:
        inductance = [f"lsrc{index} lead{index} {node} {_positive(source['inductance_h'])}"]
        if source.get("damping_ohm") is not None:
            inductance.append(f"rdamp{index} lead{index} {node} {_positive(source['damping_ohm'])}")
        node, lines = f"lead{index}", inductance + lines
    if source.get("resistance_ohm") is not None:
        resistance = f"rsrc{index} src{index} {node} {_positive(source['resistance_ohm'])}"
        node, lines = f"src{index}", [resistance, *lines]
    return node, lines


def assumptions(bench, corner):
    """What the lowering of the sources leaves out, for the report."""
    notes = []
    for source in (in_corner(source, corner) for source in bench.get("sources", [])):
        name, contact = f"Source {source['id']}", source.get("contact")
        if source.get("inductance_h") is not None:
            notes.append(f"{name}: constant lead inductance without cable capacitance or skin effect.")
        if contact is not None:
            notes.append(f"{name}: the contact resistance changes exponentially during a transition. An open gap starts "
                         f"to conduct at {contact.get('breakdown_v', AIR_BREAKDOWN_V):g} V, an assumed clamp that rises "
                         "by 1 V per ampere; an arc at a lower voltage is not modelled.")
        if contact is not None and contact["closed_s"][0][0] > 0 and "initial_v" not in bench:
            notes.append(f"{name}: the contact starts open, but its leakage still charges unloaded nets before the run. "
                         "Set initial_v to start them discharged.")
    return notes


def requested_reltol(bench: dict) -> float:
    """The bench's own relative tolerance before any device tightens it."""
    value = (bench.get("solver") or {}).get("reltol")
    return _DEFAULT_RELTOL if value is None else value


def _heated(parts: list[Element]) -> Iterator[Element]:
    return (part for part in parts if "states" in part.manifest and hasattr(DEVICES.get(part.kind), "RELTOL"))


def effective_reltol(bench: dict, parts: list[Element]) -> float:
    """The requested relative tolerance capped by the heat states of a transient."""
    asked = requested_reltol(bench)
    if bench["analysis"] != "tran":
        return asked
    method = (bench.get("solver") or {}).get("method") or "trap"
    limits = (DEVICES[part.kind].RELTOL[method] for part in _heated(parts))
    return min(asked, min(limits, default=asked))


def tightened(bench: dict, parts: list[Element]) -> tuple[dict, list[str]]:
    """The bench with the solver tolerance that its heat states need, and a note if that differs from what it asked."""
    asked, reltol = requested_reltol(bench), effective_reltol(bench, parts)
    if asked == reltol:
        return bench, []
    needs = ", ".join(part.ref for part in _heated(parts))
    return {**bench, "solver": {**bench.get("solver", {}), "reltol": reltol}}, [
        f"Solver tolerance: {reltol:g} instead of {asked:g}, which the heat of {needs} needs."]


def coarse(bench: dict, decides: dict[str, float]) -> list[str]:
    """A note for each part that needs shorter steps than the solver can take beside the longest step of this bench."""
    if bench["analysis"] != "tran":
        return []
    longest = bench.get("solver", {}).get("max_step_s", bench["step_s"])
    return [f"{ref}: the solver may stop at a short event here, because {ref} decides within {within:.2g} s and a step may last "
            f"{longest:g} s. If it does, set max_step_s to {10 ** math.floor(math.log10(_LONGEST_STEP * within)):g} s or less."
            for ref, within in decides.items() if longest > _LONGEST_STEP * within]


_SOLVER_OPTIONS = {"method": "method", "reltol": "reltol", "abstol_a": "abstol", "vntol_v": "vntol"}


def _transient(bench):
    step, duration = _positive(bench["step_s"]), _positive(bench["duration_s"])
    if bench["step_s"] > bench["duration_s"]:
        raise ValueError("invalid transient interval")
    solver = bench.get("solver", {})
    largest_step = _positive(solver.get("max_step_s", bench["step_s"]))
    return f".tran {step} {duration} {_number(solver.get('record_from_s', 0))} {largest_step}"


def _with_options(directive, solver):
    options = " ".join(f"{option}={solver[key]}" for key, option in _SOLVER_OPTIONS.items() if key in solver)
    return f".options {options}\n{directive}" if options else directive


def _demand(index, load, nodes, scale):
    """A current demand that fades out smoothly below the load's knee voltage."""
    profile = load["current"]
    positive, negative = _terminals(load, nodes)
    voltage = f"v({positive},{negative})"
    knee = _positive(profile["knee_v"])
    share = f"min(max({voltage}/{knee},0),1)"
    waveform = {key: value for key, value in profile.items() if key not in ("knee_v", "power_v")}
    # A downstream converter keeps its input power, so its current rises as its supply falls.
    conversion = f"*{_positive(profile['power_v'])}/max({voltage},{knee})" if "power_v" in profile else ""
    return [f"vdemand{index} demand{index} 0 {_source_expression(waveform, profile['value'])}",
            (f"bdemand{index} {positive} {negative} "
             f"i={_number(scale)}*v(demand{index})*{share}^2*(3-2*{share}){conversion}")]


def _analysis(bench, names):
    analysis = bench["analysis"]
    if analysis == "op":
        return ".op"
    if analysis == "tran":
        return _transient(bench)
    if analysis in ("dc", "ac"):
        sweep = bench["sweep"]
        start, stop, points = sweep["start"], sweep["stop"], sweep["points"]
        start_text, stop_text = _number(start), _number(stop)
        if type(points) is not int or not 2 <= points <= 100000 or stop <= start:
            raise ValueError("invalid sweep")
        if analysis == "ac":
            if start <= 0 or sweep.get("source") is not None:
                raise ValueError("invalid ac sweep")
            return f".ac lin {points} {start_text} {stop_text}"
        if sweep.get("source") not in names:
            raise ValueError("unknown sweep source")
        step = _positive((stop - start) / (points - 1))
        return f".dc {names[sweep['source']]} {start_text} {stop_text} {step}"
    raise ValueError("unsupported analysis")


def emit(bench: dict, corner: dict, nodes: dict) -> tuple[list[str], dict[str, str], str]:
    """Emit independent elements and analysis using generated SPICE names."""
    lines, names, parents = [], {}, {}
    counts = {"v": 0, "i": 0}

    def root(node):
        parents.setdefault(node, node)
        while parents[node] != node:
            parents[node] = parents[parents[node]]
            node = parents[node]
        return node

    overrides = corner.get("sources", {})
    scales = corner.get("load_scale", {})
    sources = bench.get("sources", [])
    ids = [source["id"] for source in sources]
    changed = set(overrides).union(*(corner.get(key, {}) for key in ("source_resistance_ohm", "source_inductance_h")))
    if len(set(ids)) != len(ids) or not changed <= set(ids):
        raise ValueError("invalid source identifiers")
    for source in sources:
        positive, negative = _terminals(source, nodes)
        kind = source["kind"]
        prefix = "i" if kind == "current" else "v"
        counts[prefix] += 1
        name = f"{prefix}{counts[prefix]}"
        names[source["id"]] = name
        source = in_corner(source, corner)
        expression = _source_expression(source.get("wave", source), overrides.get(source["id"], source["value"]))
        start, lead = _lead(counts["v"], source, positive)
        if lead and prefix == "i":
            raise ValueError("a series lead on a current source is unsupported")
        # A lead inductance is a short circuit at the operating point.
        if prefix == "v" and source.get("resistance_ohm") is None and source.get("contact") is None:
            a, b = root(positive), root(negative)
            if a == b:
                raise ValueError("ideal voltage source loop")
            parents[a] = b
        lines += [f"{name} {start} {negative} {expression}", *lead]
    for index, load in enumerate(bench.get("loads", []), 1):
        positive, negative = _terminals(load, nodes)
        resistance, capacitance = load.get("resistance_ohm"), load.get("capacitance_f")
        scale = scales.get(load.get("id"), 1)
        if resistance is None and capacitance is None and load.get("current") is None:
            raise ValueError("empty load")
        if resistance is not None and scale:
            lines.append(f"rload{index} {positive} {negative} {_positive(resistance / scale)}")
        if capacitance is not None:
            lines.append(f"cload{index} {positive} {negative} {_positive(capacitance)}")
        if load.get("current") is not None:
            lines.extend(_demand(index, load, nodes, scale))
    try:
        directive = _with_options(_analysis(bench, names), bench.get("solver", {}))
    except (KeyError, TypeError, OverflowError, ZeroDivisionError):
        raise ValueError("invalid analysis") from None
    return lines, names, directive
