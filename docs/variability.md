# Vary uncertain inputs together

A corner of a testbench fixes one set of values. On a real board every part
deviates at once, and the harmful combination is often not the one you would
pick. A **study** varies the uncertain inputs of a testbench together, inside
ranges that you declare. It reports the worst margin it finds for every
assertion and the inputs that cause it.

A study finds bad cases. It does not prove that there are no worse ones.

- [Try the examples](#try-the-examples)
- [Declare a study](#declare-a-study)
- [Choose the methods](#choose-the-methods)
- [Read the report](#read-the-report)
- [Describe real capacitors and inductors](#describe-real-capacitors-and-inductors)
- [Example: the garage transfer](#example-the-garage-transfer)
- [How far to trust it](#how-far-to-trust-it)
- [Reference](#reference)

## Try the examples

You need `uv` and `ngspice` on PATH.

```sh
uv run --frozen python -m tracecad.sim.study examples/studies/hold-up.json \
  --study joint --workers 2 --report hold-up-report.json
```

| Design | Requirement | One input at a time | All together |
|---|---|---|---|
| [`hold-up`](../examples/studies/hold-up.json) | Four ceramic capacitors keep a bus above 6 V while its supply is gone for 10 ms | 7.37 V or more | 4.53 V |
| [`undervoltage-cutoff`](../examples/studies/undervoltage-cutoff.json) | A comparator keeps the load on for 3.5 ms after a falling battery passes 24 V | 3.77 ms or more | 2.83 ms |
| [`input-filter`](../examples/studies/input-filter.json) | A filter leaves 50 mV of ripple below 0.5 V | 0.33 V or less, and 0.22 V with all bounds combined | 0.78 V, between the bounds |

Each study fails this requirement on purpose and passes its others. They are
simulation examples without routing, not reviewed products. They take between
346 and 650 solver runs, about a minute each on two cores.

## Declare a study

A study belongs to `simulation_spec.studies`:

```json
{"id": "joint", "bench": "interruption", "corner": "typical",
 "parameters": [
   {"id": "tolerance", "unit": "%", "nominal": 0.0, "low": -10.0, "high": 10.0,
    "targets": [{"kind": "variation", "ref": "C1", "name": "tolerance_pct"},
                {"kind": "variation", "ref": "C2", "name": "tolerance_pct"}],
    "provenance": "datasheet", "source": "Data sheet: 10 %. Both parts come from one reel."},
   {"id": "ambient", "unit": "degC", "nominal": 25.0, "low": -40.0, "high": 85.0,
    "targets": [{"kind": "temperature_c"}],
    "provenance": "assumption", "source": "Temperature range of the equipment."}],
 "one_at_a_time": {}, "extremes": {"max_runs": 64}, "search": {"max_runs": 300}}
```

1. Name the `bench` and the `corner` to start from. The corner supplies every
   value that the study does not set.
2. Give each uncertain input its nominal value, its bounds and a `source`. State
   honestly what the `provenance` is. An `assumption` is fine if its source says
   what you assumed.
3. Say what depends on what. Independent inputs are the default and usually the
   most severe one.

   | Dependence | Declare it as |
   |---|---|
   | Several parts take the same value | several `targets` of one parameter |
   | Different inputs move together or against each other, such as limits of one die | `correlations` with `together` and `opposed` |
   | A value follows another one, such as copper resistance from temperature | `derived` with a `curve` |
   | Some combinations cannot exist, such as a falling threshold above the rising one | `orderings` |

4. Assert that the event happens, not only what must not follow from it. In `hold-up`,
   `supply-was-gone` shows that the supply was really interrupted. Without it the
   study would also pass for a supply that never fails.
5. Choose [methods](#choose-the-methods) and run the study.

Every input has to reach the circuit. Before anything is solved, the study builds
the circuit with each input and target at its bounds. If that shows nothing, it
also tries the bends of `derived` curves and points that the study visits. From
each of these points it moves the input both ways, as far as the orderings allow.
It refuses what changed nothing anywhere, up to the 12th digit of the numbers in
the circuit, and lists up to twelve of the levels. Typical causes
are the tolerance of a part that the corner opens, a temperature coefficient while
the temperature stays at 25 °C, or two correlated inputs that cancel each other.

Start with the inputs you suspect, because the search needs more runs with every
input. The report names inputs that changed no margin, neither alone nor in the
explanation of a worst case. Some inputs matter only in combination. For example,
the resistor drift in `undervoltage-cutoff` matters away from 25 °C.

Before leaving out an input, take the worst case found and move the omitted
values together to the ends that lower its margin. Try the other ends together
too. Compare the shifts with the margin and with the scatter of repeated runs.
If the combined shift uses up the margin, include those values in the study.

An ordering forbids combinations, and the study then runs allowed inputs near
them. This is a rule of thumb that can miss the worst allowed combination. Add a
`search` to a study with orderings.

## Choose the methods

| Method | What it runs | What it tells you | What it misses |
|---|---|---|---|
| `one_at_a_time` | Each input alone at its bounds, or at more levels | Which inputs matter, and whether one is worst between its bounds | Everything that needs two inputs |
| `extremes` | Every combination of the bounds if that fits `max_runs`, otherwise a screening design | The worst corner of a circuit that reacts steadily to every input | Cases between the bounds. Screening also misses inputs that only matter together |
| `search` | Starts at the worst cases so far and walks downhill | Bad cases between the bounds and combined effects | A separate low point that no start is near |
| `sampling` | Random points or a Latin hypercube with a `seed` | Coverage, or probabilities if you can justify them | Rare cases |

`max_runs` limits the cases that a method asks for, also those that another method
has run already. Only a search does not count these.

A further method never makes a study look better. All that the others would have
run without it is still run: their cases, the explanation of their worst ones and
the repetition with finer settings. The order in which you list the inputs changes
nothing either. Their names do, because they decide which column of a screening
design an input gets. **Renaming an input can therefore give a study other cases and
another verdict.**

The search is the exception, because it starts from the worst points known and the
other methods change these. It can then miss a case that it would have found alone.
Raise `max_runs` rather than leaving out methods.

Use the first three together for a worst case. `undervoltage-cutoff` shows why:
resistor drift matters only away from 25 °C, so screening found 2.86 ms for its
earliest cut-off and the search 2.83 ms.

Sampling reports a probability only when **every** parameter declares a
`distribution` with a `justification`. Without that the report calls the samples
coverage and gives no yield. A manufacturer's limits say nothing about how often
a value occurs. A study with a `missing` line gives no probability either. Its
report names the first gap instead.

- `monte_carlo` draws independent samples, so its estimate comes with a 95 %
  interval and an error of the mean. A `latin_hypercube` covers the ranges more
  evenly, but its samples depend on each other. It gives an estimate without them.
- With `orderings`, draws that they forbid are left out. The probability then
  belongs to the allowed circuits only, and the report says how many draws those
  were.
- A sample whose margin is no larger than what finer solver settings changed can
  count either way. The report says how many there are, and its estimate and
  interval cover both counts.

## Read the report

```text
FAIL: joint, 9 independent axes, 346 runs
  failed: bus-holds.minimum: broken by 1.469 V in search-0102 and in 96 more runs
  FAIL bus-holds.minimum 6 V: margin -1.469 V, at 4.53145 V in search-0102
       finer solver settings changed a margin by up to 8.81e-07 V
       margins by method: nominal +2.086, one-at-a-time +1.376, extremes -1.468, search -1.469
       margin regained in search-0102 by one input back at nominal: load +1.05, ambient +0.82, ageing +0.629, tolerance +0.629, supply +0.566
  ok   supply-was-gone.maximum 0.002 A: margin +0.001387 A, at 0.000613085 A in refinement-search-0089
       finer solver settings changed a margin by up to 4.36e-17 A
       margins by method: nominal +0.001985, one-at-a-time +0.001387, extremes +0.001387, search +0.001387
       margin regained in search-0089 by one input back at nominal: ambient +0.000598, supply +2.04e-11, load +2.13e-12, bias-loss +1.08e-12, tolerance +7.42e-13
  ok   recharge-current.maximum 40 A: margin +16.78 A, at 23.2155 A in refinement-search-0100
       finer solver settings changed a margin by up to 0.0041 A
       margins by method: nominal +33.81, one-at-a-time +30.54, extremes +17.28, search +16.78
       margin regained in search-0100 by one input back at nominal: cable-at-20 +8.36, cable-inductance +4.23, ambient +4.14, load +4.13, ageing +1.86
  All 17 single changes were run.
  All 24 rows of a screening design were run. The design stands for 512 combinations of the bounds. Main effects are clear of two-axis interactions, which are confounded with each other. The corner that the main effects predict was run for bus-holds.minimum, supply-was-gone.maximum, recharge-current.maximum.
  The search spent 223 of 300 runs. 9 of 9 descents reached a local minimum, where no step of 0.015625 lowers the margin by more than 0.1% of its spread. Why it ended: bus-holds.minimum: nothing worse nearby; supply-was-gone.maximum: nothing worse nearby; recharge-current.maximum: nothing worse nearby. A worse point may still exist.
  Source supply: constant lead inductance without cable capacitance or skin effect.
  Worst case found, not a limit on how bad it can get. Nothing outside the declared ranges, inputs and models was examined.
  The search also started from what the other methods found. That mostly helps, but alone it takes another way and can find a case that this one missed. A larger max_runs makes that less likely, leaving out methods does not.
```

The first word is the verdict. Only `PASS` ends the command with 0.

| Verdict | Meaning |
|---|---|
| `FAIL` | A case broke a bound, its evaluation objected to something else, or a worst case breaks its bound once it is solved with finer settings |
| `INCOMPLETE` | Nothing broke, but the study does not show all that a pass stands for. Each `missing` line names one reason |
| `PASS` | Nothing broke and nothing is missing |

A study is incomplete if:

- a case could not run or a metric could not be measured, also with finer settings.
  Without a result for the nominal case the study runs no other one;
- a value is too large to compare with its bound: beyond 10³⁰⁰, or equal to the
  bound beyond 2⁵³, where floating point rounds whole numbers;
- a margin is not resolved: finer settings change it by at least as much as the
  smallest margin of that bound. Give the bench a smaller step or tolerance;
- a method ran no case of its own, because the `orderings` forbid them all;
- an assertion has no bound;
- the cases do not all record the same solver.

A bench without any bound is refused, because nothing in it could fail.

Then come the bounds and the methods:

- **The margin** of a bound is the lowest one of all runs. It is `ok` only in a
  study that misses nothing. Otherwise the bound stays `open`.
- **Finer solver settings** separate the circuit from its numerics. The worst cases
  of each bound and method are solved again with a tenth of the `reltol` used in the
  first solve, including any tightening a part required, down to a floor of `1e-7`.
  A transient also uses a quarter of the maximum step. At the floor only the
  step can get smaller; an analysis without steps has no finer check there.
  The report uses the largest margin change it finds in those cases as an estimate
  for the bound. Other cases can be further off ([how far to trust it](#how-far-to-trust-it)).
- **Margins by method** show the lowest margin among the cases that each one asked
  for. If `search` is much lower than `extremes`, inputs interact or the worst case
  lies between the bounds.
- **Cases that share the worst margin exactly** are counted. Up to four of them are
  explained and solved again, in the order of their inputs by name. A clipped
  margin, a counted result or an input without an effect makes cases equal.
  The explanation looks at most two rounds and four cases deep. A `PASS` speaks for
  the cases that ran, not for those one step further.
- **Margin regained** puts one input of the named case back to nominal. The first
  one is the best candidate for a tighter part.
- **Worst between the bounds** names inputs whose bounds are both better than the
  value in between. Checking corners alone would have missed this case.
- **Combinations** counts what ran as planned and what the orderings changed. The
  effect of a single input is given only for a design without gaps.
- **Why it ended** tells for each bound why the search stopped:

  | Reason | What it means |
  |---|---|
  | `nothing worse nearby` | The search ended at a point all of whose neighbours were measured. None was lower by more than 0.1 % of the spread of the margin |
  | `a neighbour could not be measured` | The same, but a neighbour has no result |
  | `budget used` | The search had not finished its descents, and the rest of its budget did not pay for the next step. Raise `max_runs` |
  | `nothing to follow` | Every measured margin was the same to a millionth. The search then looked at points spread over the box until its budget was used |
  | `no new admissible point in N draws` | As before, but hardly any other point is allowed |
  | `no measured point` | No case shows this assertion |

The last lines say what the study leaves out: each known fault of a part version
that your design uses, a firmware loop of the bench, and what the circuit says about
itself. None of this changes the verdict.

The JSON report holds every case with its inputs, derived values, metrics and
digests. Run one again to look at it or to see what a design change does to it:

```sh
uv run --frozen python -m tracecad.sim.study examples/studies/hold-up.json \
  --study joint --report hold-up-report.json --replay extremes-0024
```

A replay is identical if the design, the study, its bounds, the solver build, the
circuit, the waveform and the outcome are the recorded ones, and if the study runs
these inputs under this name. The command then ends with 0. Otherwise it marks what
is `DIFFERENT`, shows both results and ends with 1.

The plan fixes the nominal case, the single changes, the combinations of the bounds
and the samples, so the replay looks their names up. What a search, an explanation
or a run with finer settings takes depends on the results of other cases, and so does
the corner that a screening design predicts. For these
the replay checks only that the study could run such a case, and says so. A replay
vouches for one case, not for what the report concludes from all of them.

## Describe real capacitors and inductors

The 22 µF, 25 V ceramic capacitors of `hold-up`, in a 1206 case, keep 26 % of
their capacitance at 12 V. Describe such parts in the `variations` of a corner:

```json
{"id": "typical", "temperature_c": 25.0, "variations": {
  "C1": {"bias": [[0.0, 1.0], [4.68, 0.65], [9.34, 0.337], [16.0, 0.177], [25.0, 0.1]],
         "temperature": [[-55.0, 0.865], [25.0, 1.0], [85.0, 1.045]],
         "esr_ohm": 0.0041, "esl_h": 4.5e-10},
  "L1": {"bias": [[0.0, 1.0], [2.0, 0.93], [4.0, 0.7]], "esr_ohm": 0.037}}}
```

- `bias` lists what is left of the value: for a capacitor against its voltage,
  for an inductor against its current. The curve starts at zero and is symmetric.
- `temperature` lists the ratio against temperature. Take the curve measured near
  your working voltage if the manufacturer has one. The two effects depend on each
  other, so a curve taken without bias is only an approximation.
- `esr_ohm` and `esl_h` are in series.
- A study bends the curves with `bias_change` and `temperature_change`: 1 keeps
  the curve, 1.1 makes the loss 10 % larger, 0 removes it.

Nothing is extrapolated. A run whose voltage or current leaves the curve is
refused, and so is a temperature outside it. Where a curve ends steeply, a coarse
step can overshoot its end by a few tenths of a percent. A smaller `max_step_s` avoids that refusal. The
data have to reach at least 1 mV, or 1 µA for an inductor. An inductor with
`saturation_a` needs a curve that reaches this current.

The capacitor stores the charge `Q(V)`, the integral of the curve. Charge and
energy are therefore conserved. A capacitance that is only looked up at each
voltage would create charge out of nothing.

Take the curves from the manufacturer's data for the exact part and state the
source. They are typical curves. The spread is your assumption, so vary it.

## Example: the garage transfer

The garage controller loses its 12 V accessory supply while USB is present.
The ESP32 module needs at least 3.0 V. In both studies, varying one input
at a time gave a minimum of 3.116401 V across 96 single changes. Only
moving inputs together exposed the failure. The `every-range` study
fails with the solver shipped in the Trace image. `rated-converter` passes for the
tested combinations that meet the [1 A rule](#why-the-second-study-restricts-the-model).
Both studies use 58 input ranges, with the peak and valley current limits
on one axis. Neither search had an unavailable case.

| Solver and machine | Study | Cases | Lowest rail on the study grid | Lowest on the finer grid | Verdict |
|---|---|---|---|---|---|
| Release ngspice 45.2, Linux x86-64, before the merge at `08d9378` (v0.45.0) | `every-range` | 2,715; 343 fail | 2.907651 V (`search-0940`) | 2.907794 V | `FAIL` |
| Release ngspice 45.2, same code and machine | `rated-converter` | 2,771; all pass | 3.066316 V (`attribution-0294`) | 3.066352 V | `PASS` under the 1 A rule |
| Archived ngspice 47, macOS arm64, `0f8836b` | `every-range` | 2,807; 343 fail | 2.907649 V, with 28.5 µs below 3.0 V | 2.907850 V | `FAIL` |
| Archived ngspice 47, macOS arm64, `0f8836b` | `rated-converter` | 2,896; all pass | 3.066293 V | 3.066340 V | `PASS` under the 1 A rule |

The release studies used the combined code before it was merged as `08d9378`.
The study inputs and the simulation code they use match that commit.
The only imported simulation file that differs is `tracecad/sim/host.py`,
which gained a helper the studies do not call.

Both `every-range` rows count 343 failures because the searches took equally
many steps around their worst points, but they visited different inputs after
the first 400 search points.

The 108-case transfer gate's lowest rail, 3.04408 V, does not bound the
study: 365 of 2,715 release `every-range` cases fell below it, and none of
the 2,771 `rated-converter` cases did.

Earlier 45.2 runs left 11 of 5,849 cases unavailable across the two studies:
the solver could lose tiny charge increments as the multiplexer ramp began.
Connecting its ramp capacitor to ground let the solver resolve those increments.

The release runs used `reltol=1e-5` on the study grid, then a four-times
shorter maximum step and `reltol=1e-6` for the finer checks. The largest
change in the low-rail margin was 0.143 mV in `every-range` and 0.036 mV in
`rated-converter`. The searches can visit different inputs on a different
solver build or model. The minima are not guaranteed worst cases: an earlier
bounded run on `0f8836b` reached 2.907505 V. Use the verdict for the cases
and ranges tested. The counts do not estimate manufacturing yield.

On `0f8836b`, the finer `rated-converter` solve gave 3.066351 V at the
search minimum and 3.066340 V at the lowest of the tied points. The sampled time below 3.0 V in `every-range` lay between
26.973 and 28.747 µs, with an interpolated duration of 28.548 µs. No direct
neighbour of either search minimum was lower, but bounded checks around earlier
points found 2.907505 V (around `0425b6b`) and 2.907633 V (around `1518d4d`).
The step and tolerance controls shifted the archived results by up to 1.28 mV
for `every-range` and 0.016 mV for `rated-converter`. Replaying an older minimum
checks that input only; it does not redo the search.

The preliminary ngspice 47 studies at `1518d4d` depended on two local overlays,
`joint.py` (`b6df907a998c`) and `copper.json` (`f66dfca9fd31`). A clean checkout
has different SHA-256 prefixes (`8e8eee2a826e` and `8a783586a5d8`) and does not
reproduce those inputs. The studies gave 3.1164 V when varying one input at a time and 2.907717 V when
varying inputs together in `every-range`, below 3.0 V for 28.53 µs. Under
`rated-converter` the minimum was 3.066333 V and none fell below 3.0 V.

### Run the garage studies

From the repository root, generate the design once with the
[current generator](../examples/garage-controller/simulation/joint.py) and
[copper data](../examples/garage-controller/simulation/copper.json). The
generated `joint.json` matches the original input byte for byte (SHA-256
`1b2ea1ea739e771631dc86ef19b1cade63e74aa3793ef7cda4910d9af1dd223b`).
The commands below use the models in your checkout and the ngspice on
`PATH`. Use the release build for a comparison with the release rows above.

```sh
uv run --frozen python examples/garage-controller/simulation/joint.py > joint.json
uv run --frozen python -m tracecad.sim.study joint.json \
  --study every-range --workers 6 --report every-range-report.json
uv run --frozen python -m tracecad.sim.study joint.json \
  --study rated-converter --workers 6 --report rated-converter-report.json
```

Run the commands separately. A failed study writes its report and exits
with code 1. Keep that report and run the second study too. Its 1 A
restriction was added **after** the unrestricted search exposed the failure.

### Why the second study restricts the model

**We added the rule after the unrestricted failure.** We recorded it at
12:53 on 24 December 2026, before the first run with it. In `rated-converter`
the peak limit minus the slope compensation over one **full clock period**
must be at least 1.0 A. A switch can turn off before the period ends.

[TI's data sheet SNVSBD7B](https://www.ti.com/lit/ds/symlink/lmr36510.pdf)
lists a 1 A output current and a 4.2 V minimum input (§6.3). It describes
the low-side limit as setting the maximum load current and notes that the
high side can trip first, for example at high input voltage (§7.3.3).
In the [model](buck-model.md#how-the-forms-work) the ramp can instead make the
high side limit current at **low** input voltage, when pulses get longer.
Figures 8-10 and 8-11 show typical 1 A dropout points of 4.095 V and
11.020 V from 4.51 V and 11.44 V. The preliminary model gave 4.114 V and
10.965 V at nominal, but only 2.729 V and 7.237 V with the peak and valley
limits at 1.6 A and 1.0 A, a slope of 0.32 A/µs and a 400 kHz clock.

The full-period rule cannot identify actual dropout or establish which
combinations are physically possible. For example, at 400 kHz with a slope
of 0.32 A/µs, a 1.799 A peak limit and its linked 1.14925 A valley limit,
the calculation leaves 1.799 − 0.800 = **0.999 A**. The rule excludes this
combination. Yet at 4.51 V in and 1 A out the model gives **4.113994 V**,
within the [test's 0.6 % tolerance](../tests/test_opener_joint.py) of the
point in figure 8-10.

The separate built-in Lab study also fails: **2.9997 V**, `FAIL`, exit code 1.
Its monitor delay is fixed and its low corner counts the converter reference
tolerance twice. Using 0.985 V instead of 0.970 V alone gives 3.0445 V.
The packaged model uses a monitor delay that depends on overdrive. Its 3V3
copper inductance is an estimate.

## How far to trust it

A study reads the lowest voltage of a rail from the solver's accepted time steps. Near a switch,
the default method, the trapezoidal rule, can add a dip of a few nanoseconds that the circuit does
not have. Whether the dip appears in the result depends on where the solver takes its steps.

To isolate the effect of step size, we drew 600 distinct waveforms at random from the two garage
studies and solved those circuits again with one twentieth of the maximum step and `reltol` fixed
at `1e-5`. Their lowest voltage moved by a median of 0.11 µV, by less than 80 µV in at least 99% of
the cases, and by 0.24 mV at most.
In 50 cases we also ran Gear and a second ramp reference at the finer steps. The three finer runs
differed by up to 0.17 mV. These numbers describe this board. They are no bound for another circuit.

A study only refines its worst cases, so it can miss a dip in another case. A smaller `reltol`
can improve agreement with a finer reference without removing a trapezoidal dip. For a voltage
margin below 1 mV on this board, solve that case with a smaller `max_step_s` and a `reltol` below
the `1e-5` the board already gets, such as `1e-6`, then repeat with `method` set to `gear`.
Two runs with the same method can show the same dip.

| Checked | Against | Result |
|---|---|---|
| Biased capacitor: charge from 1 pF to 10 µF, and small-signal value | Integral of the curve, and the curve | within 10⁻⁴ of the step, and within 10⁻⁶ |
| Capacitor with ESR and ESL, with and without bias | Closed form of the series circuit | within 1 % of the first peak over four periods |
| `hold-up`, every case of the study in the tests | Separate integration of the charge that is left | within 10 mV of up to 12 V |
| `undervoltage-cutoff`, every case of the study in the tests, and its extremes against all 512 corners of the equation | Divider equation | within 10 µs of 2.8 to 5.8 ms |
| `input-filter`, every case of the study in the tests | Phasor equation | within 10⁻⁶ |
| The search on `input-filter` | True maximum of the phasor equation | at least 98 % of it with 300 runs |
| Probabilities | Analytic propagation through a divider | the 95 % interval holds the exact value in at least 94 % of 400 repetitions |
| The verdict | A separately written rule on 500 random studies with made-up results | the same verdict every time |
| A replay | Every value that a report holds about a case and the rules of its study, except how long it took and on which machine, changed one at a time | never identical |

The tests hold all of this on ngspice 47 and 45.2. These checks cover the method and the
passive parts. They do not check whether your ranges or device models are right.

## Reference

### Targets

Every target sets one value of the studied corner.

| `kind` | Address | Sets |
|---|---|---|
| `temperature_c` | none | the corner's temperature |
| `source` | `id` | a source's value. A point list in a transient has none, so use `source_scale` there |
| `source_scale` | `id` | a factor on all levels of a source, its points and `ac` included. It multiplies the value that the corner or a `source` target sets |
| `source_resistance_ohm`, `source_inductance_h` | `id` | the lead of a source |
| `load_scale` | `id` | a factor on a load |
| `parameter` | `ref`, `name` | a parameter of a device model |
| `variation` | `ref`, `name` | `tolerance_pct`, `derating`, `tempco_ppm`, `esr_ohm`, `esl_h`, `bias_change` or `temperature_change` of a passive |
| `interconnect_scale` | `id`, `name` | a factor on the `resistance`, `inductance` or `capacitance` of an [extracted net](parasitics.md), within its declared range |

### Fields

| Field | Meaning |
|---|---|
| `parameters[].scale` | `log` spaces the values between nominal and a bound by ratio. Use it for ranges over a decade |
| `parameters[].distribution` | `uniform`, `triangular` or `normal` with `deviation`, cut off at the bounds and refused if floating point cannot resolve it between them. Or `quantiles`, which have to stay within the bounds |
| `derived[].of`, `.curve`, `.times`, `.plus` | `curve(of) × times + plus`; the result may feed another derived value |
| `orderings[].lower`, `.upper`, `.gap` | keep `lower + gap ≤ upper`. Allowed inputs near a forbidden combination replace it, if the study finds any |
| `one_at_a_time.levels_per_side` | 1 to 16 levels between nominal and each bound, default 1. An ordering can end a single change early |
| `extremes.max_runs` | default 256. More combinations than that lead to a Plackett-Burman design with its mirror image, plus the corner that its main effects predict for each bound |
| `sampling` | `kind` is `monte_carlo` or `latin_hypercube`, with `samples` and `seed` |
| `search` | `max_runs` (400), `starts` per bound (3), `finest_step` (1/64 of the way from nominal to a bound, at least 10⁻⁶), `seed` |

A study has up to 64 parameters. Two things come on top of the budgets, for every
bound and method: explaining the worst case takes one run per input, after a search
up to three, and twice that at most. With `orderings` it can take more, because the
allowed inputs near every forbidden change are run. Solving it with finer settings
takes one run.
Cases that share the worst margin cost up to four times that. Many of these cases
are the same.

### Command

`python -m tracecad.sim.study DESIGN --study ID` (and
`tracecad study PROJECT --study ID`) accepts `--workers N|auto`, `--timeout S`
for one case (60), `--report FILE` and `--replay CASE`. `--workers` defaults to
`auto`, which sizes the pool from the host's physical or performance cores and
its permitted memory, task and file-descriptor limits (at most 64 workers;
`--replay` uses 1 unless `--workers N` is given). It exits with 0 for `PASS` or
an identical replay, 1 otherwise, and 2 for refused input, such as a report
file that cannot be written.

### Python

`run_study` works on anything that you can evaluate for one set of values, not
only on testbenches:

```python
from tracecad.sim.study.engine import Execution, run_study
from tracecad.sim.study.testbench import bench_problem

report = run_study(bench_problem(design, "joint"), Execution(workers=2))
print(report.summary())
```

For another solver or model, build a `Problem` from a `Plan`, the bounds to watch
and a module-level function. The function takes a case, reads the inputs from
`case.axes` and returns metrics, findings and provenance, as in a
[case matrix](transfer-gate.md#build-a-gate-for-another-circuit). A finding fails
the study, unless it starts with the name of an assertion and a colon and that
assertion has no value: such evidence is missing. State in `identity` what else
decides the results, or no replay can be identical, and in `limitations` what they
leave out. `tracecad/garage_sensitivity.py` is such a problem, for the built-in
garage model.

Say `refinable=True` if the function can also solve a case with finer settings. It
then finds a divisor for its steps in `case.axes["solver.refinement"]`, and has to
return a digest of what it solved, settings included, as `compiled_sha256`. Two equal
digests, or a missing one, show nothing about the solver and leave the study
incomplete. Without `refinable` the report says that the numerical error of the
margins is not known.

### Limits

- The result covers the declared ranges, the declared inputs and the models. An
  input that nobody declared is not in it.
- The numerical error is measured at the worst cases of the methods only. A bench with a case that
  is much harder to solve than those can still hide an error.
- An `ac` or `dc` bench is judged at the points of its sweep. Finer settings solve
  these points more exactly, but add none between them.
- The search needs steady behavior. Chatter or a run that switches between two
  outcomes gives it nothing to follow.
- An input that acts only in a small part of its range is refused if none of the
  levels that the check tries lies there. The message lists up to twelve of them.
- A study of a bench that a [coupling](firmware-coupling.md) uses runs it without
  the firmware. The result names the loop.
- An `ac` bench checks at the operating point that every part stays within its
  data. The size of the small signal is not part of that check, so look at a large
  ripple in a transient.
- Curves have no hysteresis, frequency dependence or dependence on the size of
  the AC voltage, and capacitors do not heat themselves.
