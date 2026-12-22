"""Conservative checks and evidence for the garage controller example."""

import re
import shutil
import subprocess
import unicodedata
from collections import Counter

_CATALOG = (
    {"mpn": "ESP32-MINI-1-N4", "manufacturer": "Espressif", "source": "Espressif", "description": "Wi-Fi and Bluetooth module"},
    {"mpn": "AQY212S", "manufacturer": "Panasonic", "source": "Panasonic", "description": "PhotoMOS relay"},
    {"mpn": "LMR36510", "manufacturer": "Texas Instruments", "source": "Texas Instruments", "description": "Buck converter"},
    {"mpn": "CP2102N", "manufacturer": "Silicon Labs", "source": "Silicon Labs", "description": "USB to UART bridge"},
)
_CHANNELS = (("K1", "DOOR", "GPIO25"), ("K2", "LIGHT", "GPIO27"), ("K3", "LOCK", "GPIO32"))
_SUPPLY_V = 3.3
_FORWARD_V = 1.2
_RESISTANCE_OHM = 220
CONTACTS_EVIDENCE_ID = "contacts"
# Panasonic catalog ASCTB136E 202306, pp. 1–2: AQY212S load ratings.
CONTACTS_MAX_VOLTAGE_V = 48
CONTACTS_MAX_CURRENT_A = 0.5
ASSUMPTION_EVIDENCE = {
    CONTACTS_EVIDENCE_ID: ("external load voltage/current versus PhotoMOS output ratings", {"measurement"}),
    "led-drive": ("LED forward voltage and GPIO drive capability", {"calculation", "datasheet"}),
    "component-values": ("component values and ratings", {"datasheet", "decision"}),
    "isolation": ("physical isolation between logic and contact circuits", {"decision"}),
}


_CONTACT_READING = re.compile(
    r"""(?<!\w)(?P<number>\S*?\d\S*?|[\(\[\{"'“‘/;:,]*[+-]?(?i:nan|infinity|inf))\s*"""
    r"(?P<unit>(?i:[kmgmunpµμ]?[va](?:dc|ac|rms|pk|pp|peak)?|volts?|amps?|amperes?|"
    r"(?:milli|kilo|micro|mega)(?:volt|amp)\w*))(?!\w)"
)
_CONTACT_DECIMAL = re.compile(r"\d+(?:\.\d+)?")
_CONTACT_GROUP_PREFIX = re.compile(r"(?<!\S)\d+\s+$")
_CONTACT_THOUSANDS_COMMA = re.compile(r"\d,\s*$")
_CONTACT_THREE_DIGIT_INTEGER = re.compile(r"\d{3}(?:\.\d+)?")
_CONTACT_OPENING = """([{"'“‘/;:,"""
_CONTACT_FORMAT_ISSUE = "measurement must state voltage and current as plain decimal numbers in V, mA or A"


def _is_split_thousands(number: str, before: str) -> bool:
    """A 3-digit integer part after `digit,` is a thousands group split by a space."""
    return bool(_CONTACT_THREE_DIGIT_INTEGER.fullmatch(number) and _CONTACT_THOUSANDS_COMMA.search(before))


def _contacts_measurement_issue(text: str) -> str | None:
    text = unicodedata.normalize("NFKC", text)
    voltages, currents = [], []
    for match in _CONTACT_READING.finditer(text):
        number, unit = match["number"].lstrip(_CONTACT_OPENING), match["unit"]
        before = text[:match.start()]
        if (unit not in {"V", "mA", "A"} or not _CONTACT_DECIMAL.fullmatch(number)
                or _CONTACT_GROUP_PREFIX.search(before) or _is_split_thousands(number, before)):
            return _CONTACT_FORMAT_ISSUE
        value = float(number)
        if unit == "V":
            voltages.append(value)
        else:
            currents.append(value / 1000 if unit == "mA" else value)
    if not voltages or not currents:
        return "measurement must state voltage and current"
    exceeded = []
    if max(voltages) > CONTACTS_MAX_VOLTAGE_V:
        exceeded.append(f"{CONTACTS_MAX_VOLTAGE_V} V voltage limit exceeded")
    if max(currents) > CONTACTS_MAX_CURRENT_A:
        exceeded.append(f"{CONTACTS_MAX_CURRENT_A} A current limit exceeded")
    return "; ".join(exceeded) or None


def search(query: str) -> list[dict]:
    """Search the embedded illustrative catalog, not live stock or pricing."""
    needle = query.casefold()
    return [dict(item) for item in _CATALOG if any(needle in value.casefold() for value in item.values())]


def _ohms(value: object) -> float | None:
    text = str(value).strip().casefold().replace("Ω", "ohm").replace(" ", "")
    match = re.fullmatch(r"(\d+(?:\.\d+)?)(r|k|m)?(?:ohms?)?", text)
    if not match:
        return None
    return float(match[1]) * {None: 1, "r": 1, "k": 1000, "m": 1000000}[match[2]]


def _connections(components: list[dict], net: str) -> list[tuple[str, str]]:
    return [
        (str(component.get("ref", "")), str(pin))
        for component in components
        for pin, connected in component.get("pins", {}).items()
        if connected == net
    ]


def _resistors_between(components: list[dict], net_a: str, net_b: str, ohms: float) -> list[dict]:
    return [
        component for component in components
        if str(component.get("ref", "")).upper().startswith("R")
        and _ohms(component.get("value")) == ohms
        and len(component.get("pins", {})) == 2
        and Counter(component["pins"].values()) == Counter((net_a, net_b))
    ]


def _channel_errors(components: list[dict], ref: str, name: str, gpio: str) -> list[str]:
    relays = [component for component in components if component.get("ref") == ref]
    if len(relays) != 1:
        return ["relay must occur exactly once"]
    relay = relays[0]
    if "AQY212S" not in (str(relay.get("mpn", "")).upper(), str(relay.get("value", "")).upper()):
        return ["relay must be an AQY212S"]
    pins = relay.get("pins", {})
    errors = []
    if pins.get("2") != "GND":
        errors.append("pin 2 must connect to GND")
    for pin, suffix in (("3", "A"), ("4", "B")):
        net = f"{name}_{suffix}"
        if pins.get(pin) != net:
            errors.append(f"pin {pin} must connect to {net}")
        connections = _connections(components, net)
        connector_pins = [connection for connection in connections if connection[0] == "J2"]
        if len(connections) != 2 or (ref, pin) not in connections or len(connector_pins) != 1:
            errors.append(f"{net} must connect only to {ref} pin {pin} and one J2 pin")
    led = pins.get("1")
    series = _resistors_between(components, led, gpio, _RESISTANCE_OHM) if led and led != gpio else []
    if len(series) != 1:
        errors.append(f"pin 1 requires one 220 ohm series resistor to {gpio}")
    elif Counter(_connections(components, led)) != Counter(((ref, "1"), (series[0]["ref"], next(pin for pin, net in series[0]["pins"].items() if net == led)))):
        errors.append("relay LED node must connect only to the relay and series resistor")
    if len(_resistors_between(components, gpio, "GND", 10000)) != 1:
        errors.append(f"{gpio} requires one 10k pulldown to GND")
    return errors


ENGINEERING_REVIEW_ID = "engineering-review"


def engineering_review_valid(design: dict) -> bool:
    """A resolved decision with a non-empty source records the engineering review."""
    return any(
        entry.get("id") == ENGINEERING_REVIEW_ID
        and entry.get("category") == "decision"
        and entry.get("status") == "resolved"
        and str(entry.get("source") or "").strip()
        for entry in design.get("evidence", [])
    )


def validate(design: dict) -> list[dict]:
    """Check the specified example's connectivity without asserting load safety."""
    if design.get("name") != "garage-controller":
        if design.get("simulation_spec") is not None:
            # The general spec is qualified by its gate, which separately requires operator policy.
            if engineering_review_valid(design):
                return []
            return [{"severity": "warning", "code": "no_validation_profile", "message": "No engineering validation profile is available for this design."}]
        from .engine import SimulationTarget
        from .lab import _profile
        from .lab_spice import validate_network

        try:
            target = SimulationTarget.model_validate(design.get("simulation")).model_dump()
            profile, _, _ = _profile(design)
            validate_network(design, {**target, "mode": "tran"})
            if profile == "passive" and engineering_review_valid(design):
                return []
        except (ValueError, TypeError, KeyError):
            pass
        return [{"severity": "warning", "code": "no_validation_profile", "message": "No engineering validation profile is available for this design."}]
    from .evidence import PHYSICAL_ONLY

    components = design.get("components", [])
    findings = [
        {"severity": "error", "code": "channel_wiring", "ref": ref, "message": error}
        for ref, name, gpio in _CHANNELS
        for error in _channel_errors(components, ref, name, gpio)
    ]
    findings.extend(
        {
            "severity": "error", "code": "physical_only_evidence", "ref": identifier,
            "message": f"{identifier} can be resolved only by a measurement on the built board; "
                       "simulation, emulation, calculation and decisions do not resolve it.",
        }
        for identifier in sorted(PHYSICAL_ONLY)
        for entry in design.get("evidence", [])
        if entry.get("id") == identifier and entry.get("status") == "resolved"
        and entry.get("category") != "measurement"
    )
    if _connections(components, "GPIO26"):
        findings.append({"severity": "error", "code": "gpio26_used", "message": "GPIO26 must remain unused."})
    unverified = [
        f"{description} ({identifier})"
        for identifier, (description, categories) in ASSUMPTION_EVIDENCE.items()
        if not any(
            entry.get("id") == identifier and isinstance(entry.get("category"), str)
            and entry.get("category") in categories
            and entry.get("status") == "resolved"
            and isinstance(entry.get("source"), str) and entry["source"].strip()
            for entry in design.get("evidence", [])
        )
    ]
    contacts = next((
        entry for entry in design.get("evidence", [])
        if entry.get("id") == CONTACTS_EVIDENCE_ID and entry.get("category") == "measurement"
        and entry.get("status") == "resolved"
        and isinstance(entry.get("source"), str) and entry["source"].strip()
    ), None)
    if contacts is not None:
        issue = _contacts_measurement_issue(str(contacts.get("text") or ""))
        if issue:
            unverified.append(f"{ASSUMPTION_EVIDENCE[CONTACTS_EVIDENCE_ID][0]} (contacts): {issue}")
    if unverified:
        findings.append({
            "severity": "warning", "code": "unverified_assumptions",
            "message": f"Unverified assumptions: {', '.join(unverified)}; connectivity alone does not establish safety.",
        })
    return findings


def _simulate_currents(count: int) -> list[float] | None:
    executable = shutil.which("ngspice")
    if not executable:
        return None
    lines = ["Trace fixed LED-drive approximation"]
    for index in range(1, count + 1):
        lines.extend((f"V{index} {index} 0 {_SUPPLY_V - _FORWARD_V}", f"R{index} {index} 0 {_RESISTANCE_OHM}"))
    lines.extend((".control", "op", *(f"print i(v{index})" for index in range(1, count + 1)), "quit", ".endc", ".end"))
    try:
        result = subprocess.run(
            [executable, "-b"], input="\n".join(lines) + "\n", text=True,
            capture_output=True, timeout=5, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    currents = []
    for index in range(1, count + 1):
        match = re.search(rf"(?im)^\s*i\(v{index}\)\s*=\s*([-+0-9.eE]+)", result.stdout)
        if not match:
            return None
        try:
            current = abs(float(match[1]))
        except ValueError:
            return None
        if not 0 <= current < 1:
            return None
        currents.append(current)
    return currents


def simulate(design: dict) -> dict:
    """Calculate or simulate only channels whose expected topology is verified."""
    components = design.get("components", [])
    verified = [
        ref for ref, name, gpio in _CHANNELS
        if design.get("name") == "garage-controller" and not _channel_errors(components, ref, name, gpio)
    ]
    currents = _simulate_currents(len(verified)) if verified else None
    return {
        "status": "simulated" if currents is not None else "calculated" if verified else "unavailable",
        "channels": [
            {"ref": ref, "current_a": currents[index] if currents is not None else (_SUPPLY_V - _FORWARD_V) / _RESISTANCE_OHM}
            for index, ref in enumerate(verified)
        ],
        "assumptions": {
            "supply_voltage_v": _SUPPLY_V, "led_forward_voltage_v": _FORWARD_V,
            "series_resistance_ohm": _RESISTANCE_OHM,
            "note": "Ideal fixed-voltage LED approximation; actual LED, GPIO and load characteristics are unknown.",
        },
    }
