"""Boundary between project JSON and native KiCad documents."""

import json
import re
import unicodedata
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    Strict,
    StringConstraints,
    ValidationError,
    field_validator,
    model_serializer,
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
from .pad_spacing import pad_spacing_findings
from .pcb import write_board
from .pcbway_mask import CopperWeight, MaskColor, Process
from .pin_roles import PinRoles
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
MIN_TRACK_WIDTH_MM = 0.20
MAX_TRACK_WIDTH_MM = 10.0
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
    pin_roles: PinRoles | None = None

    @model_validator(mode="after")
    def validate_pin_roles(self):
        if self.pin_roles is None:
            return self
        if self.assembly == "board-only":
            raise ValueError("Board-only features cannot declare pin_roles")
        groups = {}
        for pin, spec in self.pin_roles.pins.items():
            if pin not in self.pins or (spec.enable_pin is not None and spec.enable_pin not in self.pins):
                raise ValueError("pin roles and enable pins must exist in pins")
            if spec.role == "no_connect" and self.pins[pin] != "":
                raise ValueError("no_connect pins must be unconnected")
            if spec.driver_group is not None:
                groups.setdefault(spec.driver_group, []).append(self.pins[pin])
        for nets in groups.values():
            if len(nets) < 2 or not nets[0] or any(net != nets[0] for net in nets):
                raise ValueError("driver_group requires at least two pins on the same nonempty net")
        return self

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


class PlaneTarget(Record):
    net: Net
    layer: "Layer"


class ReturnPathSpec(Record):
    from_pad: Pad
    to_pad: Pad | None = None
    to_plane: PlaneTarget | None = None

    @model_validator(mode="after")
    def validate_endpoints(self):
        if (self.to_pad is None) == (self.to_plane is None):
            raise ValueError("return_path must specify exactly one of to_pad or to_plane")
        if self.to_pad is not None and self.from_pad == self.to_pad:
            raise ValueError("return_path endpoints must be distinct")
        return self


class RoutedPathRule(Record):
    id: str = Field(pattern=r"^[a-z0-9-]{1,64}$")
    from_pad: Pad
    to_pad: Pad
    max_length_mm: Annotated[float, Strict(), Field(gt=0, le=10_000.0, allow_inf_nan=False)]
    max_vias: Annotated[int, Strict(), Field(ge=0, le=1000)]
    return_path: ReturnPathSpec | None = None

    @model_validator(mode="after")
    def validate_endpoints(self):
        if self.from_pad == self.to_pad:
            raise ValueError("routed path endpoints must be distinct")
        return self


class Rules(Record):
    external_drivers: list[Net] = Field(default_factory=list, max_length=256)
    nets: dict[Net, Annotated[list[Pad], Field(max_length=256)]] = Field(default_factory=dict, max_length=256,
                                              description="Net to the exact pads on it; an empty list means the net must not be used.")
    pads: dict[Pad, Net | Literal[""]] = Field(default_factory=dict, max_length=256,
                                               description="Pad to the net it must be on; an empty string means unconnected.")
    values: dict[Reference, Label] = Field(default_factory=dict, max_length=256, description="Component to its required value.")
    # Lost circuit-model rules can be retained alongside the design's own rules.
    evidence: list[EvidenceRule] = Field(default_factory=list, max_length=256, description="Evidence this design requires.")
    routed_paths: list[RoutedPathRule] = Field(
        default_factory=list, max_length=128, description="Maximum routed length and via limits between named pin pairs."
    )

    @model_validator(mode="after")
    def validate_rules(self):
        if not (self.nets or self.pads or self.values or self.evidence or self.routed_paths or self.external_drivers):
            raise ValueError("rules must state at least one net, pad, value or evidence rule, or a routed path rule")
        if len({rule.id for rule in self.evidence}) != len(self.evidence):
            raise ValueError("duplicate evidence rule ID")
        if len({rule.id for rule in self.routed_paths}) != len(self.routed_paths):
            raise ValueError("duplicate routed_path rule ID")
        if len(set(self.external_drivers)) != len(self.external_drivers):
            raise ValueError("duplicate external driver net")
        return self

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        result = handler(self)
        if not self.routed_paths:
            result.pop("routed_paths", None)
        if not self.external_drivers:
            result.pop("external_drivers", None)
        return result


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


TrackWidth = Annotated[float, Field(strict=True, ge=MIN_TRACK_WIDTH_MM, le=MAX_TRACK_WIDTH_MM, allow_inf_nan=False)]
Layer = Literal["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]
Segment = Annotated[
    tuple[Net, Distance, Distance, Distance, Distance, Layer]
    | tuple[Net, Distance, Distance, Distance, Distance, Layer, TrackWidth],
    BeforeValidator(_json_tuple),
]
Via = Annotated[tuple[Net, Distance, Distance], BeforeValidator(_json_tuple)]


class Routing(Record):
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    segments: list[Segment] = Field(max_length=MAX_ROUTING_SEGMENTS)
    vias: list[Via] = Field(max_length=MAX_ROUTING_VIAS)
    net_widths_mm: dict[Net, TrackWidth] | None = None

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        result = handler(self)
        if not self.net_widths_mm:
            result.pop("net_widths_mm", None)
        return result


def resolve_track_width(net: str, segment: Sequence, routing: dict | Routing | None) -> float:
    from .multilayer import POWER_WIDTH_MM, _is_power

    if len(segment) == 7:
        return float(segment[6])
    widths = routing.get("net_widths_mm") if isinstance(routing, dict) else routing.net_widths_mm if routing else None
    if widths and net in widths:
        return float(widths[net])
    return POWER_WIDTH_MM if _is_power(net) else SIGNAL_WIDTH_MM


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


FabricationProfile = Literal["generic", "jlcpcb", "pcbway", "oshpark"]
FabricationScope = Literal["assembly", "bare_board"]


class PcbwayChoices(Record):
    process: Process | None = None
    outer_copper_oz: CopperWeight | None = None
    solder_mask_color: MaskColor | None = None

    @field_validator("outer_copper_oz", mode="before")
    @classmethod
    def validate_copper_weight(cls, value):
        if value is not None and type(value) is not int:
            raise ValueError("outer copper weight must be an integer")
        return value

    def chosen(self) -> "PcbwayChoices | None":
        """Nothing when no choice is made, so that the design stays as it was without them."""
        return self if any(self.model_dump().values()) else None


class FabricationTarget(Record):
    profile: FabricationProfile = "generic"
    scope: FabricationScope = "assembly"
    vendor: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)] | None = None
    pcbway: PcbwayChoices | None = None

    @model_validator(mode="after")
    def validate_target(self):
        if self.pcbway is not None:
            if self.profile != "pcbway":
                raise ValueError("pcbway choices are allowed only for the pcbway profile")
            self.pcbway = self.pcbway.chosen()
        if self.vendor is not None:
            if not self.vendor.isprintable():
                raise ValueError("vendor must contain printable characters only")
            if self.profile != "generic":
                raise ValueError("vendor is allowed only for the generic profile")
            if self.vendor.casefold() in {"generic", "jlcpcb", "pcbway", "oshpark", "osh park"}:
                raise ValueError("choose the matching manufacturer profile instead of naming it as a generic vendor")
        if self.profile == "oshpark" and self.scope != "bare_board":
            raise ValueError("oshpark supports bare_board scope only")
        return self


class Design(Record):
    name: str = Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=64)
    width: Dimension
    height: Dimension
    layers: Literal[2, 4]
    fabrication: FabricationTarget | None = None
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
        if self.routing and self.routing.net_widths_mm:
            nets = {net for component in self.components for net in component.pins.values() if net}
            unknown = set(self.routing.net_widths_mm) - nets
            if unknown:
                raise ValueError(f"net_widths_mm names unknown nets: {', '.join(sorted(unknown))}")
        return self


def prune_orphaned_net_widths(design: dict) -> None:
    """Remove width overrides for nets no longer present after a schematic edit."""
    routing = design.get("routing")
    if routing and routing.get("net_widths_mm") is not None:
        components = design.get("components")
        if not isinstance(components, list) or any(
            not isinstance(component, dict) or not isinstance(component.get("pins"), dict)
            or any(not isinstance(net, str) for net in component["pins"].values())
            for component in components
        ):
            return
        nets = {net for component in components for net in component["pins"].values() if net}
        widths = {net: width for net, width in routing["net_widths_mm"].items() if net in nets}
        if widths:
            routing["net_widths_mm"] = widths
        else:
            routing.pop("net_widths_mm")


def review_findings(data: dict) -> list[dict]:
    from .fabrication import waived_on_bare_board

    findings = engineering.validate(data)
    findings.extend({"severity": "warning", "code": "open_" + entry["category"],
                     "message": entry["text"], "evidence": entry["id"]}
                    for entry in data["evidence"]
                    if entry["status"] == "open" and not waived_on_bare_board(data, entry["id"]))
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
    findings.extend(pad_spacing_findings(data, dest / "board.kicad_pcb"))
    if design.enclosure:
        from .enclosure import report

        findings.extend(report(data)["findings"])
    findings.extend(review_findings(data))
    findings.append({"severity": "warning", "code": "generic_symbols",
                     "message": "Generated pins are passive. Verify pin types and package mappings against datasheets."})
    return findings
