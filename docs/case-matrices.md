# Check every combination of conditions

A case matrix solves one circuit question at every combination of its
conditions. It passes only when each declared case ran once and passed.

A gate runs such a matrix from the command line. It is a regression test of a
simulated board. It grants no manufacturing approval, and a pass does not cover
parts, layouts or loads outside its cases. Trace's CI runs one with 108 cases on
the [controller example](../examples/garage-controller/simulation/transfer-gate.md).

- [Build a gate](#build-a-gate)
- [Run a gate](#run-a-gate)
- [Read a failure](#read-a-failure)

## Hosted campaigns

`simulation_campaign_create(name, revision, extra_benches)` adds the supplied
bench definitions to the saved ones for this experiment only. Use unique IDs
and the revision's existing requirements and model bindings. An empty list
runs just the saved cases. The campaign pins the ordered cases, circuit,
resolved models, evaluator and installed solver. It accepts at most 128 cases
and 1 MiB of manifest data. A project holds up to 32 distinct campaigns.

Pass its `id` to `simulation_campaign_run(name, id, limit=32)`. The server
starts one case at a time and may return before the batch finishes. Follow
any active `run_id` with `lab_run_status`, then repeat the campaign call.
`simulation_campaign_status(name, id)` names each bench and corner. Its
compact checks survive eviction of the corresponding waveform. Missing
cases are incomplete. Empty or unverified checks cannot pass. A change to
the solver or model identity requires a new campaign. Campaigns don't
replace the package's separate qualification run.

## Build a gate

`tracecad.sim.matrix` works with any design. Give it the cases and a function
that evaluates one of them. `solve_case` evaluates a bench of any design with a
[`simulation_spec`](simulation.md#input-reference) by the bench's own assertions:

```python
from tracecad.sim.matrix import Gate, product_cases, solve_case

CASES = product_cases({"gap_ms": [5, 10], "hold_uf": [1000, 2200], "load_ohm": [100, 220]})

def evaluate(case):
    return solve_case(hold_up_design(case.axes), {"bench": "gap"})

def inputs():
    return {"design_sha256": digest_of_everything_that_hold_up_design_reads()}

GATE = Gate(title="24 V hold-up", cases=CASES, evaluate=evaluate, timeout_s=60,
            worst_is={"bus-minimum": "min"}, identity=inputs)

if __name__ == "__main__":
    raise SystemExit(GATE.main())
```

`hold_up_design` and `digest_of_everything_that_hold_up_design_reads` stand for
your own functions. The [engine tests](../tests/test_sim_matrix.py) contain this
circuit in full: two 24 V supplies with OR-ing diodes and a hold-up capacitor.

- `evaluate` runs in worker processes, so define it at module level. It returns
  metrics, findings and provenance. Any finding fails the case, and so does a
  result without metrics.
- Raise `Unavailable` when the case cannot be observed and `TimeoutError` when
  your own solver limit ran out.
- `timeout_s` limits each evaluation, measured in its worker. An evaluation that
  overruns is ended together with the solver that it started, even while the main
  process is busy. If the main process is killed, its workers end too, unless C
  code holds their interpreter lock. Set the limit above the solver's own.
- Containers and programs in a session of their own are not ended with the
  worker. Imported models run in a container. Only the kernel's limit of 20 s of
  CPU time bounds their solver after its worker was killed.
- `worst_is` lists metrics that every passing case must have, and whether their
  minimum or maximum is the worst.
- `identity` returns digests of the inputs that decide the results. The report
  always includes the evaluator's file, the values bound to it, Trace's own code
  and `uv.lock`, but it cannot see what your file reads or imports. A gate outside
  `tracecad` must therefore have this function, even if it returns nothing.
- To bind values to `evaluate`, use `functools.partial` with plain JSON data or
  with pydantic models that hold nothing else. For any other value, `identity`
  must return a fact named `bound`. Bound values count as the same if their type
  and their JSON are the same, so `evaluate` must not change what is bound to it
  or depend on how it was built.
- All cases must record the same `solver`. `solve_case` records its version and
  build. `recorded` lists what else must not be missing. `expected` returns, for
  one case, the values that only its own inputs can produce, such as a deck
  digest. With it, a result cannot count for another case.

Use `run_matrix` and `merge_reports` to do the same from Python.

## Run a gate

You need `uv`, and `ngspice` on PATH if the gate solves circuits with it. With the
example above saved as `hold_up_gate.py`, run:

```sh
uv run --frozen python hold_up_gate.py --workers 3 --out hold-up.json
```

The command prints one line per case, then the verdict and the worst case of
each metric in `worst_is`. `--workers` defaults to `auto`, which sizes the pool
from the host's physical or performance cores and its permitted memory, task and
file-descriptor limits (at most 64 workers). Pass `--workers N` to choose a
fixed count instead, and give it no more workers than the machine has free
cores: on an overloaded machine, cases run out of time.

To split the work, run each shard and then judge all reports together:

```sh
uv run --frozen python hold_up_gate.py --workers 2 --shard 1/2 --out part-1.json
uv run --frozen python hold_up_gate.py --workers 2 --shard 2/2 --out part-2.json
uv run --frozen python hold_up_gate.py --merge part-1.json part-2.json --out hold-up.json
```

| Exit code | Meaning |
|---|---|
| 0 | Every covered case passed. For a shard this covers that shard only. |
| 1 | A case failed, is missing or could not be observed. |
| 2 | The arguments or reports were refused. |

A shard's report has the status `incomplete` and never counts as a pass. The
merge needs exactly one report per shard, each with its own cases, and judges
them by the gate's present rules. It refuses reports from other code or
dependencies, with other facts from `identity`, or from different solver builds.
If the gate declares `expected`, the merge also works out again which values
belong to each case.

Add `--identity NAME=VALUE` to every command to state further facts that all
parts must share. Trace's CI states the commit and the workflow run, so a merge
cannot pick up a part of an earlier run.

These checks find mix-ups, not forgeries. The solver's samples are not in the
reports, so a merge trusts whoever wrote the files. In Trace's CI they come from
jobs of the same workflow run. Judge reports from elsewhere by running the gate
again.

## Read a failure

Each problem line about a case starts with its name, so you can find its metrics
in the JSON report.

| Status | Meaning |
|---|---|
| `fail` | The case was solved, and the listed checks did not pass. |
| `unavailable` | There is nothing to judge, for example without ngspice or a model. `solve_case` also reports this when the solver fails or exceeds its own limits. |
| `timeout` | The evaluation needed longer than `timeout_s`, or raised `TimeoutError` for a limit of its own. |
| `error` | The evaluation or its process crashed or gave no answer. |
| `not run`, `ran 2 times`, `not a declared case` | The set of results does not match the matrix. |

A timeout is a failure even if the circuit is good. Rerun with fewer workers on
a faster machine instead of raising the limit. With `solve_case`, do the same
for an `unavailable` case whose solver exceeded its own limit of 20 s.

With `solve_case`, each case records the solver's version, for an installed
ngspice also the SHA-256 of its executable, the SHA-256 of the compiled circuit
and of the waveform, and the number of samples. `content_sha256` covers the whole report
except run times. Two runs of such a gate on the same machine and ngspice build
give the same value.
