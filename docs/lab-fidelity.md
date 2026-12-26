# How far to trust the Lab's simulations

This page covers nine gaps between the Lab's simulations and the circuits they describe. For each gap it says
what was wrong, what the simulation does now, how to repeat the evidence, and what is still open.

Everything here is simulation and emulation. Nothing was measured on a physical board, and no result approves
a board for manufacturing.

**Circuit verification with release ngspice 45.2:**
the same nine of 427 checks fail in 53 packaged garage cases. The converter
and multiplexer campaigns have the same verdicts as on `0f8836b`. The unrestricted tolerance
search still fails, and the restricted search passes in the tested range. The [study results](variability.md#example-the-garage-transfer)
name the tested revision. The declared `100 → 53.3 µs` packaged firmware pair remains unverified.
These results apply to the tested designs and conditions; none approves the current garage board.

- [The nine gaps](#the-nine-gaps)
- [What does not pass](#what-does-not-pass)
- [What is generic and what is not](#what-is-generic-and-what-is-not)
- [Evidence for each gap](#evidence-for-each-gap)
- [How the evidence was made](#how-the-evidence-was-made)

## The nine gaps

| Gap | Before | Now |
|---|---|---|
| [1. Firmware and circuit](#1-firmware-and-circuit) | Firmware and circuit exchanged values at up to 16 times, at the nominal corner only. A change of the contact or of a pin between two of them was lost | Both run from power-on until they agree on every event. The result is then checked with a finer solver and other input readings |
| [2. Brown-out](#2-brown-out) | The detector was not linked to a supply, and its effects were reported as not modelled | The supply is compared with the selected level. Interrupt, reset, flash and radio follow |
| [3. RMT memory](#3-rmt-memory-written-while-it-is-sent) | A write to the memory of a running pulse was reported as not modelled | The write takes effect where the transmitter has not read yet. A write that may come too late is still reported |
| [4. Step-down converter](#4-step-down-converter) | Averaged, with a fixed efficiency of 80 % and assumed loop constants. No ripple, no loop response | A pulse-by-pulse form and an averaged form share one controller. Both have losses, dropout and a loop response |
| [5. Combined tolerances](#5-combined-tolerances) | One constant changed at a time, on the garage circuit only | Any inputs of any bench vary together inside declared bounds, and a search looks for the worst margin |
| [6. Power transients](#6-power-transients) | Supplies with at most a resistance, resistor loads, a fuse that never heats | Leads, bouncing contacts, realistic loads, stored charge, and fuses and suppressors that heat |
| [7. Copper of the board](#7-copper-of-the-board) | DC resistance of one named net of the garage board | Resistance, inductance and capacitance of any routed net, with a range, or a refusal with the reason |
| [8. Supply transfer](#8-supply-transfer) | A study that was run once by hand | CI solves all 108 cases on every change and fails if one is missing |
| [9. Power multiplexer](#9-power-multiplexer) | The packaged model connected the new supply before it released the old one | Both paths are off for the published delay, as in the built-in Lab |

## What does not pass

These results are as real as the passing ones. Read them before you rely on a green check.

**Firmware in the emulator**

- **One of the 17 fault cases fails, so the `firmware-faults` gate stays blocked.** `A7-mwdt0-cpu` resets one of
  the two CPUs. The other one then executes memory that the boot overwrites, and writes to registers that are
  not modelled. What a chip does there depends on the contents of its memory.
- **`A8` passes only because the emulator starts slowly.** A brown-out interrupts a relay pulse, and the pulse
  goes on until the firmware's start-up code resets the peripheral. With a faster start that reset cuts the
  pulse, and the case fails. [The table](../tools/esp32/qemu/README.md#patch-0024-rmt-transmissions-follow-the-apb-clock)
  shows both. Only a measurement can tell which start a board has.
- **The declared `100 → 53.3 µs` packaged garage pair stays unverified.**
  On `0f8836b` under the 20 s solver limit, the declared 100 µs step failed on the first solve (`5344b5`,
  ngspice 45.2). In a `200 → 100 µs` attempt on ngspice 47 (`6f4cd2`) both 200 µs nominal loops closed and
  agreed (one 249.430 ms press and 0.400 µA in both idle contacts; 0.395 µs max fixed-output shift at
  100 µs), and the finer solver's own loop then exceeded 20 s (17.740 CPU s before extra stops,
  `inconclusive`, all four checks `unknown`). `5f2db63` raised the per-solve limit from 20 s to 120 s for
  coupled runs only; the checks, the 16 MiB raw limit and the 100,000-point limit are unchanged. One nominal
  `200 → 100 µs` run on `5f2db63` (ngspice 47) closed with all four checks passing and a 4.43 ms
  `press-length` margin (249.430 ms against 245 to 255 ms). The same run on `e83fb3b` with the image's patched
  ngspice 45.2 on x86-64 closed too, with the same checks and margin. The declared `100 → 53.3 µs` pair was not
  repeated under the 120 s limit: scaling linearly from the measured 10.42 MiB (38,795 points) at 100 µs
  estimates about 19.5 MiB at 53.3 µs, above the unchanged 16 MiB limit.
- **The nominal pump verdict depends on the solver build.** On `b0fbe60` with real `lab-pump` firmware,
  Linux x86-64 ngspice 45.2 closed `nominal`; Linux x86-64 ngspice 47 reported `inconclusive`, as did
  ngspice 47 on macOS arm64 at `7dd3f5a`. See [the pump replay](firmware-replay.md#run-the-pump) for the
  message and the solver to use. `unplugged` closed with its intended failing check.
  `cold`, `weak` and `weak-early-reset` are inconclusive: `weak` was unfinished
  at a 2 h host cap (`2228888`), and a 4 h run on `0f8836b` (ngspice 45.2) finished inconclusive with
  `unbroken` and `lowest` failing and `stopped` unknown, because the below-range loop with all outputs
  low raised a new doubt at 0.755 s that the chip ran outside 3.0 to 3.6 V.
- **A brown-out does not release a relay at once** in any variant that was tried. The first closure lasted 163
  to 375 ms instead of 250 ms.
- **Below 2.7 V the flash is outside its operating range.** A run can assume operation below
  that level without recording a flash command. The absence of a command is not evidence that
  the flash would work there.
- **The low corner of a supply cut during a door command has no verdict.** Two detector falls and
  reset can reach the chip in different orders. Trace tests the order of two events, and cannot
  settle all three. See [the three corner results](firmware-coupling.md#losing-power-during-a-door-command).
- **Two other supply-loss scenarios were documented as inconclusive in `2228888`:** a supply cut with the production
  image and a supply that bounces at startup. If all three relay pads were high, the chip's brown-out
  detector and the supervisor's reset could come within 10 µs of each other, too close to order.
  The newer corner tests did not repeat these scenarios.
- Matching crossings by number still has [four known limits](firmware-coupling.md#times-are-not-exact).
- **A networked run can end early if the computer stalls.** Such runs follow the computer's clock, and so do sessions
  with **Power on** in the firmware lab, which are never evidence. 1 of 30 networked runs ended like this. After 14 of
  40 deliberate pauses of 0.4 to 1.2 s the firmware restarted, 6 times with `Interrupt wdt timeout`. All other runs
  count instructions, and pausing them changes nothing.

**Parts of earlier releases**

- **Nine released versions of seven part models can show a wrong state without a message.** For example, the relay
  `aqy212sx` closes its contact at 2.2 mA where 3 mA are declared, the supervisor `tlv803ea29` can end a reset after
  27 ms instead of 200 ms, and `tps3808g01` can hold a 1.8 V supply in reset for good. New versions cure them.
- A pinned design keeps the old model and its fault. The Lab checks for `KNOWN_FAULT` notices each time you select
  a report. An older report without model digests still opens if its revision is unreadable. `UNKNOWN_MODEL_VERSION`
  means that later warnings may be missing. Offline, a cached report shows only its original notes and offers **Retry**.

**Failures found while checking the new models**

- On a disabled converter the solver could report a negative input and output with no source to drive them.
  Checking only the initial state missed a second case: the input contact opened eight periods into the run.
  Rejecting every negative voltage would also reject a real reverse feed.
- A discharged capacitor bank exposed a different problem. To find a current of about 80 µA, ngspice 47
  subtracted two numbers of about ten million amperes with `trap`, or 59 million with `gear`. The smallest
  difference it could represent there exceeded the tolerance, so the run stopped. Even adding a check that
  never fired could change the order of the equations and expose this rounding error.
- On the TPS3808G01, one curved voltage dip did not restart the reset timer. RESET released at least 13.340 µs
  early on ngspice 45.2. In another run the dip counter went negative on recovery. The next dip asserted RESET
  at least 159.859 ns late on 45.2 and 84.062 ns late on 47. These are errors against the model's timing rules.
  The corrected timer met all 20 timing windows, but following the dip and its recovery takes more solver steps.
- **Coarse steps can make RESET assert early as well as miss a dip.** In version 2 of the TLV803EA29
  and TPS3808G01, nine assertions came before the earliest time allowed by the accepted input samples:
  one on ngspice 45.2 and eight on 47, at 1.929–3.719 requested steps per ripple period. The largest
  measured lead was 12.092 µs. The 5 % count error in the model note is an earlier observation, not a
  bound on RESET timing or its direction.
  Set `max_step_s` to at most one tenth of the shortest relevant period or slope, and well below either
  side's dwell time if a threshold is crossed briefly. At one tenth of a period, four flagged runs returned
  within bounds and five exceeded the validation budget. This step size does not guarantee accuracy.
  An `UNDECIDED` or unavailable run gives no timing verdict.
- In a separate [check of 169 inductive leads](simulation.md), 54 had no local capacitor. Before the timer
  change the solver stopped on nine of those 54 on each version. It now stops on 12 with ngspice 45.2 and
  10 with 47. Two other cases on each return `UNDECIDED`. Of the 115 with a capacitor, one exceeds 100,000
  samples on both solvers (a TLV803EA29 with 100 nF). None of these refusals gives a RESET verdict.
- The original multiplexer model showed −47.12 mA against a positive 2.732 V drop during a restart. In a
  separate case, the second input took at least 1.849 % too long to reconnect. Finer steps cleared those flags,
  but one coarse and fine pair still disagreed about whether the restart was cold or warm. Another run returned
  `UNDECIDED` after repeated threshold crossings, so there was no restart measurement.

**Standalone solver test**

- ngspice 45.2 crashed while reading a generated test deck with `pwl()` of a constant,
  such as `pwl(2.5, ...)`. This test did not establish whether Trace emits that form.
  The stopped solve gives no circuit verdict.

**The garage controller, which is a draft**

With release ngspice 45.2, nine of 427 checks fail across the 53 packaged cases. They are the
same nine that failed on `0f8836b` with ngspice 45.2 and 47. Two have to, because a relay is stuck there. The README
[explains each one](../examples/garage-controller/simulation/README.md#failing-checks-in-detail).

- In the packaged `idle-decay` bench at 29.5 mA, EN stays above 0.6 V while 3V3 is below 3.0 V for
  1.3 ms, beyond the assumed 1 ms allowance. The built-in [Power-down check](#6-power-transients)
  measures a different signal: at zero programmed MCU load, its modeled running state stays high
  for up to 2.94 ms below 3.0 V.
- Connecting a stiff accessory supply draws a peak of about 21 A for microseconds. The illustrative 2 A limit fails.
- A peak check misses a problem at the connector. In `accessory-insertion/stiff-30v` the contact finishes closing
  at 10.01 µs, and D10 turns off at about 15.028 µs from the start of the bench. The instantaneous `ACC_IN`
  voltage there depends on the solver settings. Don't use the trough or the diode's reverse peak as a rating.
- 150 ms after a transfer to USB the idle converter output is still above 3.2 V. It needs about 4 s to reach the
  assumed 1 V.
- In a slow decay the fuse's I²t exceeds the value that melts it in a short pulse. Its element stays cool, because that
  value holds only for pulses up to 1 ms.
- During an automatic reset EN stays above 0.6 V for 2.3 ms while the rail is below 3 V. That comes from the bench, which
  drives two pins before their chip has power.
- **The built-in Lab model of the supply transfer falls 0.3 mV below 3.0 V, to 2.9997 V,** when its 54 uncertain
  inputs stand at their worst ends at once (12 V, 500 mA, 80 °C). Its corners count the tolerance of the converter's
  reference twice, 0.970 V instead of TI's 0.985 V. With the published tolerance the same case gives 3.0445 V, 45 mV to
  spare. [The study](variability.md#example-the-garage-transfer) compares it with the packaged circuit.
- **The packaged circuit fails its 58-input `every-range` study:** with release ngspice 45.2, 343 of
  2,715 cases break the 3.0 V check limit. The lowest rail found by that search is 2.907651 V;
  the search does not prove that no worse combination exists.
  See the [two searches](variability.md#example-the-garage-transfer) for the tested ranges and finer checks.

**Comparisons with published data that the models miss**

- Two of six measured hot-plug traces: a 10 µF ceramic alone reaches 57 V, the model gives 46 to 48 V. A 22 µF ceramic
  behind 10 µH reaches 41 V, the model gives 54 to 61 V.
- The multiplexer follows its datasheet table. The one waveform that TI published is about half as deep.
- Converter efficiency between 1 and 10 mA is off by up to 12 points, worst at 1 mA and 48 V.

## What is generic and what is not

The garage controller is one demanding test circuit. The general path of the simulation does not know it. Generic
parts take their topology, values, pins and limits from the design and were shown on circuits that have nothing to
do with the garage board.

| Gap | Generic | Specific to a device | Example or test only |
|---|---|---|---|
| 1 | Closed loop, its verification, pins and supply of a chip, any `tran` bench | ESP32 script lines, reset states, brown-out levels | Oscillator and pump boards; the garage circuit as one user |
| 2, 3 | Script lines for supply and enable; every RMT channel, pin and divider | ESP32 registers; write times of one flash chip | Guests on other pins than the garage; the 17 garage fault cases |
| 4 | `buck_switching`, `buck_averaged`, loop measurement | LMR36510A values | 24 V to 5 V and 12 V to 1.8 V converters |
| 5 | Studies of any bench; passive parts with bias, temperature, ESR and ESL | Capacitor curves of named parts | Hold-up, undervoltage and filter circuits; the garage transfer |
| 6 | Leads, contacts, loads, `thermal_fuse`, `tvs` | Littelfuse 0466.750, SMAJ33A, ESP32 currents | Hot plug, coin cell and fuse coordination; garage stress cases |
| 7 | Extraction of any routed net of a generated board | none | Two coupon boards; the garage 3V3 feed |
| 8 | Case matrices of any design, with time limits and merging | none | The 108 garage cases and their limits; a 24 V hold-up circuit |
| 9 | `power_mux` | TPS2116 values | Three small circuits; the garage board |

## Evidence for each gap

Run every command from the repository root. Those of the first three gaps need PlatformIO and the
[emulator image](esp32-lab.md), which is built once:

```sh
docker build -f docker/Dockerfile --target emulator -t trace-emulator:local .
```

The others need `ngspice`.

### 1. Firmware and circuit

The emulator runs the real firmware, ngspice runs the declared circuit, and each gets the other's events until both show
the same history. A verdict is `closed` only if the checks agree on replay, with a finer solver and in the
alternatives tested. These include both input thresholds, both orders of close events and each possible logic
level of a pad whose state is unknown.

These fixtures used release ngspice 45.2 on Linux x86-64, on an earlier integration before
`08d9378` (v0.45.0). That code predates the multiplexer ramp and finer relative-tolerance changes
in v0.45.0 as well as the later [coupled timing corrections](firmware-coupling.md#times-are-not-exact).

| Firmware fixtures | Verdict |
|---|---|
| Oscillator, four corners and two feeds | All six `closed`; all 18 checks passed. |
| Pump, five corners | `nominal` and `unplugged` `closed`; `unplugged` had its intended failing check. `cold` and `weak` were `inconclusive`. `weak-early-reset` stopped. |
| Garage contact feedback, three corners; stalled core; native controller | All five `closed`; all 15 checks passed. |
| Garage supply cut during a door command, three corners | High `closed`; nominal and low `inconclusive`. See the [later results by corner](firmware-coupling.md#losing-power-during-a-door-command). |
| Brown-out, both cases | Both `inconclusive`; three checks `unknown` across their three corners. |

Twenty of the 21 fixtures completed: 14 `closed` and six `inconclusive`. In `pump-weak-early-reset`,
one solve reached the 120 s limit while the test server was short of memory. The partial report
says `inconclusive` and gives no verdict on the board.

A separate release-solver run of the nominal packaged garage board with the corrected ramp
closed at `200 → 100 µs`, with all four checks passing in 2,497 solves, including 2,434 margin solves.
Relative to the old ramp, only the press length changed: it rose by 9.9 ps in a 249.430 ms press.

Earlier firmware comparisons:

| Real firmware on | Verdict |
|---|---|
| Oscillator example, four corners, plus ideal and extracted feeds | All six `closed` on native Linux ngspice 45.2. All 18 frequency and voltage swing checks passed |
| Pump example, all five corners | On Linux x86-64 at `b0fbe60`, `nominal` `closed` with ngspice 45.2 (three checks passed, 15 loops, 465 solves, 378 margin solves). With ngspice 47 it was `inconclusive` (three checks `unknown`, 3 loops, 20 solves, no margin solves). At `2228888`, `unplugged` `closed` with its intended failing check; `cold` and `weak-early-reset` were `inconclusive`; `weak` was unfinished at a 2 h host cap. On `0f8836b` (unchanged pump circuit, 4 h cap, ngspice 45.2): `weak` finished `inconclusive`, with `unbroken` and `lowest` failing and `stopped` `unknown` |
| Packaged garage circuit with real firmware, nominal corner | On `0f8836b` (20 s limit): `failed` on the first 100 µs solve (`5344b5`, ngspice 45.2) and `inconclusive` in the 100 µs finer loop from 200 µs (`6f4cd2`, ngspice 47, all four checks `unknown`). On `5f2db63` (120 s coupled-solve limit; checks, 16 MiB and 100,000 points unchanged): one `200 → 100 µs` run on ngspice 47 `closed` with all four checks passing (4.43 ms `press-length` margin). On `e83fb3b` with the image's patched ngspice 45.2 (x86-64) the same run also `closed`, with all four checks passing and the same 4.43 ms margin. The declared `100 → 53.3 µs` pair was not repeated (estimated ~19.5 MiB at 53.3 µs from 10.42 MiB at 100 µs) |
| Garage circuit with feedback from its door contact, three corners, and with a stalled processor core | `closed` in the earlier runs |
| Two other garage supply-loss scenarios | The supply cut with the production image and the supply that bounces at startup were [documented as inconclusive](#what-does-not-pass) in `2228888`. Neither was repeated. |

```sh
pio run -d firmware/esp32_guest/lab_oscillator
uv run python -m tracecad.sim.firmware.couple examples/coupling/oscillator.json \
  --build firmware/esp32_guest/lab_oscillator/.pio/build/lab-oscillator \
  --image trace-emulator:local --corner nominal --report oscillator.json
pio run -d firmware/esp32_guest/lab_oscillator -e lab-pump
uv run --frozen python -m tracecad.sim.firmware.couple examples/coupling/pump.json \
  --build firmware/esp32_guest/lab_oscillator/.pio/build/lab-pump \
  --image trace-emulator:local --report pump.json
```

The oscillator command selects one corner. The pump command runs all five.
For the pinned guests, routed feed and garage comparisons, [replay the firmware checks](firmware-replay.md).
See [how to run a guest](firmware-coupling.md#run-an-example) and
[how to check electrical feedback](esp32-lab.md#run-the-diagnostic-guest-with-electrical-feedback).
The [frequency regression tests](../tests/test_coupling_frequency.py) run without an emulator:
`uv run --frozen pytest -q tests/test_coupling_frequency.py`.

The six direct runs used the verifier at `20151d03` and the oscillator input now checked in.
Each repeated the nominal loop and checked 17 variants. All 4,298 observations covered the
required window. Tightening `reltol` from the historical `1e-3` to `1e-4` reduced the largest
raw edge error across the four plain corners from 10.244 to 0.611 µs. At `wide`, the largest
**corrected** error increased from 2.890 to 4.304 µs.

With extracted copper, the 60,000-step budget limited refinement to 25 → 8.333… µs.
The effective ratio was 3, so the correction factor was 3/2. The peak error against the
[RC calculation](firmware-coupling.md#when-each-edge-causes-the-next) went from 0.309 to
322.632 µs measured from the first drive, or 0.313 to 22.574 µs relative to the first comparator
edge. `known_to_s` was 327.937 µs. The 5 µs agreement check does not guarantee 5 µs accuracy.
The built-in 7 s loss cases use a separate path, with 250 → 125 µs steps.

Instructions
run at a fixed rate, so the length of a computation and of a boot is not that of a chip. Pads
have no clamp diodes, and the ADC, buses and radio see no circuit. See
[firmware in closed loop](firmware-coupling.md#limits).

### 2. Brown-out

| Check | Result |
|---|---|
| Fault case `A8` on the controller fixture, three runs | 14 of 14 checks, under the condition [above](#what-does-not-pass) |
| Each of the eight levels, on another module and other pins | A dip to the level does nothing. A dip 1 mV lower trips the detector |
| 29 stated cases of that guest, three runs each | All as stated, with identical records: restart by ESP-IDF's handler, reset by the detector, a supply that stays low, enable, radio, a dip in a flash write |

```sh
pio run -d firmware/esp32_guest/lab_brownout
uv run python firmware/esp32_guest/lab_brownout/run.py --image trace-emulator:local \
  --build firmware/esp32_guest/lab_brownout/.pio/build/lab-brownout --runs 3
```

For the controller cases, [build the `native-rmt` fixture](esp32-lab.md#the-fixture-build) from
[garage-door-opener `25a914677e80ea7dbf87eb57dd820128aa368d0e`](https://github.com/mattv8/garage-door-opener/tree/25a914677e80ea7dbf87eb57dd820128aa368d0e).
Use that commit as `--source-commit` for both the [pulse command](esp32-lab.md#the-pulse-command)
(`A1`–`A5`) and the [fault command](esp32-lab.md#the-fault-command) (including `A8`).
The fault gate stays blocked by `A7-mwdt0-cpu`.
The [faster-start A8 controls](../tools/esp32/qemu/README.md#patch-0024-rmt-transmissions-follow-the-apb-clock)
use modified images. They show why the result depends on boot time.

The references are Espressif's technical reference manual, its datasheet and the ESP-IDF sources. Each rule of the
model cites one or is marked as assumed, with what follows if it is wrong
([`models.json`](../tools/esp32/qemu/models.json)).

Open: levels have no spread, hysteresis or delay. Whether the radio works after a dip without a restart is not
documented, so the model reports it.

### 3. RMT memory written while it is sent

| Check | Result |
|---|---|
| Fault case `A9-end-marker`, three runs | 14 of 14 checks. GPIO25 is high for 250.000 ms |
| Frames of 63 to 480 items through ESP-IDF's unmodified driver, two channels, other pins | 3960 of 3960 edges, 7 ns worst case against a separate calculation. The emulator's instruction clock is 8 ns |
| The same driver with refills that come too late | Refused, with seven records |

```sh
pio run -d firmware/esp32_guest/lab_rmt_stream
uv run python firmware/esp32_guest/lab_rmt_stream/run.py --image trace-emulator:local \
  --build firmware/esp32_guest/lab_rmt_stream/.pio/build/lab-rmt-stream
uv run --frozen pytest -q tests/test_esp32_rmt_stream.py
```

The [stream guest instructions](../firmware/esp32_guest/lab_rmt_stream/README.md#run-it)
include the late-refill build. The pytest command checks recorded taps.
For `A9-end-marker` use the [controller fault command](esp32-lab.md#the-fault-command).

Open: receive mode, FIFO access, continuous transmission and the carrier are refused or reported. Stopping a
transmission does not release a relay at once: at the controller's tick the pad can stay high for up to 204.8 ms.

### 4. Step-down converter

| Check | Result |
|---|---|
| Pulse-by-pulse form against an exact solver, four converters through a step of the input voltage | Every pulse matches. Peak current within 2 % of the ripple |
| Loop gain of the averaged form against sampled-data theory, 12 random converters | Crossover within 2 %, phase margin within 1° |
| Averaged form against the pulse-by-pulse form, load steps | Swing of the output within 6 % |
| Converter campaign at `576c54e`, including forced unplug `8650-1` | Both engines passed 50 ordinary checks and 1,137 expanded checks. These include 2 and 21 expected refusals respectively |
| Expanded converter campaign, release ngspice 45.2 on Linux x86-64 | 1,135 of 1,137 passed, including the 21 expected refusals, as on `0f8836b`. No averaged-form failure; `8650-1` passed. The pulse-by-pulse cases `8800-start` and `8802-reconnected input` reached the raw output limit on both tested 45.2 builds on the same workstation. Neither returned a waveform. The archived `0f8836b` run used the same converter sources as `0425b6b`. |
| LMR36510A load steps against two figures that were not used for the fit | −105 / +94 mV against −99 / +86 mV, and −180 / +151 mV against −167 / +167 mV |

```sh
uv run tracecad import examples/converters/lmr36510a-5v.json
uv run tracecad lab lmr36510a-5v --settings '{"bench":"load-step","corner":"nominal"}'
uv run --frozen pytest -q tests/test_converter_switching.py tests/test_converter_loop.py tests/test_converter_lmr36510.py
uv run --frozen pytest -q 'tests/test_converter_campaign.py::test_an_unplugged_board_only_loses_energy[8650-1]'
```

See the [converter evidence](buck-model.md#evidence) for the separate expanded campaign.

Open: with an input close to the output, the real part lowers its frequency at half load where the model does not, so
its ripple can be twice the modelled one. In an overload the averaged form shows too little current where a pulse would
have to be shorter than the minimum on-time. See the [limits](buck-model.md#limits).

### 5. Combined tolerances

Both searches use the same 58 input ranges. The peak and valley current limits move
together, leaving 57 independent axes. New model equations changed the generated
circuits, so the earlier minima cannot stand in for the current searches.

The original 58-input `every-range` search found **2.907717 V**, below 3.0 V. **After seeing that failure**
we restricted `rated-converter` to combinations with at least 1 A of headroom over a full switching period
in the model. The original search under that condition found 3.066333 V. The separate built-in Lab study
also failed, at **2.9997 V**.

With release ngspice 45.2, both studies varied one input at a time in 96 single changes
and found a minimum of 3.116401 V. Only moving inputs together exposed the failure.
In `every-range`, 365 of 2,715 cases fell below 3.04408 V, the lowest rail of the
108-case transfer gate. `rated-converter` passed all 2,771 cases and none fell below
that level. Neither search left a case unavailable. See the
[study results](variability.md#example-the-garage-transfer) for the minima, the finer checks and
the archived ngspice 47 comparison.

The rule excludes some combinations that pass the modeled dropout check. For example, a 1.799 A peak,
1.14925 A valley, 0.32 A/µs slope and 400 kHz clock give 0.999 A of full-period headroom. Yet the model
produces 4.113994 V with 4.51 V in and 1 A out, within the Figure 8-10 test tolerance. The rule cannot tell
which combinations are physically possible, whether a real part meets its dropout specification or what
fraction of boards would pass. A declared study blocks qualification and manufacturing download even if
the study and every declared corner pass. The qualification report covers only the corners.

Changing a part can move the worst case. [Run both garage searches](variability.md#run-the-garage-studies),
then recheck all 53 packaged garage cases and the
five pump runs that use the same reset model on one revision. Replaying the old minima alone misses that shift.

```sh
uv run --frozen tracecad import examples/studies/hold-up.json
uv run --frozen tracecad study sensor-hold-up --study joint --workers 2
```

The [hold-up example](variability.md#try-the-examples) exits with code 1 because it fails one
of its two requirements on purpose. The built-in garage study uses a separate circuit:

```sh
uv run --frozen python -m tracecad.garage_sensitivity \
  --voltage 12 --load-ma 500 --temperature-c 80 --workers 1 --report built-in-study.json
```

### 6. Power transients

| Check | Result |
|---|---|
| Insertion into R, L and C, three damping ratios, against the closed form | Peak current within 0.1 %, voltage within 6 mV of 12 V |
| Fuse opening time against 16 published points from 1 ms to 100 s | Within 2.5 % of the current. Half of the points were used to fit the model |
| Clamping voltage of 56 published suppressors with two rules | Within 2 % for 10/1000 µs, 6 % for 8/20 µs |
| Four hot-plug traces measured by the manufacturer | 24.7 to 35.4 V against 25 to 35 V. Two more traces are [missed](#what-does-not-pass) |

```sh
uv run --frozen tracecad import examples/power-transients/hot-plug-input.json
uv run --frozen tracecad lab hot-plug-input --settings '{"bench":"plug-in","corner":"nominal"}'
uv run --frozen pytest -q tests/test_power_transients_sources.py tests/test_power_transients_fuse.py tests/test_power_transients_protection.py
```

For the separate built-in **Power-down** check, use a fresh store and set the programmed MCU load
to zero explicitly. The default is 100 mA.

```sh
uv run --frozen tracecad demo
uv run --frozen tracecad lab garage-controller --settings '{"scenario":"decay","voltage":20,"load_ma":0}'
```

The [check](../tracecad/lab_garage.py) takes the longest continuous overlap of `v(3V3) < 3.0 V`
and `v(run) > 0.5` across corners. The high corner gave 2.939 ms. The running state depends on
the brown-out, enable and boot models. It does not measure firmware execution. The
[packaged bench](../examples/garage-controller/simulation/README.md#failing-checks-in-detail)
checks EN directly. See the [transient reference checks](power-transients.md#how-far-to-trust-it).

Rerunning all 53 packaged cases after
[grounding the multiplexer ramp capacitor](power-mux.md#parameters) kept the same nine failures.
The largest change in a check value was 5.5 mA of a 21.16 A peak in the fuse, in
`usb-transitions-heavy/low-threshold`. The fuse is also judged by the heat of its element.
The older I²t check is still reported and still exceeds its limit.

Open: arcs below 327 V, cable capacitance and fuse fatigue are not modelled. See the
[limits](power-transients.md#limits).

### 7. Copper of the board

| Check | Result |
|---|---|
| Inductance per length, 17.5 to 70 µm copper, against boundary elements | −0.4 to +0.2 % |
| Straight, via, branched and parallel routes over a plane against a meshed plane | Within 1.5 % |
| Resistance of a plane through necks, past slits and between holes against a fine raster | 2.3 to 7.1 % too low. The stated range covers it |
| Every end of the ranges of R, L and C for 18 boards with other copper beside and below, against the boards' own copper on a raster | All ranges hold |
| `plane-feed`, 1 A load step, against a separate integrator | 4.790 V at the load in both. An ideal net shows 4.978 V |
| `plane-feed`, 5 V plugged in live over 0.5 µH, against a separate integrator | 7.472 V in both. An ideal net shows 8.874 V |
| Both example boards in native KiCad | No finding in DRC, ERC, connections or parity |
| Garage board filled by native KiCad, all pads of each net listed, default limits | 14 of 40 nets extracted. 18 refusals name the loop and the reason. 7 nets run where the ground plane ends, and 1 has two pads on the same copper |

```sh
uv run tracecad import examples/interconnect/plane-feed/design.json
uv run tracecad lab plane-feed --settings '{"bench":"load-step","corner":"nominal"}'
uv run --frozen pytest -q tests/test_parasitics_raster.py tests/test_interconnect.py
uv run --frozen pytest -q tests/test_parasitics_boards.py tests/test_parasitics_garage.py
```

The last command needs native KiCad 10 with `KICAD_CLI` and `KICAD10_FOOTPRINT_DIR` set;
otherwise the native checks can skip. See [how to extract a net](parasitics.md#extract-a-net).

Open: no board was measured. Values assume a plane without holes, and only the range covers real ones.
The upper range of the inductance is 2 to 4.3 times the true effect of a slot, so some usable nets are refused. See
[how accurate the values are](parasitics.md#how-accurate-they-are).

### 8. Supply transfer

The gate changes the garage supply in 108 cases: three directions, three input voltages, two loads, three component
corners, and the typical and the doubled multiplexer delay. Each case sends one 250 ms door command across the change.

| Value | Result |
|---|---|
| Matrix | All 108 passed on Linux x86-64 with the release build and with an unpatched build of ngspice 45.2. The two runs agreed on measured values and waveform digests. All 108 also passed with ngspice 47 at `0425b6b`. [Grounding the packaged model's ramp capacitor](power-mux.md#parameters) changes none of these built-in circuits. CI solves all 108 again for every change. |
| Lowest 3V3, limit 3.0 V | 3.088 V. With the doubled delay 3.044 V |
| Highest 3V3, limit 3.6 V | 3.500 V |
| Contact closure | 249.18 to 249.83 ms |
| Difference to a separate Runge-Kutta solution of the weakest cases | 0.13 mV |
| Original circuit, before the supply monitor, nominal corner | Fails: 3V3 falls to 1.4 V, and the contact closes for 101 ms |

```sh
uv run --frozen python -m tracecad.garage_transfer --workers 3 --out transfer.json
uv run --frozen pytest -q tests/test_garage_transfer.py::test_the_original_circuit_collapses_and_cuts_the_command
```

Open: a merge of partial reports finds mix-ups, not forgeries. Removing one storage capacitor still passes at the
typical delay, so the gate does not prove that every part is needed. See [how to run the transfer gate](transfer-gate.md#run-the-transfer-gate).

### 9. Power multiplexer

| Check | Result |
|---|---|
| Droop against the constant-current and resistive closed forms, 10 to 330 µF | Within 0.5 % of the calculated droop plus 0.1 mV |
| Gap against the declared delay, 0.5 µs to 1 ms | Required interval: 1.00 to 1.01 times the delay, including gate motion. No extra allowance for the gate |
| Packaged model against the built-in Lab, 24 cases with identical inputs and nominal parts | Same order of switching. The lowest voltages agree within 1 mV without two simplifications of the Lab |
| Lowest garage rail in repeated transfers with 6.6 Ω | 3.258 V, and 3.237 V with twice the typical delay |

```sh
uv run --frozen tracecad import examples/power-mux/usb-battery.json
uv run --frozen tracecad lab usb-battery-mux --settings '{"bench":"usb-unplugged","corner":"nominal"}'
uv run --frozen pytest -q tests/test_mux_dead_time.py tests/test_mux_campaign.py tests/test_mux_lab_parity.py
uv run --frozen pytest -q tests/test_opener_stress.py::test_twice_the_typical_delay_of_the_multiplexer_leaves_the_rail_up
```

Grounding the ramp capacitor changes 8,816 of the 23,450 campaign circuits. We reran those cases
with release ngspice 45.2. The verdicts across the campaign stayed the same: 18,479 completed checks,
584 accepted start refusals, 4,384 unresolved cases including 22 unrefined lifts, `restart_levels:600139` unavailable,
`storms:603937` partial and `storms:606211` violating a check. The violation uses an unchanged circuit.
The campaign exits with code 1.

On the earlier `0f8836b` run with native ngspice 45.2, 3,085 strict warm intervals lay within bounds,
5,557 were unavailable and one was flagged. On native macOS arm64 ngspice 47 every case matched `0425b6b`: 18,481
completed checks, 584 refusals, 4,383 unresolved with 22 unrefined lifts, `600139` unavailable and the
raw `606211` flag; 3,139 strict intervals within bounds, 5,514 unavailable and one flagged. It also exits
with code 1.

These are maintained controls. [Replay the mux evidence](power-mux.md#replay-the-mux-evidence)
shows how to reconstruct the ordered inputs for the historical 23,450-case campaign.
The [step-size comparison](power-mux.md#when-the-lowest-voltage-changes-with-the-step) gives
the individual seeds for two sensitive transfers.

In an earlier model, both paths could stop conducting while the old timer still held a small positive or
negative value. Waiting for its magnitude to fall below 0.000001 delayed the next start. On ngspice 47
the shortest possible gaps in three IN1 transfers (600365) were 1.092 to 1.955 % late. Three IN2 gaps
(607295) were 1.069 to 1.253 % late. Both still failed with finer settings. The 1 % limit includes gate
motion. An interval that straddles the limit gives no verdict.

**An unresolved voltage rise:** in case 604164 on ngspice 47, one output sample was
48.621 mV above the highest source. The reverse-current metric at the source was 0 A. It excludes the
input with local storage. The simulated IN2 path showed −169.25 A into that storage while its upstream
contact was open. The capacitors lost energy during the step. A passive replay with the same gate history
put the peak about 3.62 µV from the original. Dividing each step into four removed the reversal in that replay
alone. Neither the peak nor the pulse is a converged result or a physical measurement.

Open: the built-in Lab decides 12 to 21 µs late, so its rail dips up to 28 mV deeper with nominal parts. That is on
the safe side for the lowest voltage, but it is not physical. No response time is published for the part, so chatter
is indicative only. Across a few milliohms the solver can show a
[reverse current that is not there](power-mux.md#false-reverse-current). See also
[the comparison](power-mux.md#how-far-to-trust-it).

## How the evidence was made

The records of the emulator are not part of this repository. They can be told apart by their SHA-256:

| What | SHA-256 |
|---|---|
| Emulator binary in the image, built with the command [above](#evidence-for-each-gap) | `ccfb0e7b8ec35418bd7528182b39cbb61283ccaf87d9dad2db7c556d09cfe81a` |
| Emulator fault runs: [native-rmt](../firmware/esp32_guest/platformio.ini), 260,144 bytes, Trace `6807ebf824cf` | `e286ae185f921e5b87ff2b2d6816c58c6002a7351a83ed2d068848db56f37124` |
| Garage firmware comparison: [lab-controller](../firmware/esp32_guest/lab_controller/platformio.ini), 263,856 bytes, Trace fixture tree `afe88912e144` | `ee54c72be241c5b75ab5ea64e11f0d7fe7cf67ef29542e102b6ab142ed0db114` |
| Initial 4 MiB flash for both garage firmware runs, before the 1.5 s warm-up | `4edace2cc8ba9ad4830001cb3ab24a0350fef9ed12ceb4d5cb1ef12785575b98` |
| Record of the 17 fault cases, three runs each | `d93dc9a6317a501e87091fe898bd959546d8a6e85bfc8bae2004e1b39305a024` |
| Record of the pulse cases `A1` to `A5`, three runs each | `0a03461e41fed0a4b96fab016360ff07f7b400b4d07196cd5a1a7f4108e11db7` |
| Record of the networked case, three runs | `205736d5e875caeabfda2afbe41ae3789539a4c295c40db8239604c6a84b27ac` |
| Record of the first attempt at the networked case, in which one run [ended early](#what-does-not-pass) | `5e526b04041871084efb1e0744dc1ff8af2046d102b5858e0bdda784130e208a` |

The two applications use the same [controller sources](https://github.com/mattv8/garage-door-opener/tree/25a914677e80ea7dbf87eb57dd820128aa368d0e).
Both garage firmware runs request GPIO34 from 2.8 to 2.9 s in a 3.2 s window. The declared packaged pair uses
maximum steps of 100 and 53.333… µs (200 and 100 µs in the run that closed on `5f2db63`), and the built-in one
250 and 62.5 µs.

The separate `lock-command` bench drives GPIO32 for 2.2 s in a 2.24 s window. The earlier models used
50 µs steps. The [regression test](../tests/test_opener_simulation.py) compares the current 200 µs step
with 100 µs at all three corners. It requires the same verdicts and a difference of at most 5 µs in contact
duration. The bench itself allows the duration to differ from 2.2 s by 3 ms.

The focused release set at `0425b6b` passed 120 of 120 checks on native Linux amd64 ngspice 45.2
and on macOS arm64 ngspice 47 (97 fresh checks and 23 verified matching results).
All 76 saved cases compiled identically. These are focused results, not full-suite counts.
At `0f8836b` the focused set has 121 checks, and all 121 passed on native Linux amd64 ngspice 45.2
and on native macOS arm64 ngspice 47 (all 27 analytic voltage windows stayed positive, with tightest
lower margins of 0.373 ps on 45.2 and 0.372 ps on 47, and all 76 saved cases still compiled identically).

In a separate control, `605398` completed under the original 20 s limit on 45.2 after an
earlier timeout. Each engine resolved 307 of 310 onsets. The unresolved lower brackets
were 6, 8 and 12 on 45.2, and 6, 10 and 12 on 47. The sampled minima varied with the grid.
Case `603937` still timed out, so the three-control run exited with code 1.

A saved design keeps the model version whose digest it stores. The archived result is immutable.
A fresh run can produce a different waveform when solver or model implementation details change.
