"""The voltage of every place on a net, tied to the pads whose voltage the circuit knows.

Between them it follows the resistive drop. What the circuit shows beyond that, mostly from inductance, is spread over the
copper as in a network whose pieces have the inductance of tracks above their nearest plane.
"""

from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np

from .board import Pin
from .conduction import Conductor, Copper, Drive
from .currents import NetCurrents


@dataclass(frozen=True)
class NetVoltage:
    """Volts = shape @ course at every vertex of the net's meshes and every cell of its planes. The first shape is even."""

    net: str
    reference: Pin | None
    state: str
    meshes: list[np.ndarray]
    planes: list[np.ndarray]
    pads: dict[Pin, np.ndarray]
    course: np.ndarray

    def at_pad(self, pin: Pin) -> np.ndarray:
        return self.pads[pin] @ self.course


def net_voltage(copper: Copper, net: NetCurrents, course: np.ndarray, known: Mapping[Pin, np.ndarray], reference: Pin) -> NetVoltage:
    """`course` belongs to all resistive patterns; `known` holds the circuit's voltage at `reference` and maybe at more pads."""
    flow, amperes = net.flow, course[net.columns]
    zero = flow.pad_volts[reference]
    shapes = _Shapes([mesh.volts - zero for mesh in flow.meshes], [plane.volts - zero for plane in flow.planes],
                     {pin: volts - zero for pin, volts in flow.pad_volts.items()})
    courses = [known[reference][None], amperes]
    others = [pin for pin in known if pin != reference and pin in flow.pad_volts]
    even = shapes.even()
    parts = [even, shapes]
    if others:
        missing = np.stack([known[pin] - known[reference] - shapes.pads[pin] @ amperes for pin in others])
        parts.append(_inductive(copper, net.net, reference, others))
        courses.append(missing)
    joined = _Shapes.joined(parts)
    return NetVoltage(net.net, reference, "ok" if others else "approximate", joined.meshes, joined.planes, joined.pads, np.concatenate(courses))


def even_voltage(copper: Copper, net: str, volts: np.ndarray, state: str) -> tuple[NetVoltage, NetCurrents]:
    """A net without a calculated current: all of its copper has one voltage."""
    flow = Conductor(copper, copper.board.nets[net], detailed=False).flow(Drive((), np.zeros((0, 0))))
    shapes = _Shapes([mesh.volts for mesh in flow.meshes], [plane.volts for plane in flow.planes], flow.pad_volts).even()
    return (NetVoltage(net, None, state, shapes.meshes, shapes.planes, shapes.pads, volts[None]),
            NetCurrents(net, Drive((), np.zeros((0, 0))), flow, slice(0, 0)))


@dataclass(frozen=True)
class _Shapes:
    meshes: list[np.ndarray]
    planes: list[np.ndarray]
    pads: dict[Pin, np.ndarray]

    def even(self) -> "_Shapes":
        return _Shapes([np.ones((len(mesh), 1)) for mesh in self.meshes], [np.ones((len(plane), 1)) for plane in self.planes],
                       {pin: np.ones(1) for pin in self.pads})

    @classmethod
    def joined(cls, parts: list["_Shapes"]) -> "_Shapes":
        return cls([np.concatenate(shapes, axis=1) for shapes in zip(*(part.meshes for part in parts))],
                   [np.concatenate(shapes, axis=1) for shapes in zip(*(part.planes for part in parts))],
                   {pin: np.concatenate([part.pads[pin] for part in parts]) for pin in parts[0].pads})

    def turned(self, mixing: np.ndarray) -> "_Shapes":
        return _Shapes([mesh @ mixing for mesh in self.meshes], [plane @ mixing for plane in self.planes],
                       {pin: volts @ mixing for pin, volts in self.pads.items()})


def _inductive(copper: Copper, net: str, reference: Pin, others: list[Pin]) -> _Shapes:
    """Shapes that are one at one of the other pads and zero at the rest and the reference."""
    amperes = np.concatenate([-np.ones((1, len(others))), np.eye(len(others))])
    flow = Conductor(copper, copper.board.nets[net], inductive=True).flow(Drive((reference, *others), amperes))
    zero = flow.pad_volts[reference]
    shapes = _Shapes([mesh.volts - zero for mesh in flow.meshes], [plane.volts - zero for plane in flow.planes],
                     {pin: volts - zero for pin, volts in flow.pad_volts.items()})
    # Two pads on one contact share a voltage, which least squares split evenly.
    return shapes.turned(np.linalg.pinv(np.stack([shapes.pads[pin] for pin in others]), rcond=1e-9))
