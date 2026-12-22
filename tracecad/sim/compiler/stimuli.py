"""Compile validated bench stimuli without embedding user-provided identifiers."""

import math
import re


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
        "sine": {"frequency_hz", "amplitude"},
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
            expression += f" SIN({_number(value)} {_number(source['amplitude'])} {_positive(source['frequency_hz'])})"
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


def _analysis(bench, names):
    analysis = bench["analysis"]
    if analysis == "op":
        return ".op"
    if analysis == "tran":
        step = _positive(bench["step_s"])
        duration = _positive(bench["duration_s"])
        if bench["step_s"] > bench["duration_s"]:
            raise ValueError("invalid transient interval")
        return f".tran {step} {duration} 0 {step}"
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
    resistances = corner.get("source_resistance_ohm", {})
    sources = bench.get("sources", [])
    ids = [source["id"] for source in sources]
    if len(set(ids)) != len(ids) or not (set(overrides) | set(resistances)) <= set(ids):
        raise ValueError("invalid source identifiers")
    for source in sources:
        positive, negative = _terminals(source, nodes)
        kind = source["kind"]
        prefix = "i" if kind == "current" else "v"
        counts[prefix] += 1
        name = f"{prefix}{counts[prefix]}"
        names[source["id"]] = name
        resistance = resistances.get(source["id"], source.get("resistance_ohm"))
        if resistance is not None and prefix == "i":
            raise ValueError("series resistance on current source is unsupported")
        expression = _source_expression(source, overrides.get(source["id"], source["value"]))
        if resistance is not None:
            internal = f"src{counts['v']}"
            lines.append(f"{name} {internal} {negative} {expression}")
            lines.append(f"rsrc{counts['v']} {internal} {positive} {_positive(resistance)}")
        else:
            if prefix == "v":
                a, b = root(positive), root(negative)
                if a == b:
                    raise ValueError("ideal voltage source loop")
                parents[a] = b
            lines.append(f"{name} {positive} {negative} {expression}")
    for index, load in enumerate(bench.get("loads", []), 1):
        positive, negative = _terminals(load, nodes)
        resistance, capacitance = load.get("resistance_ohm"), load.get("capacitance_f")
        if resistance is None and capacitance is None:
            raise ValueError("empty load")
        if resistance is not None:
            lines.append(f"rload{index} {positive} {negative} {_positive(resistance)}")
        if capacitance is not None:
            lines.append(f"cload{index} {positive} {negative} {_positive(capacitance)}")
    try:
        directive = _analysis(bench, names)
    except (KeyError, TypeError, OverflowError, ZeroDivisionError):
        raise ValueError("invalid analysis") from None
    return lines, names, directive
