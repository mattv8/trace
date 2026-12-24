# Simulate a new circuit

Use `simulation_spec` to describe electrical behavior separately from board
placement. It takes precedence over legacy `simulation` targets and the
legacy Lab circuits: the built-in garage and LED circuit models and the
passive R/C profile. `lab_inspect` names the circuit in `label` and lists the
settings it accepts in `fields`. An incomplete specification is useful while
building a design: Trace reports missing bindings rather than guessing models
or falling back to a different circuit.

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
An unavailable run has no usable measurements. Checks use the full solver
waveform; the chart may show fewer points.

## Stored results

Each Lab run is stored with its report. The run may come from the **Circuit**
part of the page, from the agent tools `lab_run`, `simulation_submit` and
`simulation_run`, or from `tracecad lab` with `--settings`. The newest 50 results per project are kept, at most 8 MiB each
and 64 MiB in all. A report over 8 MiB is not stored. An identical report for
the same revision renews the stored time instead of adding a row. If storage
fails, the simulation still returns its result. Designs with private model
bindings are not stored. Anyone who can read the project can open its stored
results. Each result records its revision, so the page marks results from an
older revision. The legacy resistor-capacitor analysis that `simulation_run`
uses for a design without `simulation_spec` is not stored.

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
4. `simulation_submit` runs the selected case synchronously. Read the summary
   with `simulation_result` using its `id` and revision. `lab_run` returns
   display traces. Check every required corner, not just the default.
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

Each testbench has a unique `id`, an `analysis`, sources, loads, probes,
assertions and optional named `corners`. No explicit corners means one
`nominal` run. The complete matrix is limited to 32 runs. Corner `sources`
override source values, `parameters` override model parameters by ref,
`temperature_c` sets solver temperature and `faults` opens or shorts
two-terminal parts. A short uses 1 µΩ. A temperature setting is not evidence
that a model predicts physical temperature behavior.

- `op` solves one DC operating point. `dc` sweeps a named source.
  `ac` sweeps positive frequencies linearly using at least three points;
  set a source's `ac` amplitude. `tran` requires `duration_s` and `step_s`.
- Sources support `dc`, `current`, `pulse`, `sine` and `pwl`. Connect
  `net` to `return_net` (defaults to the explicit ground). PWL points
  are increasing `[seconds, volts]` pairs. A PWL corner value changes
  the DC bias, not the table. Loads are parallel resistance/capacitance.
- Voltage and phase probes name nets; current and power probes name voltage
  sources. Positive current flows into the positive source terminal.
  Power is signed absorbed power. Check the sign before integrating energy.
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

### Packaged devices and hardware checks

Use `model_search` with the exact MPN, then inspect `pin_map`, `currents`,
`faults`, `characterization` and `limitations`. The following behavioral
models require the listed device's MPN, footprint and package pad mapping.
`buck_averaged` and `buck_switching` describe no product and accept any pads.
The models support `op` and `tran`. Averaged converters also support `ac`,
switching converters only `tran`. Their digests cover the model version,
default parameters, pinout, limitations and source records. The compiled
digest also covers the emitted circuit, including overrides.

| Model | Current observables (A) | Scope |
|---|---|---|
| `aqy212sx` | `led`, `contact` | LED and isolated contacts with hysteresis and delay; `led_open`, `contact_open`, `contact_short` |
| `ss110`, `smaj33a` | `junction` | Forward junction and approximate reverse behavior |
| `fuse0466` | `fuse` | Cold resistance, forced open/short; no melting model |
| `lmr36510a`, `buck_averaged` | `input`, `inductor` | Averaged step-down converter: losses, dropout, start-up and loop response. Needs one inductor at the switch pin |
| `lmr36510a_switching`, `buck_switching` | `input`, `inductor` | The same converters pulse by pulse, for short windows: ripple, peak current and input current edges |
| `tps2116` | `primary`, `secondary` | Supply selection, cold-start slew and idealized reverse blocking |
| `tps3808g01` | `sink` | Adjustable supervisor with CT open and MR tied to VDD |
| `ap2112` | `output` | Load-dependent dropout and shutdown discharge |
| `tlv803ea29` | `sink` | Reset threshold, hysteresis and delayed release |

For example, `{"id":"button","kind":"device_current","ref":"K1","observable":"contact"}`
measures current entering terminal `a`. A contact circuit needs its own
return and reference path. Relay isolation does not establish dielectric
withstand. The [converter models](buck-model.md) show the loop response or the
ripple, depending on the form, but not EMI.

New `lmr36510a` bindings use version 3. New `tps2116` bindings use version 2.
The mux uses the MODE voltage
and PR1 decision even when VIN2 is absent. Its cold-start ramp uses typical
10–90% rise times. It does not model the break between sources. Saved
version 1 digests select the original emitters; regenerate a fixture to
adopt the new models.

Rated passives such as `4.7uF 100V` and `220Ω 1%` use their nominal value.
Ratings do not create limits or automatic corners. For example, a corner
can specify `{"id":"warm","temperature_c":50,"source_resistance_ohm":{"supply":1},
"variations":{"C1":{"derating":0.6,"esr_ohm":0.02},"R1":{"tolerance_pct":1,"tempco_ppm":100}}}`.
The value scales by `(1 + tolerance_pct/100) × derating × (1 + tempco_ppm × (temperature_c - 25)/1e6)`.
`esr_ohm` adds series resistance to capacitors or inductors. Specifying
`saturation_a` blocks compilation because the linear inductor cannot
predict saturation. The packaged models and these physical variations
are excluded from manufacturing qualification even with a matching approval.

`peak_abs` measures magnitude. Transient checks include `i2t` (A²s),
`duration_below`, `longest_above`, `longest_below` and `pulse_count`
(transitions from at or below to strictly above the threshold).
`below_while_enabled` totals time below `threshold` while a `reference`
trace exceeds `reference_threshold`. `delay` accepts `direction` and
`reference_direction` (`rising` by default or `falling`) and a separate
reference threshold. `settling_time` uses an absolute band around the
last sample of the selected window; it cannot establish future stability.

See the [opener fixture](../examples/garage-controller/simulation/README.md)
for complete examples and [hardware correlation](hardware-correlation.md)
for local comparison against independently collected captures.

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
steps and up to one step of feedback latency. The local garage adapter can
[replay stored faults or couple a trusted ESP32 guest](esp32-lab.md#scheduled-faults).

To run ESP32 firmware and a transient bench as one system, with exact event times
and verified errors, declare a coupling. See
[firmware in closed loop with a circuit](firmware-coupling.md).

## Garage supply transfer

Run the built-in garage model with ngspice and the saved example project:

```sh
uv run tracecad lab garage-controller --settings '{"scenario":"handover"}'
uv run tracecad lab garage-controller --settings '{"scenario":"handover_command"}'
```

**Source handover** checks that USB takes over and the MCU recovers.
**Handover continuity** requires 3.0–3.6 V, valid EN and uninterrupted MCU
operation from accessory loss to the end of the run. The command case also
checks that the door pulse lasts its specified width. Checks use native
solver samples at all three corners. The plot displays fewer samples. The
report records each corner's ngspice version and integration method.

Both scenarios count toward the 27-run suite at 20 V / 100 mA and at
12, 20 and 30 V / 500 mA. An interrupted pulse or failed continuity check
blocks PCBWay submission. Older packages without the required runs and
checks cannot establish eligibility. The original buck-divider circuit
still fails: its delayed PR1 decision lets the rail fall to about 1.3 V
and cuts the nominal 250 ms command to about 101 ms of contact closure.

The revised board monitors the protected accessory input with U7. USB
turns on Q3, changing the nominal falling threshold from 3.45 to 4.24 V.
This requests transfer before the buck output collapses. Without USB the
lower threshold allows accessory startup. A low PR1 with VIN2 absent
[can turn both paths off](https://e2e.ti.com/support/power-management-group/power-management/f/power-management-forum/1437587/tps2116-priority-when-vin2-is-absent).
On a very slow rise, selection can retry before the MCU boots. Operation
below the buck's 4.2 V rated input is an extrapolation.

The Lab deck uses a 20 µs typical supervisor response and models the
6.2 µs typical mux interval as time with both paths off. The fixed 3.3 V
capacitance estimates come from Murata's typical bias plots:
[C16, C25 and C28](https://pim.murata.com/en-us/pim/details?partNum=GRM31CR60J227ME11L)
retain about 88 µF each, and
[C17](https://pim.murata.com/en-us/pim/details?partNum=GRM31CR61A107MEA8L)
about 53 µF. The corners vary these estimates by ±20%. The example's
calculated feed resistance is 90.6 mΩ. The separate C28 branch uses
28.4 mΩ of copper plus an assumed 1.6 mΩ ESR.
Changing the layout leaves the electrical model available for exploration,
but blocks qualification with those extracted resistances.

The [transfer gate](transfer-gate.md) runs the 250 ms door command through
abrupt loss, a 150 ms ramp down and accessory return with USB already powering
the board. CI requires all 108 cases: 12, 20 and 30 V, 100 and 500 mA, three
component corners and two mux delays. The minimum rail is 3.088 V at 6.2 µs and
3.044 V at 12.4 µs, both on abrupt loss at 500 mA. EN stays valid and the MCU
keeps running. The command is open-loop replay; turn-on and release delays
yield 249.18–249.83 ms of contact closure. Doubling a typical delay tests
sensitivity, not a guaranteed worst case. The gate does not change
qualification. Its engine runs [case matrices of any design](transfer-gate.md#build-a-gate-for-another-circuit).

With USB absent, a separate 20 V, 150 ms shutdown at zero programmed MCU
load left the MCU running below 3 V for up to 2.94 ms, beyond the 1 ms
allowance. At 100 and 500 mA the longest exposures were 0.50 and 0.27 ms.
See the [packaged stress cases](../examples/garage-controller/simulation/README.md)
for fuse and unloaded-buck findings. In Lab, open **Simulation limitations**
for run-specific assumptions.

### Explore a characterized input

Use `tracecad.garage_characterization.Series` for external measurements,
datasheet points, estimates or calculations. Declare the exact part and
reference, quantity, unit, source, one varying condition, fixed conditions
and absolute uncertainty per point. The resolver interpolates only inside
the supplied range. It checks nominal operating conditions; a constant
point cannot track load, bias or temperature throughout a transient.

Supported inputs include capacitor bias derating, buck efficiency, GPIO
source resistance, PR1 hysteresis and 3V3 feed resistance. The solver uses
a 4 mV minimum hysteresis for numerical stability and reports substitutions.
The [opener stress bench](../examples/garage-controller/simulation/stress.py)
also accepts the first three through `sensitivity_design`.

For a routed feed estimate, supply `board` as the generated KiCad PCB
`Path` and `stack` as a [Stackup](../tracecad/sim/route_resistance.py).
Specify each copper layer's depth and thickness in mm, resistivity in Ω·m
at the stated temperature, via plating in mm and relative uncertainty.

```python
from tracecad.cli import example
from tracecad.garage_sensitivity import Input, predict
from tracecad.lab_garage import GarageSettings
from tracecad.lab_rmt import pulses
from tracecad.sim.route_resistance import feed_resistance

design = example("garage-controller")
settings = GarageSettings(scenario="handover", temperature_c=stack.temperature_c).model_dump()
feed = feed_resistance(design, board, ("U3", "7"), ("U1", "3"), stack)
inputs = [Input(feed, {"temperature_c": stack.temperature_c})]
for run in predict(design, settings, pulses(), inputs).runs:
    print(run.name, run.deck_sha256, run.solver_version, run.numerical_note)
```

The calculation uses ideal pads, track centerlines and plated via barrels.
It rejects unsupported geometry such as a connected 3V3 plane or ambiguous
intersections. The result depends on the declared stack and uncertainty.
`predict` changes one input at a time and retains the deck, parameters,
sources and full-resolution vectors. This does not change qualification.

### Compare against independent captures

Before examining holdout measurements, choose channel mappings, limits,
timing offsets and separate calibration and holdout acquisition IDs.
Use `solver_prediction(design, settings, pulses(), inputs, channels, board=board)`
from [garage_predictions](../tracecad/sim/garage_predictions.py) to bind
native vectors to the model, operating conditions and exact PCB bytes.
The board check verifies pad/net parity and the presence of routed copper;
it does not establish routing completeness or DRC compliance. Calculated
feed resistance must come from this PCB's U3.7 to U1.3 path.

Create a [GaragePlan](../tracecad/sim/garage_correlation.py) with a
`CaptureDeclaration` for each acquisition and preserve its digest separately.
Import the instrument CSVs with `tracecad.sim.measurements.import_csv`.
Call `compare_frozen(plan, captures, predictions_by_id, saved_digest)`.
Each CSV starts with `time_s` followed by the mapped channel columns.
Synthetic captures cannot serve as holdouts.

The comparison interpolates within the prediction interval only. Read
`sample_coverage` before interpreting a pass: it applies only at the sampled
instants and can miss an entire transfer. `buck_input_branch_current`
excludes high-side diode current; `buck_inductor_current` is not the load
current. Digests detect changes but cannot verify acquisition origin,
independence or physical operation. No comparison grants manufacturing approval.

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
`sha256:` image ID of an already installed trusted image with ngspice.
The runner uses a non-root, network-disabled container with read-only root,
bounded resources and no project mounts. It never pulls an image or falls
back to native execution. Keep the registry and Docker access off hosted
services. HTTP Lab and hosted MCP reject private bindings. Snapshots carry
references, not registry files.

## Qualification

General designs are blocked by default. Independent engineering review is
required for the **specific mathematical scope** of the circuit, model
approximations and requirements. Qualification cannot verify omitted physics.
Private models, digital or mixed benches, and firmware replay are exploratory.
The built-in garage model's three-corner suite remains separate; the general drive comparison
in the regression tests covers only a powered LED input.

The worker and service read `TRACE_SIM_APPROVALS`, an absolute operator-owned
JSON file outside the checkout and store. Protect it from agents and service
writes. Use a regular file, not a symlink, without group or other write
permissions. Never store approval records in design JSON. The file contains
an array of independently reviewed records:

- `reviewer`, `source`: reviewer identity and external review reference.
- `design_sha256`: exact saved design digest including evidence and tests.
- `models`, `effects`: per-ref locked model digests and reviewed model
  effects. `boundary_refs` explicitly names all external ports.
- `compiled_sha256`: ordered list of compiled digests, in testbench order
  then corner order. Review the values and pin maps from `simulation_compile`.
- `solver_version`: the exact ngspice version reported by the runner.

Every binding must pin its model digest. For qualification, take passive
values from the BOM; a `value` override in a binding or corner blocks the
gate. Each bench needs assertions, each requirement needs coverage, and each
assertion needs at least one bound and an explicit `effect` matching the
analysis. The operator must review the requirements, limits, completeness of the
matrix, model applicability and port declarations before accepting those
identifiers. Trace does not infer that a test suite is sufficient from its
size. `engineering-review` must also be a resolved, sourced decision.
The manufacturing worker reruns the matrix and checks measured values
and margins. At download, Trace checks the archived report digest and
revalidates the runs against the current policy, including solver version.
A stale, incomplete or failed run blocks submission.
[PCBWay checks](pcbway.md) remain independent.

For Compose, mount the same operator-managed directory read-only into
`web` and `worker` so both see revocations. For example, merge this override
with `docker-compose.yml` in the deployment directory after provisioning
`/etc/trace/review` on the host:

```yaml
services:
  web:
    environment:
      TRACE_SIM_APPROVALS: /run/trace-review/approvals.json
    volumes:
      - /etc/trace/review:/run/trace-review:ro
  worker:
    environment:
      TRACE_SIM_APPROVALS: /run/trace-review/approvals.json
    volumes:
      - /etc/trace/review:/run/trace-review:ro
```

The amplifier example is for schematic simulation. Its board is unrouted.
