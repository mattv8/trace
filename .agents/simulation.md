# Simulation: what the code does not show

Each point on this page cost a wrong result, a failed CI run or hours of search while pull requests #48 and #49
were built in December 2026. The code alone does not tell you. Read this page before you change a part model,
the compiler, the closed loop of firmware and circuit, or a test that runs ngspice.

The guides describe how the simulation behaves; start with [Simulate a new circuit](../docs/simulation.md). To
make it faster, read [the hand-over on performance](simulation-performance.md).

## Trace is general, the garage controller is one example

- **Work for any circuit.** Trace simulates and checks what a design declares in its `simulation_spec`. The garage
  controller in `examples/garage-controller/` was the first test board, nothing more. Describe a feature, a fix or an
  issue for circuits in general. What only that board needs belongs to the example.
- **Its code lives in `tracecad/circuits/garage/`.** No other Python module under `tracecad/` imports that package or
  contains the word "garage" outside imports, apart from the exceptions in `tests/test_circuit_boundaries.py`. The
  test leaves out `tracecad/examples/` and matches the word in upper or lower case, inside longer words too.
  - **`MAY_IMPORT`** permits only `tracecad/circuits/registry.py`, which hands the model, the firmware profile and the
    evidence policy to generic code.
  - **`MAY_NAME`** permits `GARAGE` in that registry, `garage-controller` in `tracecad/cli.py`, and the released
    version 1 limitation text in `tracecad/sim/devices/supervisor.py`. That limitation is part of a digest and must
    not be edited.
  - **Keep the allowlists current.** Put a new exception in the appropriate list with its reason; an entry
    that no longer applies fails the test. A built-in circuit reaches generic code through the registry and the
    `CircuitModel` hooks `assemble`, `export`, `fault_replay` and `earlier_circuits` in `tracecad/lab_models.py`.
- **Its guides live in `examples/garage-controller/`.** `docs/`, `README.md`, these notes and the READMEs under `tools/`
  describe any circuit. They call it "the controller example" and name the garage only in a path, a module or a
  project name that somebody has to type or open. No test checks this.
- **Its firmware contract is one acceptance profile among others.** A project declares its pulses, pins and fault cases
  in a profile (`tracecad/esp32/acceptance_profile.py`). The one in `tracecad/circuits/garage/firmware.py` applies only
  to a fixture build without a profile.
- **Part data has a shared home.** The datasheet table for all device models is
  `tracecad/sim/characterization/parts.py`; the garage board's assumptions are in
  `tracecad/circuits/garage/parts.py`.
- **Stored identifiers must not be renamed.** These are the profile id `garage`, schema `trace.garage-coupling/2`,
  report key `garage_plan_digest`, example name `garage-controller`, the two pinned layout digests, the pinned
  circuit digest, and the package's `GarageSettings`, `GaragePlan`, `GarageCircuit`, `GarageSolution`,
  `couple_garage` and `compare_garage` names. Changing them can stop saved projects, stored reports and gates
  from matching their circuit or policy.
- **The RMT guest stays in place.** `firmware/esp32_guest/lab_rmt_stream/` is a guest fixture directory, not a
  leftover of the moved `rmt` module.

## Solver builds, and none stands for the others

| Where | ngspice | SHA-256 of the executable |
|---|---|---|
| **CI and the published Trace image**, `/opt/ngspice` | **45.2 with three patches of Trace**, baseline `x86-64` / `arm64` | `0911dd3a1e8b…` on x86-64, `55545bd8fb83…` on arm64 (`installed` in `tools/ngspice/digests.lock`) |
| The same build without the patches, only for comparison | 45.2 | `60f16ee0b46d…` / `21165a74cc4d…` (`official` in the same file) |
| Ubuntu 26.04 package (`amd64v3` / `amd64`) | 45.2+ds-1 | `72827edc42bb…` / `25b6a73fafd9…` |
| macOS with Homebrew, arm64 | 47 | differs with every bottle |
| Older Trace images (Ubuntu 24.04 package) | 42 | `6b2ecd9b0869…` on arm64 |

- **The version does not identify a build.** One step-down converter deck passed on `amd64` and stopped with
  `Timestep too small` on `amd64v3`. Both were 45.2, and the input was the same to the byte.
- **The patched solver also calls itself 45.2.** `ngspice --version` cannot tell it from the official program. Only
  the SHA-256 of the executable does. Reports of studies and gates record it (`solver_build` in `sim/matrix.py`); a
  single Lab run and a qualification run record only the version.
- **The processor matters as much as the version.** At one point about 78 converter tests stopped on x86-64 with
  45.2 and with 47, and none on arm64 with either. A green run on a Mac says nothing about a numerical change. Let
  CI run it on x86-64 before you ask for a review.
- **CI and the published image run the same `/opt/ngspice` tree.** `docker/Dockerfile` builds ngspice 45.2 on a
  pinned Debian bookworm snapshot and bundles its XSPICE code models, `spinit` and runtime libraries (`libm.so.6`,
  `libc.so.6`), verified by `tools/ngspice/check.sh`. `smoke.sh` solves a circuit in the image, and the `image` job
  checks that the image and the CI runner produce identical raw bytes. On x86-64, glibc's `libm.so.6` chooses its
  math routines at run time by processor (with or without FMA), so two different x86-64 processors can still differ
  in the last digit even though all files are the same.
- **The three patches only avoid calculating the same formula again.** The convergence test no longer evaluates a
  behavioural source a second time at the same point, and equal parts of a formula are calculated once. Results must
  stay the same to the byte. CI's `solver-compare` job solves eleven circuits with the official and the patched
  program and compares exit code, messages and raw output. It leaves out what the official program does not repeat
  itself: the `Date:` line, the lines about time and memory, the progress value that ngspice prints after every
  0.25 s of processor time, and the imaginary part of the frequency in an AC plot, which ngspice never sets.
- **Very long formulas are the only known exception.** While it reads a sum of 80,000 terms, the patched program needs
  52 instead of 38 MiB (measured on arm64). On x86-64 with a stack of 8 MiB it solves sums of 87,319 to 104,782
  terms, which crash the official program.

To get the pinned solver locally (and check its digests against `tools/ngspice/digests.lock`):

```sh
docker build -f docker/Dockerfile --target solver -t trace-solver:local .
docker run --rm --network none --entrypoint sh trace-solver:local -c 'cat /opt/ngspice-licenses/digests.lock && sha256sum /opt/ngspice/bin/ngspice'
```

To run Trace's tests with it on Linux, install it as CI does. **`install-ci.sh` uses `sudo` and deletes an existing
`/opt/ngspice` and `/opt/ngspice-licenses`.**

```sh
docker run --rm --network none --entrypoint tar trace-solver:local -C / -cf - opt/ngspice opt/ngspice-licenses > ngspice.tar
sh tools/ngspice/install-ci.sh ngspice.tar
PATH="/opt/ngspice/bin:$PATH" uv run pytest
```

To change a patch, edit it in `tools/ngspice/patches/` and put its new SHA-256 into `source.lock`. It has to apply
without offset or fuzz. The build then stops and prints the new digests. An x86-64 digest comes from the `solver` job
in CI, an arm64 digest from a local build. Pin both under `installed`; `official` must not change. Then compare the two
programs:

```sh
docker build -f docker/Dockerfile --target solver-official -t trace-solver:official .
uv run python tools/ngspice/compare.py --require-different --left docker:trace-solver:local --right docker:trace-solver:official
```

## A finished run is not a good run

- **ngspice can fail and exit with 0.** It printed `Error: 1.05e+255, 3.9e+109 out of range for *`, went on, and
  wrote a complete plot. The backend refuses such a run because of that line. Never loosen the filter because "the
  run finished".
- **A finite expression can still overflow.** ngspice differentiates every behavioural source and evaluates the
  derivative too. The quotient rule multiplies before it divides by the squared denominator. If an expression
  cannot overflow, look at its derivative.
- **`Timestep too small` names a place, not a cause.** In one case the named node belonged to a coil, and the
  cause was a guard elsewhere that never acted. Adding it had changed the order of the equations. ngspice 47 then
  had to find a current of about 80 µA as the difference of two numbers of about ten million amperes with `trap`, or
  59 million with `gear`. The smallest step between such numbers is larger than the tolerance.
- **No line you emit is neutral.** Test every change with shuffled elements, with `trap` and `gear`, at the
  default and at a tight `reltol`, on both architectures.

## Equal digests, different circuits

- **`content_sha256` compares runs of one commit only.** It covers a digest of every Python file in the package
  and of the solver. To compare two commits, compare the ordered results without `elapsed_s` and without
  provenance.
- **A part's digest covers its data, not the code that writes its lines.** Three reviewed changes altered the
  decks of all 53 packaged cases of the controller example, and no part digest moved. After such a change the worst
  case that a study found before may no longer be the worst. Search again; a replay is not enough. Then solve all
  packaged cases and every coupling that uses the part, on the same revision.
- **Do not edit a limitation text of a released part version.** The text is part of the digest, so saved designs
  would no longer find their part. Put later advice into `limitation_correction` and a proven fault into
  `known_fault`.
- **Do not compare samples of two builds by index.** Their time axes part after 7 to 9 points. Compare measured
  values.

## Tests that cannot fail

- **`pytest.approx(x, rel=…)` also allows 1e-12.** For farads and picoseconds that is everything. Four tests could
  never fail and nine were weaker than written. One of them hid a real fault: 239 fF instead of 442 fF. Give
  `abs=0`.
- **A bench can pass with a dead circuit.** 23 of 27 cases with a controller passed although its enable pin
  never rose. 19 of 63 other cases passed with every net at 0 V, and 33 of 48 if their event never came. Spoil the
  recorded samples of every new bench that way and see which check notices.
- **CI runs only a token sample of the random campaigns.** A wrong verdict turned up about once in 10,000 cases,
  or once in 1,500 closed ones. After a change, raise the number of cases yourself:

  | You changed | Variable | CI uses | We used |
  |---|---|---:|---:|
  | The closed loop of firmware and circuit | `TRACE_COUPLING_CASES` | 24 | 1,000 |
  | Its verdicts on checks | `TRACE_VERDICT_CASES` | 4 | 100 |
  | A step-down converter | `TRACE_CONVERTER_CAMPAIGN` | 0 | 4 |
  | A multiplexer | `TRACE_MUX_CAMPAIGN` | 1 | 20 |

- **A test that judges results must not depend on a time limit.** GitHub's machines differ by a factor of about
  2.4. In one run four tests stopped at the 20 s limit although nothing was wrong. The limits protect the
  server. If a solve needs more than a quarter of its limit on a fast desktop, let the test pass
  `ngspice.MAX_TIMEOUT_SECONDS`, as `tests/garage_example_cases.py` does. The price: CI no longer notices when a bench
  gets too slow for the product.
- **Split the suite by file, never by test.** `pytest-xdist` spreads the cases of one module over its workers, and
  each one repeats the module's fixture. One of them solves 72 circuits.

## Shortcuts that let a wrong pass through

The closed loop looks as if it does too much. Each of these simplifications was tried or proposed. A random campaign
or a constructed case broke all but the last. [The guide](../docs/firmware-coupling.md) describes the rules in force.

| Shortcut | What happened |
|---|---|
| Do not judge a loop again if its events lie within a tenth of the tolerance of a judged one | It passed a circuit that a valid chip breaks. Only an identical history may be reused |
| Use the requested step ratio for the error estimate | The sample budget had cut 4 to 3. A deadline missed by 8 ns counted as met |
| Ignore the sign when errors are added up | Two outputs that overlap by 0.15 µs passed |
| Judge the margins of the nominal loop only | A wrong pass in the random campaign |
| Settle all unknown periods of one pad together | Another one |
| Give an input between its two thresholds one level at the start | One wrong pass in 10,884 cases |
| Leave inputs out of a tolerance study because each is small alone | 22 inputs, each worth 0 to 3 mV, together moved a 3.3 V supply from 3.02 to 2.94 V |
| Answer a repeat or the final fresh solve from a cache | Nothing broke, but these runs are the evidence that the result repeats |

## Runs with and without an allowance

`service.run` has two paths. Without an allowance, the limits of released evidence hold: 20 s, 16 MiB, 100,000 samples,
5,000,000 steps. Gates, studies, qualification and closed loops use this path and no other. With an allowance, as the
Lab uses it, the run ends when it is done or by the exception `Ended`. Both give the same report to the byte, and
`tests/test_sim_allowance.py` holds that for each analysis. After a change to either path, compare the benches of
all examples, on 47 and with the published image's solver (`/opt/ngspice`).

- **ngspice exits with 0 after a failed write.** A full disk or a closed pipe looks like a good run with fewer
  samples. Into a pipe it appends its row count behind the last row, and only that proves the end.
- **It writes and prints nothing before `record_from_s`.** With an allowance the solver therefore records from zero, and
  `backends/pipe.py` drops the first rows. The rows that stay are the same bytes. The text of the start has to be read
  as ngspice reads it, which is not always `float(text)`.
- **Binary numbers have one digit more than the text plot.** `recording.as_text` rounds them, or the digest changes.
- **The imaginary part of an AC frequency is never set on Linux.** Two runs differ there. Never hash raw AC bytes.
- **A stopped process stays for ever if nobody ends it.** End the process group before you collect its leader; after
  that its number may belong to somebody else.
- **A container outlives the process that started it.** Killing the client of Docker only ends its input. So the first
  process of the container of a private model is a shell that ends the solver when the input ends
  (`backends/isolated.py`). It has no limit of the processor time, because nobody could raise it during the run.
- **`python -m` loads from the current folder first.** Another checkout there would judge the run. Start modules of
  this package with `own_code.module_command`.
- **A solver that a signal ended says nothing about the circuit.** It is `Broken`, never an `unavailable` report.
- **Checks go through the samples without lists of what they find.** A long run can have millions of crossings, and its
  memory is counted before the solver starts.
- **Limits of samples and steps are no part of the contract.** A design may declare a bench that only a run with an allowance can
  solve. `prepare` says so in `Case.excess`. A new caller that goes past `service.solve` has to look at it.
- **`MAX_SAMPLES` shapes the decks of closed loops.** Raising it changes released evidence.

## Working here

- **Every push starts the whole test suite,** even if only a comment changed: about 17 jobs and 12 to 15 minutes.
  A newer push does not stop the older run. Collect your commits.
- **Every merge to `development` publishes a release** once CI is green. If CI fails there, that merge has no
  release yet. A merge that only changes documentation is a release too.
