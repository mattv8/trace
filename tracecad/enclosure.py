"""Bounded box-based enclosure fit checks, in millimetres, with Z positive up."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Coordinate = Annotated[float, Field(ge=-10000, le=10000)]
Point = Annotated[list[Coordinate], Field(min_length=3, max_length=3)]
Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,64}$")]


class Box(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    id: Identifier
    min: Point
    max: Point

    @model_validator(mode="after")
    def ordered(self):
        if any(a >= b for a, b in zip(self.min, self.max)):
            raise ValueError("box minimum must be below maximum on every axis")
        return self


class PartBox(Box):
    ref: Annotated[str, StringConstraints(pattern=r"^[A-Za-z]{1,8}[0-9]{1,6}$")]
    kind: Literal["component", "pin", "plug"]


class Enclosure(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    origin: Point
    rotation: Literal[0, 90, 180, 270]
    thickness: Annotated[float, Field(gt=0, le=100)]
    walls: list[Box] = Field(default_factory=list, max_length=64)
    cutouts: list[Box] = Field(default_factory=list, max_length=32)
    obstacles: list[Box] = Field(default_factory=list, max_length=64)
    parts: list[PartBox] = Field(default_factory=list, max_length=256)

    @model_validator(mode="after")
    def unique_ids(self):
        boxes = self.walls + self.cutouts + self.obstacles + self.parts
        if len({box.id for box in boxes}) != len(boxes):
            raise ValueError("enclosure box IDs must be unique")
        return self


def _rotate(x, y, angle):
    return {0: (x, y), 90: (-y, x), 180: (-x, -y), 270: (y, -x)}[angle]


def _transform(bounds, origin, rotation):
    low, high = bounds
    points = [_rotate(x, y, rotation) for x in (low[0], high[0]) for y in (low[1], high[1])]
    return ([min(p[0] for p in points) + origin[0], min(p[1] for p in points) + origin[1], low[2] + origin[2]],
            [max(p[0] for p in points) + origin[0], max(p[1] for p in points) + origin[1], high[2] + origin[2]])


def _intersection(a, b):
    low = [max(x, y) for x, y in zip(a[0], b[0])]
    high = [min(x, y) for x, y in zip(a[1], b[1])]
    return (low, high) if all(x < y for x, y in zip(low, high)) else None


def _subtract(bounds, cut):
    overlap = _intersection(bounds, cut)
    if overlap is None:
        return [bounds]
    low, high = map(list, bounds)
    pieces = []
    for axis in range(3):
        for side in (0, 1):
            edge = overlap[side][axis]
            if (low[axis] < edge if side == 0 else edge < high[axis]):
                a, b = low.copy(), high.copy()
                if side == 0:
                    b[axis] = edge
                    low[axis] = edge
                else:
                    a[axis] = edge
                    high[axis] = edge
                pieces.append((a, b))
    return pieces


def _export(id, bounds, **extra):
    return {"id": id, "min": [round(v, 9) for v in bounds[0]],
            "max": [round(v, 9) for v in bounds[1]], **extra}


def report(design: dict) -> dict:
    """Check supplied envelopes; missing part dimensions are never inferred."""
    enclosure = Enclosure.model_validate(design["enclosure"])
    components = {c["ref"]: c for c in design["components"]}
    board = _transform(([0, 0, -enclosure.thickness], [design["width"], design["height"], 0]),
                       enclosure.origin, enclosure.rotation)
    parts = []
    modeled = {part.ref for part in enclosure.parts if part.kind == "component"}
    missing = set(components) - modeled
    for part in enclosure.parts:
        component = components.get(part.ref)
        if component is None:
            missing.add(part.ref)
            continue
        local = _transform((part.min, part.max), [component["x"], component["y"], 0], component["rotation"])
        parts.append((part, _transform(local, enclosure.origin, enclosure.rotation)))

    findings = []
    incomplete = False
    for subject, bounds in [(None, board), *parts]:
        if incomplete:
            break
        for obstacle in [*enclosure.walls, *enclosure.obstacles]:
            overlap = _intersection(bounds, (obstacle.min, obstacle.max))
            if overlap is None:
                continue
            pieces = [overlap]
            if obstacle in enclosure.walls:
                for cutout in enclosure.cutouts:
                    pieces = [piece for item in pieces for piece in _subtract(item, (cutout.min, cutout.max))]
                    if len(pieces) > 4096:
                        incomplete = True
                        pieces = []
                        break
            for low, high in pieces:
                if len(findings) == 4096:
                    incomplete = True
                    break
                findings.append({
                    "code": "enclosure_interference", "severity": "warning",
                    **({"ref": subject.ref, "part_id": subject.id, "kind": subject.kind} if subject else {"kind": "board"}),
                    "obstacle_id": obstacle.id, "location_mm": [round((a + b) / 2, 9) for a, b in zip(low, high)],
                    "intersection": {"min": low, "max": high},
                    "depth_mm": round(min(b - a for a, b in zip(low, high)), 9),
                    "message": f"{subject.id if subject else 'board'} overlaps {obstacle.id}",
                })
            if incomplete:
                break
    return {
        "status": "interference" if findings else "unknown" if missing or incomplete else "clear",
        "unknown_refs": sorted(missing), "findings": findings, "incomplete": incomplete,
        "envelopes": {"board": _export("board", board),
                      "parts": [_export(p.id, b, ref=p.ref, kind=p.kind) for p, b in parts],
                      "walls": [b.model_dump() for b in enclosure.walls],
                      "cutouts": [b.model_dump() for b in enclosure.cutouts],
                      "obstacles": [b.model_dump() for b in enclosure.obstacles]},
        "origin": enclosure.origin, "rotation": enclosure.rotation,
    }
