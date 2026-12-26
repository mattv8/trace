# Simulation performance: hand-over

For the next agent who makes the simulations faster. It says where the time goes, what to do next, what was
tried in vain, and how to prove that nothing changed.

State: `6a7bdd6` (v0.40.0), 25 December 2026. Times were measured on an M5 Max (18 cores, ngspice 47) unless a line
names the Ryzen 9 7950X (16 cores, ngspice 45.2). Read [what the code does not show](simulation.md) first.

**One rule shaped everything here:** no deck, sample, check, verdict or report changes by a single bit, for
any number of workers. Only measured times may differ. The stored evidence depends on it. An idea that changes
digits is a new model version with new evidence, not a speedup.

## Three kinds of runs wait for three different things

Find out which kind you have before you change anything.

| Run | Waits for | Measured |
|---|---|---|
| Large circuit: garage cases, studies, the packaged board with firmware | the solver | One `slow-decay` solve: 5.6 s solver, 0.13 s Python. The packaged board kept 3.7 of 4 slots busy |
| Small circuit with firmware: `pump` | Python's interpreter lock | Corner `unplugged` with one slot: solver 327 s, Python 150 s, emulator 82 s (profile of `d625337` without the hashes that `345de54` removed). Corner `weak` kept 2.0 of 8 slots busy |
| Firmware that answers every edge: `oscillator` | the emulator | 259 to 423 emulator runs per corner, about 4 s each. With two slots, solver and Python together used 0.5 to 0.9 processors |

A rough model for a coupled run, good enough to rank ideas:

```text
wall time = emulator runs that follow each other + max(Python, (solver + Python) / slots)
```

One `pump` solve takes 0.80 s in the solver and 0.37 s in Python. So slots beyond the third gain almost nothing
until Python leaves the lock. A solve of the packaged board takes about ten seconds in the solver, and the same
limit is far away.

## What to do next

Gains marked *estimated* follow from the measurements above and were not tried.

| # | Idea | Helps | Gain | Risk |
|---|---|---|---|---|
| 1 | [Move Python work out of the threads](#1-move-python-work-out-of-the-threads) | `pump` | 1.3x to 2x at 4 to 8 slots, estimated | medium |
| 2 | [Shorten the waits between batches](#2-shorten-the-waits-between-batches) | studies with many workers | unknown | high |
| 3 | [Give large boards more cores](#3-give-large-boards-more-cores) | packaged board | 2 h to about 1 h at 16 slots, estimated | none, no code |
| 4 | [Cheaper formulas in the part models](#4-cheaper-formulas-in-the-part-models) | every garage run | 16 % once, measured; more is unknown | high |
| 5 | [Start the emulator after its boot](#5-start-the-emulator-after-its-boot) | `oscillator` | large, unknown | high |

### 1. Move Python work out of the threads

The solves of a corner run in threads. The solver is a process of its own, but reading its output, looking for
threshold crossings and checking the samples hold the interpreter lock.

| Per `pump` solve, 5 MiB of text | Seconds |
|---|---:|
| `ChipBoundary.observe`, crossings of supply and pins | 0.18 |
| `_parse_raw` | 0.08 |
| Building and checking the deck | 0.03 |
| Everything else | 0.07 |

- **The opening:** 87 % of all solves in `pump`, corner `weak`, and 97 % in the packaged board are margin moves,
  `Loops.solve_moved`. They return a closure without samples. A worker process would send back kilobytes instead
  of megabytes. Loops from which others start need their samples and can stay in threads.
- **Traps:** a worker must die with its parent, so build on `sim/supervision.py`. Threads and `fork` do not mix on
  macOS. The cached solver version belongs to one process ID. Budget 120 to 200 MB per worker: as Python numbers,
  4 MiB of text take many times that.
- **Expected:** `nominal` 10 to 12 instead of 15.7 minutes at 4 slots, `weak` about 1 h instead of 2 h 5 min at 8.

### 2. Shorten the waits between batches

A study asks for its cases in batches and waits for the end of each. Of the 252 batches of `input-filter`, 235 hold a
single case. If all cases took the same time, 18 workers could save no more than a factor of 2.4 there, 10 for
`undervoltage-cutoff` and 11 for `hold-up`. The search chooses its next cases from the results of the last ones, so
running some in advance must not change which cases the report holds. Nobody has tried it.

The workers stay from one batch to the next. One `Crew` (`sim/supervision.py`) belongs to one `run_study` call and ends
with it. Against new workers for each batch, on macOS, medians of three runs that alternated:

| Study | Workers | Worker starts | Processor time | Duration |
|---|---:|---:|---:|---:|
| `hold-up` | 1 | 23 → 1 | 24.0 → 20.9 s | 34.8 → 31.7 s |
| `hold-up` | 4 | 88 → 4 | 33.3 → 22.6 s | 12.4 → 9.0 s |
| `undervoltage-cutoff` | 4 | 141 → 4 | 31.6 → 15.9 s | 11.7 → 7.0 s |
| `input-filter` | 1 | 252 → 1 | 57.1 → 27.6 s | 71.2 → 43.2 s |

- **Keep it that small.** No queue, no registry, no watcher thread, no reuse between studies. With one shared count of
  processes, file handles and memory, idle workers of one pool starved the next, in the same process or in another
  one, until its queue timed out.
- **An idle worker keeps its memory,** about 100 MB after garage cases, until the study ends. Over 200 cases neither that
  nor its open files grew.
- **An evaluator must not keep state between batches.** What it leaves behind, such as a file or a child process, stays
  until the study ends.
- **A worker keeps the code that it imported at its start.** One that starts later, as a replacement or for a larger
  batch, takes what is on the disk then. Do not edit the code while a study runs: its report does not show it.
- **Compile both sides before you compare anything that starts Python often,** with `python -m compileall` for Trace and
  its packages. Without compiled files each worker start costs about 0.12 s more. The release image has none, and its
  user cannot write them.
- **A worker that is killed while it is idle is replaced.** If the next case is handed out within milliseconds of the
  kill, the worker can still look alive, and that case ends as an error.

### 3. Give large boards more cores

The packaged board took 1 h 57 min for 2,497 solves at 4 slots. Nothing in the code stops 16. Count physical
cores: 108 garage cases took 69.3 s with one worker, 8.3 s with 16 and with 24, and 9.1 s with 64 on the 7950X.

Its declared step pair, 100 and 53.3 µs, meets another limit first. The text output would be about 19.5 MiB, and
the limit is 16 MiB. Lab runs with an allowance read binary output without new digits (`backends/pipe.py`,
`evaluation.py`), so the size need not be the obstacle. Closed loops do not use that path, because their limits belong to
the evidence. Somebody has to decide. Time is no longer the obstacle.

### 4. Cheaper formulas in the part models

About 85 % of a garage solve evaluates behavioural sources: 61 % while loading the matrix, 23 % in convergence
tests. Factoring and solving the matrix takes 5 %. Of all visits to expression nodes, 77 % belong to derivatives.
By part: LMR36510A 56 %, TPS2116 23 %, every other part at most 4 %. On an earlier state the converter alone had
76 %, so measure again before you pick a target.

- **Rewriting that keeps every digit:** `0f8836b` saved 16 % by letting `?:` skip the branch that does not count.
  It kept the order in which each source first names its controlling voltages, and the sign of zero in the
  derivatives. Both decide the last digits.
- **Rewriting that does not:** a repeated subexpression as a node of its own. It took 8.4 to 7.0 s in one trial, but
  adds an equation, and with it other steps and digits.
- **Never tried: compiled models.** All solver builds in use can load OSDI libraries. A converter in
  Verilog-A could replace the interpreted expressions. It needs new part versions, new evidence and a compiler for
  every platform. Try the converter alone and compare time and results before you plan more.

### 5. Start the emulator after its boot

Of about 3.7 s of processor time per run, the guest's own boot takes nearly all: 350 ms of virtual time, the same
in every run up to the first input. Starting the process takes 0.13 s, so a warm container gains nothing.

A snapshot after the boot would help most. Nobody has shown that it can hold the whole state: virtual timers,
the instruction counter, the patched peripherals, the position in the script, and the record streams. Compare
complete records byte by byte with full runs, including faults, resets and simultaneous events. Never copy a
running QEMU with `fork`; it has several threads.

### Smaller things

- `matrix_identity` reads and hashes the whole package, 15 ms. A study does that once, only to refuse an evaluator that
  cannot be identified. Its report does not hold the digest, so nothing there names the code that ran.
- In the built-in Lab circuit, the `low` corner of the 500 mA sweep takes 2.75 times as long as any other of the
  81 solves. Its converter chatters at its lock-out between 4.2 and 4.8 V. Hysteresis would cure that, but it
  would also change saved results.
- CI: the longest part took 14 minutes. Do not put two pytest processes on one runner. Its four CPUs are two
  cores, and some tests start several solvers of their own.

## What was tried and lost

| Idea | Result |
|---|---|
| CUDA or Metal | The largest circuit has 528 unknowns. An RTX 4090 wins in double precision from 2,500 on. Many small circuits at once win from about 2,000 on; the project solves 6 to 108. A solver at no cost would save 4 to 11 %. Single precision fails: states sit at −100,000 V, where one step is 7.8 mV |
| `.options klu` | Two transients took 2 and 11 times as long. A garage run stopped at 26 ms. On 45.2 one exited with 0 after `out of range for ^` |
| Other compiler flags | `-O3 -march=native` with LTO saved 0.9 % and changed 5 of 5 waveforms. Profile-guided builds gained nothing on long runs |
| OpenMP | ngspice has no parallel loop in the code that these decks use |
| Binary output | 3,900 of 9,924 numbers differ, by up to 5e-15. It would save the parsing, 0.08 s of a `pump` solve, and take about 40 % of the space |
| Longer steps, fewer saved vectors | Steps change the results. Dropping vectors saved nothing measurable |
| A cache of waveforms | 14 of 985 decks repeat. Margin moves never do. The one small cache that pays is in `sim/firmware/garage.py` |
| Shifting known samples in time | Not exact: steps, stops and feedback depend on absolute time |
| One queue for all solvers of a host | Failed five reviews, see [idea 2](#2-shorten-the-waits-between-batches). macOS and the Linux VM of Docker Desktop do not see each other's file locks, so it could not cover both |

Two caches are forbidden, however well they would work. The repeats of a loop and the fresh solve at the end of a
verification must run again. They are the evidence that the result repeats.

## How to measure

- Start old and new at the same moment on the same machine, with equal slots. A single time from a busy machine is
  worth nothing.
- `getrusage`, `time` and a control group around your command miss the emulator. Its containers belong to the
  Docker daemon.
- `solver_runs` in a report counts rounds. One round can start up to ten ngspice processes to find an edge. On an
  earlier state 430 rounds of the oscillator were 985 processes.
- `.option acct` prints elapsed time, not processor time.
- An ngspice that you build yourself does not find the distribution's `spinit`; copy that file before you compare.
  A build without a display then still starts 8 ms faster. That makes an operating point 20 % faster and a long
  run not at all, so never judge a build by small circuits.
- On macOS `sample <pid> 3 1` shows the hot functions of a running solver. `PTeval` is the evaluation of an
  expression.

## How to prove it

1. Reports at 1, 2, 4 and 8 slots are equal: `cmp` for coupled runs. Study and matrix reports also hold
   `elapsed_s`; remove it first.
2. One real pair, old against new, takes about five minutes:

   ```sh
   uv run python -m tracecad.sim.firmware.couple examples/coupling/pump.json --corner unplugged --solvers 4 \
     --build firmware/esp32_guest/lab_oscillator/.pio/build/lab-pump --image trace-emulator:local --report pump.json
   ```

   It covers 376 solver rounds and 19 emulator runs. It exits with 1, because `unbroken` fails on purpose in this
   corner. If every run ends with `QEMU exited unsuccessfully` at 0 s, the image is older than your code: build it
   again with `docker build -f docker/Dockerfile --target emulator -t trace-emulator:local .`
3. If you touch who runs the emulator, measure `oscillator.json`, corner `nominal`, too. #49 moved the emulator to
   the coordinating thread and measured only `pump`. Nobody noticed that the oscillator now took 1,049 instead of
   813 s at 4 slots. #52 runs whole sibling loops in the workers again: 700 s, same report. `pump`, corner
   `unplugged`, took 181 s before #52 and 167 s after it.
4. All 108 transfer cases, with one worker and with many: `python -m tracecad.garage_transfer --workers N`.
5. Kill the coordinator of a study or gate with `SIGKILL`. After five seconds no worker, solver or scratch folder
   is left. Coupled runs have no such guard today: a killed one can leave a solver until its CPU limit, and an
   emulator container for up to 130 s.
6. Run the tests with [CI's solver build](simulation.md#four-solver-builds-and-none-stands-for-the-others).
