"""The recorded run as the solver needs it."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from .board import Board, Pin

if TYPE_CHECKING:
    from tracecad.sim.placement import Placed
    from tracecad.sim.record import Record

_QUIET_A = 1e-9
_UNBALANCED_A, _UNBALANCED = 3e-6, 1e-3


@dataclass(frozen=True)
class Run:
    """The record as the solver needs it: amperes by net, balanced, and where voltages are known."""

    board: Board
    record: "Record"
    placed: "Sequence[Placed]"
    amperes: dict[str, dict[Pin, np.ndarray]]
    states: dict[str, tuple[str, str]]
    retained: object = None

    @classmethod
    def of(cls, design: dict, board: Board, record, placed: Sequence) -> "Run":
        nets: dict[str, dict[Pin, np.ndarray]] = {}
        states: dict[str, tuple[str, str]] = {net: ("missing", reason) for net, reason in record.missing.items()}
        for part in design["components"]:
            for pad, net in part["pins"].items():
                pin = part["ref"], pad
                if net in board.nets and pin in record.pads and net not in states:
                    nets.setdefault(net, {})[pin] = record.pads[pin]
        for net, reason in board.refused.items():
            states[net] = ("missing", reason)
        amperes = {}
        for net, currents in nets.items():
            if net in states:
                continue
            most = max(np.abs(current).max(initial=0.0) for current in currents.values())
            if most <= _QUIET_A:
                continue
            missing = sum(currents.values())
            if np.abs(missing).max() > _UNBALANCED_A + _UNBALANCED * most:
                states[net] = ("missing", f"the simulated currents into {net} do not add up to zero")
                continue
            largest = max(currents, key=lambda pin: np.abs(currents[pin]).max())
            amperes[net] = {**currents, largest: currents[largest] - missing}
        return cls(board, record, placed, amperes, states)

    @property
    def joined(self) -> list[tuple[Pin, ...]]:
        """Pads that one source or load holds together."""
        return [tuple(map(tuple, pads)) for item in self.placed for pads in (item.pads, item.return_pads) if len(pads) > 1]

    def reference(self, net: str) -> Pin:
        """The pad where a net's source connects, or else the one that feeds the most current."""
        pads = self.board.nets[net].pads
        for kind in ("generator", "source", "driver"):
            for item in self.placed:
                for own, contact in ((item.net == net, item.pads), (True, item.return_pads)):
                    if item.kind == kind and own and contact and tuple(contact[0]) in pads and tuple(contact[0]) in self.amperes.get(net, pads):
                        return tuple(contact[0])
        currents = self.amperes.get(net)
        return max(currents, key=lambda pin: np.abs(currents[pin]).max()) if currents else min(pads)

    def volts(self, net: str) -> np.ndarray:
        """The circuit's voltage of a net, zero where the circuit has none."""
        return self.record.nets.get(net, np.zeros(len(self.record.x)))

    def known(self, net: str, reference: Pin) -> dict[Pin, np.ndarray]:
        own = {pin: volts for pin, volts in self.record.pad_volts.items() if pin in self.board.nets[net].pads}
        return {reference: own.pop(reference, self.volts(net)), **own}
