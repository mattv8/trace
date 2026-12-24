"""Contract for the resistance, inductance and capacitance between a net's pads, extracted from a board."""

from collections import Counter
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, FiniteFloat, model_validator

from .contract_base import (
    Contract,
    Identifier,
    Name,
    Nonnegative,
    Number,
    Pair,
    PinRef,
    Positive,
)
from .parasitics.linear import positive_definite
from .parasitics.stack import Stackup, checked, refuse_impossible

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Ratio = Annotated[FiniteFloat, Field(gt=0, le=100)]
Sentence = Annotated[str, Field(min_length=1, max_length=512)]
LimitName = Literal["highest_hz", "void_share", "neighbour_share", "parallel_share", "crowding_share", "contact_share"]


class Terminal(Contract):
    """A component pad that connects to its own network node instead of the net's common node."""

    node: Identifier
    ref: Name
    pad: Name
    returns_at: PinRef | None = None


class Branch(Contract):
    """Resistance and inductance in series between two network nodes.

    `damping_ohm` lies across the inductance and adds loss with the square of frequency.
    """

    id: Identifier
    start: Identifier
    end: Identifier
    resistance_ohm: Positive
    inductance_h: Positive | None = None
    damping_ohm: Positive | None = None

    @model_validator(mode="after")
    def damps_an_inductance(self):
        if self.damping_ohm is not None and self.inductance_h is None:
            raise ValueError("damping requires an inductance")
        return self


class Coupling(Contract):
    """Voltage in one branch per ampere, or per ampere per second, in the other. Signs follow start to end."""

    first: Identifier
    second: Identifier
    resistance_ohm: Number | None = None
    inductance_h: Number | None = None


class Shunt(Contract):
    """Capacitance from a network node to the return net."""

    node: Identifier
    capacitance_f: Positive


class Range(Contract):
    """Lowest and highest expected value as ratios of the declared one."""

    low: Ratio
    high: Ratio

    @model_validator(mode="after")
    def contains_nominal(self):
        if not self.low <= 1 <= self.high:
            raise ValueError("a range must contain the declared value")
        return self


class DeclaredStack(Contract):
    """The layer stack of an extraction, as in `Stackup`."""

    layers: dict[Name, Pair] = Field(min_length=1, max_length=64)
    resistivity_ohm_m: Number
    temperature_c: Number
    via_plating_mm: Number
    relative_uncertainty: Number
    permittivity: list[Number] | None = Field(default=None, max_length=63)
    solder_mask: Pair | None = None

    @model_validator(mode="after")
    def belongs_to_a_board(self):
        refuse_impossible(self.stackup())
        return self

    def stackup(self) -> Stackup:
        return checked(Stackup(**self.model_dump()))


class Provenance(Contract):
    """What the values were extracted from and how far they can be trusted.

    `method` names who made them: `METHOD` of `parasitics`, or for example a measurement. With its `stack`, an extracted
    entry can be compared with any filled board of its design. `opened_limits` lists extraction limits above their default.

    `resistance`, `inductance` and `capacitance` are ranges for corner factors on the values. That of the resistance is the
    one at direct current. `fast_resistance` is the highest expected resistance at `highest_hz` as a ratio of the declared
    one. It is no such factor, because `damping_ohm` stands for the added loss. The inductance holds from `lowest_hz` to
    `highest_hz`. An entry without inductance stands for the copper up to `resistive_to_hz`. Every run repeats the `doubts`.
    """

    board_sha256: Digest
    stack_sha256: Digest
    stack: DeclaredStack | None = None
    method: Name
    opened_limits: dict[LimitName, Nonnegative] | None = None
    temperature_c: Annotated[FiniteFloat, Field(gt=-273.15, le=1000)]
    resistance: Range
    fast_resistance: Ratio | None = None
    inductance: Range | None = None
    capacitance: Range | None = None
    lowest_hz: Annotated[FiniteFloat, Field(ge=0)]
    highest_hz: Positive
    resistive_to_hz: Positive | None = None
    assumptions: list[Sentence] = Field(max_length=32)
    doubts: list[Sentence] = Field(default_factory=list, max_length=9)

    @model_validator(mode="after")
    def names_its_own_stack(self):
        if self.stack and (self.stack.stackup().digest, self.stack.temperature_c) != (self.stack_sha256, self.temperature_c):
            raise ValueError("the declared stack has another digest or temperature")
        return self


class Interconnect(Contract):
    """Network of one net. `anchor` is the network node that keeps the net's name.

    Listed pads move to their own nodes. Every other pad, source and probe of the net stays on the anchor.
    """

    id: Identifier
    net: Name
    return_net: Name
    anchor: Identifier
    terminals: list[Terminal] = Field(min_length=2, max_length=64)
    branches: list[Branch] = Field(min_length=1, max_length=256)
    couplings: list[Coupling] = Field(default_factory=list, max_length=2048)
    shunts: list[Shunt] = Field(default_factory=list, max_length=256)
    provenance: Provenance

    @model_validator(mode="after")
    def validate_network(self):
        if self.net == self.return_net:
            raise ValueError("a net cannot return through itself")
        _require_unique((terminal.ref, terminal.pad) for terminal in self.terminals)
        _require_unique(branch.id for branch in self.branches)
        _require_unique(shunt.node for shunt in self.shunts)
        nodes = {self.anchor, *(item.node for item in (*self.terminals, *self.shunts))}
        if nodes - self._reached():
            raise ValueError("every network node must connect to the anchor")
        self._validate_couplings()
        self._validate_ranges()
        return self

    def _reached(self) -> set[str]:
        """Nodes that branches connect to the anchor."""
        links: dict[str, set[str]] = {}
        for branch in self.branches:
            if branch.start == branch.end:
                raise ValueError("a branch needs two different nodes")
            links.setdefault(branch.start, set()).add(branch.end)
            links.setdefault(branch.end, set()).add(branch.start)
        reached, todo = set(), [self.anchor]
        while todo:
            node = todo.pop()
            if node not in reached:
                reached.add(node)
                todo.extend(links.get(node, ()))
        if set(links) - reached:
            raise ValueError("every branch must connect to the anchor")
        return reached

    def _validate_couplings(self) -> None:
        branches = {branch.id: branch for branch in self.branches}
        _require_unique(frozenset((item.first, item.second)) for item in self.couplings)
        for item in self.couplings:
            if item.first == item.second or not {item.first, item.second} <= branches.keys():
                raise ValueError("a coupling needs two different known branches")
            if item.resistance_ohm is None and item.inductance_h is None:
                raise ValueError("a coupling needs a resistance or an inductance")
            if item.inductance_h is not None and None in (branches[item.first].inductance_h,
                                                          branches[item.second].inductance_h):
                raise ValueError("only inductive branches have a mutual inductance")
        for quantity in ("resistance_ohm", "inductance_h"):
            # A network that could deliver energy would let the solver invent it.
            if not positive_definite(self._matrix(quantity)):
                raise ValueError(f"the branch {quantity} matrix is not passive")

    def _validate_ranges(self) -> None:
        inductive = any(branch.inductance_h is not None for branch in self.branches)
        for quantity, held in (("inductance", inductive), ("capacitance", bool(self.shunts))):
            if held and getattr(self.provenance, quantity) is None:
                raise ValueError(f"a network with {quantity} needs the range of its {quantity}")

    def _matrix(self, quantity: str) -> list[list[float]]:
        own = {branch.id: getattr(branch, quantity) for branch in self.branches}
        names = [name for name, value in own.items() if value is not None]
        shared = {frozenset((item.first, item.second)): getattr(item, quantity) or 0.0 for item in self.couplings}
        return [[own[row] if row == column else shared.get(frozenset((row, column)), 0.0) for column in names]
                for row in names]


class InterconnectScale(Contract):
    """Factors on one extracted network, within the range its provenance declares."""

    resistance: Ratio = 1.0
    inductance: Ratio = 1.0
    capacitance: Ratio = 1.0


def _require_unique(items) -> None:
    if any(count > 1 for count in Counter(items).values()):
        raise ValueError("duplicate pad, branch, shunt or coupling")


def _separate_copper(entries: list[Interconnect]) -> list[Interconnect]:
    for values in ([entry.id for entry in entries], [entry.net for entry in entries]):
        if len(set(values)) != len(values):
            raise ValueError("each interconnect needs its own id and net")
    owners = {entry.net: entry.id for entry in entries}
    for entry in entries:
        if entry.return_net in owners:
            # A loop's values contain its return, so another network of that net would count the copper twice.
            raise ValueError(f"{entry.id} returns through {entry.return_net}, whose copper {owners[entry.return_net]} describes again")
    return entries


Interconnects = Annotated[list[Interconnect], Field(min_length=1, max_length=32), AfterValidator(_separate_copper)]
