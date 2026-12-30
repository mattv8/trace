"""The range in which a design uses a packaged part, and the range checks that keep every run inside it.

A limit bounds the voltage from one terminal to another (`vdd-gnd`), a current that the model reports (`sink`), or the
temperature of a corner (`temperature_c`). The circuit checks voltages and currents at each time point that the solver
accepts, to the accuracy of the solver. A part with a fault, and the small signals of an `ac` analysis, are not checked.
"""

from .connectivity import Element
from .devices import DEVICES

TEMPERATURE = "temperature_c"
REFERENCE_C = 25.0  # Where the datasheet values of the packaged models hold. The solver itself would take 27 °C.

Limits = dict[str, list[float]]


def device_current_vector(observable: str, index: int) -> str:
    """Name the solver vector for a packaged device current."""
    return f"i(v{observable}z{index})"


def currents(manifest: dict) -> list[str]:
    """What this release of a packaged model reports, which can differ from the current one."""
    return manifest.get("currents", DEVICES[manifest["kind"]].CURRENTS)


def unknown_names(limits: Limits, manifest: dict) -> list[str]:
    """The limits that name neither a voltage between two terminals of this model nor a current that it reports."""
    def is_voltage(name: str) -> bool:
        first, _, second = name.partition("-")
        return first != second and {first, second} <= set(manifest["terminals"])

    return [name for name in limits if not is_voltage(name) and name != TEMPERATURE and name not in currents(manifest)]


def check_names(limits: Limits, manifest: dict) -> None:
    """Refuse limits that say nothing about this model, so that a typing error cannot leave a pin unchecked."""
    if manifest["kind"] not in DEVICES:
        raise ValueError("operating limits need a packaged model")
    if unknown := unknown_names(limits, manifest):
        raise ValueError(f"unknown operating limit: {unknown[0]}")


def keeps_temperature(limits: Limits, temperature_c: float | None) -> bool:
    """Whether a corner of this temperature stays inside the limits. None is a corner that names none."""
    low, high = limits.get(TEMPERATURE, (float("-inf"), float("inf")))
    actual = REFERENCE_C if temperature_c is None else temperature_c
    return low <= actual <= high


def circuit_temperature(parts: list[Element], corner: dict) -> float | None:
    """What to state for a run whose corner may name no temperature. None leaves it to the solver, as in every circuit
    without a temperature limit, so those keep their digests."""
    temperature = corner.get(TEMPERATURE)
    if temperature is not None:
        return temperature
    if any(TEMPERATURE in part.manifest.get("operating_limits", {}) for part in parts):
        return REFERENCE_C
    return None


def check_temperature(part: Element, corner: dict) -> None:
    """Few packaged models react to the temperature of a corner, so a run beyond the limits would look like a result."""
    limits = part.manifest.get("operating_limits", {})
    temperature = corner.get("temperature_c")
    if not keeps_temperature(limits, temperature):
        low, high = limits[TEMPERATURE]
        actual = REFERENCE_C if temperature is None else temperature
        raise ValueError(_refusal(part.ref, f"{actual:g} °C is outside", low, high, "°C"))


def range_checks(part: Element, index: int) -> list[dict]:
    """The stated voltages and currents of a part, for `lower_guards`. Their order does not depend on the design's."""
    limits = part.manifest.get("operating_limits")
    if not limits:
        return []  # A port has terminals, too, but no nodes.
    nodes = dict(zip(part.manifest["terminals"], part.nodes, strict=True))
    checks = []
    for name, (low, high) in sorted(limits.items()):
        if name == TEMPERATURE:
            continue
        if name in currents(part.manifest):
            quantity, what, unit = device_current_vector(name, index), f"the current {name} leaves", "A"
        else:
            quantity, what, unit = f"v({','.join(nodes[terminal] for terminal in name.split('-'))})", f"the voltage {name} leaves", "V"
        checks.append({"quantity": quantity, "range": (low, high), "message": _refusal(part.ref, what, low, high, unit)})
    return checks


def _refusal(ref: str, what: str, low: float, high: float, unit: str) -> str:
    return (f"OPERATING_LIMITS: {ref}: {what} its operating limits, {low:g} to {high:g} {unit}. "
            "The model is not characterized beyond them.")


def beyond(stated: Limits, reviewed: Limits) -> list[str]:
    """The reviewed limits that a design does not keep to, because it states wider ones or none."""
    return sorted(name for name, (low, high) in reviewed.items()
                  if name not in stated or stated[name][0] < low or stated[name][1] > high)
