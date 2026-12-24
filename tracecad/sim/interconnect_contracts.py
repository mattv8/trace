"""Contract for the resistance, inductance and capacitance between a net's pads, extracted from a board."""

from collections import Counter
from typing import Annotated

from pydantic import AfterValidator, Field, FiniteFloat, model_validator

from .contract_base import Contract, Identifier, Name, Number, PinRef, Positive
from .parasitics.linear import positive_definite

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Ratio = Annotated[FiniteFloat, Field(gt=0, le=100)]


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


class Provenance(Contract):
    """What the values were extracted from and how far they can be trusted."""

    board_sha256: Digest
    stack_sha256: Digest
    method: Name
    temperature_c: Annotated[FiniteFloat, Field(gt=-273.15, le=1000)]
    resistance: Range
    inductance: Range
    capacitance: Range
    lowest_hz: Annotated[FiniteFloat, Field(ge=0)]
    highest_hz: Positive
    assumptions: list[Annotated[str, Field(min_length=1, max_length=512)]] = Field(max_length=32)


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


def _distinct_nets(entries: list[Interconnect]) -> list[Interconnect]:
    for values in ([entry.id for entry in entries], [entry.net for entry in entries]):
        if len(set(values)) != len(values):
            raise ValueError("each interconnect needs its own id and net")
    return entries


Interconnects = Annotated[list[Interconnect], Field(min_length=1, max_length=32), AfterValidator(_distinct_nets)]
