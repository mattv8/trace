"""Boundary between project JSON and native KiCad documents."""

import json
import re
import unicodedata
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
from .artwork import ArtworkEdit
from .enclosure import Enclosure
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
from .project_footprints import ProjectFootprint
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
DispositionLine = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
FootprintId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,39}$")]
MIN_TEXT_HEIGHT_MM = 0.8
MIN_TEXT_LINE_MM = 0.15
# Characters that KiCad's font draws. KiCad reads braces as variables or markup.
SILKSCREEN_CHARACTERS = re.compile(
    r"[ -z|~\u00a1-\u00ac\u00ae-\u017f\u0384-\u04ff\u2010-\u2027\u2030-\u205e\u2190-\u23e7]+"
)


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
    assembly: Literal["board-only"] | None = Field(
        default=None, description="KiCad mounting hole, test point, or fiducial formed on the board, not bought or placed."
    )
    pins: dict[Pin, Net | Literal[""]] = Field(
        max_length=256, description="Pad number to net. An empty string marks an intentional no-connect. "
        "Only board-only footprints without numbered pads can have an empty map."
    )

    @model_validator(mode="after")
    def validate_programmability(self):
        if self.mcu is not None and self.non_programmable is not None:
            raise ValueError("mcu and non_programmable cannot both be set")
        return self

    @model_validator(mode="after")
    def validate_assembly(self):
        if self.assembly is None:
            if not self.pins:
                raise ValueError("Installed components must specify pins")
            return self
        library, _, name = self.footprint.partition(":")
        bare_test_pad = library == "TestPoint" and name.startswith("TestPoint_Pad_")
        if library not in {"MountingHole", "Fiducial"} and not bare_test_pad:
            raise ValueError("A board-only footprint must be a KiCad mounting hole, fiducial, or bare TestPoint_Pad_*")
        if self.mpn is not None:
            raise ValueError("Board-only features cannot declare an mpn")
        if self.mcu is not None or self.non_programmable is not None:
            raise ValueError("Board-only features cannot declare mcu or non_programmable")
        if len(set(self.pins.values()) - {""}) > 1:
            raise ValueError("Board-only features can connect to at most one net")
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
    needs: Literal["measurement", "built-board", "vendor", "owner", "review", "design", "software"] = Field(
        description="Measurement means a measurement possible before ordering; built-board means one that requires "
        "the built board; vendor means an answer from a board house or part maker; owner means a project owner's "
        "decision; review means a check against datasheets or drawings; design means a design change; "
        "software means a software or firmware change."
    )
    responsible: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)] = Field(
        description="The person or role responsible for the next action."
    )
    action: DispositionLine = Field(description="The one action that remains.")
    risk: DispositionLine | None = Field(
        default=None, description="What could happen if the measurement or decision is left open."
    )
    limit: DispositionLine | None = Field(
        default=None, description="The measurement limit that decides, required for built-board work."
    )

    @model_validator(mode="after")
    def printable_lines(self):
        if not all(line.isprintable() for line in (self.responsible, self.action, self.risk, self.limit) if line is not None):
            raise ValueError("responsible, action, risk and limit must each be one line of printable text")
        if self.needs == "built-board" and self.limit is None:
            raise ValueError("built-board needs a measurement limit")
        return self


class Evidence(Record):
    id: str = Field(pattern=r"^[a-z0-9-]{1,64}$")
    category: Category
    text: str = Field(min_length=1, max_length=2048)
    status: Literal["open", "resolved"]
    source: str | None = Field(default=None, max_length=1024)
    result: Literal["pass", "fail"] | None = Field(default=None, description="Result of a completed measurement.")
    disposition: Disposition | None = Field(
        default=None, description="For an open entry, who must act and how; a resolved entry has none. "
        "An entry replaces the whole record."
    )

    @model_validator(mode="after")
    def require_source(self):
        if self.result is not None and (self.status != "resolved" or self.category != "measurement"):
            raise ValueError("only a resolved measurement can have a result")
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


class SilkscreenText(Record):
    id: str = Field(pattern=r"^[a-z0-9-]{1,64}$", description="A stable name for this label, unique in the design.")
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)] = Field(
        description="One line of printed text: Latin, Greek or Cyrillic letters, digits, punctuation, arrows and "
        "technical symbols such as Ω, µ, ± and °. Braces are not allowed."
    )
    x: Distance = Field(description="Centre of the text in mm from the left board edge, seen from the top.")
    y: Distance = Field(description="Centre of the text in mm from the top board edge, downwards.")
    height: float = Field(default=1.0, ge=MIN_TEXT_HEIGHT_MM, le=20, description="Letter height in mm.")
    line_width: float | None = Field(
        default=None, ge=MIN_TEXT_LINE_MM,
        description="Stroke width in mm, at most a quarter of height. Default: 15 % of height, at least 0.15 mm."
    )
    rotation: Literal[0, 90, 180, 270] = Field(default=0, description="Degrees clockwise, as read on the printed side.")
    side: Literal["top", "bottom"] = Field(default="top", description="Trace mirrors text on the bottom, so it reads normally there.")

    @field_validator("text", mode="before")
    @classmethod
    def compose_characters(cls, value):
        """Pasted text can hold the ohm sign or separate accents; NFC turns them into the letters KiCad draws."""
        return unicodedata.normalize("NFC", value) if isinstance(value, str) else value

    @field_validator("text")
    @classmethod
    def validate_text(cls, value):
        if not SILKSCREEN_CHARACTERS.fullmatch(value):
            raise ValueError("text can only have Latin, Greek or Cyrillic letters, digits, punctuation, arrows and "
                             "common technical symbols on one line, without braces")
        return value

    @model_validator(mode="after")
    def fit_line_width(self):
        if self.line_width is None:
            self.line_width = round(max(MIN_TEXT_LINE_MM, 0.15 * self.height), 3)
        if self.line_width > self.height / 4:
            raise ValueError("line_width can be at most a quarter of height; KiCad thins a wider line")
        return self


class Design(Record):
    name: str = Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=64)
    width: Dimension
    height: Dimension
    layers: Literal[2, 4]
    simulation: SimulationTarget | None = None
    simulation_spec: SimulationSpec | None = None
    components: list[Component] = Field(min_length=1, max_length=256)
    project_footprints: dict[FootprintId, ProjectFootprint] | None = Field(default=None, max_length=32)
    schematic_groups: dict[Label, Annotated[list[Reference], Field(max_length=256)]] = Field(
        default_factory=dict, max_length=256
    )
    constraints: Constraints = Field(default_factory=Constraints)
    autoroute: bool | None = None
    routing: Routing | None = None
    artwork: list[ArtworkEdit] | None = Field(default=None, max_length=256)
    enclosure: Enclosure | None = None
    notes: list[Annotated[str, Field(max_length=4096)]] = Field(
        default_factory=list, max_length=256,
        description="Facts about the board itself, saved with each revision. Hand-offs, failed attempts and reasons "
                    "belong in project_note, which does not change the design.",
    )
    evidence: list[Evidence] = Field(default_factory=list, max_length=128)
    silkscreen: list[SilkscreenText] | None = Field(
        default=None, max_length=64,
        description="Text to print on the board, such as connector names, polarity or a version. Trace prints "
                    "component references itself unless constraints.assembly_references_only is set. A label never "
                    "moves copper. The checks job reports a label over a pad, a mask opening or the board edge.",
    )
    rules: Rules | None = Field(default=None, description="Electrical and evidence rules this design states for itself; they only add findings.")

    @model_validator(mode="after")
    def check_components(self):
        if self.enclosure and self.enclosure.thickness != 1.6:
            raise ValueError("The generated board is 1.6 mm thick")
        if len({c.ref.upper() for c in self.components}) != len(self.components):
            raise ValueError("duplicate component reference")
        grouped_refs = [ref.upper() for refs in self.schematic_groups.values() for ref in refs]
        if len(grouped_refs) != len(set(grouped_refs)):
            raise ValueError("duplicate schematic group membership")
        if len(grouped_refs) > 256:
            raise ValueError("schematic groups exceed 256 references")
        if len({item.id for item in self.evidence}) != len(self.evidence):
            raise ValueError("duplicate evidence ID")
        if len({label.id for label in self.silkscreen or []}) != len(self.silkscreen or []):
            raise ValueError("duplicate silkscreen ID")
        self.silkscreen = self.silkscreen or None
        if sum(len(c.pins) for c in self.components) > 2048:
            raise ValueError("design exceeds 2048 connected pins")
        footprints = self.project_footprints or {}
        placed_pads = 0
        for component in self.components:
            library, _, identifier = component.footprint.partition(":")
            definition = footprints.get(identifier) if library == "Project" else None
            placed_pads += max(len(component.pins), len(definition.pads) if definition else 0)
        if placed_pads > 2048:
            raise ValueError("design exceeds 2048 placed pads")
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
    rules = {
        "min_clearance": clearance,
        "min_track_width": track_width,
        "min_via_diameter": 2 * VIA_RADIUS_MM,
        "min_through_hole_diameter": VIA_DRILL_MM,
        "min_via_annular_width": (2 * VIA_RADIUS_MM - VIA_DRILL_MM) / 2,
        "min_copper_edge_clearance": edge_clearance,
        "min_hole_clearance": HOLE_CLEARANCE_MM,
        "min_hole_to_hole": HOLE_CLEARANCE_MM,
    }
    if design.silkscreen:
        rules |= {"min_text_height": MIN_TEXT_HEIGHT_MM, "min_text_thickness": MIN_TEXT_LINE_MM}
    (dest / "board.kicad_pro").write_text(json.dumps({
        "meta": {"filename": "board.kicad_pro", "version": 1},
        "board": {"design_settings": {"rules": rules}},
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
    if design.enclosure:
        from .enclosure import report

        findings.extend(report(data)["findings"])
    findings.extend(review_findings(data))
    findings.append({"severity": "warning", "code": "generic_symbols",
                     "message": "Generated pins are passive. Verify pin types and package mappings against datasheets."})
    return findings
