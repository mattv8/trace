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
| 1 A load step with 50 ns edges, lowest voltage | 4.978 V | 4.790 V |
| 5 V supply plugged in live over 0.5 µH, highest voltage | 8.87 V | 7.47 V |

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
With any limit above its default, all ranges are estimates, and so is the
resistance at high frequency. The entry and every run with it say so.

The values describe the copper as saved in that board file. Trace refuses a
fill that touches other copper, but it cannot tell whether KiCad would fill the
zones differently today. If the return plane comes closer to another net than
its own zone asks for, the entry and every run say so: either a board rule
allows it, or the fill is older than the zone's setting. The native checks
refill first, so extract from the board that they return.

## Set up a bench

- Put loads and probes at a pad: `"at": {"ref": "J2", "pad": "1"}`. Without
  `at` they stay on the anchor.
- `at` chooses the positive node only. A probe reads against the simulation's
  ground unless it names another net in `return_net`. If the entry's return net
  is not that ground, name it there.
- Against the return net, a pad reads the voltage to its own return pad. Drops
  in the ground copper are part of the network.
- Resolve the edges you apply. In the load step above, a 1 ns step is within
  0.3 mV of an independent solution from 3 ns after each corner of a 50 ns
  ramp.
- Give capacitors their own series resistance and inductance
  (`variations`). The network ends at the pads.
- Try the ends of the declared range. A corner takes
  `"interconnect_scale": {"feed": {"inductance": 1.15}}` and refuses factors
  outside it. The range of the resistance is the one at direct current. Do not
  add the loss at high frequency to it: `damping_ohm` in the network stands
  for that already.
- `temperature_c` changes the copper resistance, from −100 to 300 °C. Outside
  that range a run refuses the entry.
- For benches that last milliseconds or longer, use
  `interconnect(result, "feed", resistive=True)`. It leaves out inductance
  and capacitance, and states the frequency up to which it stands for the
  copper. Averaged converter models switch their input current
  instantly at a threshold. Behind a few nanohenries this can force the solver
  into steps far below a nanosecond until it exceeds its time limit.

Do not give a return net an entry of its own. Its copper is part of every loop
that returns through it, so Trace refuses the second entry. Several nets may
return through the same ground, but a current in one does not shift the ground
of another. A run with such entries says so.

A design with an extracted network stays exploratory. Manufacturing
qualification refuses it.

## Check that an entry still fits its board

A simulation run has only the design. It cannot tell whether the layout has
changed since the extraction, and its limitations say so. The native checks
can: they refill the zones, extract every entry again and compare the values.
You can do the same with any filled board:

```python
from tracecad.sim.parasitics.binding import verify
from tracecad.sim.parasitics.board_check import board_findings

board = folder / "board.kicad_pcb"
print(board_findings(design, board))  # [] when every entry fits

entry, = design["simulation_spec"]["interconnect"]
verify(design, entry, board)
```

`board_findings` accepts any file with the same copper, because KiCad writes
new identifiers on every save. `verify` checks one entry and also requires the
very file it came from. Both use the stack stored in the entry.

| Warning | Meaning | What to do |
|---|---|---|
| `interconnect_differs` | the board gives other values | extract the entry again |
| `interconnect_unverified` | the entry could not be compared; the message says why | refill the zones or extract again, as the reason says. Values of another origin stay unverified |

The warnings change neither the status of a native check nor its files. All
entries together have 30 seconds. What does not fit is reported as not
verified. After a failed check there is no comparison.

## Reference

### Result of `extract`

| Field | Meaning |
|---|---|
| `resistance_ohm` | loop resistance between terminals at direct current, including ground copper and the plane |
| `fast_resistance_ohm` | the same at `highest_hz`: an upper estimate up to the default limits, beyond them an estimate |
| `net_resistance_ohm` | the net's own copper only |
| `inductance_h` | the copper's share of each loop inductance |
| `closed_inductance_h` | the same with a bare strip across each component, about the least a component adds |
| `capacitance_f` | capacitance to the return at the anchor and each terminal |
| `resistance`, `inductance`, `capacitance` | lowest and highest expected value, as ratios of the extracted one; the resistance at direct current |
| `fast_resistance` | highest expected resistance at `highest_hz`, as a ratio of `resistance_ohm` |
| `lowest_hz`, `highest_hz` | frequency range of the inductance |
| `elements` | every piece of copper used, with its size and layer |
| `assumptions` | what the numbers assume for this net |
| `doubts` | what is doubtful about the saved return plane |

Matrices follow the order of `terminals`. Off-diagonal values belong to copper
that two loops share.

### `Limits`

| Field | Default | Refuses when |
|---|---|---|
| `highest_hz` | 10 MHz | the route is longer than 1/20 wavelength, or its return needs a higher frequency to gather in the plane |
| `void_share` | 0.25 | holes, edges and narrow parts of the plane could add more to a loop inductance |
| `neighbour_share` | 0.35 | copper beside the route could take more of it, if every piece formed a closed loop |
| `parallel_share` | 0.10 | parallel paths divide direct and fast current more differently |
| `crowding_share` | 0.50 | current gathering between close tracks of a routed loop could take more of it |
| `contact_share` | 0.25 | copper that only touches could shorten a loop more |

Every limit must be finite and not negative.

### Refused copper

- a net or return net whose copper touches another net
- curved tracks, teardrops and copper zones on the net itself
- zones that are not filled or not solid
- a fill that contradicts its file: it touches another net's copper or fill,
  enters a rule area without copper or a zone that comes first, or covers the
  board edge, a cut-out or an unplated hole
- a connection to the plane with a radius below 0.05 mm, or closer than that to
  the next one
- a plane so intricate that the copper around its connections cannot be
  calculated far enough to bound its resistance
- a cut-out or an unplated hole through a track of the net
- text or drawings on copper, anywhere on the board
- a return plane that ends under the route or has a notch between a part's
  pads, or return copper on two layers
- a return pad that reaches the plane over a track in the plane's own layer
- a zone of another net near the route on the same side of its return plane,
  or in a loop without a plane
- pads or vias with rings or drills that differ by layer, anywhere on the board
- pads other than circles, rectangles, rounded rectangles and ovals, and
  parts on the back
- tracks narrower than twice their copper thickness
- a net of more than 300 pieces, or a loop without a plane of more than 120
  tracks
- a stack that differs from the board's layers, thickness or physical stack, or
  has values that no board has

### Entry in `simulation_spec.interconnect`

[`interconnect_contracts.py`](../tracecad/sim/interconnect_contracts.py)
defines the fields. An entry names its net, return net, anchor, terminals,
branches, couplings, shunt capacitances and provenance. Trace checks that every
node connects to the anchor, that pads belong to the net, that no return net
has its own entry, and that the resistance and inductance matrices are passive.

`provenance` holds the ranges for corner factors and what they are good for:

| Field | Meaning |
|---|---|
| `resistance` | range of `resistance_ohm` at direct current |
| `inductance`, `capacitance` | their ranges, if the network has them |
| `fast_resistance` | highest expected resistance at `highest_hz`, as a ratio of `resistance_ohm`. It is no corner factor |
| `lowest_hz`, `highest_hz` | where the inductance holds |
| `resistive_to_hz` | without inductance: highest frequency at which the resistance alone stands for the copper |
| `opened_limits` | limits above their default |
| `doubts` | sentences that every run repeats |

You can also declare a network from another origin, such as a measurement or a
field solver. Name the origin in `provenance.method` and state the range you
trust. `fast_resistance` may stay out. A run then says that Trace neither
extracted nor checked the values, and the native checks report the entry as not
verified. Names that begin with `trace-parasitics-` belong to the extractor. A
run refuses those of its earlier versions; extract such entries again.

## How the values are calculated

**Loops.** Inductance belongs to a closed loop, so each terminal gets the loop
from the anchor through the net and back through its return copper. Trace adds
up partial inductances of straight tracks and via barrels (Rosa 1908; Grover,
*Inductance Calculations*, chapter 7). The voltage that return copper drops
counts in the branch of the net.

**Return path.** A filled plane on one layer carries the return where it lies
under the whole route. For fast current its effect equals mirror images of the
tracks. Below `lowest_hz` the plane's resistance spreads the return current and
the loop inductance rises. For direct current, finite elements on the saved
fill give the resistance between the places where ground vias and pads feed the
plane. Without a plane, the return net's own tracks close the loop. Trace never
assumes a plane.

**Area of the plane.** Trace calculates the copper around these places twice:
alone, and with a perfect conductor along every line where the area cuts copper
off. More copper can only lower the loss (Rayleigh's monotonicity law), so the
plane lies between both, whatever is outside. The area grows until they differ
by at most 10 %, about the usual tolerance of copper. The value is that of the
area alone. The range covers both for every combination of currents.

**Edges, holes and necks of the plane.** The inductance assumes a plane without
them. What they add is in the upper range. Where the plane ends on one or both
sides of a track, an exact solution for a strip of copper gives the amount, at
several positions across a wide track. Each hole counts as an edge as long as
the hole. A plane that is so narrow, or so full of holes, that it could add more
than `void_share` is refused.

The same solution gives the higher loss of the crowded return current. It holds
for a plane whose width does not change along the track. Under default limits
the resistance at high frequency came out at most 1 % below any reference. With
a limit above its default it is an estimate. Where the plane could add more
than 150 % to an inductance, the comparisons found it too low, so only
`resistive=True` is possible there.

**Capacitance.** A quasi-static solution of the layered cross-section gives
the capacitance per length. Pads count as short lines with two open ends
(Kirschning, Jansen and Koster 1981). The rings of a via count half, with a
range from nothing to all. The network has capacitance only at the anchor and
the listed pads. Their total is exact while the whole net moves against its
return, which is what charges it. A voltage between two pads of the net also
drives the capacitors at both ends. On `plane-feed` at 10 MHz this misplaces
less than 0.01 % of the current in the copper between them.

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
| resistance of copper from −100 to 300 °C | NBS Handbook 100 (1966) | −1 to +3 % |
| any two straight pieces | numerical integration | within 10⁻⁶ |
| straight, via, branched and parallel routes over a plane | meshed plane | within 1.5 % |
| resistance of a plane between two contacts, radius 0.05 to 2 mm, 0.05 to 30 mm apart | exact solution | lower calculation −7 to −1 %, upper one −3 to +4 % |
| the same through necks 0.15 to 1 mm wide, past slits, between rows and fields of holes | fine raster | −9 to −1 % |
| tracks up to 3 mm wide over a plane that ends beside them, upper range | current filaments | +1 to +12 % where accepted |
| round holes beside and under tracks up to 3 mm wide, upper range | meshed plane | 1.2 to 4 times the effect |
| slots across a track, upper range | meshed plane | 4 to 13 times the effect |
| loops of the `plane-feed` board | meshed plane without holes | −0.4 to −0.5 % |
| loop of the `routed-return` board | numerical integration | within 1 % |
| resistance over a plane, 3 to 30 MHz | current filaments | −1 to +21 % |
| impedance at `resistive_to_hz` over a plane, against the resistance alone | meshed plane | 0 to +7 % |
| resistance at 10 MHz over a plane that ends beside the track | current filaments | +9 to +36 % where accepted |
| 51 close track pairs without a plane | current filaments | lower range of inductance holds; resistance at 10 MHz −1 to +57 % |

The mesh of the plane adds its own error, for which the range allows 12 % above
the higher and 5 % below the lower of both calculations. These margins are
empirical: they cover the shapes in the two rows on a plane's resistance, each
turned by several angles. No proof extends them to others. Trace's own boards
allow no fill narrower than 0.2 mm.

KiCad's real clearance holes raise the two `plane-feed` loops by 7.4 % and
4.6 %. The upper range allows 16 %.

Both transients in the examples agree with an independent integration of the
same network: the lowest voltage of the load step to 1 µV at a 1 ns step, and
the peak current of the hot plug to 5 parts per million at a 20 ns step.

These comparisons confirm the calculation for the shapes they contain. Some
inductance references share assumptions with the code: round conductors stand
for tracks and barrels at the same effective radius, and a flat strip stands
for each component that closes a loop. An error in those assumptions would not
show. Copper unlike these shapes is less certain than the table suggests.

Not covered:

- measurements of a real board
- the field between a component's body and the board
- surface roughness, plating thickness spread and etching of the tracks, which
  belong in the stack's `relative_uncertainty`
- dielectric loss, radiation and anything above `highest_hz`
- currents in other nets' copper beyond the stated range
- coupling between two extracted nets, including the drop in ground copper they
  share
