"""Boundary between project JSON and native KiCad documents."""

import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from . import engineering
from .pcb import generate_pcb
from .schematic import generate_schematic

Distance = Annotated[float, Field(ge=0, le=2000)]
Dimension = Annotated[float, Field(gt=0, le=2000)]
Label = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_µΩ][a-zA-Z0-9_µΩ ./+:%()-]{0,95}$")]
Pin = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,12}$")]
Net = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_+./~-]{1,64}$")]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Component(Record):
    ref: str = Field(pattern=r"^[A-Za-z]{1,8}[0-9]{1,6}$")
    value: Label
    footprint: str = Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}:[A-Za-z0-9_][A-Za-z0-9_.+()-]{0,127}$")
    mpn: Label | None = None
    x: Distance
    y: Distance
    rotation: Literal[0, 90, 180, 270] = 0
    pins: dict[Pin, Net] = Field(min_length=1, max_length=256)


class Keepout(Record):
    x: Distance
    y: Distance
    width: Dimension
    height: Dimension


class Constraints(Record):
    keepouts: list[Keepout] = Field(default_factory=list, max_length=64)
    autoroute: bool = Field(default=False, exclude=True, description="Legacy input; top-level autoroute takes precedence.")


class Evidence(Record):
    id: str = Field(pattern=r"^[a-z0-9-]{1,64}$")
    category: Literal["task", "requirement", "decision", "question", "datasheet", "calculation", "measurement"]
    text: str = Field(min_length=1, max_length=2048)
    status: Literal["open", "resolved"]
    source: str | None = Field(default=None, max_length=1024)

    @model_validator(mode="after")
    def require_source(self):
        if self.status == "resolved" and not (self.source or "").strip():
            raise ValueError("resolved entries require supporting evidence")
        return self


class Design(Record):
    name: str = Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=64)
    width: Dimension
    height: Dimension
    layers: Literal[2, 4]
    components: list[Component] = Field(min_length=1, max_length=256)
    constraints: Constraints = Field(default_factory=Constraints)
    autoroute: bool | None = None
    notes: list[Annotated[str, Field(max_length=4096)]] = Field(default_factory=list, max_length=256)
    evidence: list[Evidence] = Field(default_factory=list, max_length=128)

    @model_validator(mode="after")
    def check_components(self):
        if len({c.ref.upper() for c in self.components}) != len(self.components):
            raise ValueError("duplicate component reference")
        if len({item.id for item in self.evidence}) != len(self.evidence):
            raise ValueError("duplicate evidence ID")
        if sum(len(c.pins) for c in self.components) > 2048:
            raise ValueError("design exceeds 2048 connected pins")
        if self.autoroute is None:
            self.autoroute = self.constraints.autoroute
        return self


def generate(design: dict, dest: Path) -> list[dict]:
    data = Design.model_validate(design).model_dump(exclude_none=True)
    (dest / "design.json").write_text(json.dumps(data, indent=2) + "\n")
    (dest / "board.kicad_pro").write_text(json.dumps({
        "meta": {"filename": "board.kicad_pro", "version": 1}
    }) + "\n")
    generate_schematic(data, dest / "board.kicad_sch")
    findings = generate_pcb(data, dest / "board.kicad_pcb")
    findings.extend(engineering.validate(data))
    findings.extend({"severity": "warning", "code": "open_" + entry["category"],
                     "message": entry["text"]} for entry in data["evidence"] if entry["status"] == "open")
    if data["name"] == "garage-controller":
        components = {c["ref"]: c for c in data["components"]}
        pins = components.get("U1", {}).get("pins", {})
        for pad, expected in {"13": "GPIO25", "15": "GPIO27", "11": "GPIO32", "14": None}.items():
            if pins.get(pad) != expected:
                findings.append({"severity": "error", "code": "firmware_pin", "ref": "U1",
                                 "message": f"Module pad {pad} must be {expected or 'unconnected'}."})
    findings.append({"severity": "warning", "code": "generic_symbols",
                     "message": "Generated pins are passive. Verify pin types and package mappings against datasheets."})
    return findings
