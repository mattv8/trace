"""Bounded, revision-owned footprint geometry; source is a citation only."""

import math
import re
from typing import Annotated, Literal

import sexpdata
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Coordinate = Annotated[float, Field(strict=True, ge=-300, le=300, allow_inf_nan=False)]
Dimension = Annotated[float, Field(strict=True, ge=0.05, le=300, allow_inf_nan=False)]
Drill = Annotated[float, Field(strict=True, gt=0, le=300, allow_inf_nan=False)]
S = sexpdata.Symbol


class Rectangle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    x: Coordinate
    y: Coordinate
    width: Dimension
    height: Dimension


class Pad(BaseModel):
    model_config = ConfigDict(extra="forbid")

    number: Annotated[str, Field(strict=True, pattern=r"^[A-Za-z0-9]{1,8}$")]
    x: Coordinate
    y: Coordinate
    width: Dimension
    height: Dimension
    shape: Literal["rect", "circle", "oval", "roundrect"]
    drill: Drill | None = None
    roundrect_rratio: Annotated[float, Field(strict=True, gt=0, le=0.5, allow_inf_nan=False)] | None = None
    angle: Annotated[float, Field(strict=True, ge=-360, le=360, allow_inf_nan=False)] | None = None
    solder_mask_margin: Annotated[float, Field(strict=True, ge=-0.5, le=0.5, allow_inf_nan=False)] | None = None
    solder_paste_margin: Annotated[float, Field(strict=True, ge=-0.5, le=0.5, allow_inf_nan=False)] | None = None
    solder_paste_margin_ratio: Annotated[float, Field(strict=True, ge=-0.5, le=0, allow_inf_nan=False)] | None = None
    paste: Annotated[bool, Field(strict=True)] | None = None

    @model_validator(mode="after")
    def check_geometry(self):
        if self.shape == "circle" and self.width != self.height:
            raise ValueError("circle pad must have equal dimensions")
        if self.drill is not None and self.drill > min(self.width, self.height):
            raise ValueError("drill must fit within pad")
        if self.shape == "roundrect" and self.roundrect_rratio is None:
            raise ValueError("roundrect pads require roundrect_rratio")
        if self.shape != "roundrect" and self.roundrect_rratio is not None:
            raise ValueError("roundrect_rratio is only valid for roundrect pads")
        return self


class ProjectFootprint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Annotated[str, Field(strict=True, min_length=1, max_length=512)]
    courtyard: Rectangle
    outline: Rectangle
    pads: Annotated[list[Pad], Field(min_length=1, max_length=256)]
    solder_mask_margin: Annotated[float, Field(strict=True, ge=-0.5, le=0.5, allow_inf_nan=False)] | None = None
    solder_paste_margin: Annotated[float, Field(strict=True, ge=-0.5, le=0.5, allow_inf_nan=False)] | None = None
    solder_paste_margin_ratio: Annotated[float, Field(strict=True, ge=-0.5, le=0, allow_inf_nan=False)] | None = None

    @field_validator("source")
    @classmethod
    def printable_source(cls, value):
        if not value.isprintable():
            raise ValueError("source must be printable")
        return value

    @model_validator(mode="after")
    def check_containment(self):
        courtyard = self.courtyard

        def contains(x, y, width, height):
            return (round(x, 6) >= round(courtyard.x, 6)
                    and round(y, 6) >= round(courtyard.y, 6)
                    and round(x + width, 6) <= round(courtyard.x + courtyard.width, 6)
                    and round(y + height, 6) <= round(courtyard.y + courtyard.height, 6))

        outline = self.outline
        if not contains(outline.x, outline.y, outline.width, outline.height):
            raise ValueError("outline must fit within courtyard")
        numbers = set()
        for pad in self.pads:
            if pad.number in numbers:
                raise ValueError("pad numbers must be distinct")
            numbers.add(pad.number)
            angle = math.radians(pad.angle or 0)
            width = abs(pad.width * math.cos(angle)) + abs(pad.height * math.sin(angle))
            height = abs(pad.width * math.sin(angle)) + abs(pad.height * math.cos(angle))
            if not contains(pad.x - width / 2, pad.y - height / 2, width, height):
                raise ValueError("pads must fit within courtyard")
        return self


def _rectangle(rectangle: Rectangle, layer: str) -> list:
    return [S("fp_rect"), [S("start"), rectangle.x, rectangle.y],
            [S("end"), rectangle.x + rectangle.width, rectangle.y + rectangle.height],
            [S("stroke"), [S("width"), 0.05], [S("type"), S("default")]],
            [S("fill"), S("none")], [S("layer"), layer]]


def _fab_property(name: str, at: list, *, hidden: bool) -> list:
    return [S("property"), name, name, [S("at"), *at], [S("layer"), "F.Fab"],
            *([[S("hide"), S("yes")]] if hidden else []), [S("effects"), [S("font"), [S("size"), 1, 1]]]]


def children(node: list, name: str) -> list[list]:
    return [item for item in node if isinstance(item, list) and item and str(item[0]) == name]


def _has_legacy_fab_artwork(footprint: list) -> bool:
    reference = next((item for item in children(footprint, "property") if item[1:2] == ["Reference"]), [])
    fab_layer = [S("layer"), "F.Fab"]
    return (fab_layer in reference and [S("hide"), S("yes")] in reference
            and any(at[1:3] == [0, 0] for at in children(reference, "at"))
            and not any(fab_layer in circle for circle in children(footprint, "fp_circle")))


def uses_legacy_fab_artwork(board_footprints: list, identifier: str, refs: set[str] | None = None) -> bool:
    """Whether the board's copies of a project footprint predate the visible reference and pin-one mark (v0.77).

    A silkscreen edit renames a copy to a TraceArtwork digest, so those copies are found by the given references."""
    def is_copy(footprint):
        if len(footprint) < 2:
            return False
        if footprint[1] == f"Project:{identifier}":
            return True
        return str(footprint[1]).startswith("TraceArtwork:") and any(
            item[1:3] == ["Reference", ref] for item in children(footprint, "property") for ref in refs or ())

    copies = [footprint for footprint in board_footprints if is_copy(footprint)]
    return bool(copies) and all(_has_legacy_fab_artwork(footprint) for footprint in copies)


def footprint_node(identifier: str, definition: dict, *, fab_artwork: bool = True) -> list:
    """Build native KiCad geometry without loading or parsing external content.

    Without fab_artwork, the fabrication layer matches boards stored before v0.77."""
    if not isinstance(identifier, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,39}", identifier):
        raise ValueError("invalid project footprint identifier")
    footprint = ProjectFootprint.model_validate(definition)
    node = [S("footprint"), f"Project:{identifier}", [S("layer"), "F.Cu"],
            _rectangle(footprint.outline, "F.Fab"), _rectangle(footprint.courtyard, "F.CrtYd")]
    for name in ("solder_mask_margin", "solder_paste_margin", "solder_paste_margin_ratio"):
        value = getattr(footprint, name)
        if value is not None:
            node.append([S(name), value])
    center = [round(footprint.outline.x + footprint.outline.width / 2, 6),
              round(footprint.outline.y + footprint.outline.height / 2, 6)]
    node.append(_fab_property("Reference", center if fab_artwork else [0, 0], hidden=not fab_artwork))
    node.append(_fab_property("Value", [0, 0], hidden=True))
    pin_one = next((pad for pad in footprint.pads if pad.number == "1"), None)
    if fab_artwork and pin_one:
        courtyard = footprint.courtyard
        radius = min(0.2, courtyard.width / 4, courtyard.height / 4)
        x = min(max(pin_one.x, courtyard.x + 2 * radius), courtyard.x + courtyard.width - 2 * radius)
        y = min(max(pin_one.y, courtyard.y + 2 * radius), courtyard.y + courtyard.height - 2 * radius)
        node.append([S("fp_circle"), [S("center"), x, y],
                     [S("end"), x + radius, y],
                     [S("stroke"), [S("width"), radius], [S("type"), S("default")]],
                     [S("fill"), S("solid")], [S("layer"), "F.Fab"]])
    for pad in footprint.pads:
        through = pad.drill is not None
        item = [S("pad"), pad.number, S("thru_hole" if through else "smd"), S(pad.shape),
                [S("at"), pad.x, pad.y, *([pad.angle] if pad.angle else [])], [S("size"), pad.width, pad.height]]
        if pad.roundrect_rratio is not None:
            item.append([S("roundrect_rratio"), pad.roundrect_rratio])
        if through:
            item.append([S("drill"), pad.drill])
        layers = ["*.Cu", "*.Mask"] if through else ["F.Cu", *(["F.Paste"] if pad.paste is not False else []), "F.Mask"]
        item.append([S("layers"), *layers])
        for name in ("solder_mask_margin", "solder_paste_margin", "solder_paste_margin_ratio"):
            value = getattr(pad, name)
            if value is not None:
                item.append([S(name), value])
        node.append(item)
    return node
