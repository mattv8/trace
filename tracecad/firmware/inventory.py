"""Conservative MCU inventory based on reviewed component identities and pads."""

import re

MINI_PADS = {
    "36": "4", "37": "5", "38": "6", "39": "7", "34": "9", "35": "10",
    "32": "11", "33": "12", "25": "13", "26": "14", "27": "15", "14": "16",
    "12": "17", "13": "18", "15": "19", "2": "20", "0": "21", "4": "22",
    "9": "25", "10": "26", "5": "29", "18": "30", "23": "31", "19": "32",
    "22": "33", "21": "34", "3": "35", "1": "36",
}
TINY_GPIO = {"23", "19", "18", "5", "22", "21", "32", "33", "4", "14", "15", "27", "26", "25"}
SUPPORTED_TARGETS = {"esp32-mini-1-n4", "tinypico"}
# Exact identities reviewed in the garage-controller pin-review evidence.
NON_MCUS = {
    "IDEAL OPAMP", "LMR36510ADDAR", "TPS2116DRLR", "CP2102N-A02-GQFN24",
    "AP2112K-3.3TRG1", "TLV803EA29DBZR",
}
GARAGE_REQUIREMENTS = {"pulses", "faults", "network", "ota"}
GARAGE_NETS = {"DOOR_A", "DOOR_B", "LIGHT_A", "LIGHT_B", "LOCK_A", "LOCK_B"}
MCU_HINTS = (
    "ESP32", "ESP8266", "STM32", "ATTINY", "ATMEGA", "RP2040", "RP2350", "NRF52", "TINYPICO",
    "MICROCONTROLLER", "MCU_",
)


def _garage_circuit(design: dict) -> bool:
    nets = {net for part in design.get("components", []) for net in part.get("pins", {}).values()}
    return design.get("name") == "garage-controller" or GARAGE_NETS <= nets


def inventory(design: dict) -> list[dict]:
    """Return sorted programmable and unclassified ICs, with blocking issues."""
    rows = []
    garage = _garage_circuit(design)
    for component in design.get("components", []):
        ref = component.get("ref", "")
        mpn = component.get("mpn") or component.get("value", "")
        identity = mpn.upper()
        metadata = component.get("mcu")
        known_target = {"ESP32-MINI-1-N4": "esp32-mini-1-n4", "TINYPICO": "tinypico"}.get(identity)
        if metadata is None and identity in NON_MCUS:
            continue
        hints = " ".join((identity, component.get("value", ""), component.get("footprint", ""))).upper()
        if (metadata is None and known_target is None and not ref.upper().startswith(("U", "IC"))
                and not any(hint in hints for hint in MCU_HINTS)):
            continue

        target = metadata.get("target", "") if metadata is not None else known_target or "unsupported"
        issues = []
        if metadata is None and known_target is None:
            issues.append("IC requires explicit programmable classification")
        if metadata is not None and (not isinstance(target, str) or not target.strip()):
            issues.append("MCU target is required")
            target = "unsupported"
        if metadata is not None and not (component.get("mpn") or "").strip():
            issues.append("Exact MCU MPN is required")
        if target in SUPPORTED_TARGETS and target != known_target:
            issues.append("Component identity and target lack a reviewed mapping")
        reviewed_pads = MINI_PADS if target == known_target == "esp32-mini-1-n4" else {}
        pads = metadata.get("pads", {}) if metadata is not None else reviewed_pads
        if metadata is not None and not pads:
            issues.append("MCU pad mapping is empty")
        if target == "tinypico" and metadata is None:
            issues.append("TinyPICO requires explicit GPIO-labelled pads")
        if len(set(pads.values())) != len(pads):
            issues.append("MCU GPIO pads must be unique")
        pins = {}
        for gpio, pad in pads.items():
            if not isinstance(gpio, str) or not re.fullmatch(r"0|[1-9][0-9]*", gpio):
                issues.append(f"GPIO {gpio} is not a canonical decimal number")
                continue
            if target == "tinypico" and (gpio not in TINY_GPIO or pad != f"GPIO{gpio}"):
                issues.append(f"GPIO {gpio} pad {pad} is not a reviewed TinyPICO header label")
                continue
            if target == "esp32-mini-1-n4" and reviewed_pads.get(gpio) != pad:
                issues.append(f"GPIO {gpio} pad {pad} is not reviewed for {target}")
                continue
            net = component.get("pins", {}).get(pad)
            if net:
                pins[gpio] = net
            elif metadata is not None:
                issues.append(f"GPIO {gpio} pad {pad} is not connected")
        if not pins:
            issues.append("No reviewed GPIO pads are connected")
        required = set(metadata.get("required", [])) if metadata is not None else set()
        if garage:
            required.update(GARAGE_REQUIREMENTS)
        if not required:
            required.add("functional")
        rows.append({
            "ref": ref, "target": target, "mpn": mpn, "pins": pins,
            "required": sorted(required), "issues": issues,
        })
    return sorted(rows, key=lambda row: row["ref"])
