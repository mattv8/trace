"""Conservative centerline DC model of a routed 3V3 feed to an ESP32.

This calculation, neither a measurement nor a DRC, applies `tracecad.sim.parasitics` to one net and destination.
"""

import math
from pathlib import Path

from tracecad.garage_characterization import Point, RouteIdentity, Series
from tracecad.sim.parasitics.layout import Layout, UnsupportedCopper
from tracecad.sim.parasitics.network import connect, potentials
from tracecad.sim.parasitics.stack import Stackup, checked

__all__ = ["Stackup", "feed_resistance"]

_NET = "3V3"


def feed_resistance(design: dict, board: Path, source: tuple[str, str],
                    destination: tuple[str, str], stack: Stackup) -> Series:
    """Extract an explicitly bounded 3V3 route, or reject unsupported copper."""
    stack = checked(stack)
    if (not isinstance(source, tuple) or not isinstance(destination, tuple)
            or len(source) != 2 or len(destination) != 2 or source == destination):
        raise ValueError("distinct pad endpoints required")
    parts = {p["ref"]: p for p in design["components"]}
    try:
        if (parts[source[0]]["pins"][source[1]] != _NET
                or parts[destination[0]]["pins"][destination[1]] != _NET
                or not parts[destination[0]]["mpn"].startswith("ESP32-MINI-1")):
            raise ValueError("endpoints must be 3V3 and destination ESP32")
    except KeyError:
        raise ValueError("missing endpoint") from None
    layout = Layout(design, board, stack)
    pads = layout.distinct_pads(_NET)
    if any(pad.drill for pad in pads.values()):
        raise ValueError(f"unsupported {_NET} pad")
    if not {source, destination} <= set(pads):
        raise ValueError("missing endpoints")
    try:
        layout.refuse_zones(_NET)
        network = connect(layout, _NET)
    except UnsupportedCopper:
        raise ValueError("unsupported arc or plane") from None
    start = network.pads[source]
    result = potentials(network.edges, network.pads[destination], [start])[start][0]
    if not math.isfinite(result) or result <= 0:
        raise ValueError("invalid equivalent resistance")
    description = (f"KiCad sha256:{layout.sha256}; endpoints {source} to {destination}; "
                   f"stack={sorted(stack.layers.items())!r}; resistivity={stack.resistivity_ohm_m!r} ohm m; "
                   f"temperature={stack.temperature_c!r} C; via plating={stack.via_plating_mm!r} mm; "
                   f"relative uncertainty={stack.relative_uncertainty!r}; ideal pads and centerline DC network "
                   "including full length of connected short bends; "
                   f"parity warnings: {layout.warnings!r}")
    return Series("feed_r", destination[0], parts[destination[0]]["mpn"], "ohm",
                  "calculation", description, "temperature_c", {},
                  (Point(stack.temperature_c, result, result * stack.relative_uncertainty),),
                  route=RouteIdentity(layout.sha256, source, destination))
