# Field calculation

`tracecad.fields` turns a recorded simulation run and a filled board into currents, voltages and fields on the real copper.
Everything it gives is calculated. Nothing is a measurement, and nothing counts as evidence for qualification.

```python
from tracecad.fields import Options, Room, calculate

room = Room(threads=2, memory_bytes=1400 * 1024 * 1024, seconds_left=lambda: 600.0)
found = calculate(design, board, record.moved(placed), placed, Options.from_json({}), lambda text, share: None, room)
found.write(Path("data.trcf"), result=result_id, revision=revision)
found.summary["places"]  # ranked, with net, value, unit, place, moment and a sentence
```

`record` and `placed` come from `tracecad.sim.record` and `tracecad.sim.placement`, see [simulation.md](simulation.md).
A `ValueError` is a refusal, and its text says why.

## When fields are calculated

Bounded `simulation_submit` and `simulation_result` summaries expose `lab_result`
for stored runs; use that handle to request fields. Explicit requests are protected
from automatic replacement, with at most `MAX_EXPLICIT_WAITING = 8` waiting per
project. Claims rotate round-robin between projects. Missing results raise
`ResultDiagnostic` with an actionable reason, such as retention eviction.

Fields follow every Lab run of a general circuit on a routed board by themselves. The run leaves the voltage and current of every pad, and the
calculation starts from these. Another mesh, layer stack or connection uses them again, so it needs no new simulation.

| What you see | What it means |
|---|---|
| Waiting | One calculation runs at a time for the whole site, because one may need all the memory of the worker. The page and `lab_fields` say how many go first. Previews, checks and manufacturing files go before all of them |
| Simulating again | The currents of this run are gone, or it is older than they are. The same simulation runs once more and has to give the same waveform. If it does not, there are no fields: run the Lab again |
| Calculating | The meshes get finer until they agree |
| Ready | The fields can be shown. Calculated, not measured |

Usually one calculation of a project waits: that of the newest Lab run, which takes the place of an older one. A run that simulated for more than a
minute keeps its place, and the newer one waits behind it. Only a new run of the same bench and corner replaces it.

**Time limit.** It is the one of the project, which simulations and firmware runs follow too, 10 minutes unless somebody changed it, and holds for each calculation from the moment it starts. If the
simulation has to run again, that has the whole limit for itself. Raising the limit helps a calculation that already runs; lowering it takes
nothing from it. Agents can give one calculation a number of its own with `max_seconds`, at least 10. It then no longer follows the project.

At the limit you still get fields, from the finest mesh that was finished. They say how wrong they may be. The first mesh always finishes. Start the same
calculation again with a higher limit to get finer ones; with the same limit nothing is calculated again. KiCad also has until the limit to
fill the copper areas, and at least 45 seconds. If it needs longer, update the renders first: the calculation uses their filled board.

**Stop** ends a calculation that waits or runs, within two seconds. It does not start again by itself.

**Earlier fields stay in view.** If a result already has fields and you calculate it again, you go on seeing the old ones until the new ones are ready. If the new
calculation is stopped or fails, they stay, with the reason beside them.

**When it ends without fields**

| Reason | What to do |
|---|---|
| The repeated simulation reached the limit, the memory or the end of the disk | Allow more time, or record less, as the text says |
| There was no room on the disk for the currents | Make room, then start the calculation by hand. The simulation runs again for it |
| Too many samples | Record a shorter part of the run |
| It stood still for 10 minutes, without any work | Start it again. A step that only takes long does not count |
| The board needs more memory than there is, also with the coarser mesh that is tried then | Leave out `mesh_mm`, `refine` and `detail` fine |

**Memory limits.** `summary.limits.availability` gives each of `voltage_drop`, `current_density`,
`return_path`, `magnetic_field`, `electric_field` and `mesh_convergence` a `state` of `full`, `reduced`,
`omitted` or `scoped`, with a `reason`. The mesh's convergence is `limits.availability.mesh_convergence.state` (`converged`, `bounded` or
`unknown`), `error_pct` and `limited_by`. When memory is the limit and no error is known,
`limits.recovery_options` lists up to three candidates, each with `options`, `estimated_mib`,
`estimated_s`, `fits_memory` and `omits` (what the candidate leaves out). A quantity left out for memory says "Not calculated: not
enough memory." in Visualization. Pass `nets` (up to 16 names) and `time_window_s` as `[start_s, stop_s]`
to bound a transient convergence check. It reuses the stored currents, so memory stays bounded, and
`summary.limits.scope` names the `nets`, the `time_window_s` and the `omitted_nets`.

**Evicted results.** When a picture is dropped, the result keeps its compact summary (at most 32 KiB)
with `state` `evicted`, `code` `EVICTED` and a `reason`. It is not calculated again until someone asks
for it, and the places and checks stay readable from the summary.

**Batches.** `lab_fields_batch` calculates up to 64 stored results (their 64-character result ids) with
one set of options, and returns a `batch_id`. Results that are already calculated are reused, at most 8
wait explicitly, and each finished calculation feeds the next waiting result. A result that the byte
limit evicts stops once and is not queued again. Poll `lab_fields_batch_status` with the id until
`status` is `completed`; `next_poll_s` says how long to wait meanwhile. Pass `batch_id` alone to resume
a stopped batch. Starting a batch needs run access; reading its status needs read access.

**What is kept.** Each project keeps 128 MiB of fields and 256 MiB of currents. The oldest go first, and the currents of runs that simulated for more than a minute
go last. The newest always stay, and so does what a waiting or running calculation needs. Currents may take at most a quarter of the disk that is
free when they are written.

**Long runs.** Up to 100,000 samples, all are used. Of a longer run, those are left out that a straight line between their neighbours replaces
within 0.05 % of the largest value of each voltage and current, or within 1 µV or 1 µA. If the memory needs it, the share grows to at most 1 %. The result
names both. Highest values and their moments are those of the samples that stayed. What depends on how fast a current changes can be further off: near fast edges, the
highest magnetic field differed by 1 to 4 % from that of all samples on the two boards compared.

**Memory and processors.** In a container the calculation may use its memory less 648 MiB for KiCad: 1,400 MiB of 2 GiB. Without a container it is
a quarter of the machine's memory, at least 3 GiB. It uses as many processors as it may, at most 8.
On a machine with two or fewer CPU lanes, a calculation runs at lower scheduler priority, and while a
project job is pending it uses one fewer thread than there are lanes, at least one. From about 200 nets with changing currents, a worker with 2 GB may be too small and the calculation then ends as too large for the memory. Raise the
worker's `mem_limit` in that case, as [Hosting](hosting.md) describes.

## Method

| Step | Module | What it does |
|---|---|---|
| Copper | `board.py` | Reads tracks, curves, pads of any shape on both sides, holes and saved fills. Copper it cannot draw removes only its own net, by name. |
| Mesh | `mesh.py`, `raster.py` | Tracks, rings and small pours become triangles. Straight stretches need two of them. Planes and large pours share one grid. A gap narrower than a cell still separates it. |
| Steady current | `conduction.py`, `multigrid.py` | Finite elements and finite volumes in one network per net, joined by plated holes. Pads are ideal contacts. |
| Changing current | `induction.py`, `loops.py` | Stream functions on every plane, and one unknown per independent loop through vias and tracks between planes, so current can change layers at every frequency. |
| Time | `response.py` | Solutions at 9 to 17 real rates span a small space (rational Krylov subspace). In it every moment and every frequency has a closed form. The record is neither resampled nor made periodic. |
| Voltage | `voltage.py` | Equals the circuit's voltage at every pad the circuit knows. Between them it follows the resistance, and the rest follows the inductance of the pieces. |
| Magnetic field | `magnetic.py` | The law of Biot and Savart for all currents, at heights beside the board. |
| Electric field | `electric.py` | Charge on all copper at its voltage, in the layered board. |
| Impedance | `impedance.py` | One value per straight track from the cross-section formulas of [parasitics.md](parasitics.md). |
| Picture | `basis.py`, `volumes.py`, `picture.py` | At most 16 patterns with their strength at every kept moment. |

The mesh gets finer until two meshes agree within 5 % on every ranked value, or until time or memory ends it.
`limits.mesh` states the pitch and in `limited_by` what ended the refinement. `error_pct` is twice the last difference, but at least 2 %: values
may be wrong by up to that much. A value that only one of the last two meshes has does not count there. A note names it, and refinement goes on.

The time only decides whether a finer mesh begins: its end has to be expected before the limit.
What has begun finishes, and no picture is simplified to save time, so a dense board can take longer than the limit. `standard` goes down to a pitch of 0.1 mm and `fine` to 0.05 mm. A finer mesh also begins only if it is expected to fit the memory: with the 1,400 MiB of a 2 GiB container a four-layer controller board of 40 × 30 mm ends at 0.1 mm, by estimate with `fine` too. Voltage patterns, the heights of the electric field,
and patterns of current run side by side on as many threads as `Room` allows (`crew.py`). With the same mesh the numbers do not depend on how many there are.
The time decides how fine the mesh gets, so more processors can lead to a finer one.

One connected piece of copper has at most 3,000 cells. If `mesh_mm` or `refine` asks for more, a note names the size that was used. Below 0.1 mm a coarse mesh
comes first, so there is a result even if the size asked for does not fit the memory.

## Data set

The file starts with `TRCF`, then the version 1 and the length of the header as 32-bit numbers, then a JSON header padded with spaces, then
the arrays. All numbers are little-endian. An accessor is `{"offset", "type", "shape", "scale"}`. Its offset counts from the first byte after
the header, and a value is the stored number times the scale.

- `axis` has 64-bit numbers, everything else at most 32. An array can begin at any multiple of 4 bytes.
- Vectors have the components x, y as in KiCad (down on the page), and up.
- `density` and `magnetic` belong to the basis `current`; `potential`, `electric` and `electric_surface` to the basis `voltage`.
- `magnetic` and `electric` are lists with one entry per distance from the board. Heights are positive above the upper copper and negative
  below the lower one. Each square holds the field at the one point in it where the run is strongest.
- The calculation has one density per triangle, the file one per corner of a triangle (`drawing.py`). The corner values are those that come closest to the calculation over
  all of a net's area on a layer. At 75 moments
  spread evenly over the run and at the strongest one of every pattern, none leaves the range of the calculation in the triangles around it. At no stored moment, for `ac`
  up to `limits.highest_hz`, does one exceed the net's `highest` on that layer.
- A reader mixes the lengths at the corners evenly over a triangle. How far that is from the calculation is calculated over the whole area of the net on the layer, as a root mean
  square at the moment at which its density is highest. Copper that the drawing leaves bare does not count: positions are rounded to 1/65535 of the largest one, 0.7 µm on a
  board of 50 mm, which uncovers at most 0.15 % of any net on the boards tried. At other moments it can be larger. The largest value of any net on any layer, or the largest error of a
  voltage against the net's drop, is part of `limits.reproduction_error_pct`. A note states it if it is
  above 5 % or if triangles were left out. The limit at `highest` causes up to 6 % of it: at sharp corners the calculation itself is higher, and there it has no finite value.
- Tracks have the triangles of the calculation if these fit half of the 8 MiB. If not, every net gets on every layer as many as its current needs: the
  fewest first, then more where the picture is furthest off.
- Voltages have 16 bits per pattern, or 32 where 16 could round away more than 1 % of a net's drop. `limits.voltage_error_v` adds up this rounding, what the patterns
  miss, and how far the voltages can be off between the moments shown. The last two are the largest values at pads, over the samples used, not over all copper.
- A board whose copper needs more than 60 % of the 8 MiB even so gets as many patterns as fit. If not even 4 do, it is refused.
- `electric_surface` is the field along the board beside the upper copper. It is zero on copper.
- `highest` values and `nets.<net>.drop_range` cover all samples used and equal the first places of their kind. A drop below 0.1 mV has a range but no place. For `ac` they and all places cover
  the samples up to `limits.highest_hz`. If no sample lies there, they cover the whole sweep, and a note says that nothing in it is covered.
- `highest` of copper is the mean over 0.04 mm² (on planes at least 0.4 mm away from every edge, pad and hole), because a sharp corner has no finite density.
- Heat (`loss`) is that of one moment. For `ac` it is the mean over a period, half of amplitude squared times resistance.
- `nets.<net>.return` tells which share of the net's return current flows within 1 mm of its tracks, steady and at 10 MHz, if the net
  carried its current alone.

## Limits

- Only copper carries current. Parts are flat connections between their pads, 1.5 mm wide, with a current that fades to both sides. Pins that
  share a pad number are joined the same way. Coils, leads and part bodies add fields that are not shown.
- Tracks and small pours keep their resistive current pattern at every frequency. Skin effect inside a track is not calculated.
- Heat in planes while currents change within nanoseconds is a lower value. In a thin sheet the current at the edge of a hole has no finite
  highest value, so a finer mesh keeps raising it (12 to 24 % per halving at a 0.5 ps step of a controller board), and skin effect adds to it.
- If there are more than 128 connections between planes, pours that tracks cut into strips keep their resistive current too. A note names them.
- `limits.highest_hz` is where the board's diagonal reaches a twentieth of the wavelength in the board. Radiation is not calculated.
- A net without an [`interconnect` entry](parasitics.md) is ideal in the circuit, however well it is routed: all its pads share one voltage. If it carries current,
  the drop along its copper is calculated from resistance alone, parallel parts share its current as if their pads were joined directly, and the net is
  `approximate`. More voltage probes do not change that. A net through which an entry returns cannot have an entry of its own.
- A net whose current is wrong because of an ideal block is `approximate`, too. Its reason names the block and, if known, the size of the error, see [simulation.md](simulation.md).
- A net whose copper is open between pads that exchange current is `missing`, and its reason names the pads.
- A run that changes more often than the samples shown can follow gets a note with how far currents and voltages can be off between them. `limits.reproduction_error_pct` and
  `limits.voltage_error_v` contain it.
- If a large board or many layers need more memory, the electric field is calculated on coarser squares, and a note names their size.
- Without a declared stack a usual one is assumed, and `stack.assumed` is true.
- `gap` places compare copper on the same layer only; the insulation between layers is not ranked. They divide the voltage between two nets by their distance. The field at a sharp edge has no finite highest value.
- The copper alone drops less than the circuit where tracks end on pads, because the extractor counts tracks to the middle of a pad: 70.0 against
  75.3 mV on `plane-feed`, 7 % less. The file shows the circuit's voltage at pads.
- Beside a part, squares of the magnetic field can exceed `highest`, partly through the assumed path in the part: 404 against 362 µT on `plane-feed`.
- A square of `magnetic` or `electric` holds the strongest of a few points in it. At 5 mm height the field at its edge can be up to 13 % higher.
- `electric_surface` beside a track can be too low, because the field rises steeply towards the edge: one square beside a 0.49 mm track it holds 3.06 V/mm
  per volt, and the mean over the same square is 4.25.
- A run without current has voltages and the electric field only. A return path that cannot be calculated is missing alone, and a note names its net.
- A data set holds 16 patterns. If more nets change independently, `limits.reproduction_error_pct` and `limits.voltage_error_v` rise and a
  note says so.

## Evidence

References are closed forms (`tests/fields_reference.py`) and solutions of PyPEEC 5.8 (`tests/data/fields/reference_*.json`), a volume method
that shares no code with this package. Run `uv run --frozen pytest -q tests/test_fields_*.py`.

| Quantity | Reference | Largest difference allowed by the tests |
|---|---|---|
| Resistance of a straight track | closed form | 1.5 % |
| Loop resistances of `plane-feed` | `parasitics.extract` | inside its stated range |
| Return current around a slot, 0.1 and 1 MHz; 10 MHz | PyPEEC | 5 %; 10 % rms over the plane |
| Ten stitching vias between two planes, 0.1 to 10 MHz | PyPEEC | 10 % rms over each plane, 10 % of the largest via current |
| Current through cuts across the plane, every stored moment | the circuit | 2 % |
| Frequencies that played no part | direct complex solutions | 2 % |
| Magnetic field of a strip; a closed loop | Biot-Savart | 1 %; 2 % |
| Magnetic field above planes | PyPEEC | 3 % at 0.1 MHz, 5 % above |
| Capacitance of tracks from 0.15 to 1 mm | `parasitics/lines.py` | 5 % |

## Examples

`tests/data/fields/plane-feed.trcf` is the bench `load-step` of `examples/interconnect/plane-feed`, below 1 MiB.

`examples/fields` holds three boards to calculate fields on. They are exploratory, not reviewed products.

```sh
uv run tracecad import examples/fields/solid-plane.json
uv run tracecad import examples/fields/slotted-plane.json
uv run tracecad import examples/fields/switching-converter.json
```

Then run a bench and look at its fields:

```sh
uv run tracecad lab slotted-plane --settings '{"bench":"load-step","corner":"nominal"}'
uv run tracecad fields slotted-plane
```

The worker calculates the fields after the Lab run; `tracecad fields` shows how far it is, and then the ranked results.

- [`solid-plane`](../examples/fields/solid-plane.json): the return current of one trace in an unbroken ground plane, while its load goes from 0.1 A to 1.1 A in 50 ns.
- [`slotted-plane`](../examples/fields/slotted-plane.json): the same circuit and trace. The return current has to go around a 1.5 x 15 mm slot in the plane.
- [`switching-converter`](../examples/fields/switching-converter.json): the currents of a converter that turns 24 V into 5 V, pulse by pulse.
