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
After you change the design or a part model, run the study again too. The change can
move the worst case to other inputs, and a replay of the old one misses that.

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
The ESP32 module needs at least 3.0 V. Three studies move 58 inputs together and
look for the lowest rail. `every-range` allows every combination.
`rated-converter` leaves out those that break the
[1 A rule](#why-the-second-study-restricts-the-model). The peak and valley
current limits of the converter move together, so each study has 57 independent axes.
`recovering-limit` uses `every-range` with the `recovering` bench corner, which
sets U2's `slope_recovery` to 200 and `slope_after_period` to 0.225.

Both default studies pass. The lowest rail is 3.066 V, 66 mV above the limit. Before
R15 changed from 51 kΩ, the lowest rail was 3.025 V. With 33 kΩ
the supply monitor asks for the change to USB at 4.68 V (4.50 to 4.86 V in the Lab's corners) instead of 4.24 V, while the
converter has more input voltage left. This is the result with
the default current limit. With recovery, the lowest simulated rail across
the six variants on both machines was 3.06626 V, 66.26 mV above the limit;
see [what the result does not cover](#what-the-result-does-not-cover).

| Solver and machine, R15 = 33 kΩ | Study | Cases | Lowest rail on the study grid | Lowest on the finer grid | Verdict |
|---|---|---|---|---|---|
| Release ngspice 45.2, Linux x86-64 | `every-range` | 2,785; all pass | 3.066299 V (`attribution-0298`) | 3.066352 V | `PASS` |
| Release ngspice 45.2, Linux x86-64 | `rated-converter` | 3,022; all pass | 3.066293 V (`search-1638`) | 3.066352 V | `PASS` |
| Release ngspice 45.2, Linux arm64 | `every-range` | 3,052; all pass | 3.066280 V (`attribution-0298`) | 3.066352 V | `PASS` |
| Release ngspice 45.2, Linux arm64 | `rated-converter` | 3,118; all pass | 3.066327 V (`attribution-0369`) | 3.066352 V | `PASS` |

No case lacked a result. Varying one input at a time in 97 single changes gave
a minimum of 3.116401 V. The 108-case [transfer gate](transfer-gate.md) goes
lower, to 3.047 V. It solves the built-in Lab circuit, whose corners count the
tolerance of the converter's reference twice.

### Before R15 changed

With 51 kΩ both studies passed too, but with 25 mV to spare:

| Solver and machine, R15 = 51 kΩ | Study | Cases | Lowest rail on the study grid | Lowest on the finer grid |
|---|---|---|---|---|
| Release ngspice 45.2, Linux x86-64 | `every-range` | 2,669 | 3.025327 V (`attribution-0281`) | 3.025444 V |
| Release ngspice 45.2, Linux x86-64 | `rated-converter` | 3,220 | 3.025478 V (`search-1598`) | 3.025699 V |
| Release ngspice 45.2, Linux arm64 | `every-range` | 2,904 | 3.025310 V (`attribution-0306`) | 3.025557 V |
| Release ngspice 45.2, Linux arm64 | `rated-converter` | 2,838 | 3.066312 V (`search-0914`) | 3.066352 V |

These runs were made at `58c08d1`, a commit from before a rebase.
On `development` the same change is `450970f`. The converter model, the
study code and the garage design are the same in both.

The two `rated-converter` searches ended 41 mV apart. The rail had two separate
low points: one where USB already carries the board, and a lower one
during the change, where the converter stops as early as possible. The arm64
search stayed at the first. So a search can miss the lowest combination. With
33 kΩ all four searches end at the first point.

### Why the old range failed

Slope compensation lowers the converter's peak current limit during each
pulse, so a long pulse gets less current. The old range let it reach
0.64 A/µs at any clock. At the lowest clock, 340 kHz, that is 1.9 A in one
period. TI's documents support 0.8 A per period, and TI's simulation model
keeps it at any clock ([derivation](buck-model.md#lmr36510a-values)). The
`buck-ramp` input now covers 0.64 to 0.96 A per period. The other 57 inputs
kept their ranges and no circuit of the model changed. All numbers in this
section are for R15 = 51 kΩ.

| Solver and machine | Study | Cases | Lowest rail on the study grid | Lowest on the finer grid | Below 3.0 V |
|---|---|---|---|---|---|
| Release ngspice 45.2, Linux x86-64, `92fbc41` | `every-range` | 2,715 | 2.907651 V (`search-0940`) | 2.907794 V | 343 |
| Release ngspice 45.2, Linux arm64, `92fbc41` | `every-range` | 2,983 | 2.907507 V (`search-0689`) | 2.907793 V | 640 |
| Release ngspice 45.2, Linux x86-64, before `08d9378` | `rated-converter` | 2,771 | 3.066316 V (`attribution-0294`) | 3.066352 V | none |
| Archived ngspice 47, macOS arm64, `0f8836b` | `every-range` | 2,807 | 2.907649 V | 2.907850 V | 343 |
| Archived ngspice 47, macOS arm64, `0f8836b` | `rated-converter` | 2,896 | 3.066293 V | 3.066340 V | none |

Both release `every-range` rows were run at `92fbc41` on 26 December 2026. The
x86-64 row equals the result that this page gave for v0.45.0. The release
`rated-converter` row is that earlier result; it was not run again. Its 3.0663 V
was not the lowest rail of the old range either: the combination that gives
3.0255 V with today's range was part of it and met the rule.

Every failing case of the two release searches has a ramp of at least 1.6 A
per period, twice the supported value. To see how far away the failure is, we
solved 40 of the 640 failing arm64 combinations again with less ramp and
everything else unchanged: the 20 with the smallest ramp and the 20 with the
lowest rail. They fall below 3.0 V from 1.47 A per period in the least
favorable case, 1.8 times the supported value, and from 1.81 A in the most
favorable one. At 0.96 A, the top of today's range, all 40 stay at or above
3.0258 V. This was not a search for the smallest failing ramp. With 33 kΩ
the worst arm64 case stays at or above 3.0427 V up to 3.2 A per period, the highest
value tried.

### What decides the worst case now

In the worst case the change itself no longer decides. The lowest rail is the
level that the USB path holds with its weakest parts. The last column says how
much higher the lowest rail of the x86-64 search is with that one input back at
nominal:

| Input | End of its range | Gain at nominal |
|---|---|---|
| USB regulator | lowest | 86.8 mV |
| Board temperature | hottest | 20.3 mV |
| Copper resistance of the 3.3 V rail | highest | 15.8 mV |
| Multiplexer resistance | highest | 9.8 mV |
| Copper of the USB path | highest | 8.0 mV |

With 51 kΩ the delay of the multiplexer, the converter's reference and the
supply monitor decided it. None of the converter's inputs is among these five.

### What the result does not cover

- **Margin and search:** No search proves that a worse combination does not
  exist. Counts do not estimate yield; nothing was measured on a board.
- **Current limit:** By default the ramp lowers the model's current limit for
  good; the optional recovery approximates TI's simulation model. A part that
  recovers can deliver more current than the default model. The stricter check
  uses `recovering-limit` in six variants: as shipped, averaging over 50 pulses,
  no averaging during the event (100,000 pulses), late share 0 and 1, and
  high-side resistance up to 0.70 Ω. Each runs on release ngspice 45.2 on arm64
  and natively on x86-64. A pass requires every case to have a result at or above
  3.0 V, every finer run to pass, and each margin to be at least ten times the
  change under finer settings. A negative control with the four storage capacitors
  at one fifth of their value must fail. The two states' time constant is varied
  from 0.02 to 1 period on the 40 lowest cases, and every report's circuits are
  compiled again from the commit and compared.

  The first x86-64 attempt was **incomplete**. With four studies running at
  once, 64 of 2,906 cases in the main study and 87 of 2,625 with 50 pulses
  reached the solver's 20 s limit. All 151 passed in isolation in at most
  9.38 s. Those diagnostic results do not fill gaps in the first attempt.
  We repeated all seven x86-64 runs with two studies at a time, keeping the
  same circuits, limits and rules. We kept the original arm64 runs.

  All 19,072 arm64 and 18,332 repeated x86-64 cases across the six variants
  passed, including 169 finer runs in total. The negative controls caught
  676 and 728 cases below 3.0 V respectively. Varying the time constant
  moved the lowest rail by at most 0.050 mV in the 40 cases tested.
- **Input below 4.2 V:** After the loss of the 12 V supply, the converter's
  input falls below 4.2 V, the lowest that TI recommends. How the part behaves
  there is not specified. A weaker gate drive would raise the resistance of its
  high-side switch. With up to 0.70 Ω, 1.5 times TI's maximum, the lowest rail
  of 2,780 arm64 cases is 3.066280 V, and all pass.
- **Ramp spread:** TI states none, so 20 % is assumed. The study also assumes
  that a part with a slower clock keeps its ramp per period, as TI's simulation
  model does.

The studies use the averaged converter form. To compare it with the switching
form, we solved the converter alone in both forms, fed with the input voltage and
the load current of the x86-64 worst case with 51 kΩ. Averaged over a clock period, both
agree within 4 mV until the multiplexer disconnects the converter. The rail
reaches its lowest point after that.

### Run the garage studies

From the repository root, generate the design once with the
[current generator](../examples/garage-controller/simulation/joint.py) and
[copper data](../examples/garage-controller/simulation/copper.json). The
generated `joint.json` has SHA-256
`f5b63bef726147c8bbbb67b2616334af6caaf7d16c71c84b84b9af7aa7139812`.
The main `recovering-limit` runs used this design at `9f26c4a` before rebase.
The earlier `every-range` and `rated-converter` runs used the design with SHA-256
`260ede7dcc8dc464f898ca3b8230d263e7c2cbc1ad62e3cc0085c3e6f7cb058c`.
The commands below use the models in your checkout and the ngspice on
`PATH`. Use the release build for a comparison with the release rows above.

```sh
uv run --frozen python examples/garage-controller/simulation/joint.py > joint.json
uv run --frozen python -m tracecad.sim.study joint.json \
  --study every-range --workers 6 --report every-range-report.json
uv run --frozen python -m tracecad.sim.study joint.json \
  --study rated-converter --workers 6 --report rated-converter-report.json
uv run --frozen python -m tracecad.sim.study joint.json \
  --study recovering-limit --workers 6 --report recovering-limit-report.json
```

Run the commands separately. `every-range` exits with code 0 when it passes;
a failed study writes its report and exits with code 1. To repeat the runs
with 51 kΩ, check out `450970f`. To repeat the old range, check out `92fbc41`. Its `joint.json` has SHA-256
`1b2ea1ea739e771631dc86ef19b1cade63e74aa3793ef7cda4910d9af1dd223b`.

### Why the second study restricts the model

**We added the rule after the old unrestricted failure.** We recorded it at
12:53 on 24 December 2026, before the first run with it. Today `every-range`
passes without the rule; `rated-converter` remains for comparison with older
results. In `rated-converter` the peak limit minus the slope compensation over
one **full clock period** must be at least 1.0 A. A switch can turn off before
the period ends.

[TI's data sheet SNVSBD7B](https://www.ti.com/lit/ds/symlink/lmr36510.pdf)
lists a 1 A output current and a 4.2 V minimum input (§6.3). It describes
the low-side limit as setting the maximum load current and notes that the
high side can trip first, for example at high input voltage (§7.3.3).
In the [model](buck-model.md#how-the-forms-work) the ramp can instead make the
high side limit current at **low** input voltage, when pulses get longer.
Figures 8-10 and 8-11 show typical 1 A dropout points of 4.095 V and
11.020 V from 4.51 V and 11.44 V. The preliminary model gave 4.114 V and
10.965 V at nominal, but only 2.729 V and 7.237 V with the peak and valley
limits at 1.6 A and 1.0 A, 0.8 A per period and a 400 kHz clock.

The full-period rule cannot identify actual dropout or establish which
combinations are physically possible. For example, at 400 kHz with 0.8 A
per period, a 1.799 A peak limit and its linked 1.14925 A valley limit,
the calculation leaves 1.799 − 0.800 = **0.999 A**. The rule excludes this
combination. Yet at 4.51 V in and 1 A out the model gives **4.113994 V**,
within the [test's 0.6 % tolerance](../tests/test_garage_example_joint.py) of the
point in figure 8-10.

The separate built-in Lab study passes since R15 has 33 kΩ, but only just:
**3.0027 V**. With 51 kΩ it failed at 2.9997 V.
Its monitor delay is fixed and its low corner counts the converter reference
tolerance twice. Using 0.985 V instead of 0.970 V alone gives 3.0473 V.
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
leave out. `tracecad/circuits/garage/sensitivity.py` is such a problem, for the built-in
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
