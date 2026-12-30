# Built-in circuit model

The seeded `garage-controller` project has no `simulation_spec`. The Lab simulates it with a circuit model that was
written for this board, in `tracecad/circuits/garage/`. For any other circuit, start with
[Simulate a new circuit](../../../docs/simulation.md).

## Run the supply transfer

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
blocks manufacturing submission. Older packages without the required runs and
checks cannot establish eligibility. The original buck-divider circuit
still fails: its delayed PR1 decision lets the rail fall to about 1.3 V
and cuts the nominal 250 ms command to about 101 ms of contact closure.

The revised board monitors the protected accessory input with U7. USB
turns on Q3, changing the nominal falling threshold from 3.45 to 4.68 V.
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
component corners and two mux delays. The minimum rail is 3.091 V at 6.2 µs and
3.047 V at 12.4 µs, both on abrupt loss at 500 mA. EN stays valid and the MCU
keeps running. The command is open-loop replay; turn-on and release delays
yield 249.18–249.83 ms of contact closure. Doubling a typical delay tests
sensitivity, not a guaranteed worst case. The gate does not change
qualification. Its engine runs [case matrices of any design](../../../docs/case-matrices.md).

## Power-down

With USB absent, the built-in **Power-down** check measures the longest
interval with 3V3 below 3 V and the modeled running state `v(run) > 0.5`.
For a 20 V, 150 ms shutdown the longest intervals were 2.94, 0.50 and 0.27 ms
at 0, 100 and 500 mA of programmed MCU load. The packaged board checks EN
above 0.6 V directly. At 29.5 mA it gave 1.3 ms, beyond the assumed 1 ms
allowance. Neither check observes firmware execution. Nobody has measured
what the board draws while its supply fades. See
[failing checks in detail](README.md#failing-checks-in-detail)
for this case, the fuse and the unloaded buck. In Lab, open **Run details**, then
**All limitations**, for run-specific assumptions.

## Try a characterized input

Supported inputs include capacitor bias derating, buck efficiency, GPIO
source resistance, PR1 hysteresis and 3V3 feed resistance. The solver uses
a 4 mV minimum hysteresis for numerical stability and reports substitutions.
The [garage example stress bench](stress.py)
also accepts the first three through `sensitivity_design`. It takes an
efficiency only with `{"lmr36510a": "2"}`, because version 3 and later compute
their losses.

For a routed feed estimate, supply `board` as the generated KiCad PCB
`Path` and `stack` as a [Stackup](../../../tracecad/sim/route_resistance.py).
Specify each copper layer's depth and thickness in mm, resistivity in Ω·m
at the stated temperature, via plating in mm and relative uncertainty.

```python
from tracecad.circuits.garage.model import GarageSettings
from tracecad.circuits.garage.rmt import pulses
from tracecad.circuits.garage.sensitivity import Input, predict
from tracecad.cli import example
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

## Compare with captures

Before examining holdout measurements, choose channel mappings, limits,
timing offsets and separate calibration and holdout acquisition IDs.
Use `solver_prediction(design, settings, pulses(), inputs, channels, board=board)`
from [garage_predictions](../../../tracecad/circuits/garage/predictions.py) to bind
native vectors to the model, operating conditions and exact PCB bytes.
The board check verifies pad/net parity and the presence of routed copper;
it does not establish routing completeness or DRC compliance. Calculated
feed resistance must come from this PCB's U3.7 to U1.3 path.

Create a [GaragePlan](../../../tracecad/circuits/garage/correlation.py) with a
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
