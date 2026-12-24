"""Resistance, inductance and capacitance of routed nets, extracted from a generated KiCad board."""

_FAMILY = "trace-parasitics-"
METHOD = f"{_FAMILY}4"  # Changes whenever extracted values or their meaning do.


def is_outdated(method: str) -> bool:
    """Whether an earlier version of this extractor made the values. Other origins have names of their own."""
    return method.startswith(_FAMILY) and method != METHOD
