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

**Between two pads close together the values are too high.** `result` holds
every value and its range as factors, for example `resistance_ohm` and
`resistance`. The values count each track up to the middle of its pad. A pad is
wide copper under a component, so the true resistance and inductance are lower,
by a fixed piece for each pad. In a long loop that is little: on a controller
board of 40 × 30 mm, the loops to the microcontroller and to the power multiplexer have
0.86 and 0.90 of the counted resistance. Between neighbouring pads it is most
of the value: the copper from `L1` to `C17` has a fifth of the counted
resistance. The range contains the true value. Judge a bench that depends on
the copper between two neighbouring capacitors by the range, not by the value.

`extract` refuses copper it cannot represent and says why. This is its answer
for `3V3` on the same controller board from `U3.7` to `U1.3` and `C28.1`, with
the stack ordered for it (copper layers 0.225, 1.065 and 0.225 mm apart):

```text
loop to C28.1: copper beside the route could take 49% of its inductance,
most of all GND on B.Cu within one height of it for 11.6 mm
```

Leave out the pad if it does not matter. If you accept a wider range, import
`Limits` from `tracecad.sim.parasitics.ranges` and pass
`limits=Limits(neighbour_share=0.5)`. The range in the result then states it.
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
  `"interconnect_scale": {"feed": {"resistance": 0.8, "inductance": 1.16}}` and
  refuses factors outside it. One factor holds for the whole network, although
  only short loops reach the low ends. The range of the resistance is the one
  at direct current. Do not add the loss at high frequency to it:
  `damping_ohm` in the network stands for that already.
- `temperature_c` changes the copper resistance, from −100 to 300 °C. Outside
  that range a run refuses the entry.
- Compare the band that an entry states with the bandwidth of your signals, not
  with the length of the bench. An edge of 1 µs reaches up to about 350 kHz
  (0.35 divided by the rise time). A run names an `ac` sweep that goes beyond
  the band.
- For signals slower than a few kilohertz, use
  `interconnect(result, "feed", resistive=True)`. It leaves out inductance and
  capacitance, and states the frequency up to which it stands for the copper.
  Averaged converter models switch their input current instantly at a
  threshold. Behind a few nanohenries this can force the solver into steps far
  below a nanosecond until it exceeds its time limit.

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
| `fast_resistance` | highest expected resistance at `highest_hz`, as a ratio of `resistance_ohm`, with the loss in other nets' copper if all of it formed closed loops |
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
| `neighbour_share` | 0.35 | other nets' copper beside, under and over the route could take more of a loop inductance, if every piece formed a closed loop |
| `parallel_share` | 0.10 | parallel paths divide direct and fast current more differently |
| `crowding_share` | 0.50 | current gathering between close tracks of a routed loop could take more of it |
| `contact_share` | 0.25 | copper that only touches could shorten a loop more |

Every limit must be finite and not negative.

### Refused copper

Expect refusals on a dense board. Of the 40 nets of a four-layer controller board of 40 × 30 mm, 14 can be extracted at
the default limits, with all pads of each net listed. The other 26 are refused with the reason: 12 for holes and edges
of the return plane, 7 because the plane ends under the route, 6 for copper beside the route and 1 because two of its
pads share their copper. Trace refuses:

- a net or return net whose copper comes within 5 µm of another net's
- curved tracks, teardrops and copper zones on the net itself
- zones that are not filled or not solid
- a fill that contradicts its file: it comes within 5 µm of another net's
  copper, enters a rule area without copper or a zone that comes first, or
  covers the board edge, a cut-out or an unplated hole
- a connection to the plane with a radius below 0.05 mm, or closer than that to
  the next one
- a plane that is too intricate around its connections: its mesh there would
  have more than 300,000 corners
- a cut-out or an unplated hole through a track of the net
- text or drawings on copper, anywhere on the board
- a return plane that ends under the route or has a notch between a part's
  pads, or return copper on two layers
- a return pad that reaches the plane over a track in the plane's own layer
- a zone of another net near the route on the same side of its return plane,
  or in a loop without a plane
- pads or vias with rings or drills that differ by layer, anywhere on the board
- pads of the net other than circles, ovals and rectangles with square, rounded
  or cut corners, and parts on the back
- a pad of another net with any other outline, if the rectangle around it
  touches the net or a fill
- tracks narrower than twice their copper thickness
- a net of more than 300 pieces, one that touches or crosses itself in more
  than 300 places, or a return net of more than 2000 tracks, vias and pads
- without a plane, a loop of more than 120 tracks or two nets of together more
  than 160 pieces
- copper beside the route that could take all inductance from the current
  between two listed pads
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
| `fast_resistance` | highest expected resistance at `highest_hz`, as a ratio of `resistance_ohm`, with other nets' copper as closed loops. It is no corner factor |
| `lowest_hz`, `highest_hz` | where the inductance holds |
| `resistive_to_hz` | without inductance: highest frequency at which the resistance alone stands for the copper |
| `opened_limits` | limits above their default |
| `doubts` | sentences that every run repeats |

In the circuit, the resistance that branches share stands as the inverse of
their matrix: one resistor and controlled current sources per branch. No
voltage source is needed, whose tiny current the solver would have to find. Two
branches that share all but a millionth of their resistance are one node, and a
run refuses them with `INTERCONNECT_RESISTANCE`.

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
*Inductance Calculations*, chapter 7). In a pad the path runs to the centre.
The voltage that return copper drops counts in the branch of the net.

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
area alone.

**Edges, holes and necks of the plane.** The inductance assumes a plane without
them. What they add is in the upper range. Where the plane ends on one or both
sides of a track, an exact solution for a strip of copper gives the amount, at
several positions across a wide track. Each hole counts as an edge as long as
the hole. A plane that is so narrow, or so full of holes, that it could add more
than `void_share` is refused.

The same solution gives the higher loss of the crowded return current. It holds
for a plane whose width does not change along the track. Under default limits
the resistance at high frequency came out above every reference. With a limit
above its default it is an estimate. Where the plane could add more than 150 %
to an inductance, the comparisons found it too low, so only `resistive=True` is
possible there.

**Other nets' copper.** The values leave it out. If a piece of it forms a
closed loop, through components or, for ground copper, through the plane, it
carries a current against the one in the route. That lowers the inductance and
raises the capacitance and the loss. The ranges assume that every piece does:

| Copper on the route's side of the plane | In the ranges |
|---|---|
| under or over a track, whether between it and the plane or beyond it | a closed sheet on that layer, for the length where it lies there |
| beside a track, on its own or another layer | closed from its nearest edge on (exact, by a conformal map) |
| vias beside a via of the route | closed upright loops |
| ground copper that touches the track from a return pad to its via | may take over the whole inductance of that track |
| tracks of the net itself, side by side | part of the network; current gathers where they face each other |
| copper of the net itself without current | in the capacitance |
| a zone of another net | refused, see above |

Several pieces together take at most the sum of what each takes from the
reciprocal of the inductance. Copper behind the plane counts nowhere: the
current in the plane shields it, and where that shield weakens at low
frequency, the inductance only rises. In a loop without a plane other nets
count as open circuits, and the result says so.

**Ranges.** The ranges of resistance and inductance hold for every combination
of currents in the loops, not only for each loop alone. This matters for
current between two listed pads, for example from one capacitor to the next.
Its loop is short, so copper beside it or a hole beneath it changes a larger
part of it. The limits that decide whether Trace accepts a board apply to each
loop alone.

The low ends of resistance and inductance follow the real shape of the copper:
all copper of the net on one layer is one shape. Pads and rings count as ideal
for the resistance. For the inductance they are as wide as they are, and two
thirds of the way to their middle count, because current builds up along a pad
that a component touches all over. Where copper goes on beyond the side of a
track, as at a turn, at a branch or in the end of a wider track, the track
counts as wider by twice the length of that opening, and by more at sharp
angles. From the inductance of every stretch comes off what the copper around
it could take over the same length. What touching copper could shorten comes
off as well.

The high ends allow for the opposite. Copper under several parallel tracks
counts for one of them only. Current may follow the copper from the middle of a
pad to a track that leaves it far from there.

**Capacitance.** A quasi-static solution of the layered cross-section gives the
capacitance per length. Pads count as short lines with two open ends
(Kirschning, Jansen and Koster 1981). The rings of a via or a plated pad on the
outer layers see a hole in the plane. They count half, with a range from
nothing to all. The network has capacitance only at the anchor and the listed
pads. Moving the capacitance there keeps the calculated total, which charges
the net when all of it moves against its return. It does not make that total
exact: the stated range still applies. A voltage between two pads of the net
also drives the capacitors at both ends. On `plane-feed` at 10 MHz this
misplaces less than 0.01 % of the current in the copper between them.

The upper end of the range adds up areas. All copper of the net on one layer is
one shape. Whatever other copper lies next above and below cuts it into plates,
each with its own distance, and where there is none, the plane counts as if it
had no holes. The field at the outline and at copper beside it comes on top.
Nothing is averaged along a track, so copper under the end of a stub counts in
full. At the lower end, pads and tracks that lie closer together than their
height over the plane share their field.

**High frequency.** Fast current gathers at edges and between close tracks.
This lowers the inductance and raises the resistance, and both ends are in the
ranges. In the circuit, `damping_ohm` across each inductance raises the branch
to the resistance that the route and its return have at `highest_hz`. The loss
that other nets' copper could add is only in the range. Without that damping,
the pads' capacitance and the feed would ring near 1 GHz, far above the range
in which the values hold.

**Touching copper.** Routers leave bends that graze a pad or a via. Trace
calculates the longest path, without contacts that are not certain, and the
shortest, with all of them. The values follow the longest path. The lower
range covers the shortest.

**Parallel tracks.** Tracks between the same two pads share the current: at
direct current by their resistance, at high frequency so that they store the
least energy. Where they touch all along the way, they count as one track of
their combined width. On the way from a return pad to the plane they always do.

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
| inductance per length, 17.5 to 70 µm copper | boundary elements | −0.4 to +0.2 % |
| capacitance per length, bare, covered and buried | boundary elements | −1.6 to +1.9 % |
| pads at least as wide as their height | three-dimensional boundary elements | −0.4 to 0 % |
| pads down to half their height | the same | +0.7 to +8 % |
| straight bars, square of bars | Rosa 1908, printed examples | within 0.03 % |
| any two straight pieces | numerical integration | within 10⁻⁶ |
| straight, via, branched and parallel routes over a plane | meshed plane | within 1.5 % |
| resistance of a plane between two contacts, radius 0.05 to 2 mm, 0.05 to 30 mm apart | exact solution | lower calculation −5.4 to −0.8 %, upper one −2.7 to +3.8 % |
| the same through necks 0.15 to 1 mm wide, past slits, between rows and fields of holes | fine raster | −7.1 to −2.3 % |
| tracks up to 3 mm wide over a plane that ends beside them, upper range | current filaments | +1.8 to +9.5 % |
| round holes beside and under tracks up to 3 mm wide, upper range | meshed plane | 1.6 to 3.1 times the effect |
| slots across a track, 0.5 and 1 mm wide, 3 to 8 mm long, upper range | meshed plane | 2 to 4.3 times the effect |
| two tracks between the same two pads, 0.6 to 3 mm apart | current filaments | +0.7 to +2.9 %; the ranges hold |
| loops of the `plane-feed` board | meshed plane without holes | −0.4 to −0.5 % |
| loop of the `routed-return` board | numerical integration | within 1 % |
| resistance over a plane, 3 to 30 MHz | current filaments | +8 to +21 % |
| impedance at `resistive_to_hz` over a plane, against the resistance alone | meshed plane | 0 to +7 % |
| resistance at 10 MHz over a plane that ends beside the track | current filaments | +14 to +33 % |
| other nets' copper on every layer of the route's side, 28 cross-sections with one or two branches | current filaments, neighbours short-circuited | all ranges hold at 10 MHz, with 4.5 % to spare for the inductance, 25 % for the loss and 45 % for the capacitance |
| wide pads, stubs, ends and zones that overlap in part, 5 boards | field between the overlapping copper alone, which the true value exceeds | the upper range of the capacitance holds |
| every end of R, L and C for 18 boards with wide and close pads, tracks that narrow, turn, branch or lie on each other, and other copper below and beside | the board's own copper on a raster, without tracks or networks | all ranges hold. Least to spare at the low and the high end: 1 and 12 % for the resistance, 10 and 3 % for the inductance, 10 and 45 % for the capacitance |
| 13 shapes of tracks that meet at 30 to 180° | the same raster | the low end of the resistance holds, at most 20 % below the true value |
| pads 1.2 to 4 mm wide, joined by a track 0.4 to 6 mm long, with either return | mesh of filaments, 0.48 to 0.81 of the value | the lower range of the inductance holds |
| closed turns 2 to 8 mm long, between and beside | meshed plane | the lower range of the inductance holds |
| 51 close track pairs without a plane | current filaments | lower range of inductance holds; resistance at 10 MHz −1 to +57 % |

The raster of the 18 boards does not judge the resistance of the return path,
plane included, because the comparison takes it from the extraction. Nor does
it judge the loss at 10 MHz. Its inductance and capacitance are estimates
themselves: two rasters, of 0.2 and 0.1 mm, are extrapolated to one without a
pitch.

The mesh of the plane adds its own error, for which the range allows 12 % above
the higher and 5 % below the lower of both calculations. These margins are
empirical: they cover the shapes in the two rows on a plane's resistance, each
turned by several angles, and 86 random planes with slits, bridges, holes and
two to four connections. There, for the worst combination of currents, the
plane was up to 9.5 % above the higher calculation on a raster of 0.05 mm and
up to 8.6 % on one of 0.025 mm. It was never below the lower one. No proof
extends the margins to other shapes. Trace's own boards allow no fill narrower
than 0.2 mm.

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
- a component that touches less than three quarters of the length and width of
  its pads. That raises the resistance and inductance of short, wide routes
- the loss at high frequency at turns and in pads. The tests check it for
  straight tracks beside other copper
- surface roughness, plating thickness spread and etching of the tracks, which
  belong in the stack's `relative_uncertainty`
- dielectric loss, radiation and anything above `highest_hz`
- currents in other nets' copper beyond the stated range
- coupling between two extracted nets, including the drop in ground copper they
  share
