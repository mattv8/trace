"""Conservative MCU inventory based on reviewed component identities and pads."""

import re

from pydantic import ValidationError

from tracecad.engine import NonProgrammable, source_url

EMULATOR_PARTS = {
    "ESP32-MINI-1-N4": {
        "target": "esp32-mini-1-n4",
        "emulator": "qemu-esp32",
        "chip": "esp32",
        "pads": {
            "36": "4", "37": "5", "38": "6", "39": "7", "34": "9", "35": "10",
            "32": "11", "33": "12", "25": "13", "26": "14", "27": "15", "14": "16",
            "12": "17", "13": "18", "15": "19", "2": "20", "0": "21", "4": "22",
            "9": "25", "10": "26", "5": "29", "18": "30", "23": "31", "19": "32",
            "22": "33", "21": "34", "3": "35", "1": "36",
        },
    },
    "TINYPICO": {
        "target": "tinypico",
        "emulator": "qemu-esp32",
        "chip": "esp32",
        "pads": {gpio: f"GPIO{gpio}" for gpio in (
            "23", "19", "18", "5", "22", "21", "32", "33", "4", "14", "15", "27", "26", "25"
        )},
    },
}
SUPPORTED_TARGETS = tuple(part["target"] for part in EMULATOR_PARTS.values())


def _classification_issue(component: dict) -> str | None:
    try:
        statement = NonProgrammable.model_validate(component["non_programmable"])
    except (KeyError, ValidationError):
        return "Invalid non-programmable classification; provide MPN, reason and datasheet or catalog source"
    mpn = component.get("mpn") or ""
    if not mpn.strip():
        return "Component MPN is required for non-programmable classification"
    if mpn.strip().upper() in EMULATOR_PARTS:
        return "Recognised microcontroller cannot be declared non-programmable"
    if statement.mpn.strip().upper() != mpn.strip().upper():
        return "Non-programmable classification MPN does not match component MPN"
    if component.get("mcu") is not None:
        return "MCU and non-programmable classifications cannot both be set"
    return None


def non_programmable(design: dict) -> list[dict]:
    """Return accepted design statements for reviewer inspection."""
    return sorted(
        ({"ref": part["ref"], **part["non_programmable"]}
         for part in design.get("components", [])
         if part.get("non_programmable") is not None and _classification_issue(part) is None),
        key=lambda part: part["ref"],
    )


def inventory(design: dict) -> list[dict]:
    """Return sorted programmable and unclassified ICs, with blocking issues."""
    rows = []
    for component in design.get("components", []):
        ref = component.get("ref", "")
        mpn = component.get("mpn") or component.get("value", "")
        identity = mpn.strip().upper()
        metadata = component.get("mcu")
        known_part = EMULATOR_PARTS.get(identity)
        known_target = known_part["target"] if known_part else None
        classification = component.get("non_programmable")
        classification_issue = _classification_issue(component) if classification is not None else None
        if classification is not None and classification_issue is None:
            continue
        library = component.get("footprint", "").partition(":")[0]
        chip_package = (library.lower().startswith("package_")
                        and not re.fullmatch(r"[QD][0-9]+", ref.upper()))
        if (classification is None and metadata is None and known_target is None and not ref.upper().startswith(("U", "IC"))
                and "module" not in library.lower() and not chip_package):
            continue

        target = metadata.get("target", "") if metadata is not None else known_target or "unsupported"
        issues = []
        if classification_issue:
            issues.append(classification_issue)
        elif metadata is None and known_target is None:
            issues.append("Look up the part in the manufacturer's datasheet or a supplier or KiCad catalog, "
                          "then declare mcu or non_programmable with mpn, reason and source")
        if metadata is not None and (not isinstance(target, str) or not target.strip()):
            issues.append("MCU target is required")
            target = "unsupported"
        if metadata is not None and not (component.get("mpn") or "").strip():
            issues.append("Exact MCU MPN is required")
        if metadata is not None and (known_part is None or metadata.get("source") is not None):
            try:
                source = metadata.get("source")
                if not isinstance(source, str) or len(source) > 1024:
                    raise ValueError("source required")
                source_url(source)
            except ValueError:
                issues.append("MCU requires an HTTPS datasheet or catalog source")
        if target in SUPPORTED_TARGETS and target != known_target:
            issues.append("Component identity and target lack a reviewed mapping")
        reviewed_pads = known_part["pads"] if known_part and target == known_target else {}
        pads = metadata.get("pads", {}) if metadata is not None else reviewed_pads
        if metadata is not None and not pads:
            issues.append("MCU pad mapping is empty")
        if len(set(pads.values())) != len(pads):
            issues.append("MCU GPIO pads must be unique")
        pins = {}
        for gpio, pad in pads.items():
            if not isinstance(gpio, str) or not re.fullmatch(r"0|[1-9][0-9]*", gpio):
                issues.append(f"GPIO {gpio} is not a canonical decimal number")
                continue
            if target in SUPPORTED_TARGETS and reviewed_pads.get(gpio) != pad:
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
        if not required:
            required.add("functional")
        rows.append({
            "ref": ref, "target": target, "mpn": mpn, "pins": pins,
            "required": sorted(required), "issues": issues,
        })
    return sorted(rows, key=lambda row: row["ref"])


def esp32_with_pins(design: dict, gpios) -> dict | None:
    """The design's only supported ESP32, without issues, when every GPIO in `gpios` is connected to it."""
    supported = [row for row in inventory(design) if row["target"] in SUPPORTED_TARGETS]
    if len(supported) != 1 or supported[0]["issues"]:
        return None
    row = supported[0]
    return row if all(str(gpio) in row["pins"] for gpio in gpios) else None
