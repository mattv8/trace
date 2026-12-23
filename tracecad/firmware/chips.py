"""Offline chip overview and validated non-programmable statements."""

import copy
from dataclasses import dataclass
from textwrap import shorten

from tracecad.engine import NonProgrammable
from tracecad.firmware.inventory import (
    accepted_chips,
    installed_library,
    inventory,
    is_recognised_module,
    non_programmable,
)
from tracecad.parts.kicad import Library
from tracecad.parts.models import Part, clean_text

MAX_STATEMENTS = 256
MAX_REASON = 256
MAX_CATEGORY = 128
MAX_DESCRIPTION = 512
FINAL_SENTENCE = "This design loads no program into it."


@dataclass(frozen=True)
class _WaitingChip:
    component: dict
    entry: Part | None
    can_declare: bool


def _decisions(design: dict, library: Library | None) -> tuple[list[dict], list[_WaitingChip]]:
    components = {component["ref"]: component for component in design.get("components", [])}
    accepted = accepted_chips(design, library) if library is not None else []
    accepted_refs = {part["ref"] for part in accepted}
    waiting = []
    for row in inventory(design):
        component = components[row["ref"]]
        if row["ref"] not in accepted_refs and component.get("mcu") is None and not is_recognised_module(component):
            mpn = component.get("mpn") or ""
            entry = next(iter(library.covering(mpn)), None) if library and mpn.strip() else None
            can_declare = bool(mpn.strip()) and not (entry and entry.processor.indication == "likely")
            waiting.append(_WaitingChip(component, entry, can_declare))
    return accepted, waiting


def _proposal(entry) -> dict | None:
    if not entry or entry.processor.indication == "likely" or not entry.citable:
        return None
    category = clean_text(entry.category, MAX_CATEGORY)
    description = clean_text(entry.description, MAX_DESCRIPTION)
    if description:
        ending = f" (KiCad: {category})."
        width = MAX_REASON - len(FINAL_SENTENCE) - len(ending) - 1
        prefix = shorten(description, width=width, placeholder="…") + ending
    else:
        prefix = f"KiCad files it under {category}."
    return {"reason": f"{prefix} {FINAL_SENTENCE}", "source": entry.citable[0]}


def _note(component: dict, entry) -> str | None:
    mpn = component.get("mpn") or ""
    if not mpn.strip():
        return "Add the exact part number (MPN) to the design first."
    if entry and entry.processor.indication == "likely":
        return f"KiCad files this part under {entry.category}. If it runs your program, declare it as an MCU."
    old = component.get("non_programmable") or {}
    if old.get("mpn") and old["mpn"].strip().upper() != mpn.strip().upper():
        return f"The design's statement names {old['mpn']}. Confirm a new one for this part."
    return None


def _open_row(component: dict, entry, can_declare: bool) -> dict:
    mpn = component.get("mpn") or None
    found = ({"name": entry.name, "match": entry.match, "category": entry.category,
              "description": entry.description, "datasheet": entry.datasheet} if entry else None)
    return {"ref": component["ref"], "mpn": mpn, "value": component.get("value"),
            "can_declare": can_declare,
            "found": found, "statement": _proposal(entry), "note": _note(component, entry)}


def chip_overview(design: dict) -> dict:
    """Chips with a statement, chips that KiCad's library settles, and chips that still wait for a decision."""
    library = installed_library()
    accepted, waiting = _decisions(design, library)
    return {"catalog": {"label": "KiCad", "version": library.version if library else None,
                        "available": library is not None},
            "stated": non_programmable(design), "accepted": accepted,
            "open": [_open_row(chip.component, chip.entry, chip.can_declare) for chip in waiting]}


def with_statements(design: dict, statements: dict) -> dict:
    """Return the design with all of these statements, or raise without a partial result."""
    if not isinstance(statements, dict) or not 1 <= len(statements) <= MAX_STATEMENTS:
        raise ValueError(f"provide 1 to {MAX_STATEMENTS} statements")
    _, waiting = _decisions(design, installed_library())
    eligible = {chip.component["ref"]: chip.component for chip in waiting if chip.can_declare}
    prepared = {}
    for ref, statement in statements.items():
        if ref not in eligible or not isinstance(statement, dict) or set(statement) != {"reason", "source"}:
            raise ValueError(f"Cannot declare {ref}")
        try:
            prepared[ref] = NonProgrammable.model_validate({"mpn": eligible[ref]["mpn"], **statement}).model_dump()
        except ValueError as error:
            raise ValueError(f"Invalid statement for {ref}") from error
    result = copy.deepcopy(design)
    for component in result["components"]:
        if component["ref"] in prepared:
            component["non_programmable"] = prepared[component["ref"]]
    return result
