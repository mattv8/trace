# Case-matrix gates and the garage transfer gate

A case matrix solves one circuit question at every combination of its
conditions. It passes only when each declared case ran once and passed.
CI uses one to check that the garage controller keeps its supply, its
controller and one door command intact while it changes between accessory
power and USB.

The gate is a regression test on a simulated example board. It grants no
manufacturing approval, and the [qualification runs](simulation.md#garage-supply-transfer)
are unchanged. A pass does not cover parts, layouts or loads outside its cases.

- [Run the transfer gate](#run-the-transfer-gate)
- [Read a failure](#read-a-failure)
- [Build a gate for another circuit](#build-a-gate-for-another-circuit)
- [What the transfer gate requires](#what-the-transfer-gate-requires)
- [Results and accuracy](#results-and-accuracy)

## Run the transfer gate

You need `uv` and `ngspice` on PATH.

```sh
uv run --frozen python -m tracecad.garage_transfer --workers 3 --out transfer.json
```

The command prints one line per case, then the verdict and the worst case of
each metric. Give it no more workers than the machine has free cores: the Lab's
12 s limit for one solve applies here too, and an overloaded machine reports
timeouts.

To split the work, run each shard and then judge all reports together:

```sh
uv run --frozen python -m tracecad.garage_transfer --workers 2 --shard 1/2 --out part-1.json
uv run --frozen python -m tracecad.garage_transfer --workers 2 --shard 2/2 --out part-2.json
uv run --frozen python -m tracecad.garage_transfer --merge part-1.json part-2.json --out transfer.json
```

| Exit code | Meaning |
|---|---|
| 0 | Every covered case passed. For a shard this covers that shard only. |
| 1 | A case failed, is missing or could not be observed. |
| 2 | The arguments or reports were refused. |

A shard's report has the status `incomplete` and never counts as a pass. The
merge refuses reports from different code, boards, commands or ngspice
versions, and reports that were edited.

## Read a failure

Each problem line starts with the case, so you can find its metrics in the JSON
report.

| Status | Meaning |
|---|---|
| `fail` | The case was solved, and the listed checks did not pass. |
| `unavailable` | There is nothing to judge, for example without ngspice or a model. |
| `timeout` | The solver used up its limit, or the case was ended by the gate. |
| `error` | The evaluation or its process crashed. |
| `not run`, `ran 2 times`, `not a declared case` | The set of results does not match the matrix. |

A timeout is a failure even if the circuit is good. Rerun with fewer workers on
a faster machine instead of raising the limit.

Each case records the ngspice version, the integration method, whether the
first method had to be replaced, and the SHA-256 of its deck and of every solver
sample. `content_sha256` covers the whole report except run times. Two runs on
the same machine and ngspice build give the same value.

## Build a gate for another circuit

`tracecad.sim.matrix` knows nothing about the garage board. Give it the cases
and a function that evaluates one of them. `solve_case` evaluates a bench of any
design with a [`simulation_spec`](simulation.md#input-reference) by the bench's
own assertions:

```python
from tracecad.sim.matrix import Gate, product_cases, solve_case

CASES = product_cases({"gap_ms": [5, 10], "hold_uf": [1000, 2200], "load_ohm": [100, 220]})

def evaluate(case):
    return solve_case(hold_up_design(case.axes), {"bench": "gap"})

GATE = Gate(title="24 V hold-up", cases=CASES, evaluate=evaluate, timeout_s=60,
            worst_is={"bus-minimum": "min"})

if __name__ == "__main__":
    raise SystemExit(GATE.main())
```

`hold_up_design` stands for your function that returns the design for one case.
The [engine tests](../tests/test_sim_matrix.py) contain this circuit in full: two
24 V supplies with OR-ing diodes and a hold-up capacitor.

- `evaluate` runs in worker processes, so define it at module level. It returns
  metrics, findings and provenance. Any finding fails the case, and so does a
  result without metrics.
- Raise `Unavailable` when the case cannot be observed and `TimeoutError` when
  your own solver limit ran out.
- `timeout_s` ends the worker together with the solver that it started. Set it
  above the solver's own limit. It cannot end a Docker container.
- `worst_is` lists metrics that every passing case must have, and whether their
  minimum or maximum is the worst.
- An optional `identity` function returns digests of further inputs that all
  shards must share. The digest of Trace's own code is always included.

Use `run_matrix` and `merge_reports` to do the same from Python.

## What the transfer gate requires

The 108 cases cross these axes. Each case starts one 250 ms door command at
500 ms and changes the accessory supply at 600 ms.

| Axis | Values |
|---|---|
| `direction` | `loss`: the accessory supply drops within 1 µs. `decay`: it falls to zero in 150 ms. `return`: it comes back within 1 µs while USB powers the board. |
| `input_v` | 12, 20, 30 V |
| `load_ma` | 100, 500 mA |
| `corner` | `nominal`, `low`, `high`: the Lab's component corners |
| `switchover` | `typical`: 6.2 µs with both mux paths off. `doubled`: 12.4 µs, a sensitivity study, not a guaranteed worst case. |

All checks use the solver's own samples. The Lab's checks for this scenario
apply, except that its **Source handover** check does not fit a returning
accessory supply. The gate adds:

| Check | Requirement |
|---|---|
| Source change | The mux selector changes once, to the required source: within 10 ms of a loss, within the 150 ms ramp, or 12–35 ms after a return. The input capacitors can carry the lightest load for at most 4.9 ms. A return waits for U7's 12–28 ms release delay and the buck's start of at most 6 ms. |
| Break before make | From the last sample with current in the old path to the first in the new one, at least the declared delay passes. |
| Supply paths | The old path carries the load from 550 ms until an abrupt loss or, in the other directions, until the selector changes. The new one carries it from 5 ms after the change to the end. The new path stays below 1 mA until the selector changes, and the old one from the takeover on. |
| Supply continuity | 3V3 never exceeds 3.6 V. From 450 ms to the end it stays at or above 3.0 V, EN stays above 0.75 × 3V3 and the MCU runs. |
| Command span | The GPIO is high and the contact is closed from before the selector changes until the new path carries current. |
| Contact timing | The contact follows the GPIO within 50 µs of the closed-form delays of the relay model. |
| Sample coverage | Samples cover the whole run, never more than 0.5 ms apart. |

The names of the reported metrics end in their unit: `_v`, `_a` or `_s`.
`source_gap_s` is the time with current in neither path. `command_lead_s` and
`command_lag_s` tell how long the contact was closed before the change and after
the takeover. `contact_timing_error_s` compares the contact with the relay
model.

## Results and accuracy

Fresh runs on 2026-12-23 reproduce the earlier one-off study:

| Metric | Earlier study | ngspice 47, macOS arm64 | ngspice 45.2, Ubuntu arm64 |
|---|---|---|---|
| Lowest 3V3, typical delay | 3.08830595 V | 3.08830595 V | 3.08832699 V |
| Lowest 3V3, doubled delay | 3.04408096 V | 3.04408096 V | 3.04410128 V |
| Highest 3V3 | 3.49986597 V | 3.49986597 V | 3.49986570 V |
| Contact closure | 249.187–249.826 ms | 249.187–249.826 ms | 249.184–249.827 ms |

The weakest cases are an abrupt loss at 500 mA in the low corner. The input
voltage hardly matters there: 12, 20 and 30 V differ by less than 0.05 mV. They
leave 88 mV of margin above 3.0 V, or 44 mV with the doubled delay.

Three comparisons bound the numerical error of these minima:

- A separate fixed-step Runge-Kutta solution of the mux, storage and USB
  regulator differs by at most 0.11 mV and 0.05 µs at 12 V and 30 V.
- Solver time points every 250 ns around the change, a tenfold tighter
  tolerance and trapezoidal integration move no minimum of the 108 cases by
  more than 0.28 mV.
- The two ngspice versions differ by at most 0.23 mV.

These comparisons check the solution of the model, not the model. The
[Lab limitations](simulation.md#garage-supply-transfer) still apply: typical
delays, estimated capacitance under bias, an assumed supply and an open-loop
command.

The tests also solve circuits that the gate must reject:

| Changed | Result |
|---|---|
| Original circuit without U7, 20 V, 100 mA | 3V3 falls to 1.31–1.75 V, depending on the corner. The contact closes for 100–102 ms instead of 250 ms. |
| Storage bank C28 removed, doubled delay | 3V3 falls to 2.96 V. The supervisor resets the MCU. |
| C28 and the MCU rail capacitors at a fifth of their value | 3V3 falls to 2.89 V. The supervisor resets the MCU. |
| Mux 20 times slower | 3V3 falls to 2.3 V on a loss and 2.5 V on a return. |
| No USB | No source takes the load over. |

Removing C28 alone at the typical delay still passes with 3.037 V. The gate does
not prove that every part is necessary.

With a light load the rail can stay above the new source for up to 0.16 ms. The
gap between the paths then exceeds the mux delay, so only the loaded cases show
the delay itself.
