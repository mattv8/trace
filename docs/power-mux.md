# Power multiplexer models

Use these models when a rail can run from two supplies, such as USB and a battery, and you need to
know whether it survives the change. During a change the part disconnects one input before it connects
the other. In between, only the output capacitors feed the load.

| Model | Use it for |
|---|---|
| `tps2116` | The TI TPS2116DRLR in its package. Defaults are typical datasheet values |
| `power_mux` | Any other two-input part. Declare its values; the defaults describe no product |

Both are exploratory approximations. They support `op` and `tran` and never count as qualification.

## Check a supply change

1. Bind the part and its output capacitors. Give each capacitor the capacitance it keeps at its
   working voltage and its series resistance: `"variations":{"C3":{"derating":0.5,"esr_ohm":0.01}}`.
2. Add a `tran` bench that removes one supply. A source `contact` unplugs it, a `pwl` source lets it sag
   or shorts it.
3. Declare the load as a `current` if it is a regulator or logic. A resistor draws less as the rail falls
   and hides part of the droop.
4. Assert the `min` of the rail. Probe `primary` and `secondary` to see which input carries the load.
5. Add a corner with twice the delay. TI publishes only typical delays, so this shows the sensitivity,
   not a guaranteed worst case.

```json
{"id": "twice-the-delay", "parameters": {"U1": {
  "switchover_delay_1v8": 35.4e-6, "switchover_delay": 12.4e-6, "switchover_delay_5v": 16e-6}}}
```

Compare the result with this estimate:

```text
droop = load current × (switchover delay / storage + series resistance)
0.5 A × 6.2 µs / 47 µF = 66 mV
```

The bench step does not have to resolve the gap. The models make the solver do that.

## Run the examples

`examples/power-mux` holds three small circuits of its own. They are simulation examples without routing,
not reviewed products.

```sh
uv run --frozen tracecad import examples/power-mux/usb-battery.json
uv run --frozen tracecad lab usb-battery-mux --settings '{"bench":"usb-unplugged","corner":"nominal"}'
```

| Design | Circuit | Lowest rail when the main supply goes |
|---|---|---|
| `usb-battery-mux` | USB or a Li-ion cell, whichever is higher | 3.48 V. With the cell at 3.3 V: 2.99 V, or 2.56 V with only 4.7 µF left, which fails |
| `backup-supply-mux` | 3.3 V rail with priority over a coin cell | 2.84 V. With an aged cell 1.99 V, which fails |
| `dual-adapter-mux` | Two 12 V supplies on the generic model | 10.29 V. With a ten times slower part 6.92 V, which fails |

The cases that fail do so on purpose. The notes in each design name them.

## What happens during a change

A path conducts once its timer has run for the switchover delay. The timer starts when the path is
selected, the other path is open and the output is at most 17 mV above the input. From then on it takes
42 mV to stop the path. The datasheet does not settle this order; see
[how far to trust it](#how-far-to-trust-it). Seven effects follow:

- **A lower new input is undershot.** The path first waits until the output has fallen to 17 mV above the
  new input. Then the delay starts. The lowest output is `input + 17 mV − load current × delay / storage`.
- **With a light load, a lower new input is fed instead.** The output is then still above it when the path
  connects. As long as the output keeps falling, the current into that supply is short and at most
  17 mV / on-resistance, which is 0.4 A with the default values. The datasheet allows up to 40 mV here. A
  corner with `"reverse_release": 0.040` shows that case, about 1 A.
- **An output that is held up feeds the new input.** If something lifts the output again during the delay,
  the path still connects up to 42 mV above its input. It then passes up to 1 A for as long as the output
  is held there.
- **A missing second input turns the output off.** With MODE high, a low PR1 selects IN2 even if nothing
  is connected there.
- **A lone input always wins in highest-input mode.** With MODE and PR1 low, an input below its lockout does
  not count. The other one takes over without having to be 0.1 or 0.2 V higher
  ([TPS2117 datasheet SLVSGZ5A](https://www.ti.com/lit/ds/symlink/tps2117.pdf), table 7-1; same logic).
- **A weak input can chatter.** Losing the load lifts the input again. If that moves PR1 by more than its
  hysteresis, the part reconnects, loses the input, and repeats. TI states that PR1 has no hysteresis.
  External hysteresis larger than that lift stops it. A capacitor at PR1 or at the input bridges short
  dips, but on a slow decline it only delays the chatter.
- **Two similar inputs can alternate.** In highest-input mode the loaded input sags below the other one.
  TI advises against this mode for two inputs of the same voltage and recommends input capacitors
  (TPS2117 datasheet, section 7.3.2).

The last output sample before the new gate starts to conduct decides whether the part restarts.
At or above 1 V it skips the soft start. Below 1 V the output gets the full delay and slew of a cold
start. The path keeps that choice through turn-off, even if the output rises during the delay.
A few millivolts can [change the choice](#when-the-lowest-voltage-changes-with-the-step).

### Which input counts in highest-input mode

The part is in this mode while MODE and PR1 are both low. With MODE low and PR1 high both paths are off.

IN2 becomes the choice when it leads by `input2_margin`, and IN1 when it leads by `input1_margin`. In between
the last result counts. The part compares its inputs all the time, also while MODE or PR1 decide, and the last
result counts once both are low. An example with PR1 low: IN2 runs alone at 3.30 V, IN1 comes up to 3.35 V, then
MODE goes low. The load stays on IN2 until IN1 leads by 0.1 V. That the comparison never stops is an
[assumption](#how-far-to-trust-it).

## How a run starts

If `initial_v` does not declare the output, a run starts settled, as if its supplies had been on for a long
time. Declaring other nets does not change that.

- A voltage between two thresholds counts as above the upper one. A supply that sags into its lockout band
  under load keeps its path. An output that is held more than 17 mV above the input keeps the path open.
- A voltage exactly at a threshold has passed it, at the start as well as later. MODE at 0.35 V is low.
- With MODE and PR1 low the run starts on IN1 if IN1 can keep the load, otherwise on IN2. To keep it, an
  input has to stay above its lockout under load, and the other one may not lead by its margin.
- If one of them is high, the [comparison of the inputs](#which-input-counts-in-highest-input-mode) has a first
  result all the same: IN1 for two valid inputs within the margins. It can change until both pins are low. If
  IN2 leads by its margin for a moment before that, it becomes the choice, until IN1 leads by its own margin.

If `initial_v` declares the output, no path carries current at time zero. The switchover delay counts as
over, and the soft start goes on where the output stands: half done at half the input voltage. At no more
than 1 mV it begins with the turn-on delay.

A settled start lasts: nothing changes until a source or a load does. That holds for one switch per output.
Between two outputs in parallel a reverse current begins in the first microseconds, and it is real.

If no input can keep the load, there is no settled start, and the run is refused with `OPERATING_POINT` or
`THRESHOLD`. Declare the output at 0 V to see how such a supply behaves: `"initial_v": {"VOUT": 0}`. If PR1
or MODE is fed from the output, the solver can also miss a state that would last. The way out is the same.

## Parameters

Voltages are in volts, times in seconds. Section numbers refer to the
[TPS2116 datasheet SLVSFG1A](https://www.ti.com/lit/ds/symlink/tps2116.pdf).

| Parameter | `tps2116` default | Source |
|---|---|---|
| `on_resistance` | 0.04 Ω | 6.5 at 3.3 V; 0.059 Ω maximum |
| `priority_reference` | 1.0 | 6.5; 0.92 to 1.08 |
| `priority_hysteresis` | 0.004 | Assumption; [TI states there is none](https://e2e.ti.com/support/power-management-group/power-management/f/power-management-forum/1158888/tps2116-hysteresis-of-the-vref-comparator) |
| `uvlo`, `uvlo_hysteresis` | 1.6, 0.05 | Assumption: an input counts from 1.6 V on, its lowest recommended voltage, and is given up at `uvlo` − `uvlo_hysteresis`, 1.55 V. TI publishes no thresholds |
| `input1_margin`, `input2_margin` | 0.1, 0.2 | Assumption: IN2 wins 0.2 V above IN1 and gives way 0.1 V below it. Inferred from test conditions in 6.5 and from TI's forum, which quotes about 100 and 200 mV |
| `switchover_delay_1v8`, `switchover_delay`, `switchover_delay_5v` | 17.7, 6.2 and 8 µs | 6.6 at 1.8, 3.3 and 5 V. Set all three for a constant delay |
| `reverse_blocking` | 0.042 | 6.5; at most 0.070. Opens a conducting path and stops a turn-on. Across 40 mΩ that is 1.05 A back; the same section also names an activation current of 1.4 A, at most 4 A |
| `reverse_release` | 0.017 | 6.5; at most 0.040. Has to be reached before every turn-on. That is an interpretation for a path that has not conducted |
| `reverse_response` | 2 µs | 6.5, with the output 1 V above the input. That it holds just above `reverse_blocking` too is an assumption. It ends when the current ends |

`power_mux` has one `switchover_delay` for every voltage. It adds `mode_low`, `mode_high`,
`startup_delay` (to 10 % of the output), `startup_rise` (10 to 90 %) and `restart_voltage`, which the
`tps2116` takes from sections 6.5, 6.6 and 7.3.2. Its terminals are `gnd`, `out`, `in1`, `pr1`, `mode` and
`in2`; map them to any pads.

New `tps2116` bindings use version 3. A saved design keeps the version whose digest it stores; a binding
without a digest follows the current version. Versions 1 and 2 have no gap between the inputs and
therefore no droop. A run with one of them carries a `KNOWN_FAULT` note.

Before the 26 December 2026 correction, a cold start of `tps2116` version 3 could leave ngspice on
x86-64 taking tiny steps until the run reached its time limit without a result. `power_mux` used the
same calculation when the wait before the output begins to rise is at least as long as the rise from
zero to full voltage. The fix applies to both models, including saved designs that use version 3.
The declared timing stays the same, but the solver takes different steps. In a replay of 5,849 study
cases of a controller board, the lowest rail moved by a median of 0.1 µV and at most 0.36 mV among the 5,838 cases with
a result before the fix ([what that means for a close limit](variability.md#how-far-to-trust-it)).
The circuit text changes in affected designs, so any [qualification approval](simulation.md#qualification)
for the old text must be given again.

## How far to trust it

| Compared with | Result |
|---|---|
| Closed forms for the droop, 10 to 330 µF, delays from 0.5 µs to 1 ms, steps from 12.5 to 300 µs | Within 0.5 % of the calculated droop plus 0.1 mV |
| Declared delay, 0.5 µs to 1 ms | Gap up to 1 % longer, never shorter. The paths never overlap |
| Declared thresholds under a slow ramp, steps up to 500 µs | Within 0.001 % |
| Datasheet turn-on delay and rise at 1.8, 3.3 and 5 V | Within 5 % |
| TI's PSpice model, lowest point after PR1 crosses 1 V | 6.2 against 6.3 µs at 3.3 V, 8.0 against 7.3 µs at 5 V |
| TI's PSpice model, 5 V to 3.3 V with 10 Ω and 10 µF | 3.12 V against 3.26 to 3.29 V |
| TI's PSpice model, 3.33 V to 3.30 V with 66 Ω and 330 µF | 0.39 A back into the new input against 0.59 to 0.61 A |
| TI's measured waveform, figure 6-12 at 5 V and 10 Ω | 8 µs without a supply against about 3.4 µs |

The tests repeat the first four rows and the values of these models in the others, on ngspice 47 and 45.2.
TI's model (SLVMDI4A) and its waveform are not part of this repository. In the last three rows the models
differ from that evidence:

- TI's PSpice model reconnects 2 µs after the output has reached a lower input. Both timing diagrams show
  the whole delay.
- TI's PSpice model does not wait if the new input is less than 42 mV below the output. Section 7.6.1 says
  that the new channel stays off until the output has discharged to `VIN + VRCB`. It does not say which of
  the two reverse blocking thresholds this means for a path that has not conducted, nor that the whole
  delay starts only then. Waiting for the lower threshold and then for the whole delay is the
  interpretation of these models. The corner with `reverse_release` covers the difference.
- The measured waveform has a shorter gap than the table, so the model shows about twice its droop.

TI does not say whether the part goes on comparing its inputs while MODE or PR1 decide. The models assume it,
because a comparator has no reason to stop. For PR1 going low while MODE is low, section 7.6.1 says that the
higher input is passed to the output, and it names no margin. Within the margins a real part may therefore
take the higher input where the models keep the last result.

The built-in circuit model of the [controller example](../examples/garage-controller/simulation/built-in-model.md)
has a multiplexer of its own. In 24 cases with identical inputs and nominal parts both
switch in the same order and settle within 0.1 mV. That model decides 12 to 21 µs late and connects the new input
gradually, so its rail dips up to 26 mV deeper. Without those two simplifications the lowest voltages agree
within 1 mV.

### What the model adds

Some values are not published and not declared, but the solver needs them. This is what they can change:

| Added value | Effect |
|---|---|
| A decision takes up to 0.5 % of the shortest declared time, at most 50 ns, and a gate four times as long | Both inputs are off for up to 1 % longer than declared, never for less |
| A voltage within 0.001 % of a threshold has reached it, or within 0.001 % of the distance to the other threshold if that is less. At the start it is twice that, so that the run keeps the choice | Less than 10 µV with the default values |
| Two thresholds of a pair have to be 0.1 mV apart | Closer ones are refused |
| A step in which the output passes its input by more than 0.1 mV is repeated in shorter ones | None if the reverse current is real. A [false one](#false-reverse-current) can still appear |
| An output declared at up to 1 mV is empty | It gets the turn-on delay. Above, the soft start goes on without it |
| 1 TΩ at the output | 3 pA, so that an open output has a voltage |

### False reverse current

An input cannot lift the output above itself. The solver's answer can, by the error that `reltol` allows, and
across a few milliohms that error is a current. It can appear right after a transfer to a higher input, if the
path resistance times the output capacitance is far shorter than the solver's step. A plain resistor and
capacitor do the same: 41 mΩ and 1 µF behind a source that rises from 3.0 to 3.3 V in 40 ns show about 0.3 A
flowing back with `gear`.

Two examples with the `tps2116`, MODE high and PR1 falling within 1 µs. They are no limits:

- From 3.0 to 3.3 V, both sources 50 mΩ, `on_resistance` 40 mΩ, 10 µF, 100 Ω, `step_s` 10 µs: nothing flows
  back, with `trap` or `gear`.
- From 3 to 5 V, both sources 1 mΩ, `on_resistance` 2 mΩ, 0.1 µF, 100 kΩ, `step_s` 10 µs: 9.9 A flow back with
  `trap`, and 3.6 A still alternate from step to step 0.5 ms later. With `gear` it is 1.3 A, and nothing later.

Two questions tell a false current from a real one:

1. **Can the circuit drive a current that way?** Something has to lift the output above the input: another
   source, a coil, or storage that a higher input has charged. Nothing does so in the examples above, so their
   amperes are false. From 3.33 to 3.30 V with 66 Ω and 330 µF the storage does, and 0.39 A really flow back.
2. **Is the value resolved?** Refine `reltol` and `max_step_s` together until the peak and a late value stay the
   same. That is a sign that they are resolved, not a proof. Before that a real current changes too, so a change
   proves nothing but a coarse solution. A false one gets smaller as both get finer, though not at every step,
   and it need not reach zero: with a `max_step_s` of 0.1 µs the 1.3 A above become 2.0, 2.3, 0.14 and 0.012 A
   at a `reltol` of 1e-3, 1e-4, 1e-5 and 1e-6.

### When the lowest voltage changes with the step

In `power_mux` case 405353 on ngspice 47, the last output sample before the new gate starts to turn on
is 0.998808 V. That is below `restart_voltage` (1 V), so the capacitor keeps feeding the load through the
cold start. The rail falls to **0.393894 V**. With finer settings the sample is 1.003944 V, the path turns
on warm and the minimum is **1.003944 V**. The restart decision has not converged.

An earlier simulation of the same circuit with a different sequence of steps gave **0.393479 V**
and **1.003944 V**. Neither pair sends current back into IN1. The soft
start limits forward current, but only an output above the input can drive reverse current.
Correcting the current direction does not settle which start the solver sees.

Fast chatter changes how much charge the capacitor gets back. In case 407749 the load pulls IN2 below
IN1 as soon as IN2 connects. Disconnecting lets IN2 rise again. Both runs give IN2 the full delay each
time, but the samples bracket the first pulse after IN2 returns at 18.55 to 26.63 ns in the original run
and 9.18 to 15.75 ns in the finer one. After repeated pulses the minima are 1.093939 and 1.052828 V.
The part has no published response time for these changes. Neither minimum is a guaranteed floor.

To repeat both examples from the repository root, keep `method` at `gear` and `step_s` unchanged. The
original maximum step is `step_s` (15.664 and 43.185 µs respectively). The first case uses the default
`reltol` of 1e-3, the second 9.863692646235433e-5. The finer runs change both options below.

```bash
PYTHONPATH=tests uv run --frozen python - <<'PY'
import random
from dataclasses import replace
from mux_campaign import random_storm, solve

for seed in (405353, 407749):
    case = random_storm(random.Random(f"storms {seed}"))
    finer = case.solver | {"reltol": 1e-5, "max_step_s": case.step_s / 20}
    for run in (case, replace(case, solver=finer)):
        wave = solve(run)
        print(seed, run.solver, f"min OUT {min(wave.out):.6f} V, min I1 {min(wave.currents[0]):.6f} A")
PY
```

## Replay the mux evidence

The paired **23,450-case campaigns are historical**. The clean checkout can reconstruct their
ordered input keys and run selected controls. The historical dispatcher, attempt recorder and
aggregate scorer were scratch tools. `TRACE_MUX_CAMPAIGN=20 uv run --frozen pytest -q tests/test_mux_campaign.py`
runs a larger maintained sample with seeds starting at zero, different counts and offsets,
and early exit from some loops after three findings. It does not reproduce the historical campaigns.

On release ngspice 45.2, x86-64, 18,479 of the 23,450 cases completed their checks, 584 starts were refused as
expected and 4,384 cases stayed unresolved. The other three are the first three seeds below. These seeds need an
explanation. The [command for one seed](#run-representative-controls) ran them again on current code, on arm64 with
ngspice 47 and 45.2:

| Seed | What it shows |
|---|---|
| `restart_levels 600139` | Refused as `UNDECIDED`. The output keeps crossing the threshold of a path faster than the model follows |
| `storms 603937` | Hit the solver's time limit in the campaign. It now runs to the end, and the rules find nothing wrong |
| `storms 606211` | A false alarm of `warm_gaps`. Near the end of a soft start the current pauses for about 0.3 µs, because the ramp is still below the output. The check takes the pause for an open path that has to wait for the whole delay. The campaign's own rules find nothing wrong, and with a soft start 10 % shorter the flag is gone |
| `storms 604164` | One output sample lies above the higher source, by 48.6 mV on 47 and 15.3 mV on 45.2, although no current flows back into a source. The cause is not known. A passive replay with the same gate history gave the same peak on 47. It is not a converged result, so do not read it as a voltage of the part |

### Verify the historical input order

The same list was used on native arm64 ngspice 47 and native Linux amd64 ngspice 45.2. The
following check writes `mux-cases.inputs.jsonl` from the repository root without calling
ngspice. The same file applies to both engines. For an exact replay, also match the recorded
source revision and solver executable hash. The input
hash checks the list and its order, not the model or solver.

```bash
PYTHONPATH=.:tests uv run --frozen python - <<'PY'
import hashlib
import json
import random
from pathlib import Path

from mux_campaign import EDGES, RULES

base = 600000
# Threshold names in EDGES order, then these offsets, then 40 seeds per pair.
offsets = (0.0, 1e-9, -1e-9, 1e-6, -1e-6)
keys = [("edge", (edge, offset, seed)) for edge in EDGES
        for offset in offsets for seed in range(base, base + 40)]
families = [("round", 3000), ("rests", 4000), ("changes", 4000), ("storms", 8000)]
families.extend((rule.__name__, 150) for rule in RULES)
keys.extend((family, seed) for family, count in families for seed in range(base, base + count))
random.Random(1).shuffle(keys)
assert len(keys) == len(set(keys)) == 23450
data = "".join(json.dumps({"kind": family, "seed": seed}) + "\n" for family, seed in keys).encode("utf-8")
digest = hashlib.sha256(data).hexdigest()
assert digest == "beadfc4f5af430b8ef27efdc3d3b9b21a8aba7496eb441319c730e76c01e5484", digest
with Path("mux-cases.inputs.jsonl").open("xb") as output:
    output.write(data)
print(len(keys), digest)
PY
```

An edge draw uses `Random(f"{edge} {seed}")`, so its five offsets share the same draw.
Other draws use `Random(f"{family} {seed}")`, including the rule's function name. The
historical run used two workers, scale 1, and the backend's 20 s wall/CPU, 16 MiB raw and
100,000-point limits. A solve may refuse. The historical change checker could then retry
with one-quarter duration and step after a solver-limit refusal; that waveform is partial.
A lift with no usable finer run remains unresolved.

Keep the historical wave and interpolated measurements separate from the strict warm score.
`warm_gaps` places each generic warm closing between sample bounds with no gate allowance.
A bracket wholly within `[1.00, 1.01] × delay` is within bounds, a disjoint one is a violation,
and a straddling or insufficient bracket is unavailable. `warm_deadlines` separately covers
intervals that might never close. TPS2116 has no single warm delay; the moving-pin tests
integrate its voltage-dependent delay. Keep raw historical flags, refusals and shortened
attempts as recorded even when a later, targeted replay explains one.

### Run representative controls

Set `PATH` to the recorded native ngspice executable on each machine and check
`ngspice -n --version`. Run the same commands on both. The tests fix the stimulus and solver
settings in source. They cover generic warm timing and nonclosing deadlines, restart ripple,
TPS2116 timing across moving pins (including six Gear requests), and Lab versus packaged
handover. The last file is a parity test. It does not replace the 108-case
[gate of the controller example](../examples/garage-controller/simulation/transfer-gate.md).

```bash
uv run --frozen pytest -q \
  tests/test_mux_transition_regressions.py \
  tests/test_mux_reset.py::test_only_ripple_during_restart_sampling_makes_the_choice_uncertain \
  tests/test_mux_voltage_timing.py \
  tests/test_mux_lab_parity.py
```

For one historical original, change the argument below to `restart_levels 600139`,
`cold_start_times 600141`, `storms 603937`, `storms 605398`, `storms 606211`, or `storms 604164`.
The tracked generators set the original duration, step and tolerances, with no finer
or shortened retry in this command. Record a refusal if the solver returns one.
The cold rules print legacy interpolated measurements, not an independent sampled crossing
audit. For a storm, the lift is the original-grid reading, not a refinement.

```bash
PYTHONPATH=.:tests uv run --frozen python - "storms 606211" <<'PY'
import random
import sys
from collections import Counter

import mux_campaign as mux
from test_mux_transition_regressions import warm_deadlines, warm_gaps

key = sys.argv[1]
family, _ = key.split()
draw = random.Random(key)
if family == "storms":
    case = mux.random_storm(draw)
    print(case.kind, case.duration_s, case.step_s, case.solver)
    wave = mux.solve(case)
    print("samples", len(wave.time), "stop", wave.time[-1], "min OUT", min(wave.out))
    lift = mux.lift(case, wave)
    print("apparent lift (A, V)", (lift.ampere, lift.volt) if lift else None)
    if case.kind == "power_mux":
        delay = case.parameters["switchover_delay"]
        print("warm gaps", Counter(gap.verdict(delay) for gap in warm_gaps(case, wave)))
        print("deadlines", Counter(event.verdict for event in warm_deadlines(case, wave)))
else:
    rule = {rule.__name__: rule for rule in mux.RULES}[family]
    for measure in rule(draw):
        print(measure.name, measure.declared, measure.shown, measure.trouble)
PY
```


## Limits

- An interruption or a glitch may be overlooked if it is shorter than 1 % of the shortest declared time,
  but no more than 0.1 µs: 20 ns with the default values. A longer one restarts the whole delay, however
  short it is. No response time is published, so the pace and depth of chatter are indicative only.
- The models judge the voltages at the accepted steps of the solver. They make it repeat a step in which a
  decision changes, but they cannot see what happens between two steps. A `sine` source has no corners, so
  its bench needs a `step_s` of a tenth of the period or less.
- Only resistance limits the inrush into a rail that steps up, and the current into a shorted input until
  its path opens. There is no current limit, thermal shutdown or temperature dependence.
- The ST output, supply current and leakage are not modelled, nor is the reset after an input collapses
  faster than 1 V in 10 µs.
- An operating point has no reverse current.
- Every change of input costs about 65 solver samples. With five probes, a study or gate whose bench chatters
  for more than a thousand changes fills its 16 MiB output limit and is refused. Shorten it or probe less.
