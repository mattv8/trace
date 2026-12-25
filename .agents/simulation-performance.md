# Simulation performance: hand-over

For the next agent who makes the simulations faster. It says where the time goes, what to do next, what was
tried in vain, and how to prove that nothing changed.

State: `ebce37c`, 25 December 2026. Times were measured on an M5 Max (18 cores, ngspice 47) unless a line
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
| 1 | [Overlap emulator runs again](#1-overlap-emulator-runs-again) | `oscillator` | up to about 1.8x at 4 slots, estimated | low |
| 2 | [Move Python work out of the threads](#2-move-python-work-out-of-the-threads) | `pump` | 1.3x to 2x at 4 to 8 slots, estimated | medium |
| 3 | [Keep the workers of a study](#3-keep-the-workers-of-a-study) | studies | 42 to 74 % less processor time on a small study, measured | medium |
| 4 | [Give large boards more cores](#4-give-large-boards-more-cores) | packaged board | 2 h to about 1 h at 16 slots, estimated | none, no code |
| 5 | [Cheaper formulas in the part models](#5-cheaper-formulas-in-the-part-models) | every garage run | 16 % once, measured; more is unknown | high |
| 6 | [Start the emulator after its boot](#6-start-the-emulator-after-its-boot) | `oscillator` | large, unknown | high |

### 1. Overlap emulator runs again

*Being fixed on the branch `fix/overlap-emulator-runs`. Look for its pull request first.*

Up to `6a88231` a sibling loop ran whole in a worker thread, emulator included, so `--solvers 4` overlapped four
emulator runs. `f01266b` moved the emulator to the coordinating thread, because the plan was written for an older
state in which `CountedGuest` could not be shared. It can: it locks per history, and every run of
`Esp32Firmware` has its own ID and folder.

With a stand-in that takes 0.5 s per emulator run, the oscillator got faster (263 to 223 s at 4 slots). A real run
takes about 4 s, and 271 of them now follow each other. Run whole sibling loops in the workers again, keep the
margin pipeline of `f01266b`, and keep the counts of an aborted batch as a serial run would leave them.

### 2. Move Python work out of the threads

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

### 3. Keep the workers of a study

`run_matrix` ends its workers after every batch, and an adaptive study has 19 to 177 batches. In the
`input-filter` example 162 batches hold a single case: 0.18 s to start an interpreter for 0.1 s of work.

- **Measured in a prototype:** 233 worker starts became 3 for the three examples, and their scheduling fell from
  55.4 to 5.0 s of processor time. The `divider` test study needed 42 % less processor time on macOS and 74 % less
  in a Linux container. Reports were identical at 1, 4 and 18 workers.
- **Why it is not in the code:** it was bundled with one queue for all solvers of a host. That bundle failed five
  reviews, never because of the reuse. Each time the shared counting of processes, file handles and memory broke
  something: idle workers of one pool starved the next, in the same process or in another one, until its queue
  timed out.
- **Do the reuse alone.** One pool belongs to one `run_study` call and ends in its `finally`. No queue, no
  registry, no watcher thread, no reuse between studies.
- **Fix this on the way:** `supervise()` assigns an item before it registers the worker in `busy`. If the item
  cannot be pickled, the process and its folder live on until the exception is released.
- **Limit:** the barriers between batches stay. At 18 workers they allow 2.6x for `input-filter` and 11x for
  `hold-up`.

### 4. Give large boards more cores

The packaged board took 1 h 57 min for 2,497 solves at 4 slots. Nothing in the code stops 16. Count physical
cores: 108 garage cases took 69.3 s with one worker, 8.3 s with 16 and with 24, and 9.1 s with 64 on the 7950X.

Its declared step pair, 100 and 53.3 µs, meets another limit first. The text output would be about 19.5 MiB, and
the limit is 16 MiB. Somebody has to decide: a higher limit, or binary output with new digits. Time is no longer
the obstacle.

### 5. Cheaper formulas in the part models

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

### 6. Start the emulator after its boot

Of about 3.7 s of processor time per run, the guest's own boot takes nearly all: 350 ms of virtual time, the same
in every run up to the first input. Starting the process takes 0.13 s, so a warm container gains nothing.

A snapshot after the boot would help most. Nobody has shown that it can hold the whole state: virtual timers,
the instruction counter, the patched peripherals, the position in the script, and the record streams. Compare
complete records byte by byte with full runs, including faults, resets and simultaneous events. Never copy a
running QEMU with `fork`; it has several threads.

### Smaller things

- `matrix_identity` reads and hashes the whole package for every batch, 15 ms each. That was three quarters of the
  coordinating process's own time in a study. One hash per study is enough if a changed file is still noticed at
  its end.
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
| One queue for all solvers of a host | Failed five reviews, see [idea 3](#3-keep-the-workers-of-a-study). macOS and the Linux VM of Docker Desktop do not see each other's file locks, so it could not cover both |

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
   corner. For idea 1 use `oscillator.json`; `pump` hides what happens to the emulator.
3. All 108 transfer cases, with one worker and with many: `python -m tracecad.garage_transfer --workers N`.
4. Kill the coordinator of a study or gate with `SIGKILL`. After five seconds no worker, solver or scratch folder
   is left. Coupled runs have no such guard today: a killed one can leave a solver until its CPU limit, and an
   emulator container for up to 130 s.
5. Run the tests with [CI's solver build](simulation.md#four-solver-builds-and-none-stands-for-the-others).
