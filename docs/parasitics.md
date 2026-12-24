# Simulate the copper of a routed net

A net in `simulation_spec` is ideal: all its pads share one voltage. On a
board, copper has resistance, inductance and capacitance. This page shows how
to extract them from a routed KiCad board and insert them into a circuit. The
values are calculated, not measured.

- [Try the examples](#try-the-examples)
- [Extract a net](#extract-a-net)
- [Set up a bench](#set-up-a-bench)
- [Check that an entry still fits its board](#check-that-an-entry-still-fits-its-board)
- [Reference](#reference)
- [How the values are calculated](#how-the-values-are-calculated)
- [How accurate they are](#how-accurate-they-are)

## Try the examples

```sh
uv run tracecad import examples/interconnect/plane-feed/design.json
uv run tracecad lab plane-feed --settings '{"bench":"load-step","corner":"nominal"}'
uv run tracecad lab plane-feed --settings '{"bench":"hot-plug","corner":"nominal"}'
```

[`plane-feed`](../examples/interconnect/plane-feed/design.json) is a
four-layer board with a ground plane. A 5 V feed changes to the back copper
and returns, then splits between a capacitor and a load.
[`routed-return`](../examples/interconnect/routed-return/design.json) is a
two-layer board without a plane. Each folder holds the design, the board that
native KiCad saved, and the declared layer stack.

What the extracted copper changes at the load pad of `plane-feed`:

| Bench | Ideal net | With the extracted feed |
|---|---|---|
| 1 A load step with 50 ns edges, lowest voltage | 4.978 V | 4.792 V |
| 5 V supply plugged in live over 0.5 µH, highest voltage | 8.87 V | 7.51 V |

## Extract a net

You need three things:

- the design, with the net routed
- a board whose zones KiCad has filled: run the native checks
  (`pcb_validate`) and take `board.kicad_pcb` from the finished job
- the layer stack. The generated board does not contain it, so declare it
  from your manufacturer's data.

```python
import json
from pathlib import Path

from tracecad.sim.parasitics.binding import interconnect
from tracecad.sim.parasitics.extraction import extract
from tracecad.sim.parasitics.stack import Stackup

folder = Path("examples/interconnect/plane-feed")
design = json.loads((folder / "design.json").read_text())
stack = Stackup(**json.loads((folder / "stack.json").read_text()))
pads = [("J1", "1"), ("J2", "1"), ("C1", "1")]  # The first pad is the anchor.

result = extract(design, folder / "board.kicad_pcb", "V5", pads, stack, return_net="GND")
design["simulation_spec"]["interconnect"] = [interconnect(result, "feed")]
```

List the pad that feeds the net first. It becomes the **anchor**, the node
that keeps the net's name. Add every pad whose own voltage matters: the load
and the capacitors near it. Pads you do not list stay on the anchor, as if
they were connected there directly. The result names them.

Each listed pad returns through the nearest pad on `return_net` of the same
component. Name another one with `returns={("L1", "2"): ("C4", "2")}`.

`extract` refuses copper it cannot represent and says why, for example
`loop to C21.1: copper beside the route could take 82% of its inductance`.
Leave out the pad if it does not matter. If you accept a wider range, import
`Limits` from `tracecad.sim.parasitics.ranges` and pass
`limits=Limits(neighbour_share=0.9)`. The range in the result then states it.

## Set up a bench

- Put loads and probes at a pad: `"at": {"ref": "J2", "pad": "1"}`. Without
  `at` they stay on the anchor.
- A pad's voltage is relative to its own return pad. Drops in the ground
  copper are part of the network.
- Resolve the edges you apply. In the load step above, a 1 ns step is within
  0.4 mV of an independent solution from 3 ns after each corner of a 50 ns
  ramp.
- Give capacitors their own series resistance and inductance
  (`variations`). The network ends at the pads.
- Try the ends of the declared range. A corner takes
  `"interconnect_scale": {"feed": {"inductance": 1.15}}` and refuses factors
  outside it. `temperature_c` changes the copper resistance.
- For benches that last milliseconds or longer, use
  `interconnect(result, "feed", resistive=True)`. It leaves out inductance
  and capacitance. Averaged converter models switch their input current
  instantly at a threshold. Behind a few nanohenries this can force the solver
  into steps far below a nanosecond until it exceeds its time limit.

A design with an extracted network stays exploratory. Manufacturing
qualification refuses it.

## Check that an entry still fits its board

```python
from tracecad.sim.parasitics.binding import verify

entry, = design["simulation_spec"]["interconnect"]
verify(design, entry, folder / "board.kicad_pcb", stack)
```

`verify` raises an error if the board file, the stack or any value differs.
KiCad writes new identifiers on every save, so an entry belongs to one saved
file, even if a new file has the same copper. Extract again after a change.

## Reference

### Result of `extract`

| Field | Meaning |
|---|---|
| `resistance_ohm` | loop resistance between terminals at direct current, including ground copper |
| `fast_resistance_ohm` | the same at `highest_hz`, an upper estimate |
| `net_resistance_ohm` | the net's own copper only |
| `inductance_h` | the copper's share of each loop inductance |
| `closed_inductance_h` | the same with a bare strip across each component, about the least a component adds |
| `capacitance_f` | capacitance to the return at the anchor and each terminal |
| `resistance`, `inductance`, `capacitance` | lowest and highest expected value, as ratios of the extracted one |
| `lowest_hz`, `highest_hz` | frequency range of the inductance |
| `elements` | every piece of copper used, with its size and layer |
| `assumptions` | what the numbers assume for this net |

Matrices follow the order of `terminals`. Off-diagonal values belong to copper
that two loops share.

### `Limits`

| Field | Default | Refuses when |
|---|---|---|
| `highest_hz` | 10 MHz | the route is longer than 1/20 wavelength, or its return needs a higher frequency to gather in the plane |
| `void_share` | 0.25 | holes and edges of the plane could add more to a loop inductance |
| `neighbour_share` | 0.35 | copper beside the route could take more of it, if every piece formed a closed loop |
| `parallel_share` | 0.10 | parallel paths divide direct and fast current more differently |
| `crowding_share` | 0.50 | current gathering between close tracks of a routed loop could take more of it |
| `contact_share` | 0.25 | copper that only touches could shorten a loop more |

### Refused copper

- a net or return net whose copper touches another net
- curved tracks, teardrops and copper zones on the net itself
- zones that are not filled, not solid, or older than the copper around them
- a return plane that ends under the route, or return copper on two layers
- a zone of another net near the route on the same side of its return plane,
  or in a loop without a plane
- vias with rings that differ by layer, or backdrilled vias
- pads other than circles, rectangles, rounded rectangles and ovals, and
  parts on the back
- tracks narrower than twice their copper thickness
- a net of more than 300 pieces, or a loop without a plane of more than 120
  tracks
- a stack that differs from the board's layers, thickness or physical stack

### Entry in `simulation_spec.interconnect`

[`interconnect_contracts.py`](../tracecad/sim/interconnect_contracts.py)
defines the fields. An entry names its net, return net, anchor, terminals,
branches, couplings, shunt capacitances and provenance. You can also write one
by hand. Trace checks that every node connects to the anchor, that pads belong
to the net, and that the resistance and inductance matrices are passive.

## How the values are calculated

**Loops.** Inductance belongs to a closed loop, so each terminal gets the loop
from the anchor through the net and back through its return copper. Trace adds
up partial inductances of straight tracks and via barrels (Rosa 1908; Grover,
*Inductance Calculations*, chapter 7). The voltage that return copper drops
counts in the branch of the net.

**Return path.** A filled plane on one layer carries the return where it lies
under the whole route. Its effect equals mirror images of the tracks. Below
`lowest_hz` the plane's resistance spreads the return current and the loop
inductance rises. Without a plane, the return net's own tracks close the loop.
Trace never assumes a plane.

**Holes in the plane.** The values assume a plane without holes. Each hole
counts in the upper range as a plane edge as long as the hole. An exact
solution exists for that case.

**Capacitance.** A quasi-static solution of the layered cross-section gives
the capacitance per length. Pads count as short lines with two open ends
(Kirschning, Jansen and Koster 1981). The rings of a via count half, with a
range from nothing to all.

**High frequency.** Fast current gathers at edges and between close tracks.
This lowers the inductance and raises the resistance, and both ends are in the
ranges. In the circuit, `damping_ohm` across each inductance raises the
branch to its resistance at `highest_hz`. Without that loss, the pads'
capacitance and the feed would ring near 1 GHz, far above the range in which
the values hold.

**Touching copper.** Routers leave bends that graze a pad or a via. Trace
calculates the longest path, without contacts that are not certain, and the
shortest, with all of them. The values follow the longest path. The lower
range covers the shortest.

## How accurate they are

The tests compare the code with solvers written separately
([`parasitics_reference.py`](../tests/parasitics_reference.py),
[`network_reference.py`](../tests/network_reference.py)), exact solutions and
published values. Tracks are 0.1 to 3 mm wide and 0.1 to 1.5 mm above the
plane unless noted.

| Quantity | Compared with | Difference |
|---|---|---|
| thin strip over ground, strip between grounds | exact solutions | −0.2 to −0.05 % |
| effective permittivity | Hammerstad and Jensen 1980 | −0.1 to +0.2 % |
| inductance per length, 17.5 to 70 µm copper | boundary elements | −0.5 to +0.2 % |
| capacitance per length, bare, covered and buried | boundary elements | −2.5 to +2.7 % |
| pads at least as wide as their height | three-dimensional boundary elements | −1 to +5 % |
| pads down to half their height | the same | 0 to +12 % |
| straight bars, square of bars | Rosa 1908, printed examples | within 0.03 % |
| any two straight pieces | numerical integration | within 10⁻⁶ |
| straight, via, branched and parallel routes over a plane | meshed plane | within 1.5 % |
| loops of the `plane-feed` board | meshed plane without holes | −0.4 to −0.5 % |
| loop of the `routed-return` board | numerical integration | within 1 % |
| resistance over a plane, 3 to 30 MHz | current filaments | −1 to +21 % |
| 51 close track pairs without a plane | current filaments | lower range of inductance holds; resistance at 10 MHz −1 to +57 % |

KiCad's real clearance holes raise the two `plane-feed` loops by 7.4 % and
4.6 %. The upper range allows 16 %.

Both transients in the examples agree with an independent integration of the
same network: the lowest voltage of the load step to 1 µV at a 1 ns step, and
the peak current of the hot plug to 2 parts per million at a 20 ns step.

Not covered:

- measurements of a real board
- the field between a component's body and the board
- surface roughness, plating thickness spread and etching of the tracks, which
  belong in the stack's `relative_uncertainty`
- dielectric loss, radiation and anything above `highest_hz`
- currents in other nets' copper beyond the stated range
- coupling between two extracted nets
