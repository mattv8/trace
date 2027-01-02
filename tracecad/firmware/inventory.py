"""Conservative MCU inventory based on reviewed component identities and pads."""

import re

from pydantic import ValidationError

from tracecad.engine import NonProgrammable, source_url
from tracecad.firmware.pins import (
    RENODE_STM32F4,
    STM32F411_MPN,
    STM32F411_TARGET,
    STM32F411CEU6_PADS,
)
from tracecad.parts.fixed_function import fixed_function, names_other_part
from tracecad.parts.kicad import KICAD, Library
from tracecad.parts.models import SourceError
from tracecad.project_footprints import ProjectFootprint

_WROOM_PADS = {
    "36": "4", "39": "5", "34": "6", "35": "7", "32": "8", "33": "9", "25": "10",
    "26": "11", "27": "12", "14": "13", "12": "14", "13": "16", "15": "23", "2": "24",
    "0": "25", "4": "26", "16": "27", "17": "28", "5": "29", "18": "30", "19": "31",
    "21": "33", "3": "34", "1": "35", "22": "36", "23": "37",
}
_WROOM_FAMILIES = ("ESP32-WROOM-32E", "ESP32-WROOM-32UE")
_PSRAM_PARTS = {f"{family}-N{size}R2" for family in _WROOM_FAMILIES for size in (4, 8, 16)}

# u-blox UBX-17065507-R17 Figure 3 and Table 4: W106 swaps pads 5 and 7 vs W101/W102.
_NINA_W106_PADS = {
    "23": "1", "34": "2", "39": "3", "36": "4", "33": "5", "32": "7",
    "21": "8", "25": "16", "26": "17", "27": "18", "22": "20", "19": "21",
    "1": "22", "3": "23", "4": "24", "2": "25", "0": "27", "5": "28",
    "18": "29", "14": "31", "15": "32", "35": "34", "13": "35", "12": "36",
}

_C6_MPN = "ESP32-C6-MINI-1-N4"
_C6_FOOTPRINT = "RF_Module:ESP32-C6-MINI-1"
_STM32_FOOTPRINTS = frozenset({
    "Package_DFN_QFN:QFN-48-1EP_7x7mm_P0.5mm_EP5.6x5.6mm",
    "Package_QFP:UFQFPN-48-1EP_7x7mm_P0.5mm",
})

EMULATOR_PARTS = {
    "ESP32-MINI-1-N4": {
        "target": "esp32-mini-1-n4",
        "emulator": "qemu-esp32",
        "chip": "esp32",
        "flash_bytes": 4 * 1024 * 1024,
        "package": "u4wdh",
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
        "flash_bytes": 4 * 1024 * 1024,
        "package": "pico-d4",
        "pads": {gpio: f"GPIO{gpio}" for gpio in (
            "23", "19", "18", "5", "22", "21", "32", "33", "4", "14", "15", "27", "26", "25"
        )},
    },
    **{
        f"{family}-{grade}{size}": {
            "target": f"{family.lower()}-n{size}",
            "emulator": "qemu-esp32",
            "chip": "esp32",
            "flash_bytes": size * 1024 * 1024,
            "package": "d0wd-v3",
            "pads": _WROOM_PADS,
        }
        for family in _WROOM_FAMILIES
        for grade, size in (("N", 4), ("H", 4), ("N", 8), ("H", 8), ("N", 16))
    },
    **{
        f"NINA-W106-{code}{revision}": {
            "target": f"nina-w106-{code.lower()}",
            "emulator": "qemu-esp32",
            "chip": "esp32",
            "flash_bytes": size * 1024 * 1024,
            "package": "d0wd-v3",
            "pads": _NINA_W106_PADS,
        }
        for code, size, version in (("00B", 4, "-01"), ("10B", 8, "-00"))
        for revision in ("", version)
    },
    _C6_MPN: {
        "target": "esp32-c6-mini-1-n4",
        "emulator": "qemu-esp32c6",
        "chip": "esp32c6",
        "flash_bytes": 4 * 1024 * 1024,
        "package": "esp32c6fh4",
        # Espressif ESP32-C6-MINI-1 & MINI-1U datasheet, Table 3-1.
        "pads": {
            "0": "12", "1": "13", "2": "5", "3": "6", "4": "9", "5": "10",
            "6": "15", "7": "16", "8": "22", "9": "23", "12": "17", "13": "18",
            "14": "19", "15": "20", "16": "31", "17": "30", "18": "24", "19": "25",
            "20": "26", "21": "27", "22": "28", "23": "29",
        },
    },
    STM32F411_MPN: {
        "target": STM32F411_TARGET, "emulator": RENODE_STM32F4, "chip": "stm32f4",
        "flash_bytes": 524_288, "max_image_bytes": 4_194_304,
        "package": None, "pads": STM32F411CEU6_PADS,
    },
}
_TARGET_MODULES = {part["target"]: part for part in EMULATOR_PARTS.values()}
SUPPORTED_TARGETS = tuple(_TARGET_MODULES)


def target_module(target: str) -> dict | None:
    """Return the flash size and eFuse package for a target."""
    part = _TARGET_MODULES.get(target)
    return {key: part[key] for key in ("flash_bytes", "package")} if part else None


def target_emulator(target: str) -> str | None:
    """Return the reviewed emulator profile for a target, if there is one."""
    part = _TARGET_MODULES.get(target)
    return part["emulator"] if part else None


def target_max_image_bytes(target: str) -> int | None:
    part = _TARGET_MODULES.get(target)
    return part.get("max_image_bytes", part["flash_bytes"]) if part else None


def is_classic_esp32_target(target: str) -> bool:
    """Whether the target has a reviewed classic ESP32 emulator profile."""
    return target_emulator(target) == "qemu-esp32"


def _wroom_family(identity: str) -> str | None:
    return next((family for family in _WROOM_FAMILIES
                 if identity == family or identity.startswith(f"{family}-")), None)


def _is_wroom(identity: str) -> bool:
    return bool(re.match(r"ESP32(?:-[A-Z0-9]+)?-WROOM(?:-|$)", identity))


def _nina_family(identity: str) -> str | None:
    family = "NINA-W106"
    return family if identity == family or identity.startswith(f"{family}-") else None


def _is_nina_w106(identity: str) -> bool:
    return _nina_family(identity) is not None


def _is_c6_mini(identity: str) -> bool:
    return bool(re.match(r"ESP32-C6-MINI-1U?(?:-|$)", identity))


def _is_stm32f411(identity: str) -> bool:
    return identity.startswith("STM32F411")


def is_recognised_module(component: dict) -> bool:
    """Whether either identity names a recognised emulator part or module."""
    identities = ((component.get(key) or "").strip().upper() for key in ("mpn", "value"))
    return any(identity in EMULATOR_PARTS or _is_wroom(identity) or _is_nina_w106(identity)
               or _is_c6_mini(identity) or _is_stm32f411(identity)
               for identity in identities)


def is_microcontroller(component: dict) -> bool:
    """Whether a component is a microcontroller: declared as one, or a recognised module."""
    return component.get("mcu") is not None or is_recognised_module(component)


def _classification_issue(component: dict) -> str | None:
    try:
        statement = NonProgrammable.model_validate(component["non_programmable"])
    except (KeyError, ValidationError):
        return "Invalid non-programmable classification; provide MPN, reason and datasheet or catalog source"
    mpn = component.get("mpn") or ""
    if not mpn.strip():
        return "Component MPN is required for non-programmable classification"
    if is_recognised_module(component):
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
         if part.get("assembly") != "board-only" and part.get("non_programmable") is not None
         and _classification_issue(part) is None),
        key=lambda part: part["ref"],
    )


def _footprint_issue(design: dict, footprint: str, reviewed_pads: dict, footprints: frozenset[str]) -> str | None:
    if footprint in footprints:
        return None
    library, _, identifier = footprint.partition(":")
    if library != "Project":
        return f"Use the reviewed {' or '.join(sorted(footprints))} footprint or a sourced Project footprint"
    definition = (design.get("project_footprints") or {}).get(identifier)
    try:
        project_footprint = ProjectFootprint.model_validate(definition)
    except ValidationError:
        return f"Project footprint {identifier} has no valid definition"
    try:
        source_url(project_footprint.source)
    except ValueError:
        return f"Project footprint {identifier} requires an HTTPS datasheet or catalog source"
    missing = set(reviewed_pads.values()) - {pad.number for pad in project_footprint.pads}
    if missing:
        return f"Project footprint {identifier} is missing reviewed GPIO pads: {', '.join(sorted(missing, key=int))}"
    return None


def inventory(design: dict) -> list[dict]:
    """Return sorted programmable and unclassified ICs, with blocking issues."""
    rows = []
    for component in design.get("components", []):
        if component.get("assembly") == "board-only":
            continue
        ref = component.get("ref", "")
        mpn = component.get("mpn") or component.get("value", "")
        identity = mpn.strip().upper()
        metadata = component.get("mcu")
        known_part = EMULATOR_PARTS.get(identity)
        psram = identity in _PSRAM_PARTS
        family = _wroom_family(identity) or _nina_family(identity)
        known_target = known_part["target"] if known_part else None
        classification = component.get("non_programmable")
        classification_issue = _classification_issue(component) if classification is not None else None
        if classification is not None and classification_issue is None:
            continue
        footprint = component.get("footprint", "")
        library = footprint.partition(":")[0]
        value = (component.get("value") or "").strip().upper()
        c6_identity = _is_c6_mini(identity) or _is_c6_mini(value)
        stm32_identity = _is_stm32f411(identity) or _is_stm32f411(value)
        chip_package = (library.lower().startswith("package_")
                        and not re.fullmatch(r"[QD][0-9]+", ref.upper()))
        if (classification is None and metadata is None and known_target is None and not family
                and not c6_identity and not stm32_identity
                and not ref.upper().startswith(("U", "IC"))
                and "module" not in library.lower() and not chip_package):
            continue

        target = metadata.get("target", "") if metadata is not None else known_target or "unsupported"
        issues = []
        if classification_issue:
            issues.append(classification_issue)
        elif ((_is_c6_mini(value) and not _is_c6_mini(identity))
              or (_is_stm32f411(value) and not _is_stm32f411(identity))):
            issues.append("MCU value conflicts with component MPN")
        elif metadata is None and psram:
            issues.append("This module has PSRAM, which the emulator does not model")
        elif metadata is None and family and known_part is None:
            example = f"{family}-00B" if _is_nina_w106(identity) else f"{family}-N8"
            issues.append(f"Use the full ordering code, such as {example}, so that flash and PSRAM are known")
        elif metadata is None and c6_identity and known_part is None:
            issues.append(f"Only the exact {_C6_MPN} ordering code has reviewed emulator support")
        elif metadata is None and stm32_identity and known_part is None:
            issues.append(f"Only the exact {STM32F411_MPN} ordering code has reviewed emulator support")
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
        if identity == _C6_MPN and target == known_target:
            if metadata is None and not (component.get("mpn") or "").strip():
                issues.append(f"Exact MCU MPN {_C6_MPN} is required")
            if value not in {_C6_MPN, "ESP32-C6-MINI-1"} and is_recognised_module({"value": value}):
                issues.append("MCU value conflicts with the reviewed component identity")
            footprint_issue = _footprint_issue(design, footprint, reviewed_pads, frozenset({_C6_FOOTPRINT}))
            if footprint_issue:
                issues.append(footprint_issue)
        if identity == STM32F411_MPN and target == known_target:
            if not (component.get("mpn") or "").strip():
                issues.append(f"Exact MCU MPN {STM32F411_MPN} is required")
            if value and not _is_stm32f411(value) and is_recognised_module({"value": value}):
                issues.append("MCU value conflicts with the reviewed component identity")
            footprint_issue = _footprint_issue(design, footprint, reviewed_pads, _STM32_FOOTPRINTS)
            if footprint_issue:
                issues.append(footprint_issue)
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
        if not pins and not ((family or c6_identity or stm32_identity) and known_part is None and metadata is None):
            issues.append("No reviewed GPIO pads are connected")
        required = set(metadata.get("required", [])) if metadata is not None else set()
        if not required:
            required.add("functional")
        rows.append({
            "ref": ref, "target": target, "mpn": mpn, "pins": pins,
            "required": sorted(required), "issues": issues,
        })
    return sorted(rows, key=lambda row: row["ref"])


def installed_library() -> Library | None:
    """Return the installed catalog, or None when it is unavailable."""
    try:
        return KICAD.library()
    except SourceError:
        return None


def accepted_chips(design: dict, library: Library | None = None) -> list[dict]:
    """Return unclassified inventory chips established by the offline catalog."""
    return _accepted_chips(design, inventory(design), library)


def _accepted_chips(design: dict, rows: list[dict], library: Library | None = None) -> list[dict]:
    if not rows:
        return []
    library = library or installed_library()
    if library is None:
        return []
    refs = {row["ref"] for row in rows}
    accepted = []
    for component in design.get("components", []):
        ref = component.get("ref", "")
        mpn = (component.get("mpn") or "").strip()
        value = (component.get("value") or "").strip()
        footprint_library = component.get("footprint", "").partition(":")[0]
        if (ref not in refs or not mpn or component.get("mcu") is not None
                or component.get("non_programmable") is not None
                or is_recognised_module(component)
                or "module" in footprint_library.lower()):
            continue
        part = fixed_function(library, mpn)
        if not part or names_other_part(library, value, part):
            continue
        accepted.append({"ref": ref, "mpn": mpn, "catalog": "KiCad", "version": part.version,
                         "category": part.category, "entry": part.entry,
                         "description": part.description, "source": part.source})
    return sorted(accepted, key=lambda part: part["ref"])


def chips_to_qualify(design: dict) -> list[dict]:
    """Return the inventory excluding automatically accepted chips."""
    rows = inventory(design)
    accepted = {part["ref"] for part in _accepted_chips(design, rows)}
    return [row for row in rows if row["ref"] not in accepted]


def esp32_with_pins(design: dict, gpios) -> dict | None:
    """The design's only supported ESP32, without issues, when every GPIO in `gpios` is connected to it."""
    supported = [row for row in inventory(design) if row["target"] in SUPPORTED_TARGETS]
    if len(supported) != 1 or supported[0]["issues"]:
        return None
    row = supported[0]
    return row if all(str(gpio) in row["pins"] for gpio in gpios) else None
