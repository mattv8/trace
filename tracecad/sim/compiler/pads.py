"""Lower timed pin drivers whose output levels follow their supply rail."""

from itertools import pairwise

# Pin leakage. Without it a released pad on a capacitive net leaves the first solver iteration singular.
_LEAKAGE_OHM = 1e9


def _schedule(pad: dict, active: str) -> str:
    """The share of time the pad drives this level, with each edge starting at its event."""
    levels = [(state["time_s"], int(state["level"] == active)) for state in pad["states"]]
    points = [(0.0, levels[0][1])]
    for (_, before), (time, after) in pairwise(levels):
        if after != before:
            points.extend(((time, before), (time + pad["edge_s"], after)))
    if len(points) == 1:
        return str(points[0][1])
    return "PWL(" + " ".join(f"{time:.17g} {level}" for time, level in points) + ")"


def emit_pads(pads: list[dict], nodes: dict) -> list[str]:
    lines = []
    for index, pad in enumerate(pads):
        output = nodes[pad["net"]]
        ground = nodes[pad["return_net"]] if "return_net" in pad else "0"
        lines.append(f"rpad{index} {output} {ground} {_LEAKAGE_OHM:.17g}")
        for side, active, rail, resistance in (("hi", "1", nodes[pad["supply_net"]], pad["high_ohm"]),
                                               ("lo", "0", ground, pad["low_ohm"])):
            control = f"pad{side}{index}"
            lines += [f"v{control} {control} 0 {_schedule(pad, active)}",
                      f"b{control} {rail} {output} i=v({rail},{output})*v({control})/{resistance:.17g}"]
    return lines
