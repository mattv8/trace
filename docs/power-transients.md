# Power transients

Check what a circuit does while its supply is plugged in, fades, bounces or fails: inrush, ringing,
hold-up, leftover charge, and whether a fuse opens. This works for any design with a
[`simulation_spec`](simulation.md). All results are exploratory and never count as qualification.

- [Plug in a live supply](#plug-in-a-live-supply)
- [Let a supply fade or fail](#let-a-supply-fade-or-fail)
- [Start from declared voltages](#start-from-declared-voltages)
- [Judge a fuse](#judge-a-fuse) and [a surge suppressor](#judge-a-surge-suppressor)
- [Examples](#examples)
- [Bench fields](#bench-fields), [starting values](#starting-values) and [device parameters](#device-parameters)
- [How far to trust it](#how-far-to-trust-it) and [limits](#limits)

## Plug in a live supply

1. Give the source the resistance and inductance of its lead, and a `contact` that closes after the start:

   ```json
   {"id": "adapter", "net": "JACK", "kind": "dc", "value": 12, "resistance_ohm": 0.08, "inductance_h": 1e-6,
    "contact": {"closed_s": [[1e-5, 1.0]], "closed_ohm": 0.02, "open_ohm": 1e9, "transition_s": 1e-8}}
   ```

2. Start the board discharged with `"initial_v": {"VIN": 0}`. A partly charged board is a nonzero
   voltage. [Name every net](#start-from-declared-voltages) whose charge you know. Several entries in
   `closed_s` make the contact bounce.
3. Give each input capacitor the capacitance it keeps at its working voltage, and its series resistance:
   `"variations": {"C1": {"derating": 0.6, "esr_ohm": 0.004}}`. A ceramic rings most when it is alone.
4. Set `step_s` to a hundredth of the ring period `2π√(LC)` or less. The overshoot is then within 0.2 %.
5. Assert the `max` of the input voltage, and the state of the parts that take the surge (below).
6. Add corners for a longer lead and a stiffer supply with `source_inductance_h` and
   `source_resistance_ohm`.

Compare the result with these estimates for a small resistance:

```text
peak current ≈ (V − V0) / √(L/C)        peak voltage ≤ 2V − V0
```

## Let a supply fade or fail

1. A `pwl` source fades, or shorts the net if it ends at 0 V. A `contact` that opens unplugs the supply
   instead: the input capacitors then keep their charge.
2. Declare logic and regulators as a `current`. A resistor draws less as the rail falls and hides part of
   the droop. `knee_v` is the voltage below which the part stops drawing. For a converter downstream, add
   `power_v`, the voltage at which it draws `value`: its current then rises as its supply falls.
3. Draw a current the part can really have. An MCU that runs on 0 mA makes every hold-up time too long.
4. Give an unloaded net its leakage paths and run for a few time constants.

Build a load from operating states instead of writing its points by hand:

```python
from tracecad.sim.loads import ESP32_CHIP, ESP32_MINI_1_PEAK, Phase, bursts, load_current

idle = ESP32_CHIP["modem_sleep_80mhz"].maximum_a
transmit = ESP32_MINI_1_PEAK["transmit_80211b"].maximum_a
phases = [Phase(idle, 0.02), *bursts(3, Phase(transmit, 2e-3), Phase(idle, 8e-3))]
load = {"id": "mcu", "net": "3V3", "current": load_current(phases, edge_s=1e-5, knee_v=1.8)}
```

The two tables hold published values with their sources and are not the ends of one range. The chip's
transmit currents are typical averages while it sends half of the time. The module's are peaks while it
sends without a pause: use those, and state the pauses yourself. Durations are your statement about the
firmware. Any other part works with its own currents. Compare with these estimates:

```text
constant current:  t = C (V1 − V2) / I        constant power:  t = C (V1² − V2²) / 2P
```

## Start from declared voltages

`"initial_v": {"VIN": 0, "3V3": 2.9}` gives nets a voltage at time zero. These voltages are then the only past
that the run knows. Without `initial_v` a run starts settled, as if its supplies had been on for ever.

Which parts a declaration concerns follows from the connections, never from the size of a part. Ground and nets at an ideal
source divide the circuit into sections. A section without a declared net starts settled, with the currents of its
coils and its heat. In a section with a declared net:

| Part or net | Starts |
|---|---|
| Declared net | At its voltage, at each of its capacitors. This is the voltage at the terminals before any current flows |
| Coil, lead of a source | Without current. To find the voltage at a free end, the solver supplies V × 1 ps / L, 1.2 µA for 12 V and 10 µH. This current fades over the first picosecond as the coil current rises |
| Copper with its capacitance, stray inductance of a resistor | With the current that flows at these voltages |
| Fuse, suppressor | At ambient temperature, the fuse intact |
| Soft start of a converter or supply switch that has power and is enabled | Where its output stands. At 0 V it starts from the beginning, at the final voltage it has finished. A part that is off starts at zero |
| Fault timers and latches | Not tripped |
| Delay of a relay or supervisor | As if the voltages at time zero had stood for long. The report names these parts |
| Net without a capacitor at a coil | Where it stands after that picosecond. Coils in a row share the voltage by their inductance, and a resistor R holds against them for a time of L / R |
| Any other net | Where the declared nets and the sources leave it. The report names each one that stores charge. For each coil or lead that reaches such a net through a junction, a part or a leak, it can be off by 1.2 nA at 12 V times the resistance that feeds it: 12 mV at 10 MΩ. Declare the net to avoid that |

A declared net separates the charge on either side. If a resistor connects both ends of a capacitor, the capacitor
can start with a known voltage even between coils. For example, a divider fed only through coils starts at ground
if its lower resistor goes to ground. A capacitor across its upper resistor starts empty.

A run is refused, and names the parts or nets, if:

- the voltage of a capacitor is not known, because only coils, leads or other capacitors connect one of its ends to a
  source. Coils start without current, and a resistor to ground does not tell how the net was charged. Declare the
  voltage of that net. A net inside an imported model cannot be declared: leave `initial_v` out.
- the current of a source or a load has no certain way at time zero, for example only through a coil or a relay
  contact. Give its net a capacitor to a fixed net and declare its voltage.
- an imported model of such a section contains an inductance.

## Judge a fuse

Bind `fuse0466` (Littelfuse 0466.750) or `thermal_fuse` with the values of another fuse. Both heat, cool
and open once. Probe the state you want to assert:

```json
{"id": "margin", "kind": "device_state", "ref": "F1", "observable": "melting"}
```

| State | Meaning |
|---|---|
| `melting` | 0 at 25 °C, 1 where the published average curve melts the element |
| `temperature` | Of the element, °C |
| `opened` | 0 intact, 1 open. It never returns within a run |

The solver can be wrong by 0.5 % of the melting heat. The element therefore opens at 1.005, and a run is refused
if it ends with `melting` at 0.995 or more and the fuse not completely open. Such a run does not decide whether the
fuse holds: let it run longer, or change the surge. For this accuracy Trace caps `reltol` at `1e-5` (`1e-6` with
`gear`) in a transient with a heating fuse or suppressor. The report notes when Trace tightens a looser request.

- **Must open:** `last` of `opened` at least 0.99.
- **Must hold:** `max` of `melting` below the limit for the number of events.
  [Littelfuse](https://www.littelfuse.com/assetdocs/fuseology-selection-guide?assetguid=d812dff2-1c47-4dc3-bce7-07a4001ddc32)
  allows a share of the melting I²t per pulse, with 10 s to cool in between. A short pulse of the share `s`
  heats the element to `(hot_ratio^s − 1) / (hot_ratio − 1)`. For the 0466.750 that is:

  | Pulses | 100 | 1000 | 10 000 | 100 000 |
  |---|---|---|---|---|
  | Share of the melting I²t | 48 % | 38 % | 29 % | 22 % |
  | `melting` | 0.40 | 0.31 | 0.23 | 0.17 |

- **Continuous load:** at most 75 % of the rating at 25 °C, for the 0466.750 a `melting` of 0.14. Apply the
  published rerating curve above 40 °C; the model is milder there.

Use the metric `i2t` only for pulses up to about 1 ms. Over longer times the element loses heat while the
integral keeps growing: 0.6 A for one second is 13 times the melting I²t of the 0466.750 and heats its element to
0.11. The [controller example](../examples/garage-controller/simulation/README.md#failing-checks-in-detail) has such a case.

## Judge a surge suppressor

`smaj33a` and the generic `tvs` clamp higher as they heat. Probe the state `stress`. It is an index, fitted to the
published pulse rating: 1 at the end of a rated pulse, for any pulse from 1 µs to 10 ms.

- Up to 1, one pulse at 25 °C stays within the published rating. The index is neither a junction temperature nor a
  prediction that the part survives.
- Keep a margin for a hot board and for repeated surges. The datasheet rates only single pulses at 25 °C.
- Above 1 the pulse is beyond the rating. The model does not short or fail there.
- The index uses the rating curve of the Bourns SMAJ series. For another package it is an illustration until you
  have compared that part's own curve.

A fuse in front of a suppressor is a race. The suppressor also limits the current, so a small one can pass its rating
while the fuse holds. The example `hot-plug-input` shows both outcomes.

## Examples

`examples/power-transients` holds three circuits without routing. They are not reviewed products.

```sh
uv run --frozen tracecad import examples/power-transients/hot-plug-input.json
uv run --frozen tracecad lab hot-plug-input --settings '{"bench":"plug-in","corner":"nominal"}'
```

| Design | Question | Result |
|---|---|---|
| `hot-plug-input` | 12 V adapter into fuse, suppressor, 22 µF ceramic and a damping electrolytic | 12.2 V peak. Without the electrolytic 17.7 V, which fails |
| | A 24 V adapter by mistake | The small suppressor passes its rating after 2 ms and the fuse holds, which fails. With a larger one the fuse opens after 0.8 ms, at an index of 0.47. That part is an illustration: its rating curve was not compared |
| `coin-cell-beacon` | 30 mA radio burst from a worn coin cell (30 Ω) | 150 µF keep 2.45 V. Without them 1.80 V, which fails |
| | The same from a flat cell (1 kΩ) | 2.09 V |
| | The flat cell with the 87 µF of [TI SWRA349](https://www.ti.com/lit/wp/swra349/swra349.pdf), appendix A | 1.85 V, which fails the paper's own 2.0 V. The paper credits the cell with `Vmin/Ri`, but it delivers only `(Vp − Vmin)/Ri` |
| `fuse-coordination` | Short in one of two fused branches | Only its 0.75 A fuse opens, after 19 µs. The 3 A main fuse takes 6 % of its melting I²t. With equal ratings the main fuse opens, which fails |
| | 200 % and 100 % of the rating | Opens after 0.11 s; holds for 4 hours |

The cases that fail do so on purpose. The notes in each design name them.

## Bench fields

| Field | Meaning |
|---|---|
| Source `resistance_ohm`, `inductance_h` | Lead and supply impedance, in this order from the source |
| Source `damping_ohm` | Loss resistance across the inductance, for a lead that rings less than its series resistance explains |
| Source `contact` | Last in the lead. `closed_s` lists `[closes, opens]` times. The resistance moves exponentially between `open_ohm` and `closed_ohm` within `transition_s`. A closed contact has only this resistance |
| Contact `breakdown_v` | Voltage at which an open gap starts to conduct, 327 V unless you declare it. That is the least that breaks down air ([NASA-HDBK-4007A](https://standards.nasa.gov/standard/NASA/NASA-HDBK-4007), table 1). It is an assumed clamp, not the prediction of an arc, and no upper limit: every ampere adds 1 V. While a contact moves, this path takes the share of the conductance that the contact has lost |
| Load `current` | `dc`, `pulse` or `pwl` demand in A, with `knee_v` and optional `power_v` |
| Bench `initial_v` | [Voltages at time zero](#start-from-declared-voltages), in V per net |
| Bench `solver` | `max_step_s`, `method` (`trap` or `gear`), `reltol`, and `record_from_s` to store only a late window |
| Corner `source_resistance_ohm`, `source_inductance_h`, `load_scale` | Changes by source or load `id` |

In a transient the first point of a `pwl` load sets its demand at time zero. `value` applies to other analyses.

## Starting values

| Quantity | Value | Source |
|---|---|---|
| Two-wire lead AWG 18, 20, 22 | 0.69, 0.74, 0.80 µH/m and 42, 67, 106 mΩ/m, both wires | [Rosa 1908](https://nvlpubs.nist.gov/nistpubs/bulletin/04/nbsbulletinv4n2p301_A2b.pdf), assuming 0.6 mm of insulation; copper at 20 °C |
| USB 2.0 cable, supply wire | 0.25 Ω at most | 125 mV drop at 500 mA, USB 2.0 section 7.2.2 |
| Bench or wall supply | 0.02 to 1 Ω | Assumption. Measure it if a result depends on it |
| ESP32 chip by state, typical | 10 µA to 240 mA | `ESP32_CHIP` in `tracecad/sim/loads.py`, from Espressif's datasheet |
| ESP32-MINI-1 module, peak while it sends or receives | 112 to 379 mA | `ESP32_MINI_1_PEAK`, the same file |
| Contact when closed | 20 mΩ | Assumption |

## Device parameters

`thermal_fuse` and `tvs` accept any package. Their defaults describe the 0466.750 and the SMAJ33A, so
declare every value for another part.

| `thermal_fuse` | Take it from |
|---|---|
| `cold_resistance`, `melting_i2t`, `open_resistance` | The datasheet table |
| `fusing_current` | The right end of the time-current curve, 100 s or more |
| `hot_ratio` | Hot to cold resistance at melting. With `w` = rated voltage drop / rated current / cold resistance and `q` = (rated / fusing current)²: `1 / (1 − (w − 1) / (w q))` |
| `melting_rise` | `(hot_ratio − 1) / 0.0039` K for copper. It scales only the reported temperature and the effect of the ambient |
| `body_share`, `body_time`, `board_share`, `board_time` | Shape of the curve from about 10 ms to 1 s, and above 1 s. Start with the defaults, drive the fuse with a few currents of the curve, and adjust until the opening times agree |
| `opening_time` | Assumption, 10 µs. It matters above about 20 times the rating |

| `tvs` | Take it from |
|---|---|
| `breakdown_voltage` | The datasheet; use the maximum for the highest clamp |
| `surge_power` | Rated power for 10/1000 µs |
| `heating_rise` | 0.84 × (clamping voltage for 10/1000 µs − maximum breakdown voltage) |
| `dynamic_resistance` | 0.25 × the same difference / rated 10/1000 µs current |
| `breakdown_tempco` | The datasheet; 0.0009 to 0.001 per K for 15 to 40 V parts |

The two rules split the published clamp into heating and slope. They were fitted to the SMAJ15A and the
SMAJ33A, which also have an 8/20 µs clamp.

New `fuse0466` and `smaj33a` bindings use version 2. A saved design keeps the version whose digest it
stores. In version 1 the fuse is a fixed resistor, and the suppressor neither heats nor tells a short surge
from a long one.

## How far to trust it

| Compared with | Result |
|---|---|
| Closed form of a series RLC insertion, three damping ratios, trapezoidal and gear | Peak current 0.1 %, voltage 6 mV of 12 V, ring frequency 0.2 % |
| Separate integrator for the example with fuse, suppressor and damping | Current, voltage and fuse heating 0.1 %. It uses the same heat law, so it checks the solver and not the law |
| Declared starts in the coil and lead tests: first sample solved in fractions, then 10 ps, 100 ps and 1 ns integrated separately | 0.2 % at the first sample and 1 % at the later samples, relative to the largest absolute starting voltage or 1 V, whichever is larger |
| Separate integrator for coils, leads, and coils and capacitors with bias curves that start from declared voltages | Peak current and voltage 0.2 % |
| Refined run or exact integrator for the peak heat of a fuse: surges, overloads and trains of up to 300 pulses, every allowed step, tolerance and method | 0.5 % of the melting heat |
| Droop, recovery and hold-up of constant-current and constant-power loads | 0.4 mV of 3.6 V, 1.5 mV while starting into a load, hold-up time 0.2 % |
| Decay through leakage, regulator discharge, a converter's body diode and a blocked multiplexer | 8 mV of 3.3 V, charge balance 0.2 % |
| Published time-current curve of the 0466.750, 16 points from 1 ms to 100 s | Within 2.5 % of the current, [half of them fitted](#what-the-fuse-curve-shows) |
| The same for the 0.5, 1, 2 and 3 A ratings, with `thermal_fuse` | 2.2, 1.8, 6.9 and 2.3 % at the fitted points; 4.4, 5.3, 12.7 and 4.8 % at the others |
| Published rerating of the fusing current, −60 to 40 °C | 3.5 % |
| Clamping voltages of the 56 Bourns SMAJ parts, with `tvs` and the two rules above | 10/1000 µs within 2 %, 8/20 µs within 6 % |
| Clamping voltage of the SMAJ33A for 8/20 µs in STMicroelectronics' datasheet | 6 % lower than published |
| Pulse rating curve of the SMAJ, 1 µs to 10 ms, and its continuous rating (both used for the fit) | `stress` 1 and temperature rise within 5 % |

### What the fuse curve shows

Eight of the 16 points were used to fit the model. The other eight lie between them on the same printed curve, and
which eight to fit was decided after a first attempt had missed some of the others. So they show that the shape
fits, not how another fuse behaves. The datasheet gives no spread of real fuses along its average curve. It bounds
only 100, 200 and 300 % of the rating.

### Measured hot-plug traces

[Linear Technology AN88](https://www.analog.com/media/en/technical-documentation/application-notes/an88f.pdf)
measured what a 24 V adapter does to a 22 µF ceramic behind 1 µH. Its loop resistance is unknown, so it was
fitted to the first trace. The loss of capacitance with voltage is an assumption, 50 to 65 % at 35 V:

| Input | Measured peak | Model |
|---|---|---|
| 22 µF ceramic | 40.8 V | 40.8 V (fitted) |
| with 22 µF and 0.5 Ω in parallel | 30 V | 28 to 30 V |
| with a 47 µF electrolytic | 25 V | 25 to 27 V |
| with a P6KE30A suppressor | 32 V and 35 V in two figures | 35 V |
| 10 µF ceramic alone | 57 V | 46 to 48 V, too low |
| 22 µF ceramic behind 10 µH | 41 V | 54 to 61 V, too high |

The last two rows are misses. The note names neither the capacitors nor the losses of its 10 µH inductor. A seventh
trace, 10 µF behind 10 µH with 50 V, is left out: a MOSFET clipped it.
With a constant capacitance the model overestimates the damped peaks by 12 and 25 %. Declare the loss with
voltage of your ceramic when a peak decides something.

Ngspice 47 and 45.2 give the same verdicts.

## Limits

- **Arcs** below the breakdown voltage of the gap are not modelled. A real contact that opens under load
  arcs longer and interrupts more gently.
- **Suppressors** follow their data sheet at 25 °C and for single pulses. Capacitance, leakage and failure are not
  modelled.
- **Leads** are one constant inductance, without cable capacitance or skin effect.
- **Fuses** open within `opening_time` after melting. Arcing and the clearing I²t are not modelled, nor is
  fatigue from repeated pulses. Compare the voltage across the open fuse with its rating yourself.
  Published curves are averages: a datasheet guarantees far less. An operating point never opens a fuse; it
  reports a `melting` above 1 instead.
- **Resettable fuses (PTC)** are not modelled, because `opened` never returns.
- **The first picosecond** brings a charge of at most V × (1 ps)² / 2L onto a declared capacitor behind a resistor
  and a coil. At 12 V and 1 nH that is 6 fC: 6 mV at 1 pF, 60 µV at 100 pF and 60 nV at 100 nF.
- **Nearly floating nets** can show numerical ringing at very short steps. For a floating supply behind a contact
  that closes later, the comparison above covers only the first sample.
- **A coil between two declared nets** starts without current. If one of them carried a load before, declare what its
  capacitors hold; the current itself cannot be declared.
- **Long runs.** A Lab run has the time that its project allows, and as many samples as fit into the memory. To save both,
  split a long decay from the fast event that starts it, or store a late window with `record_from_s`. Studies, gates
  and closed loops with firmware end above 100 000 samples, 16 MiB or their own time limit.
