"""Small boards in the syntax KiCad 10 saves, for testing the extractor without KiCad."""

import math
from itertools import pairwise
from pathlib import Path

from tracecad.sim.parasitics.stack import Stackup

# Half a millimetre to the plane keeps the return current wide enough for a coarse independent mesh.
FOUR_LAYERS = Stackup({"F.Cu": (0.0, 0.035), "In1.Cu": (0.5, 0.035), "In2.Cu": (1.0, 0.035), "B.Cu": (1.565, 0.035)},
                      1.72e-8, 25.0, 0.025, 0.1, permittivity=(4.4, 4.6, 4.4))
TWO_LAYERS = Stackup({"F.Cu": (0.0, 0.035), "B.Cu": (1.565, 0.035)}, 1.72e-8, 25.0, 0.025, 0.1, permittivity=(4.5,))


class BoardText:
    """Collects parts and copper, then writes the board and the matching design."""

    def __init__(self, layers: tuple[str, ...] = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"), thickness: float = 1.6):
        self.layers, self.thickness = layers, thickness
        self.components: list[dict] = []
        self.items: list[str] = []

    def part(self, ref: str, **pads: tuple[str, float, float]) -> "BoardText":
        """Square 0.8 mm surface pads given as p1=(net, x, y), p2=..."""
        pins = {name[1:]: pad for name, pad in pads.items()}
        self.components.append({"ref": ref, "pins": {number: net for number, (net, _, _) in pins.items()}})
        body = " ".join(f'(pad "{number}" smd rect (at {x} {y}) (size 0.8 0.8) (layers "F.Cu" "F.Mask") (net "{net}"))'
                        for number, (net, x, y) in pins.items())
        self.items.append(f'(footprint "Test:{ref}" (layer "F.Cu") (at 0 0) (property "Reference" "{ref}") {body})')
        return self

    def track(self, net: str, *points: tuple[float, float], layer: str = "F.Cu", width: float = 0.3) -> "BoardText":
        self.items += [f'(segment (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (width {width}) (layer "{layer}") (net "{net}"))'
                       for a, b in pairwise(points)]
        return self

    def via(self, net: str, x: float, y: float, *layers: str) -> "BoardText":
        ends = " ".join(f'"{layer}"' for layer in layers or (self.layers[0], self.layers[-1]))
        self.items.append(f'(via (at {x} {y}) (size 0.6) (drill 0.3) (layers {ends}) (net "{net}"))')
        return self

    def plane(self, net: str, corners: tuple[float, float, float, float], *holes: tuple[float, float, float],
              layer: str = "In1.Cu", extra: str = "") -> "BoardText":
        """A filled rectangle x0, y0, x1, y1 with round holes (x, y, diameter), cut open the way KiCad stores them."""
        x0, y0, x1, y1 = corners
        ring = [(x0, y0)]
        for x, y, diameter in sorted(holes, key=lambda hole: hole[1]):
            circle = [(x - diameter / 2 * math.cos(k * math.pi / 16), y - diameter / 2 * math.sin(k * math.pi / 16))
                      for k in range(33)]
            ring += [(x0, y), *circle, (x0, y)]
        ring += [(x0, y1), (x1, y1), (x1, y0)]
        outline = " ".join(f"(xy {x} {y})" for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)))
        filled = " ".join(f"(xy {x:.6f} {y:.6f})" for x, y in ring)
        self.items.append(f'(zone (net "{net}") (layer "{layer}") {extra} (fill yes) (polygon (pts {outline})) '
                          f'(filled_polygon (layer "{layer}") (pts {filled})))')
        return self

    def raw(self, text: str) -> "BoardText":
        self.items.append(text)
        return self

    @property
    def design(self) -> dict:
        return {"components": self.components}

    def write(self, folder: Path, name: str = "board.kicad_pcb") -> Path:
        table = " ".join(f'({index} "{layer}" signal)' for index, layer in enumerate(self.layers))
        path = folder / name
        path.write_text(f'(kicad_pcb (version 20260206) (generator "pcbnew") (general (thickness {self.thickness})) '
                        f'(layers {table}) (setup) {" ".join(self.items)})')
        return path
