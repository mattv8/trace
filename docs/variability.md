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
| [`hold-up`](../examples/studies/hold-up.json) | Four ceramic capacitors keep a bus above 6 V while its supply is gone for 10 ms | 7.38 V or more | 4.53 V |
| [`undervoltage-cutoff`](../examples/studies/undervoltage-cutoff.json) | A comparator keeps the load on until the battery has fallen for 3.5 ms | 3.78 ms or more | 2.83 ms |
| [`input-filter`](../examples/studies/input-filter.json) | A filter leaves 50 mV of ripple below 0.5 V | 0.32 V or less, and 0.22 V with all bounds combined | 0.78 V, between the bounds |

Each study fails this requirement on purpose and passes its second one. They are
simulation examples without routing, not reviewed products. They take between
269 and 501 solver runs, half a minute to a good minute each on two cores.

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

4. Choose [methods](#choose-the-methods) and run the study.

Every input has to reach the circuit. Before anything is solved, the study builds
the circuit with each input and target at its bounds. If that shows nothing, it
also tries the bends of `derived` curves and points that the study visits. From
each of these points it moves the input both ways, as far as the orderings allow.
It refuses what changed nothing anywhere, up to the 12th digit of the numbers in
the circuit, and lists the levels. Typical causes
are the tolerance of a part that the corner opens, a temperature coefficient while
the temperature stays at 25 °C, or two correlated inputs that cancel each other.

Start with the inputs you suspect, because the search needs more runs with every
input. The report names inputs that changed no margin on their own. That is no
reason to drop them. Some act only together with others, like the drifts and the
temperature in `undervoltage-cutoff`, or only at values that the study did not try.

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
other methods change these. In 1200 pairs of random studies on rough, made-up
responses the larger study missed a failure that its search found alone in 2, and
found one that the search alone missed in 22. For 13.5 % of the bounds the search
alone got at least 1 % of the spread lower with 20 runs, and for 2.5 % with 400. So
raise `max_runs` rather than leaving out methods.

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
FAIL: joint, 9 independent axes, 269 runs
  failed: bus-holds.minimum: broken by 1.469 V in search-0093 and in 96 more runs
  FAIL bus-holds.minimum 6 V: margin -1.469 V, at 4.53145 V in search-0093
       finer solver settings changed a margin by up to 8.81e-07 V
       margins by method: nominal +2.086, one-at-a-time +1.376, extremes -1.468, search -1.469
       margin regained in search-0093 by one input back at nominal: load +1.05, ambient +0.82, ageing +0.629, tolerance +0.629, supply +0.566
  ok   recharge-current.maximum 40 A: margin +16.78 A, at 23.2155 A in refinement-search-0091
       finer solver settings changed a margin by up to 0.0041 A
       margins by method: nominal +33.81, one-at-a-time +30.54, extremes +17.28, search +16.78
       margin regained in search-0091 by one input back at nominal: cable-at-20 +8.36, cable-inductance +4.23, ambient +4.14, load +4.13, ageing +1.86
  All 17 single changes were run.
  All 24 rows of a screening design were run. The design stands for 512 combinations of the bounds. Main effects are clear of two-axis interactions, which are confounded with each other. The corner that the main effects predict was run for bus-holds.minimum, recharge-current.maximum.
  The search spent 172 of 300 runs. 6 of 6 descents reached a local minimum, where no step of 0.015625 lowers the margin by more than 0.1% of its spread. Why it ended: bus-holds.minimum: nothing worse nearby; recharge-current.maximum: nothing worse nearby. A worse point may still exist.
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
- **Finer solver settings** separate the circuit from its numerics. The worst case
  of each bound and method is solved again with a tenth of the tolerance and, in a
  transient, a quarter of the step. The line says how far that moved a margin. Only
  these cases are solved again, so the largest change stands for the error of all
  margins of the bound.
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
or a run with finer settings takes depends on the results of other cases. For these
the replay checks only that the study could run such a case, and says so. A replay
vouches for one case, not for what the report concludes from all of them.

## Describe real capacitors and inductors

A 22 µF, 25 V ceramic capacitor in a 1206 case can keep a quarter of its
capacitance at 12 V. Describe such parts in the `variations` of a corner:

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
  your working voltage if the manufacturer has one. Multiplying a bias curve by a
  temperature curve taken without bias was up to 9 % wrong for five Samsung parts.
- `esr_ohm` and `esl_h` are in series.
- A study bends the curves with `bias_change` and `temperature_change`: 1 keeps
  the curve, 1.1 makes the loss 10 % larger, 0 removes it.

Nothing is extrapolated. A run whose voltage or current leaves the curve is
refused, and so is a temperature outside it. An inductor with `saturation_a` needs
a curve that reaches this current.

The capacitor stores the charge `Q(V)`, the integral of the curve. Charge and
energy are therefore conserved. A capacitance that is only looked up at each
voltage would create charge out of nothing.

Take the curves from the manufacturer's data for the exact part and state the
source. They are typical curves. The spread is your assumption, so vary it.

## Example: the garage transfer

GARAGE_SECTION

## How far to trust it

| Checked | Against | Result |
|---|---|---|
| Biased capacitor: charge, ramp and small-signal value | Integral of the curve | CAP_CHECK |
| Capacitor with ESR and ESL | Ring frequency and damping of the series circuit | RING_CHECK |
| `hold-up`, every case | Separate integration of the charge that is left | within 10 mV of up to 12 V |
| `undervoltage-cutoff`, every case and all 512 corners | Divider equation | within 7 µs of 2.8 to 5.8 ms |
| `input-filter`, every case | Phasor equation | within 10⁻⁶ |
| The search on `input-filter` | True maximum of the phasor equation | 97 to 100 % of it over six seeds with 300 or 400 runs |
| Probabilities | Analytic propagation through a divider | the 95 % interval holds the exact value in at least 94 % of 400 repetitions |
| The verdict | A separately written rule on 500 random studies with made-up results | the same verdict every time |
| A replay | Every value that a report holds about a case and the rules of its study, changed one at a time | never identical |

Ngspice 47 and 45.2 agree on all of these. These checks cover the method and the
passive parts. They do not check whether your ranges or device models are right.

FUZZ_NOTE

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
| `parameters[].distribution` | `uniform`, `triangular`, `normal` with `deviation`, or `quantiles`; cut off at the bounds. Refused if floating point cannot resolve it between them |
| `derived[].of`, `.curve`, `.times`, `.plus` | `curve(of) × times + plus`; the result may feed another derived value |
| `orderings[].lower`, `.upper`, `.gap` | keep `lower + gap ≤ upper`. Allowed inputs near a forbidden combination replace it, if the study finds any |
| `one_at_a_time.levels_per_side` | 1 to 16 levels between nominal and each bound, default 1. An ordering can end a single change early |
| `extremes.max_runs` | default 256. More combinations than that lead to a Plackett-Burman design with its mirror image, plus the corner that its main effects predict for each bound |
| `sampling` | `kind` is `monte_carlo` or `latin_hypercube`, with `samples` and `seed` |
| `search` | `max_runs` (400), `starts` per bound (3), `finest_step` (1/64 of the way from nominal to a bound, at least 10⁻⁶), `seed` |

A study has up to 64 parameters. Two things come on top of the budgets, for every
bound and method: explaining the worst case takes one run per input, after a search
up to three, and twice that at most. Solving it with finer settings takes one run.
Cases that share the worst margin cost up to four times that. Many of these cases
are the same.

### Command

`python -m tracecad.sim.study DESIGN --study ID` accepts `--workers N`,
`--timeout S` for one case (60), `--report FILE` and `--replay CASE`. It exits
with 0 for `PASS` or an identical replay, 1 otherwise, and 2 for refused input,
such as a report file that cannot be written.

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
decides the results, or no replay can be identical. `tracecad/garage_sensitivity.py`
does all this for the built-in garage model.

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
  levels that the check tries lies there. The message lists them.
- A study of a bench that a [coupling](firmware-coupling.md) uses runs it without
  the firmware.
- An `ac` bench checks at the operating point that every part stays within its
  data. The size of the small signal is not part of that check, so look at a large
  ripple in a transient.
- Curves have no hysteresis, frequency dependence or dependence on the size of
  the AC voltage, and capacitors do not heat themselves.
