# Simulate a new circuit

## Companion diagnostic suites

The `diagnostic_suite_read`, `diagnostic_suite_apply`, `diagnostic_suite_copy`,
`diagnostic_suite_history` and `diagnostic_suite_restore` tools and corresponding HTTP endpoints manage companion
diagnostic benches in immutable, revision-keyed snapshots. Editing a suite does not
change the design revision or release coverage. Diagnostic runs are separate from
the strictly release-only qualification gate; they cannot satisfy or block it.

Packaged device results include bounded `device_provenance`. The
`tlv803ea29dckr` behavioral model is unverified and is not qualification eligible.
Read model limitations before interpreting a result.

Use `simulation_spec` to describe electrical behavior separately from board
placement. It takes precedence over legacy `simulation` targets, the built-in
circuit models and the passive R/C profile. A built-in circuit model is written
for one example board; the models live in `tracecad/circuits/`. A run with
`simulation_spec` does not use a built-in model. Without it, Lab chooses a
built-in circuit model if one matches. Otherwise it uses the passive profile if
the circuit is eligible, or reports the circuit as unsupported.
`lab_inspect` names the circuit in `label` and lists the settings it accepts in
`fields`. An incomplete specification is useful while building a design: Trace
reports missing bindings rather than guessing models or falling back to a
different circuit.

## Try the amplifier

With `uv` and `ngspice` on PATH, use a store without an existing `amplifier`:

```sh
uv run tracecad import examples/amplifier/design.json
uv run tracecad lab amplifier
uv run tracecad lab amplifier --settings '{"bench":"operating-point","corner":"nominal"}'
uv run tracecad lab amplifier --settings '{"bench":"operating-point","corner":"saturation"}'
```

The [design](../examples/amplifier/design.json) connects a 2 kΩ feedback
resistor and 1 kΩ resistor to a non-inverting amplifier. The ideal gain is
1 + 2/1 = 3. With 1 V in, expect about 3 V out. The second run intentionally
asks for 6 V from a 5 V supply. The output clips at 5 V and the 2.95–3.05 V
check fails. Both runs complete. Neither verifies an actual op-amp.

On the **Lab** tab's **Circuit** part, choose a testbench and corner. Inspect the model list and
diagnostics first. `resolved` counts bound parts, not verified parts.
`unlocked` means the design does not pin the model digest. Requirement
coverage counts requirements with assertions, including failing assertions.
`KNOWN_FAULT` names a part whose pinned model version can show a wrong state
without any other message, and the version that cures it. Remove the binding's
`digest` to use the current version, and check your results again.
An unavailable run has no usable measurements. `CONVERGENCE: Timestep too
small` means ngspice stopped before it could solve the transient. The
diagnostic can include `time_s` and, for a solver node that maps to a public
circuit net, `net`. Inspect transitions around that time; the cause can be
elsewhere. Even if ngspice wrote samples, Lab returns no waveform or checks
for that run. For a completed
run, checks use the full solver waveform; the chart may show fewer points.
A long record keeps 2,000 samples evenly spaced by row number, and when the report
size allows it, the lowest and highest sample of each trace in up to 1,500 stretches.
Very dense signals can still be simplified. Stored results keep the samples
they have.

## Stored results

Each Lab run is stored with its report. The run may come from the **Circuit**
part of the page, from the agent tools `lab_run`, `simulation_submit` and
`simulation_run`, or from `tracecad lab` with `--settings`. Ordinary reports
have a per-project budget of 128 reports and 256 MiB compressed. Bulk campaign
reports have a separate budget of 512 reports and 512 MiB compressed; they
cannot evict ordinary reports. Each report is limited to 8 MiB before compression. A report over
that limit is not stored. An identical report for
the same revision renews the stored time instead of adding a row. If storage
fails, the simulation still returns its result. Designs with private model
bindings are not stored. Anyone who can read the project can open its stored
results. Each result records its revision, so the page marks results from an
older revision. The legacy resistor-capacitor analysis that `simulation_run`
uses for a design without `simulation_spec` is not stored.

Field data has separate budgets from these reports; see
[field storage](hosting.md#field-calculations). Bulk campaign progress and
compact checks can outlive an evicted waveform; see
[bulk campaign batches](case-matrices.md#bulk-campaign-batches).

The Lab shows the original diagnostics and adds any `KNOWN_FAULT` notices
for the models that ran. The notices don't change the saved report or its ID.
New general simulations record each part's model digest, because even the
same revision can use a different default model later. A new run can also give
a different waveform after an update of Trace or of the solver.

For an older result the Lab reads the bindings of the saved revision. For
unlocked parts it tries up to three compilations (no solver run) and requires
an exact match to the saved compilation digest. If it can't recover the
versions, for example because the old revision is missing or unreadable,
the report still opens. `UNKNOWN_MODEL_VERSION` means later notices may be
missing. Selecting a result again checks for new notices. If that check
fails, the Lab identifies the cached report, shows only its original notes
and offers **Retry**.

## Campaign case results

A campaign case stores a bounded summary of its run, at most 128 KiB, so the
result stays readable after its full waveforms age out. The case's
`result_id` is the stored Lab result's ID when one exists. Otherwise it is the
SHA-256 of the summary. Read it with `simulation_result`, giving the campaign
name and the case ID. The lookup checks the revision's stored results, then the
campaign's summaries. Invalid IDs, revision mismatches, evicted results, live
Lab IDs and summaries that cannot be retrieved each return their own error.

Each summary's `probe_summaries` lists every probe with `min`, `max`,
`peak_abs`, `peak_to_peak` and `last`. A probe over a window also reports where
its extremes occur and the window itself. Analog transients add `mean` and
`rms`. A probe recorded from a later time includes `recorded_from_s`. Baselines
for a campaign record compare against the campaign's `extra_benches` as well as
the testbenches in the spec.

## Long simulations

A simulation goes on until it is done, reaches its time limit, or is stopped by
somebody. It also ends when its samples fill the memory, when the disk is nearly full,
after an error, or when the program that runs it ends. The list of runs says which one
it was.

**The time limit** is one number per project, 10 minutes by default. It holds for
every single simulation, for every [field calculation](fields.md) after it and for
every [firmware run](firmware-lab.md#time-limit-progress-and-stop) except qualification runs. Any
number from 10 seconds up is allowed (on the page, from 0.2 minutes). If you raise it, open simulations,
calculations and firmware runs get more time at once. Lowering it shortens none of them. A
simulation can also start with a limit of its own; then the project's does not
apply to it. The built-in circuits keep their own short limits.

**Waiting:** as many simulations run side by side as the machine has processors and
memory for. The others wait for their turn, and their time limit does not count
meanwhile. After a minute of work a long simulation is paused when somebody else needs
its place, and goes on later from where it was. So a short one rarely waits for long.
It can take a few minutes if several members have long ones at the same time, or if the
long ones cannot be paused: built-in circuits, imported private models, and any
simulation whose samples are being evaluated. At most 20 simulations of a project can
wait for their first place.

**Without a result:** a simulation that was stopped or reached its limit leaves
nothing in the list of results. For 24 hours, the list of runs says why it ended, for at
most 20 of them. If the reason was the time limit, it also says how long the whole run
would take, once enough of it is done to estimate that.

| | Page | Agent | Command line |
|---|---|---|---|
| Set the limit | **Change** below the Run button | `lab_limit` | `tracecad lab NAME --limit 1800` |
| One run with its own limit | | `max_seconds` of `lab_run`, `simulation_run` and `simulation_submit` | `--settings … --max-seconds 1800` |
| Follow it | Below the Run button, also after a reload | `lab_run_status` | Progress in the terminal |
| List runs | Below the Run button | `lab_run_status` without `run_id` | `--runs` |
| Stop it | **Stop** | `lab_run_stop` | Ctrl+C, or `--stop RUN` for any run |
| Stop the fields | **Stop** in the line about the fields | `lab_fields_run` with `stop=true` | `tracecad fields NAME --stop` |

Agents: `lab_run`, `simulation_run` and `simulation_submit` answer as usual if the run
is done within 25 seconds. If it ended without a result, they answer with its state as
`status`, such as `limit`, and a `run` that says why. If it goes on, `status` is `running`. Ask
`lab_run_status` with its `id` until `state` is no longer `waiting` or `running`. Its
`answer` is then what the tool would have returned, for `lab_run` a summary or, with
`report=true`, the full report. If the result has left the retained results by
then, `answer` says so. A run goes on when your login expires; only your next
question needs a valid one.

You can close the page while a hosted run continues. In the current Compose stack,
restarting web does not end a simulation; restarting the simulation worker interrupts
active runs, which do not start again by themselves. Accepted runs waiting for their first
turn survive the restart, but abandoned queued work expires after 24 hours.
Submissions fail temporarily while the worker is unavailable. Local agent
(`tracecad mcp`) and command-line runs still end with the program that started them.

For a hosted [bulk campaign batch](case-matrices.md#bulk-campaign-batches),
restarting web ends its coordinator: no new cases start until explicit resume.
Cases already accepted by the simulation worker can survive the web restart.
A worker restart interrupts active simulations; accepted cases waiting for their
first turn can survive it, subject to the queue expiry above.
Older combined server commands keep their original behavior.

Firmware runs are listed in the **Firmware** part. `lab_run_status` and `--runs` list both
kinds, and an ID that begins with `fw-` is a firmware run. A stopped one keeps what it
recorded; see [Firmware Lab](firmware-lab.md#time-limit-progress-and-stop).

Members of a project see each other's runs; owners and editors may stop them. Runs with
imported private models appear neither on the page nor to hosted agents, and their results are not stored.

## Agent workflow

1. Call `design_schema`, `simulation_capabilities` and `project_inspect`.
   Use `simulation_inspect` for binding diagnostics. MCP clients may prefix
   these names with `trace_`.
2. Search `model_search` and read `model_inspect`. Verify the exact device,
   package, datasheet pin functions and **terminal order**. `model_bind`
   takes a component `ref`, a `binding` and the current `expected` revision.
   `testbench_apply` replaces the entire `simulation_spec` and locks the
   supplied models. Preserve unrelated benches and requirements.
3. Call `simulation_compile` with `name`, `revision` and `settings`, e.g.
   `{"bench":"operating-point","corner":"nominal"}`. Check resolved values,
   roles, unsupported behavior and source/load assumptions. A compile digest
   identifies an input, not a successful execution.
4. `simulation_submit` runs the selected case. Read the summary
   with `simulation_result` using its `id` and revision. `lab_run` returns
   display traces. A run that takes longer than 25 seconds goes on by itself:
   see [long simulations](#long-simulations). Check every required corner, not
   just the default.
5. On failure, inspect the probe, limits, margin and nets. Apply a circuit
   change with `schematic_apply` against the current revision. Rebind if the
   package or device changed. Rerun and use `simulation_compare` with
   `before`, `after`, `before_revision` and `after_revision`. Stop on missing
   source evidence or repeated failures. Don't widen limits to pass.
6. `simulation_qualify` queues the manufacturing worker. Inspect
   `job_status.gate` for that revision. This does not place an order.

## Input reference

`simulation_spec.version` is `1`. Use the schema returned by
`simulation_capabilities` for the complete JSON contract. Quantities are SI
unless named otherwise. `ground` selects one actual reference net. Separate
returns remain separate. `components[].pins` maps physical pads to nets;
an empty net means intentional no-connect. Each binding's `pin_map` maps
model terminal names to pad strings and covers connected pads exactly once.
Component reference prefixes do not select models.

For separate copper lands of the same numbered terminal, list the number
once in `pin_map`. A `driver_group` in sourced pin roles groups distinct
output pins for [contention checks](content/checks.md). Keep both pins in the model. BQ24074 OUT pins
10 and 11, for instance, still map to `out` and `out2`.

`optional_open` in `model_inspect` lists terminals that may have an empty
net. For BQ24074 v2, retain `"iterm": "15"` and explicitly set pin 15 to
`""` for [TI's internal default](https://www.ti.com/lit/ds/symlink/bq24074.pdf)
(SLUS810N §9.3.5.2). The solver gives the terminal a private node and a
1 GΩ numerical bleed. There is no new PCB connection or recorded pad current.
Trace refuses `operating_limits` naming an open terminal. Termination
behavior remains outside the model.
Pinned v1 bindings still require a connected ITERM. To change versions,
inspect the current mapping and reapply the binding without the old digest.

| Model ID | Terminals | Behavior |
|---|---|---|
| `resistor`, `capacitor`, `inductor` | `p,n` | Ideal; value from component or explicit SI parameter |
| `diode`, `led` | `a,k` | Exponential junction (`is`, `n`) |
| `npn`, `pnp` | `c,b,e` | Generic BJT (`is`, `bf`) |
| `nmos`, `pmos` | `d,g,s` | Bulk tied to source (`vto`, `kp`) |
| `opamp`, `comparator` | `plus,minus,vp,vn,out` | Finite gain clipped to rails, no dynamics |
| `regulator` | `in,gnd,out` | Output set point and dropout, no current or thermal limit |
| `switch` | `p,n,cp,cn` | Voltage-controlled resistance |
| `port` | Named boundary pins | No internal device; declare external behavior in the bench |
| `digital` | Gate roles | Timed logic or continuous bridge as described below |

### Port coverage and bench elements

Port fidelity is connectivity only: a pin map supplies no load current,
regulation, clamping or switching. `coverage["port_only"]` counts boundary and
unresolved ports and identifies those on probed rails. Declare boundary refs in
`SimulationSpec.boundary_refs`; connector refs matching
`^(?:J|CN|CON|X|TP)[0-9]+[A-Z]?$` are also boundaries. Inspection does not
read `TRACE_SIM_APPROVALS`. Bench source and load summaries reflect the selected
corner, but do not replace device behavior.

### Exploratory protected path

`protected_path` version `1` is an exploratory behavioral model, not a
qualified physical device. Its state codes are 0 Off, 1 Slewing, 2 On,
3 Limiting, 4 Reverse blocked, 5 Fault latched and 6 Retry wait. A latched
fault clears only when EN or UVLO drops below its reset threshold; `rearm_v`
does not clear it. Validate the model and its limits against the actual device.

### Exploratory single-FET eFuses

`efuse_qod` and `efuse_flt` model one FET with fixed terminals: `in`, `out`,
`en`, `dvdt`, `ilim`, `gnd`, and `qod` or `flt`. Like `protected_path`, they are
exploratory. The FET conducts in reverse through its body diode and has no
active reverse blocking. `qod_ohm` (default 250 Ω; 0 disables it) sets the
quick output discharge on `efuse_qod`. The `dvdt` and `ilim` pins each have a
1 GΩ bleed.

A `shared_pads` entry maps one fixed terminal to several package pads on the
same net, such as a multi-pin ground. `pin_map` still holds one pad per
terminal. Trace rejects a part when its MPN or `flt`/`qod` pin belongs to the
other variant, when an exposed ground pad is missing (a `1EP` footprint or a
`DSG` MPN), when a pad alias sits on a different net, when pads are duplicated
or missing, or when an interconnect splits pads that share a terminal.

`control_pins` in the device provenance lists each control pin with its pad,
net, the external parts that set it and a note. Each eFuse part in a run also gets an
`OMITTED_BEHAVIOR` diagnostic: external dvdt and ilim transfer laws, the
overvoltage clamp, thermal shutdown and active reverse blocking are not modeled.

### Transient stress advisories

Declare `stress_limits` in `simulation_spec`, keyed by reference, to compare a
capacitor or resistor with a cited limit. A capacitor limit sets at least one of
`max_peak_v`, `max_reverse_v` or `max_peak_to_peak_v`. A resistor limit gives
`resistance_ohm_range`, its waveform and pulse count, and optionally its power,
pulse voltage or pulse curves. Every limit names its `source`.

Trace computes each advisory from the nominal simulated waveform across the
part's two terminals, one per quantity and corner. Status is `exceeded`,
`within_limit` or `insufficient_data`. The output is calculated from simulated
waveforms. It is not a measurement, a safety rating or a reliability prediction,
and it does not change the compiled deck, the waveforms or their digest. A part
that has only a pin map is listed in `omitted_protection`, because its clamping
is not simulated. `stress_advisories` appears only when a limit is declared.

### Directional charge checks

Transient current checks support `net_charge`, `positive_charge`,
`reverse_charge`, `excess_charge` and `charge_above`, in coulombs (`C`).
`positive_direction` is `forward` by default or `reverse`. Trace integrates
piecewise-linear solver samples over the clipped window, not decimated display
samples. Threshold metrics use the declared threshold; reports and matrix
provenance record the charge direction and sign convention.

Each testbench has a unique `id`, an `analysis`, sources, loads, probes,
assertions and optional named `corners`. No explicit corners means one
`nominal` run. The saved specification is limited to 32 runs. For additional
cases, use a [hosted campaign](case-matrices.md#hosted-campaigns). Corner `sources`
override source values, `parameters` override model parameters by ref,
`temperature_c` sets solver temperature and `faults` opens or shorts
two-terminal parts. A short uses 1 µΩ. A temperature setting is not evidence
that a model predicts physical temperature behavior.

- `op` solves one DC operating point. `dc` sweeps a named source.
  `ac` sweeps positive frequencies linearly using at least three points;
  set a source's `ac` amplitude. `tran` requires `duration_s` and `step_s`.
- A bench's `solver` changes the numerical settings. `reltol` (default 1e-3),
  `abstol_a` and `vntol_v` apply to every analogue bench. They decide when the
  solver stops iterating and are no bound for the error: with nonlinear parts,
  the operating point, and with it a `dc` or `ac` result, can be further off.
  Tighten them and compare. `method`, `max_step_s` and `record_from_s` need a
  transient. A current through a very small resistance inherits the error of the
  voltages: 0.1 % of 3.3 V across 40 mΩ are 80 mA. After a fast change it can even
  have the wrong direction. A plain 41 mΩ and 1 µF behind a source that rises from
  3.0 to 3.3 V in 40 ns show about 0.3 A flowing back with `gear`. With `trap` such
  an error can alternate from step to step until the end. First ask whether the
  circuit can drive a current that way at all. Here nothing lifts the capacitor
  above the source, so the current is false. Then refine `reltol` and `max_step_s`
  together until the peak and a late value stay the same. Before that a real
  current changes too.
  If a run beside large capacitors fails or exceeds its limits, the solver may ask
  for more than the voltages resolve. By default it wants currents to within 1 pA,
  but the last digit of 3.3 V across 100 µF is 90 pA in a step of 1 ns. Set
  `abstol_a` to 1e-9 for 100 µF, or to 1e-6 for 1 F, if no current that matters is
  that small. An ideal source on a net with a large capacitor and no current of
  its own can stop a run for the same reason. Give the net a load, or the source
  1 mΩ. Whether that happens can depend on the processor.
  With an inductive lead, a fast rise in a load's demand for current can
  stop the solver near `knee_v`, especially without a local capacitor.
  Neither a shorter `max_step_s` nor `gear` reliably cures that failure.
  Check the actual lead resistance, damping and local capacitance. Adding
  a capacitor or damping changes the circuit. A stopped run gives no verdict.
  In a check of 169 leads at default tolerances, 54 had no local capacitor.
  Of those 54, the solver stopped on 12 with ngspice 45.2 and 10 with 47,
  up from nine on each before the reset timing correction. Two other runs
  on each solver were `UNDECIDED` because the voltage crossed the threshold
  too often.
- Version 2 of the TLV803EA29 and TPS3808G01 takes extra steps to count a
  dip and follow recovery. Even with a local capacitor, a ringing supply
  can take more than 100,000 samples. Qualification, gates and studies enforce
  that sample limit. Studies, gates and closed loops also cap text solver output at
  16 MiB. Manufacturing qualification streams binary output with per-case limits
  of 100,000 samples, 16 MiB of declared waveform data, 64 MiB of total binary
  plot data, 256 MiB of evaluation memory and 120 seconds per run, within a
  five-minute package simulation budget. The Lab has no such fixed limits. One of
  the 115 leads with a capacitor exceeded the sample limit on both solvers:
  a TLV803EA29 with 100 nF across its supply, a 28.44 µH lead and a pulsed
  130 mA load. On ngspice 45.2 the count rose from 99,823 to 135,378;
  on 47 it rose from 99,557 to 135,328. With those limits both runs are refused,
  with no waveform or verdict.
  In a separate stress check, all 14 runs on each solver returned results:
  six long pulses and eight sine trains of 100, 200, 300 or 500 cycles.
  Shorten a run only if it still covers the event and the history that
  determines RESET.
- Sources support `dc`, `current`, `pulse`, `sine` and `pwl`. Connect
  `net` to `return_net` (defaults to the explicit ground). PWL points
  are increasing `[seconds, volts]` pairs. A PWL corner value changes
  the DC bias, not the table. A voltage source can have a lead impedance
  and a scheduled contact. Loads are parallel resistance, capacitance or a
  current demand. See [power transients](power-transients.md) for insertion,
  hold-up and fuses.
- `initial_v` gives nets a voltage at time zero. These voltages are then the only
  past of the run. In every section of the circuit with a declared net, coils and
  source leads start without current, heat starts at ambient, fuses are intact,
  and fault timers and latches have not tripped. A soft start begins where the
  output stands. The delays of relays and supervisors start as if the voltages at
  time zero had stood for long. Any other net starts where the declared nets and
  the sources leave it, and the report names those that store charge. What cannot
  start like this is refused by name. Ground and nets at an ideal source separate
  the sections. A section without a declared net starts settled, as every run does
  without `initial_v`. See
  [start from declared voltages](power-transients.md#start-from-declared-voltages).
- A run without `initial_v` starts from a settled state. If the solver finds none,
  or finds one only after other attempts failed, the run is refused with
  `OPERATING_POINT`. Mostly a supply cannot carry its load at the voltage at which
  it starts. In a transient, declare that supply's output at 0 V to see what happens.
- Voltage and phase probes name nets; current and power probes name voltage
  sources. A voltage is measured against ground, or against the probe's
  `return_net` if it names one. `at` moves only the positive side to a pad of an
  [extracted net](parasitics.md). Positive current flows into the positive
  source terminal.
  Power is signed absorbed power. Check the sign before integrating energy.
  A `device_state` probe reads what happens inside a part, for example how
  close a fuse is to melting. `model_inspect` lists the states.
- `interconnect` replaces an ideal net by the resistance, inductance and
  capacitance of its routed copper. See
  [Simulate the copper of a routed net](parasitics.md).
- `requirements` maps IDs to source descriptions. Each assertion identifies
  a requirement, probe, metric and acceptance bounds. Time windows use
  seconds, AC positions use Hz. Timing metrics use interpolated crossings;
  rise/fall times use 10–90% of the observed span. AC gain uses the magnitude
  ratio at `at`; a missing frequency or zero reference is unknown. A missing
  bound, unavailable effect or invalid measurement cannot pass. Explicit
  `effect` names the applicable analysis, not unmodeled physics such as EMI.
- `assumed_requirements` optionally lists requirement IDs whose limits are
  assumptions. Lab checks show the requirement text and mark those limits;
  a failed check remains a failure. Comparison reports identify changes to
  this designation as changes to the check's baseline.

### Drive a net with a signal generator

Add `gen_` keys to the settings of `lab_run`, `simulation_submit` or `simulation_run`
to connect a generator for one run. `simulation_compile` accepts them, too. The last
three tools need `bench` in the settings. The saved design does not change. For
example, this drives CLK of a 4 µs transient bench:

```json
{"bench": "timing", "gen_wave": "square", "gen_low": 0, "gen_high": 3.3,
 "gen_frequency_hz": 10e6, "gen_ref": "J1", "gen_pad": "1"}
```

| Key | Meaning |
|---|---|
| `gen_wave` | `dc`, `sine`, `square`, `pulse` or `points` |
| `gen_output` | `voltage` (default) or `current`. A positive current flows into the net |
| `gen_net`, or `gen_ref` and `gen_pad` | Where it connects. On extracted copper a pad has its own voltage |
| `gen_return` | Net of the other end. Default: ground |
| `gen_resistance_ohm` | Source resistance of a voltage output. Default: 50 |
| `gen_replaces` | The bench source that the generator stands in for |

All levels are in V or A, and all times in seconds:

| Wave | Required | Optional |
|---|---|---|
| `dc` | `gen_level` | |
| `sine` | `gen_amplitude`, `gen_frequency_hz` | `gen_offset`, `gen_delay_s` |
| `square` | `gen_high`, `gen_frequency_hz` | `gen_low`, `gen_duty_pct`, `gen_delay_s`, `gen_rise_s`, `gen_fall_s` |
| `pulse` | `gen_high`, `gen_width_s` | `gen_low`, `gen_delay_s`, `gen_period_s`, `gen_rise_s`, `gen_fall_s` |
| `points` | `gen_points`, for example `"0,0;1e-6,3.3"` | |

- The duty cycle counts the time toward `gen_high` between the midpoints of the
  edges, even when `gen_high` is below `gen_low`. `gen_width_s`
  excludes the edges. An omitted edge takes 1 % of the width, or of the shorter
  half of a square. A pulse without a period comes once.
- A wave needs a transient bench, and `dc` works on every electrical one. On an `ac`
  bench a `sine` has its amplitude at every frequency of the sweep, and
  `gen_frequency_hz` has no effect.
- A periodic wave limits the solver to 100 steps per period, so a high frequency on a
  long bench makes a long run.
- Corner values of a replaced source do not apply to the generator.
- `gen_points` takes 2 to 4096 points. The report keeps them. The list of results and
  `lab_fields` name only their number, `gen_points_count`, and the digest
  `gen_points_sha256`, which differs between two waves.

The report repeats the keys and describes the generator in `generator`. A refused run
is `unavailable` with one of these diagnostics:

| Code | Reason |
|---|---|
| `GENERATOR_CONFLICT` | A voltage source of up to 1 kΩ already drives the net. `source` names it. Set `gen_replaces` to it |
| `GENERATOR_TARGET` | There is no such net, pad or source, or both ends are on one net, or `gen_replaces` names the source that a `dc` bench sweeps |
| `GENERATOR_SHAPE` | A value is missing or impossible, or the bench cannot show the wave |

`GENERATOR_UNMODELED_DRIVER` is a warning. A chip bound as a `port` is on the same net
and may drive it, too. The run ignores that. A run with a generator never counts for
[qualification](#qualification).

### Record the current of every pad

A Lab run on a routed board also saves every node voltage and the current of every part.
`tracecad.sim.record.read(design, settings, plot, proof)` makes a record of it: all node
voltages and the current of every pad at every solver step. `plot` is the file
`record.raw` of the run and `proof` the content of its `record.json`. Results of `ac` benches are
complex. Currents in `pads` are positive into the copper. A scope trace counts the other
way, from the board into the part, so that a load reads positive and its supply negative,
as in the report. `Record.trace` returns the values of an entry of `traces` like this, and
the limits of `moments` have the same sign.

A plot that is not complete or belongs to another circuit is refused. Digital benches and
imported models have no record. If a run has more than 100,000 samples, `record.thin`
first leaves out those that a straight line between their neighbours replaces, to 0.05 %
of the largest value of each quantity, or up to 1 % if memory is short, but never finer
than 1 µA or 1 µV. The first two
samples, the extremes and the steepest change of each quantity always stay.

The solver keeps the current of a nonlinear part from an earlier iteration, so stored
currents can miss Kirchhoff's law by up to a few percent at a fast edge. Trace derives
such a current from the others of its part or node. A net is listed in `missing`,
with the reason, instead of `pads` if one of these holds:

- Its pad currents add up to more than 1 µA plus a millionth of the largest.
- A derived current differs from the stored one by more than 1 µA plus 5 % of the
  largest current at the node.
- Nothing determines the current of a part. This occurs in `ac` benches, for
  example with two diodes in parallel.

Because each net is balanced on its own, the currents at the pads of one part can miss zero
by the same limit, 1 µA plus 5 %.

With `initial_v`, an ideal source outside the circuit holds the voltages at time zero.
The first sample of each current therefore repeats the second one. The capacitance
of extracted copper is charged at the pad where the network has it.

The ideal `regulator`, `opamp` and `comparator` and the bridge of a digital gate draw no
supply current. What their output delivers comes out of their ground pin. The record
repeats that, so the supply rail lacks this current and ground carries too much. The same
holds for every net between the supply pin and the bench source that feeds it, through
resistors, inductors, fuses, diodes, switches, transistors, regulators and other ideal
blocks. If the return pin is not at ground, it holds for the nets behind that pin, too.
`approximate` names each of these nets and the size of the error, if it is at least 1 % of
the largest pad current of the net. Loads beside the rail are not marked, nor are ways that
would carry less than a thousandth of the current, such as a pull-up. For the real currents,
use a model of the actual part.

Bench sources and loads name nets, but copper needs pads. `placement.place` chooses them
in this order:

1. The pad that the bench or the generator names.
2. The pads at the anchor of the net's `interconnect` entry.
3. The pad that an override names.
4. The only `port` part on the net.
5. Of several, the one whose `pin_map` name marks a supplier or, for a load, a consumer.
   Then a connector for a source and a chip for a load or driver. Then the lowest
   reference.

All pads of one part on one net are one contact with equal shares of the current. The
return uses the same part, or else the nearest one on the return net. The candidates
are always listed, and an override moves the current without another run. The first two
rules fix an item, because the simulated voltages already contain its place. An override
of a fixed item is refused with `PLACEMENT`.

`lab_fields_run` takes such an override as `placement`, and a layer stack as `stack`.
Its option `remember` keeps them for the project's later field calculations, outside the
design. `true` keeps both that the request names. A list keeps only the ones in it, for
example `["stack"]`; the other one then counts for this calculation only. An empty `{}`
clears the remembered one. A stack that is sent counts as declared: check the values
of an assumed one before you send them, and leave out its `assumed`. The command line and the HTTP interface take the same options.

### Packaged devices and hardware checks

Use `model_search` with the exact MPN, then inspect `pin_map`, `currents`,
`faults`, `characterization` and `limitations`. The following behavioral
models require the listed device's MPN, footprint and package pad mapping.
`buck_averaged`, `buck_switching`, `power_mux`, `thermal_fuse` and `tvs`
describe no product and accept any pads.
Most models support `op` and `tran`. The averaged step-down converters and
`tps63802` v2 also support `ac`. Switching converters and pinned `tps63802`
v1 support only `tran`.
Their digests cover the model version,
default parameters, pinout, limitations and source records. The compiled
digest also covers the emitted circuit, including overrides.

A binding may set `manufacturer` (for example `Taiwan Semiconductor` for `smf6_0a_tsc`). Trace
accepts it only when it matches the model's manufacturer, ignoring case, the same check as `mpn`.
Reviewed multi-source models such as `smf6_0a_tsc` require `manufacturer` on the component or binding.

`model_inspect` takes `model` alone for the current release, or `model` with `digest` (64
lowercase hexadecimal characters) for that exact release; a digest that no release has is
refused. The result carries `limitations_sha256`, `corrected_limitations`, `release_notices`
and `newer_version` (`version` and `digest`, only when the head has moved on). Some packaged
models omit a digest from their current version, so a digest cannot be checked for them. To read the release
that a binding pinned in a revision, give `name`, the `revision` and the component `ref` instead.
That read changes no binding. On hosted MCP, `name` needs read access, and `private-` models are
always refused.

| Model | Current observables (A) | Scope |
|---|---|---|
| `aqy212sx` | `led`, `contact` | LED and isolated contact. It closes after the turn-on time above the operate current, opens after the turn-off time below the release current and keeps its state in between; `led_open`, `contact_open`, `contact_short` |
| `ss110` | `junction` | Forward junction and approximate reverse behavior |
| `smaj33a`, `tvs` | `junction` | Clamping that rises with heat. State `stress`: an index of the pulse rating, 1 at the end of a rated pulse. No prediction that the part survives |
| `smf6_0a_tsc` | `junction` | Taiwan Semiconductor SMF6.0A, a reviewed TVS clamp without the SMAJ pulse-rating stress; `a` on pad 2, `k` on pad 1 of `Diode_SMD:D_SOD-123F` |
| `fuse0466`, `thermal_fuse` | `fuse` | Heats, cools and opens once; forced open/short. States `melting`, `temperature` and `opened` |
| `lmr36510a`, `buck_averaged` | `input`, `inductor` | Averaged step-down converter: losses, dropout, start-up and loop response. Needs one inductor at the switch pin |
| `lmr36510a_switching`, `buck_switching` | `input`, `inductor` | The same converters pulse by pulse, for short windows: ripple, peak current and input current edges |
| `tps63802` | `input`, `output` | [Four-switch averaged buck-boost supply](tps63802.md); v2 supports `op`, `tran`, `ac`, adjustable parameters and corners. Requires an external inductor, feedback divider, open-drain PG and manufacturer `Texas Instruments`. |
| `tps2116`, `power_mux` | `primary`, `secondary` | [Two-input supply selection](power-mux.md) with a gap between the inputs, hysteresis, reverse blocking and cold start |
| `tps3808g01` | `sink` | Adjustable supervisor with CT open and MR tied to VDD. Ignores short dips as its datasheet curve says; a longer one restarts the whole release delay |
| `tps389001dser` | `sink` | [Adjustable supervisor](#check-a-tps389001dser-reset) with separate SENSE, manual reset, external timing capacitor and open-drain RESET |
| `ap2112` | `output` | Load-dependent dropout and shutdown discharge |
| `bq24074` | `input`, `battery` | [USB power path](usb-charging.md); positive battery current charges the cell. Version 2 permits open ITERM and smooths the transition at 1.8 V BAT. |
| `tlv803ea29` | `sink` | Fixed reset threshold with hysteresis. Ignores short dips as its datasheet curve says; a longer one restarts the whole release delay |

For example, `{"id":"button","kind":"device_current","ref":"K1","observable":"contact"}`
measures current entering terminal `a`. A contact circuit needs its own
return and reference path. Relay isolation does not establish dielectric
withstand. The [converter models](buck-model.md) show the loop response or the
ripple, depending on the form, but not EMI.

A packaged binding can state the range in which the design uses the part, for example:

```json
{"operating_limits": {"vdd-gnd": [-0.3, 3.6], "sink": [-1e-6, 0.001], "temperature_c": [20, 30]}}
```

`vdd-gnd` is the voltage from terminal `vdd` to terminal `gnd`, `sink` a current
from the table above and `temperature_c` the temperature of a corner. If any part
has a temperature limit, a corner without a temperature runs the whole circuit at
25 °C instead of the solver's 27 °C. A run in which the part leaves a limit gives
no result. Its diagnostic `OPERATING_LIMITS` names the part and the limit.

Voltages and currents are checked at every time point that the solver accepts, and
in an `ac` bench at the operating point. A limit may be passed by a millionth of
its value, one at zero by 1 µV or 1 pA. A corner that opens or shorts the part does
not check it. The limits hold for all benches, so keep deliberate overloads in
another project.

A limit judges what the model simulates. An averaged converter has the average at
`sw` and no switching edges. On a pin whose function the model leaves out, such as
PG of the LMR36510A, it judges only the voltage that the circuit around it sets.
The `limitations` of the model name such pins.

New `lmr36510a` bindings use version 5, `lmr36510a_switching` version 3 and
`tps2116` version 3. New `aqy212sx`, `tlv803ea29` and `tps3808g01` bindings
use version 2. The mux uses the MODE voltage and PR1 decision even when VIN2
is absent. It leaves both paths off for the typical switchover delay and starts
with the typical turn-on delay and 10–90% rise. Saved digests select the
earlier emitters, whose mux has no gap between the sources; regenerate a
fixture to adopt the new models.

Rated passives such as `4.7uF 100V` and `220Ω 1%` use their nominal value.
Ratings do not create limits or automatic corners. For example, a corner
can specify `{"id":"warm","temperature_c":50,"source_resistance_ohm":{"supply":1},
"variations":{"C1":{"derating":0.6,"esr_ohm":0.02},"R1":{"tolerance_pct":1,"tempco_ppm":100}}}`.
The value scales by `(1 + tolerance_pct/100) × derating × (1 + tempco_ppm × (temperature_c - 25)/1e6)`.
`esr_ohm` adds series resistance to capacitors and inductors, `esl_h` series
inductance to capacitors and resistors. `bias` and `temperature` take [curves
from a datasheet](variability.md#describe-real-capacitors-and-inductors)
instead of one number. An inductor with `saturation_a` needs a `bias` curve
that reaches this current, otherwise the bench does not compile. These physical
variations have qualification limitations. A packaged model's
[characterization](#characterize-a-packaged-part) provides useful context but
is not a production sign-off.

A run is refused if a part leaves the data of its model, for example the
[`bias` curve](variability.md) of a capacitor. The curve has to reach at least
1 mV, or 1 µA for a coil. Every time point that the solver accepts is compared
with the end of the data, to one millionth of it. Points before `record_from_s`
count too, and so does the operating point of an `ac` analysis. One check
judges only the last point: a run is refused if it ends while a fuse is still
melting. Close to the end of the data, a coarse step can refuse a run whose
exact solution stays just inside. A smaller `max_step_s` may resolve it.

`peak_abs` measures magnitude. Transient checks include `i2t` (A²s),
`duration_below`, `longest_above`, `longest_below` and `pulse_count`
(transitions from at or below to strictly above the threshold).
`below_while_enabled` totals time below `threshold` while a `reference`
trace exceeds `reference_threshold`. `delay` accepts `direction` and
`reference_direction` (`rising` by default or `falling`) and a separate
reference threshold. A `delay` result reports its `reference`, `direction`, `reference_direction`,
`threshold` with `threshold_unit`, `reference_threshold` with `reference_threshold_unit`, the
`window_s` it covers and `reference_threshold_inherited`, which is true when the reference threshold
is the same as `threshold`. `settling_time` uses an absolute band around the
last sample of the selected window; it cannot establish future stability.

See the [controller example](../examples/garage-controller/simulation/README.md)
for complete benches and [hardware correlation](hardware-correlation.md)
for local comparison against independently collected captures.

### Parameter overrides and device loading

A `parameters` override outside the range that a model's published data gives for that
parameter produces a `PARAMETER_RANGE` diagnostic. It names `ref`, `model`, `version`,
`parameter`, `requested`, `unit`, `min`, `typ`, `max`, `source` and a `basis`:
`outside_published`, `at_published_bound`, `typical_only`, `assumption` or
`no_comparable_fact`. An override inside the published range produces nothing. The diagnostic
appears in the compile report, in each run's diagnostics and in `simulation_inspect` under
`coverage["parameter_overrides"]`.

Each run reports `device_loading`, one entry per packaged part with a continuous current
rating: its `observable`, `steady_value` and `peak_value` in `unit`, its `rating` (`min`,
`max`, `unit`), `conditions`, `source` and `transient_duration_s`. The `regime` is
`above_continuous`, `within_continuous`, `transient_only` or `insufficient_data`. Only
`above_continuous` adds a `DEVICE_LOADING` diagnostic. These are calculated from the model,
not measured. The solver reads each device current through `.save` vectors named
`i(v<observable>z<index>)`, added while the solver runs. They never enter the compiled deck,
its vectors or the waveform digest, so an allowance run and a run without one match byte for byte.

### Check a TPS389001DSER reset

Search for `TPS3890` or `supervisor` on hosted or local Lab. Bind the
**TPS389001DSER** with footprint `Package_SON:WSON-6_1.5x1.5mm_P0.5mm`
using the DSE pads in [TI SLVSD65A](https://www.ti.com/lit/ds/symlink/tps3890.pdf),
section 6. For example, the binding for U7 is:

```json
{"model":"tps389001dser","pin_map":{"sense":"1","gnd":"2","mr":"3","vdd":"4","ct":"5","reset":"6"}}
```

Connect the divider midpoint to SENSE. Tie MR to VDD if unused. Put a
low-leakage capacitor from CT to GND and a pull-up from RESET to the desired
logic rail. The model sinks current through RESET or lets the board pull it
high. Probe the rail and RESET/EN as `rail` and `en`. With a requirement
named `reset`, this assertion totals **all** intervals that overlap:

```json
{"id":"overlap","requirement":"reset","probe":"rail","metric":"below_while_enabled",
 "threshold":3.0,"reference":"en","reference_threshold":0.6,"maximum":0.001}
```

For a cold start, ramp VDD from zero. A run starting powered assumes settled
inputs. The model holds RESET low between 0.8 V and 1.5 V VDD and allows
325 µs for startup after reaching 1.5 V. Below 0.8 V the physical output is
undefined. Use 1.5–5.5 V for operation, 0–5.5 V on SENSE and RESET, and
no more than 5 mA of sink current. MR counts low below 0.25 × VDD and high
at or above 0.7 × VDD. The model uses 250 ns for MR and supply loss.

SENSE trips at 1.15 V falling and about 1.157 V rising. The time below
the falling threshold accumulates until assertion, pauses inside the band
and clears above it with MR high and startup complete. Once clear, the
model waits 25 µs and charges the board's CT capacitor (up to 22 µF).
From empty, release takes `25 µs + C × ct_threshold / ct_current`, about
5.052 ms with 4.7 nF (sections 7.5–7.6 and 8.3.1). A new reset discharges
CT through 200 Ω. Residual charge can shorten the next delay.

| Binding parameter | Default | Accepted range |
|---|---:|---:|
| `threshold` (V) | 1.15 | 1.1385–1.1615 |
| `hysteresis` (fraction of falling threshold) | 0.00575 | 0.00325–0.00825 |
| `ct_current` (A) | 1.15e-6 | 0.9e-6–1.35e-6 |
| `ct_threshold` (V) | 1.23 | 1.17–1.29 |
| `assertion_delay` (s) | 18e-6 | 8e-6–18e-6 |
| `sink_resistance` (Ω) | 125 | 100–625 |

The last two ranges are modeling choices based on typical delays and
output-low test points, not guaranteed device limits. This is an exploratory
Trace model, not TI's PSpice netlist or manufacturing qualification. It
omits temperature and overdrive dependence, input and supply currents and
accurate leakage. Don't use it to predict glitch rejection, the final CT
voltage or precise timing close to a limit.

### Digital and firmware boundaries

Use `analysis: "digital"` with `digital.gates`, timed `digital.events`,
`duration_s` and logic probes. States are 0, 1, X (unknown) and Z (undriven);
display traces encode X and Z as -1 and -2. The event model supports logic
gates, tri-state, open-drain and rising-edge D flip-flops with active-high
reset. It cannot verify electrical drive margins.

For mixed transients, bind combinational `not`, `and`, `or` or `xor` gates
with `vp`/`vn` and physical input/output pads. Thresholds are volts above
`vn` by default; `threshold_mode: "rail_fraction"` selects a fraction of
instantaneous supply. Continuous interpolation and an RC delay approximation
run in the same ngspice circuit, including feedback. They are not a digital
timing signoff.

`firmware` declares a target, image digest, pin-to-net map, voltage and
timestamped events including each initial level. Transient benches replay
driven voltages only. Trace does not authenticate the capture or run uploaded
firmware. The trusted in-process [adapter protocol](../tracecad/sim/firmware/protocol.py)
accepts stateful firmware and electrical adapters with bounded virtual-time
steps and up to one step of feedback latency. The adapter of the controller example can
[replay a stored fault](../examples/garage-controller/firmware/README.md#replay-a-recorded-fault) or
[couple a trusted ESP32 guest](../examples/garage-controller/simulation/firmware-loop.md#run-the-diagnostic-guest-from-python).

To run ESP32 firmware and a transient bench as one system, with exact event times
and verified errors, declare a coupling. See
[firmware in closed loop with a circuit](firmware-coupling.md).

## Go beyond a single run

- To vary uncertain inputs together, declare a [study](variability.md).
- To solve one question at every combination of its conditions, build a [case matrix](case-matrices.md).
- To run ESP32 firmware with the circuit, declare a [coupling](firmware-coupling.md).
- To include the copper of a routed net, [extract it](parasitics.md).

The [controller example](../examples/garage-controller/README.md) does all four on one board.

## Explore a characterized input

Use `tracecad.sim.characterization.series.Series` for external measurements,
datasheet points, estimates or calculations. Declare the exact part and
reference, quantity, unit, source, one varying condition, fixed conditions
and absolute uncertainty per point. The resolver interpolates only inside
the supplied range. It checks nominal operating conditions; a constant
point cannot track load, bias or temperature throughout a transient.

The [controller example](../examples/garage-controller/simulation/built-in-model.md#try-a-characterized-input) feeds such
series into its circuit.

## Compare against independent captures

Before examining holdout measurements, choose channel mappings, limits,
timing offsets and separate calibration and holdout acquisition IDs. Then follow
[local hardware correlation](hardware-correlation.md) to compare predictions of a
circuit with imported captures. No comparison grants manufacturing approval.

The [controller example](../examples/garage-controller/simulation/built-in-model.md#compare-with-captures) binds its
predictions to one board file.

## Import a local model

Set `TRACE_MODEL_DIR` to an absolute, private directory outside the project
and store. Use `uv run tracecad model-import model.json` locally with a JSON
object containing `manufacturer`, `mpn`, `footprint`, `source` (document
reference), `version`, `license` and `spice` strings. The size limit is
64 KiB. Use only models you have permission to run. Accepted declarations are
`local-use`, `MIT` and `BSD-3-Clause`; Trace does not verify license ownership.

The importer accepts a single numeric D, BJT or MOS `.model`, or a flat
`.subckt` containing R/L/C and those devices with local model definitions.
It rejects external dependencies, control commands, encrypted files and
unsupported syntax. There is no automatic vendor translation. See the
[LMR36510A example](buck-model.md#tis-simulation-model). Pin the returned private ID and
digest, then characterize the model against independent known points.

Private execution requires Docker and `TRACE_NGSPICE_IMAGE` set to the full
`sha256:` image ID of an already installed trusted image with ngspice and the usual
shell tools `sh`, `head`, `cat` and `kill`, as in any Debian or Ubuntu image.
The runner uses a non-root, network-disabled container with read-only root,
bounded resources and no project mounts. It never pulls an image or falls
back to native execution. Keep the registry and Docker access off hosted
services. HTTP Lab and hosted MCP reject private bindings. Snapshots carry
references, not registry files.

## Qualification

Qualification runs the required simulation matrix automatically. It cannot
verify omitted physics or replace independent engineering judgment about the
**specific mathematical scope**, model approximations and requirements.
Private models, digital or mixed benches, firmware replay, closed loops with
firmware, signal generators and extracted copper are exploratory. So are [studies](variability.md).
The qualification runs cover the declared corners, which can pass even when a
study finds a failure between them or beyond them. Production lists these
studies in `excluded_studies` and in the package checklist. Their results
neither block production nor substitute for a required run.
The three-corner suite of a built-in circuit model remains separate; the general drive comparison
in the regression tests covers only a powered LED input.

Every binding must pin its model digest. For qualification, take passive
values from the BOM; a `value` override in a binding or corner blocks the
gate. Each bench needs assertions, each requirement needs coverage, and each
assertion needs at least one bound and an explicit `effect` matching the
analysis. Trace does not infer that a test suite is sufficient from its size.
The manufacturing worker reruns the matrix and checks simulated values
and margins. At download, Trace checks the archived report digest and
revalidates the runs against the current policy, including solver version.
A stale, incomplete or failed run blocks submission.
[Manufacturing checks](manufacturing.md) remain independent.

Production does not require `TRACE_SIM_APPROVALS` or a characterization
record. Selected model correction and parameter-range warnings need a release
decision with a reason: bypass the next build, accept the risk, or mark a false
positive. An editor or editing agent may record it. The warning remains visible;
failed or incomplete required simulations cannot be waived.

### Reconcile release results

`review.read` (`project_review`) returns `simulation_reconciliation`, and
`simulation_inspect` returns `reconciliation`. Both read the revision's latest
completed manufacturing gate's `simulation` step alongside retained Lab matches.
`simulation_inspect` does not refresh package eligibility. Only jobs with finished
status `ready`, `partial` or `failed` supply a gate; jobs from other revisions
are ignored. If the latest job's metadata is unreadable or invalid during gate
reload, both calls raise a path-free error and return no reconciliation rather
than falling back to `not_run` or reporting a pass. Policy authorization denials
propagate unchanged.
Reconciliation matches the stored Lab results of a revision with the release cases: same
revision, same bench and corner, `purpose` release, no generator and no fault case. For each case
it checks the newest candidate's `compiled_sha256` and models. `unretained_results_count` counts
evicted results. Before export, `project_review` reports in `simulation_reconciliation` any
bench/corner whose minimum output bytes, samples or solver steps exceed qualification bounds.
It names the affected case, limiting stage, estimated size or count and configured cap, and
marks matching Lab passes with `allowance_exceeded`. Its policy state is `configured`, `missing` or `invalid`, and nothing more:
no policy contents, paths or reviewer names. It reports the match; a reconciled result does not
qualify a design; Lab passes do not count as qualification.

### See what is missing

`simulation_inspect` returns `qualification`. Its `blockers` name what the design
itself lacks, including pre-export output, sample and step budget overflows with
their affected cases, estimated sizes or counts, limiting stages and caps. It compiles and runs nothing, so
run every bench and corner as well. `packaged` lists parts and their
characterization context. The production package reports its checks and any
release decisions.

Unchanged stimulus defaults are not variations. A source resistance, source
inductance or load scale that equals the design's own value is listed in a
corner's `unchanged_fields` and is not treated as a variation. Changed values
still exclude the corner, and so do changed BOM values and packaged faults. The
qualification output's `excluded_corners` gives each excluded corner's bench,
corner, `excluded_fields`, `unchanged_fields`, `policy_reason`, any
`equivalent_fixed_fixture`, its normalized sources and a `remediation`. Blockers
for supported exploratory cases name the companion diagnostic suite.

`qualification_eligible` in a model manifest is `false` for every model, because
no model counts by itself.

### Characterize a packaged part

A packaged model approximates a datasheet. Compare exactly this model with the
real part, for example with [captures from the bench](hardware-correlation.md).
The datasheet that the model
was built from is not independent evidence. Such a comparison is useful
context, not a prerequisite for the automatic production gate.

1. State `operating_limits` in the binding, no wider than the comparison reached.
2. Read the part's `limitations` under `models` in `simulation_inspect`. These
   include later corrections that `model_inspect` omits. The comparison has to
   cover what the design relies on.
3. For legacy approval records, `characterized` can describe the comparison.
   For example (replace the evidence and digest with the actual record):

```json
{"characterized": {
  "U7": {
    "evidence": "Bench report TPS389001-01, 2027-01-14",
    "operating_limits": {"vdd-gnd": [-0.3, 3.8], "sink": [-1e-6, 0.002], "temperature_c": [20, 30]},
    "parameters": {"threshold": [1.14, 1.16]},
    "limitations_sha256": "the digest from simulation_inspect"
  }
}}
```

| Key | Meaning |
|---|---|
| `evidence` | Where the comparison is recorded. Reports never repeat it |
| `operating_limits` | What the comparison covers, always with `temperature_c`. The design has to state each of these limits, at most as wide |
| `parameters` | Covered parameter ranges. Optional; a parameter without a range must keep its model default in every run |
| `limitations_sha256` | The digest of that exact `limitations` list, returned under `qualification.packaged` in `simulation_inspect` |

A model digest does not cover the code that writes the circuit: if compiled
digests change after an upgrade, check that any comparison still holds.

### When a part cannot be characterized

Declare it as a `port`. Drive the nets of its outputs with sources that repeat a
capture or the worst case of the datasheet, and load the nets of its inputs. The
operator names the part in `boundary_refs`. The simulation then covers the circuit
around the part, not the part itself, so require a
[measurement on the board](manufacturing.md#rules-a-design-states-for-itself) as well.

The amplifier example is for schematic simulation. Its board is unrouted.
