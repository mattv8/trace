"""Bounded, revision-owned footprint geometry; source is a citation only."""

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
    shape: Literal["rect", "circle", "oval"]
    drill: Drill | None = None

    @model_validator(mode="after")
    def check_geometry(self):
        if self.shape == "circle" and self.width != self.height:
            raise ValueError("circle pad must have equal dimensions")
        if self.drill is not None and self.drill > min(self.width, self.height):
            raise ValueError("drill must fit within pad")
        return self


class ProjectFootprint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Annotated[str, Field(strict=True, min_length=1, max_length=512)]
    courtyard: Rectangle
    outline: Rectangle
    pads: Annotated[list[Pad], Field(min_length=1, max_length=256)]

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
            if not contains(pad.x - pad.width / 2, pad.y - pad.height / 2, pad.width, pad.height):
                raise ValueError("pads must fit within courtyard")
        return self


def _rectangle(rectangle: Rectangle, layer: str) -> list:
    return [S("fp_rect"), [S("start"), rectangle.x, rectangle.y],
            [S("end"), rectangle.x + rectangle.width, rectangle.y + rectangle.height],
            [S("stroke"), [S("width"), 0.05], [S("type"), S("default")]],
            [S("fill"), S("none")], [S("layer"), layer]]


def footprint_node(identifier: str, definition: dict) -> list:
    """Build native KiCad geometry without loading or parsing external content."""
    if not isinstance(identifier, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,39}", identifier):
        raise ValueError("invalid project footprint identifier")
    footprint = ProjectFootprint.model_validate(definition)
    node = [S("footprint"), f"Project:{identifier}", [S("layer"), "F.Cu"],
            _rectangle(footprint.outline, "F.Fab"), _rectangle(footprint.courtyard, "F.CrtYd")]
    for name in ("Reference", "Value"):
        node.append([S("property"), name, name, [S("at"), 0, 0], [S("layer"), "F.Fab"],
                     [S("hide"), S("yes")], [S("effects"), [S("font"), [S("size"), 1, 1]]]])
    for pad in footprint.pads:
        through = pad.drill is not None
        item = [S("pad"), pad.number, S("thru_hole" if through else "smd"), S(pad.shape),
                [S("at"), pad.x, pad.y], [S("size"), pad.width, pad.height]]
        if through:
            item.append([S("drill"), pad.drill])
        item.append([S("layers"), *(["*.Cu", "*.Mask"] if through else ["F.Cu", "F.Paste", "F.Mask"])])
        node.append(item)
    return node
