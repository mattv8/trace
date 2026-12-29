"""Bounded edits to footprint-local silkscreen artwork."""

import copy
import hashlib
import math

import sexpdata
from pydantic import BaseModel, ConfigDict, field_validator, model_validator


class ArtworkEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    ref: str
    source: str
    mark: str
    at: tuple[float, float] | None = None
    start: tuple[float, float] | None = None
    end: tuple[float, float] | None = None

    @field_validator("ref", "source", "mark")
    @classmethod
    def nonempty(cls, value):
        if not value:
            raise ValueError("Artwork identity cannot be empty")
        return value

    @field_validator("at", "start", "end", mode="before")
    @classmethod
    def coordinates(cls, value):
        if value is not None and (not isinstance(value, (tuple, list)) or len(value) != 2
                                  or any(isinstance(n, bool) or not isinstance(n, (int, float))
                                         or not math.isfinite(n) for n in value)):
            raise ValueError("Coordinates must be two finite numbers")
        return tuple(value) if value is not None else None

    @model_validator(mode="after")
    def one_kind(self):
        if (self.at is None) == (self.start is None and self.end is None):
            raise ValueError("Move text or change a line, not both")
        return self


def _item(node, tag):
    return next((p for p in node if isinstance(p, list) and p and str(p[0]) == tag), None)


def _digest(node):
    return hashlib.sha256(sexpdata.dumps(node).encode()).hexdigest()


def _marks(node):
    for part in node:
        if not isinstance(part, list) or len(part) < 2:
            continue
        kind = str(part[0])
        layer = _item(part, "layer")
        if not layer or len(layer) != 2 or layer[1] not in ("F.SilkS", "B.SilkS"):
            continue
        if kind == "fp_text" and str(part[1]) == "user":
            fields = ("at",)
        elif kind == "fp_line":
            fields = ("start", "end")
        else:
            continue
        coords = [_item(part, name) for name in fields]
        if any(not c or len(c) < 3 for c in coords):
            continue
        info = {"mark": _digest(part), "kind": kind, "layer": layer[1],
                **{name: list(coord[1:3]) for name, coord in zip(fields, coords)}}
        if kind == "fp_text":
            info["text"] = str(part[2])
            info["rotation"] = coords[0][3] if len(coords[0]) > 3 else 0
        yield part, info


def inspect_artwork(design: dict, ref: str) -> dict:
    from .pcb import _footprint

    matches = [part for part in design.get("components", []) if part.get("ref") == ref]
    if len(matches) != 1:
        raise ValueError("Artwork requires one matching component")
    component = matches[0]
    node = _footprint(component, design.get("project_footprints"))
    return {"ref": ref, "source": _digest(node), "marks": [info for _, info in _marks(node)],
            "device_documentation": (component.get("non_programmable") or component.get("mcu") or {}).get("source"),
            "package_documentation": package_datasheet(node)}


def package_datasheet(node: list) -> str | None:
    for part in node:
        if isinstance(part, list) and len(part) >= 3 and str(part[0]) == "property" and part[1] == "Datasheet":
            return str(part[2]) or None
    return None


def apply_artwork(node: list, edits: list[dict]) -> list:
    result = copy.deepcopy(node)
    source = _digest(node)
    marks = list(_marks(result))
    seen = set()
    for raw in edits:
        edit = ArtworkEdit.model_validate(raw)
        if edit.source != source:
            raise ValueError("Artwork source is stale")
        if edit.mark in seen:
            raise ValueError("Duplicate artwork edit")
        seen.add(edit.mark)
        matches = [(part, info) for part, info in marks if info["mark"] == edit.mark]
        if len(matches) != 1:
            raise ValueError("Artwork mark is missing or ambiguous")
        part, info = matches[0]
        if (info["kind"] == "fp_text") != (edit.at is not None):
            raise ValueError("Unsupported artwork edit")
        for name in ("at", "start", "end"):
            value = getattr(edit, name)
            if value is not None:
                _item(part, name)[1:3] = value
        if info["kind"] == "fp_line" and _item(part, "start")[1:3] == _item(part, "end")[1:3]:
            raise ValueError("Artwork line cannot be removed")
    return result


def edits_by_ref(design: dict) -> dict[str, list[dict]]:
    refs = [component["ref"] for component in design.get("components", [])]
    result = {}
    for raw in design.get("artwork") or []:
        edit = ArtworkEdit.model_validate(raw)
        if refs.count(edit.ref) != 1:
            raise ValueError("Artwork requires one matching component")
        result.setdefault(edit.ref, []).append(edit.model_dump(exclude_none=True))
    return result


def adjusted_footprint(component: dict, edits: list[dict], project_footprints=None) -> tuple[str, list]:
    from .pcb import _footprint

    return adjusted_node(_footprint(component, project_footprints), edits)


def adjusted_node(source: list, edits: list[dict]) -> tuple[str, list]:
    node = apply_artwork(source, edits)
    name = "fp" + _digest(node)
    node[1] = name
    return "TraceArtwork:" + name, node
