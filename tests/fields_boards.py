"""The boards behind the PyPEEC references, in KiCad's syntax."""

import json
from pathlib import Path

import numpy as np
from parasitics_boards import BoardText
from shapely.geometry import box

from tracecad.fields import Room
from tracecad.sim.parasitics.stack import Stackup

DATA = Path(__file__).parent / "data/fields"
MIB = 2**20
ROOM = Room(threads=2, memory_bytes=1400 * MIB, seconds_left=lambda: 1e9)  # That of a container with 2 GB, and no time limit near.


def quiet(_text: str, _share: float) -> None:
    pass


def reference(name: str) -> dict:
    return json.loads((DATA / f"reference_{name}.json").read_text())


def stack(name: str) -> Stackup:
    """35 um copper with the middles of the reference. Solid stitching posts become tubes with the same metal."""
    lower = 1.015 if name == "vias" else 0.8
    return Stackup({"F.Cu": (0.0, 0.035), "In1.Cu": (0.245, 0.035), "In2.Cu": (lower, 0.035), "B.Cu": (1.565, 0.035)},
                   1.72e-8, 25.0, 0.1258, 0.1, permittivity=(4.4, 4.6, 4.4))


def _pad(number: str, net: str, x: float, layer: str) -> str:
    return f'(pad "{number}" smd rect (at {x} 10) (size 0.5 1) (layers "{layer}") (net "{net}"))'


def board(name: str) -> BoardText:
    """A 1 mm track from J1 to R1, whose other pads lie on the planes right below. `strip` has a whole plane."""
    text = BoardText()
    far = "In2.Cu" if name == "vias" else "In1.Cu"
    for ref, x, layer in (("J1", 5.25, "In1.Cu"), ("R1", 24.75, far)):
        text.components.append({"ref": ref, "pins": {"1": "SIG", "2": "GND"}})
        text.raw(f'(footprint "Test:{ref}" (layer "F.Cu") (at 0 0) (property "Reference" "{ref}") '
                 f'{_pad("1", "SIG", x, "F.Cu")} {_pad("2", "GND", x, layer)})')
    # The round ends of KiCad's tracks lie within the pads, whose corners reach as far as the reference's track.
    text.track("SIG", (5.5, 10), (24.5, 10), width=1.0)
    if name == "strip":
        return text.plane("GND", (0, 0, 30, 20), layer="In1.Cu")
    if name == "slot":
        return text.plane("GND", (0, 0, 30, 20), box(14.5, 6, 15.5, 14), layer="In1.Cu")
    text.plane("GND", (0, 0, 17, 20), layer="In1.Cu").plane("GND", (13, 0, 30, 20), layer="In2.Cu")
    for y in np.arange(1, 20, 2):
        text.raw(f'(via blind (at 15 {y}) (size 0.8) (drill 0.5) (layers "In1.Cu" "In2.Cu") (net "GND"))')
    return text
