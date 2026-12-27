"""Assemble the example design from its fragments."""

import json
from pathlib import Path


def assemble(directory: Path) -> dict:
    data = json.loads((directory / "design.json").read_text())
    for block in ("power", "usb"):
        fragment = json.loads((directory / f"{block}.json").read_text())
        for key in ("components", "notes"):
            data[key].extend(fragment[key])
    layout = json.loads((directory / "layout.json").read_text())
    data["routing"] = json.loads((directory / "routing.json").read_text())
    parts = {part["ref"]: part for part in data["components"]}
    for ref, part in parts.items():
        part["x"], part["y"] = layout["positions"][ref]
        part["rotation"] = layout["rotation"].get(ref, 0)
    for footprint, refs in layout["packages"].items():
        for ref in refs:
            parts[ref]["footprint"] = footprint
    data["notes"].extend(layout["notes"])
    data["constraints"]["assembly_references_only"] = True
    data["autoroute"] = True
    return data
