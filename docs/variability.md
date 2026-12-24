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
221 and 487 solver runs, half a minute to a good minute each on two cores.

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
also tries the bends of `derived` curves and levels that the study visits. It
refuses what changed nothing at any of these levels and lists them. Typical causes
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

`max_runs` limits all runs that a method starts for itself.

Use the first three together for a worst case. `undervoltage-cutoff` shows why:
resistor drift matters only away from 25 °C, so screening found 5.20 ms for its
latest cut-off and the search 5.53 ms.

Sampling reports a probability only when **every** parameter declares a
`distribution` with a `justification`. Without that the report calls the samples
coverage and gives no yield. A manufacturer's limits say nothing about how often
a value occurs.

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
HOLD_UP_SUMMARY
```

The first word is the verdict. Only `PASS` ends the command with 0.

| Verdict | Meaning |
|---|---|
| `FAIL` | A case broke a bound, its evaluation objected to something else, or a worst case breaks its bound once it is solved with finer settings |
| `INCOMPLETE` | Nothing broke, but the study does not show all that a pass stands for. Each `missing` line names one reason |
| `PASS` | Nothing broke and nothing is missing |

A study is incomplete if:

- a case could not run or a metric could not be measured, also with finer settings;
- a value is too large to compare with its bound, beyond 10³⁰⁰;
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
  of each bound is solved again with a tenth of the tolerance and, in a transient,
  a quarter of the step. The line says how far that moved a margin. Only the worst
  cases are solved again, so the largest change stands for the error of all margins
  of the bound.
- **Margins by method** show what each one found. If `search` is much lower than
  `extremes`, inputs interact or the worst case lies between the bounds.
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
  | `no new admissible point in N draws` | As before, but the `orderings` forbid nearly the whole box |
  | `no measured point` | No case shows this assertion |

The JSON report holds every case with its inputs, derived values, metrics and
digests. Run one again to look at it or to see what a design change does to it:

```sh
uv run --frozen python -m tracecad.sim.study examples/studies/hold-up.json \
  --study joint --report hold-up-report.json --replay extremes-0037
```

A replay is identical if the design, the study, its bounds, the solver build, the
circuit, the waveform and the outcome are the recorded ones, and if the study
itself would run this case: its position, inputs and derived values have to fit
together. The command then ends with 0. Otherwise it marks what is `DIFFERENT`,
shows both results and ends with 1. A replay vouches for one case, not for what
the report concludes from all of them.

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
| `search` | `max_runs` (400), `starts` per bound (3), `finest_step` (1/64 of the way from nominal to a bound), `seed` |

A study has up to 64 parameters. Two things come on top of the budgets: explaining
the worst cases takes up to three runs per input and bound, twice at most, and
solving them with finer settings takes one run per bound.

### Command

`python -m tracecad.sim.study DESIGN --study ID` accepts `--workers N`,
`--timeout S` for one case (60), `--report FILE` and `--replay CASE`. It exits
with 0 for `PASS` or an identical replay, 1 otherwise, and 2 for refused input or
a nominal case without a result.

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
digests, or none, show nothing about the solver. Without `refinable` the report says
that the numerical error of the margins is not known.

### Limits

- The result covers the declared ranges, the declared inputs and the models. An
  input that nobody declared is not in it.
- The numerical error is measured at the worst cases only. A bench with a case that
  is much harder to solve than those can still hide an error.
- An `ac` or `dc` bench is judged at the points of its sweep. Finer settings solve
  these points more exactly, but add none between them.
- The search needs steady behavior. Chatter or a run that switches between two
  outcomes gives it nothing to follow.
- A study of a bench that a [coupling](firmware-coupling.md) uses runs it without
  the firmware.
- An `ac` bench checks at the operating point that every part stays within its
  data. The size of the small signal is not part of that check, so look at a large
  ripple in a transient.
- Curves have no hysteresis, frequency dependence or dependence on the size of
  the AC voltage, and capacitors do not heat themselves.
