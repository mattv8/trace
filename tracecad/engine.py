"""Boundary between project JSON and native KiCad documents."""

import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

from . import engineering
from .links import source_url
from .multilayer import (
    CLEARANCE_MM,
    EDGE_CLEARANCE_MM,
    HOLE_CLEARANCE_MM,
    SIGNAL_WIDTH_MM,
    VIA_DRILL_MM,
    VIA_RADIUS_MM,
)
from .pcb import write_board
from .routing import CLEARANCE, EDGE_CLEARANCE, TRACE_WIDTH
from .schematic import generate_schematic
from .sim.contracts import SimulationSpec

Distance = Annotated[float, Field(ge=0, le=2000)]
Dimension = Annotated[float, Field(gt=0, le=2000)]
Label = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_µΩ][a-zA-Z0-9_µΩ ./+:%()-]{0,95}$")]
Pin = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,12}$")]
Net = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_+./~-]{1,64}$")]
Reference = Annotated[str, StringConstraints(pattern=r"^[A-Za-z]{1,8}[0-9]{1,6}$")]
Pad = Annotated[str, StringConstraints(pattern=r"^[A-Za-z]{1,8}[0-9]{1,6}\.[A-Za-z0-9_.-]{1,12}$")]
Category = Literal["task", "requirement", "decision", "question", "datasheet", "calculation", "measurement"]
MAX_ROUTING_SEGMENTS = 10000
MAX_ROUTING_VIAS = 2000


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class MCU(Record):
    target: str = Field(min_length=1, max_length=64)
    pads: dict[Pin, Pin] = Field(default_factory=dict, max_length=64)
    required: list[Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]{1,64}$")]] = Field(
        default_factory=list, max_length=64
    )
    source: str | None = Field(default=None, max_length=1024,
                               description="HTTPS URL of the datasheet or catalog entry; look it up with component_lookup, never guess.")

    @field_validator("source")
    @classmethod
    def validate_source(cls, value):
        return source_url(value) if value is not None else None


class NonProgrammable(Record):
    mpn: Label
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
    source: str = Field(max_length=1024, description="HTTPS URL of the datasheet or catalog entry that shows it; look it up with component_lookup, never guess.")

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
        default=None, description="Look up the part with component_lookup, never guess from its name. Declare a non-programmable part with its exact MPN, reason and HTTPS datasheet or catalog source."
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


class EvidenceRule(Record):
    id: str = Field(pattern=r"^[a-z0-9-]{1,64}$", description="The evidence ID this rule resolves.")
    about: str = Field(min_length=1, max_length=256, description="What must be known, in one printable line.")
    categories: list[Category] = Field(min_length=1, max_length=7, description="Only these categories resolve it.")
    required: bool = Field(default=True, description="False: the evidence may be missing, but only these categories resolve it.")
    max_voltage_v: float | None = Field(default=None, gt=0, description="Measured voltage limit; measurement only.")
    max_current_a: float | None = Field(default=None, gt=0, description="Measured current limit; measurement only.")

    @model_validator(mode="after")
    def validate_rule(self):
        if not self.about.isprintable():
            raise ValueError("about must be one line of printable text")
        if len(set(self.categories)) != len(self.categories):
            raise ValueError("categories must be unique")
        limits = (self.max_voltage_v, self.max_current_a)
        if any(limit is not None for limit in limits):
            if self.categories != ["measurement"]:
                raise ValueError("voltage and current limits need the measurement category only")
            if None in limits:
                raise ValueError("state both voltage and current limits, or neither")
        return self


class Rules(Record):
    nets: dict[Net, Annotated[list[Pad], Field(max_length=256)]] = Field(default_factory=dict, max_length=256,
                                              description="Net to the exact pads on it; an empty list means the net must not be used.")
    pads: dict[Pad, Net | Literal[""]] = Field(default_factory=dict, max_length=256,
                                               description="Pad to the net it must be on; an empty string means unconnected.")
    values: dict[Reference, Label] = Field(default_factory=dict, max_length=256, description="Component to its required value.")
    # Lost circuit-model rules can be retained alongside the design's own rules.
    evidence: list[EvidenceRule] = Field(default_factory=list, max_length=256, description="Evidence this design requires.")

    @model_validator(mode="after")
    def validate_rules(self):
        if not (self.nets or self.pads or self.values or self.evidence):
            raise ValueError("rules must state at least one net, pad, value or evidence rule")
        if len({rule.id for rule in self.evidence}) != len(self.evidence):
            raise ValueError("duplicate evidence rule ID")
        return self


class Disposition(Record):
    needs: Literal["measurement", "vendor", "owner", "review", "design", "software"] = Field(
        description="Measurement means a measurement on the built board; vendor means an answer from a board house or "
        "part maker; owner means a project owner's decision; review means a reviewer's check against datasheets or "
        "drawings; design means a design change; software means a software or firmware change."
    )
    responsible: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)] = Field(
        description="The person or role responsible for the next action."
    )
    action: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)] = Field(
        description="The one action that remains."
    )

    @model_validator(mode="after")
    def printable_lines(self):
        if not self.responsible.isprintable() or not self.action.isprintable():
            raise ValueError("responsible and action must each be one line of printable text")
        return self


class Evidence(Record):
    id: str = Field(pattern=r"^[a-z0-9-]{1,64}$")
    category: Category
    text: str = Field(min_length=1, max_length=2048)
    status: Literal["open", "resolved"]
    source: str | None = Field(default=None, max_length=1024)
    disposition: Disposition | None = Field(
        default=None, description="For an open entry, who must act and how; a resolved entry has none. "
        "An entry replaces the whole record."
    )

    @model_validator(mode="after")
    def require_source(self):
        if self.status == "resolved" and self.disposition is not None:
            raise ValueError("only an open entry can have a disposition")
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
    segments: list[Segment] = Field(max_length=MAX_ROUTING_SEGMENTS)
    vias: list[Via] = Field(max_length=MAX_ROUTING_VIAS)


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
    notes: list[Annotated[str, Field(max_length=4096)]] = Field(
        default_factory=list, max_length=256,
        description="Facts about the board itself, saved with each revision. Hand-offs, failed attempts and reasons "
                    "belong in project_note, which does not change the design.",
    )
    evidence: list[Evidence] = Field(default_factory=list, max_length=128)
    rules: Rules | None = Field(default=None, description="Electrical and evidence rules this design states for itself; they only add findings.")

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
                     "message": entry["text"], "evidence": entry["id"]}
                    for entry in data["evidence"] if entry["status"] == "open")
    return findings


def generate(design: dict, dest: Path, earlier_no_connects=()) -> list[dict]:
    return _generate(Design.model_validate(design), dest, earlier_no_connects)


def generate_route_candidate(design: dict, routing: dict, dest: Path) -> list[dict]:
    try:
        explicit = {"fingerprint": "0" * 64, **routing}
        data = Design.model_validate({**design, "autoroute": True, "routing": explicit})
    except ValidationError as error:
        return [{"severity": "error", "code": "invalid_routing", "message": str(error)}]
    return _generate(data, dest, (), strict_routing=True, fingerprint_supplied="fingerprint" in routing)


def _generate(design: Design, dest: Path, earlier_no_connects, *, strict_routing=False, fingerprint_supplied=False):
    data = design.model_dump(exclude_none=True)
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
    board = write_board(data, dest / "board.kicad_pcb", earlier_no_connects,
                        strict_routing=strict_routing, fingerprint_supplied=fingerprint_supplied)
    if board.restamped is not None:
        data["routing"]["fingerprint"] = board.restamped
    (dest / "design.json").write_text(json.dumps(data, indent=2) + "\n")
    findings = board.findings
    findings.extend(review_findings(data))
    findings.append({"severity": "warning", "code": "generic_symbols",
                     "message": "Generated pins are passive. Verify pin types and package mappings against datasheets."})
    return findings
