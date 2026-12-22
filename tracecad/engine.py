"""Boundary between project JSON and native KiCad documents."""

import json
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from . import engineering
from .multilayer import (
    CLEARANCE_MM,
    EDGE_CLEARANCE_MM,
    HOLE_CLEARANCE_MM,
    SIGNAL_WIDTH_MM,
    VIA_DRILL_MM,
    VIA_RADIUS_MM,
)
from .pcb import generate_pcb
from .routing import CLEARANCE, EDGE_CLEARANCE, TRACE_WIDTH
from .schematic import generate_schematic
from .sim.contracts import SimulationSpec

Distance = Annotated[float, Field(ge=0, le=2000)]
Dimension = Annotated[float, Field(gt=0, le=2000)]
Label = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_µΩ][a-zA-Z0-9_µΩ ./+:%()-]{0,95}$")]
Pin = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,12}$")]
Net = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_+./~-]{1,64}$")]
Reference = Annotated[str, StringConstraints(pattern=r"^[A-Za-z]{1,8}[0-9]{1,6}$")]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


def source_url(value: str) -> str:
    try:
        url = urlsplit(value)
        _ = url.port
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or url.password is not None or not value.isprintable()
                or any(c.isspace() or c in '<>"`\\' for c in value)):
            raise ValueError("invalid URL")
    except ValueError as exc:
        raise ValueError("source must be an HTTPS datasheet or catalog URL with a host") from exc
    return value


class MCU(Record):
    target: str = Field(min_length=1, max_length=64)
    pads: dict[Pin, Pin] = Field(default_factory=dict, max_length=64)
    required: list[Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]{1,64}$")]] = Field(
        default_factory=list, max_length=64
    )
    source: str | None = Field(default=None, max_length=1024,
                               description="HTTPS URL of the datasheet or catalog entry; look it up, never guess.")

    @field_validator("source")
    @classmethod
    def validate_source(cls, value):
        return source_url(value) if value is not None else None


class NonProgrammable(Record):
    mpn: Label
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
    source: str = Field(max_length=1024, description="HTTPS URL of the datasheet or catalog entry that shows it.")

    @model_validator(mode="after")
    def validate_reason_and_source(self):
        if not self.reason.isprintable():
            raise ValueError("reason must be one line of printable text")
        source_url(self.source)
        return self


class Component(Record):
    ref: Reference
    value: Label
    footprint: str = Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}:[A-Za-z0-9_][A-Za-z0-9_.+()-]{0,127}$")
    mpn: Label | None = None
    mcu: MCU | None = None
    non_programmable: NonProgrammable | None = Field(
        default=None, description="Look up the part, never guess from its name. Declare a non-programmable part with its exact MPN, reason and HTTPS datasheet or catalog source."
    )
    x: Distance
    y: Distance
    rotation: Literal[0, 90, 180, 270] = 0
    pins: dict[Pin, Net | Literal[""]] = Field(
        min_length=1, max_length=256, description="Pad number to net. An empty string marks an intentional no-connect."
    )

    @model_validator(mode="after")
    def validate_programmability(self):
        if self.mcu is not None and self.non_programmable is not None:
            raise ValueError("mcu and non_programmable cannot both be set")
        return self


class Keepout(Record):
    x: Distance
    y: Distance
    width: Dimension
    height: Dimension


class Constraints(Record):
    assembly_references_only: bool = False
    keepouts: list[Keepout] = Field(default_factory=list, max_length=64)
    plane_cutouts: list[Keepout] = Field(default_factory=list, max_length=16)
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


class SimulationTarget(Record):
    supply: Net
    output: Net
    voltage: float = Field(gt=0, le=1000)
    duration_s: float = Field(ge=1e-9, le=1000)
    min_v: float
    max_v: float

    @model_validator(mode="after")
    def validate_target(self):
        if self.supply == self.output or "GND" in (self.supply, self.output):
            raise ValueError("Supply and output must be distinct non-ground nets")
        if not 0 <= self.min_v <= self.max_v <= self.voltage:
            raise ValueError("Output limits must be ordered and within the supply range")
        return self


def _json_tuple(value):
    return tuple(value) if isinstance(value, list) else value


Segment = Annotated[
    tuple[Net, Distance, Distance, Distance, Distance, Literal["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]],
    BeforeValidator(_json_tuple),
]
Via = Annotated[tuple[Net, Distance, Distance], BeforeValidator(_json_tuple)]


class Routing(Record):
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    segments: list[Segment] = Field(max_length=10000)
    vias: list[Via] = Field(max_length=2000)


class Design(Record):
    name: str = Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=64)
    width: Dimension
    height: Dimension
    layers: Literal[2, 4]
    simulation: SimulationTarget | None = None
    simulation_spec: SimulationSpec | None = None
    components: list[Component] = Field(min_length=1, max_length=256)
    schematic_groups: dict[Label, Annotated[list[Reference], Field(max_length=256)]] = Field(
        default_factory=dict, max_length=256
    )
    constraints: Constraints = Field(default_factory=Constraints)
    autoroute: bool | None = None
    routing: Routing | None = None
    notes: list[Annotated[str, Field(max_length=4096)]] = Field(default_factory=list, max_length=256)
    evidence: list[Evidence] = Field(default_factory=list, max_length=128)

    @model_validator(mode="after")
    def check_components(self):
        if len({c.ref.upper() for c in self.components}) != len(self.components):
            raise ValueError("duplicate component reference")
        grouped_refs = [ref.upper() for refs in self.schematic_groups.values() for ref in refs]
        if len(grouped_refs) != len(set(grouped_refs)):
            raise ValueError("duplicate schematic group membership")
        if len(grouped_refs) > 256:
            raise ValueError("schematic groups exceed 256 references")
        if len({item.id for item in self.evidence}) != len(self.evidence):
            raise ValueError("duplicate evidence ID")
        if sum(len(c.pins) for c in self.components) > 2048:
            raise ValueError("design exceeds 2048 connected pins")
        if self.autoroute is None:
            self.autoroute = self.constraints.autoroute
        if self.routing is not None and (self.layers != 4 or not self.autoroute):
            raise ValueError("explicit routing requires four layers and autoroute")
        return self


def review_findings(data: dict) -> list[dict]:
    findings = engineering.validate(data)
    findings.extend({"severity": "warning", "code": "open_" + entry["category"],
                     "message": entry["text"]} for entry in data["evidence"] if entry["status"] == "open")
    return findings


def generate(design: dict, dest: Path) -> list[dict]:
    data = Design.model_validate(design).model_dump(exclude_none=True)
    (dest / "design.json").write_text(json.dumps(data, indent=2) + "\n")
    clearance, edge_clearance, track_width = (
        (CLEARANCE_MM, EDGE_CLEARANCE_MM, SIGNAL_WIDTH_MM)
        if data["layers"] == 4 else (CLEARANCE, EDGE_CLEARANCE, TRACE_WIDTH)
    )
    (dest / "board.kicad_pro").write_text(json.dumps({
        "meta": {"filename": "board.kicad_pro", "version": 1},
        "board": {"design_settings": {"rules": {
            "min_clearance": clearance,
            "min_track_width": track_width,
            "min_via_diameter": 2 * VIA_RADIUS_MM,
            "min_through_hole_diameter": VIA_DRILL_MM,
            "min_via_annular_width": (2 * VIA_RADIUS_MM - VIA_DRILL_MM) / 2,
            "min_copper_edge_clearance": edge_clearance,
            "min_hole_clearance": HOLE_CLEARANCE_MM,
            "min_hole_to_hole": HOLE_CLEARANCE_MM,
        }}},
        "net_settings": {"meta": {"version": 4}, "classes": [{
            "name": "Default", "clearance": clearance, "track_width": track_width,
            "via_diameter": 2 * VIA_RADIUS_MM, "via_drill": VIA_DRILL_MM,
            "wire_width": 6, "bus_width": 12,
        }]},
    }) + "\n")
    generate_schematic(data, dest / "board.kicad_sch")
    findings = generate_pcb(data, dest / "board.kicad_pcb")
    findings.extend(review_findings(data))
    if data["name"] == "garage-controller":
        components = {c["ref"]: c for c in data["components"]}
        pins = components.get("U1", {}).get("pins", {})
        for pad, expected in {"13": "GPIO25", "15": "GPIO27", "11": "GPIO32", "14": None}.items():
            if (pins.get(pad) or None) != expected:
                findings.append({"severity": "error", "code": "firmware_pin", "ref": "U1",
                                 "message": f"Module pad {pad} must be {expected or 'unconnected'}."})
    findings.append({"severity": "warning", "code": "generic_symbols",
                     "message": "Generated pins are passive. Verify pin types and package mappings against datasheets."})
    return findings
