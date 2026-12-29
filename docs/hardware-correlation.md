# Local hardware correlation

This is an offline comparison of supplied data, not a capture tool, calibration
procedure, qualification, electrical safety assessment, or engineering
approval. No prototype or real measurements are provided. A passing comparison
is not approval; `approved` is always false. Physical work requires independent
engineering review. Simulated and synthetic data are not measurements.

## Capture format

Import UTF-8 CSV bytes with a unique `time_s` column and exactly the explicitly
mapped signal columns. Values are SI volts (`V`), amperes (`A`), or binary
`logic` (0 or 1); there is no scaling, interpolation, filtering, or automatic
unit conversion. Times must be finite, nonnegative, and strictly increasing.
Inputs are limited to 8 MiB, 100,000 rows and 32 signals. Each channel maps a
unique CSV column to a unique net and records a nonnegative absolute instrument
uncertainty in that unit. Sampling and instrument identity are descriptive
records, not verified calibration certificates.

Metadata requires capture, assembly and unit IDs; lowercase SHA-256 board and
model digests; instrument name and identity; probe, calibration reference,
measurement time, reviewer and sampling description; exact applicability
conditions; and an explicit boolean synthetic marker. None of these assertions
are independently verified. Set `synthetic=True` for synthetic data; marking
data non-synthetic does not establish its provenance. Source is `scope`, `logic`,
`psu`, or `manual`. A fixed `time_offset_s` is the only transformation: it is added to
each time and recorded in metadata. Offset alignment must retain a strictly
increasing finite grid. The raw bytes remain in memory; callers manage local
storage and access. `raw_digest` is SHA-256 of the bytes. `digest` is SHA-256
of an 8-byte big-endian metadata length, canonical JSON metadata (UTF-8,
sorted keys, compact separators), and the raw bytes. These identify content;
they do not authenticate the instrument or establish chain of custody.

```python
from dataclasses import replace
from tracecad.sim.measurements import Channel, Metadata, import_csv, import_points

metadata = Metadata(
    capture_id="holdout-1",
    board_digest="b" * 64,  # replace with the actual board artifact digest
    model_digest="a" * 64,  # replace with the actual model artifact digest
    instrument="oscilloscope",
    instrument_id="serial-and-calibration-reference",
    sampling="1 sample/s",
    assembly_id="assembly-1",
    unit_id="unit-1",
    probe="probe-serial",
    calibration="calibration-record",
    measured_at="2026-01-01T00:00:00Z",
    reviewer="reviewer-identity",
    synthetic=True,  # example data are not physical measurements
    conditions=(("temperature", "25 C"), ("supply", "5 V")),
    channels=(Channel("CH1", "rail", "V", 0.05),),
    source="scope",
)
capture = import_csv(b"time_s,CH1\n0,5.0\n1,4.9\n", metadata)
# Manual points are rows in the same order as the mapped channels.
manual = import_points(((0.0, 5.0), (1.0, 4.9)), replace(metadata, source="manual"))
```

For manual observations, set `source="manual"` and describe the instrument,
identity and sampling appropriately. Manual imports generate CSV and undergo
the same validation; neither path opens files or contacts instruments.

## Predeclared comparison

Before observing holdout results, declare the exact model and board digests,
conditions, separate calibration and holdout IDs, units and positive
per-net absolute error limits. At least one holdout is required. The plan is an
immutable record, not proof of when it was declared; preserve it independently
before collecting or inspecting holdout data.

### Physical measurement protocols

These are starting points for a measurement plan, not observations or fixed
acceptance limits. Before collecting holdouts, record the board and model
revision, relevant schematic and test points, unit and assembly identities,
instrument and probe calibration, bandwidth, sampling, trigger, loading,
environment, supply and load conditions, alignment method, uncertainty budget,
predicted values and numerical error limits. Preserve the dated plan and the
predictions independently. Use at least three distinct physical units as
holdouts for each comparison, separate from all units used for calibration or
model fitting. Record every attempt, including missing, invalid and failed
results; do not replace a failure with a selected passing capture. Independent
engineering review is required before energizing or probing a board.

For each of the following, identify the exact signals, thresholds and time
windows in the plan. Capture the raw signals as well as derived values. Choose
thresholds, windows and limits for the particular design before the holdouts
are observed; none are prescribed by this guide.

1. **Brown-out pulse and restart:** capture the supply, output pulse and a
   firmware restart indicator on a common timebase. Declare edge polarity and
   thresholds for pulse start, pulse end, brown-out and restart. Compare the
   pulse duration and the delay from the declared brown-out event to restart
   against the prediction, with timing uncertainty and resolution.
2. **Rail decay:** capture rail voltage, enable voltage and supply current
   through the declared fade. Declare the fade profile, load, voltage
   thresholds, current convention and time window. Compare the time between
   rail and enable threshold crossings and the current waveform; retain
   captures where no crossing occurs as incomplete rather than estimating one.
3. **Supply insertion:** capture connector voltage and current from before
   connection through settling. Declare source impedance, connection method,
   load, trigger and peak window. Compare peak current and voltage waveform;
   include probe bandwidth and current-sensor uncertainty in the limits.
4. **TPS2116 switchover:** capture both inputs and output during each declared
   switchover direction. Declare input conditions, load, event and output
   threshold. Compare the time for which output is below that threshold; a
   missing or clipped interval is incomplete, not zero.
5. **Routed-net resistance and inductance:** identify the exact net, endpoints,
   return path, fixture, frequency or transient method and de-embedding
   procedure. Declare how voltage and current yield resistance and inductance,
   the predicted values, uncertainty and error limits. Include fixture and
   probe effects; preserve the underlying voltage and current measurements.

The pointwise `compare` API below does not calculate these derived metrics or
enforce the three-unit campaign rule. `campaign(plan, captures, predictions)`
in `tracecad.sim.correlation_report` wraps that comparison, retains its full
report, and requires at least three different holdout unit IDs, separate from
calibration unit IDs. For these checks, surrounding whitespace is ignored and
labels remain case-sensitive; original IDs and digests are unchanged. It also
flags identical complete holdout sample sets.
It requires a `CampaignDeclaration` containing the plan digest, prediction
digests indexed by capture ID, and expected derived metrics with units and
positive absolute error limits. Capture IDs and metric names are sorted in the
immutable declaration. Its `digest` is SHA-256 of the UTF-8 JSON dataclass
record with sorted keys and compact separators. Save the declaration and
predictions independently before taking holdout measurements; the digest
does not prove when they were declared.

Supply each holdout's derived metric value, matching unit, and nonnegative
absolute uncertainty. The report retains each supplied valid metric value,
including misses and results on synthetic captures. A metric passes only when
absolute error plus uncertainty is within its predeclared limit. Missing
declarations, predictions or metric values prevent completeness, and
mismatched digests, units or exceeded limits fail the report. For example,
using values from your own plan and calculations rather than a real capture
included here:

```python
from tracecad.sim.correlation_report import (
    CampaignDeclaration, MetricExpectation, MetricObservation, campaign,
)

declaration = CampaignDeclaration(
    plan.digest,
    tuple((capture_id, prediction.digest) for capture_id, prediction in predictions.items()),
    (MetricExpectation("duration", "s", expected_duration_s, allowed_error_s),),
)
# Preserve the declaration before measuring; these inputs come from your campaign.
observations = {
    capture_id: {"duration": MetricObservation(duration_s, "s", uncertainty_s)}
    for capture_id, duration_s, uncertainty_s in measured_durations
}
report = campaign(plan, captures, predictions, declaration, observations)
```

It cannot establish whether records are real or independent, detect altered
copies, verify derived metric calculations, or authenticate supplied values. An individual passing report
is not a completed physical campaign. Measurement provenance, independence,
and the time at which a plan was fixed still need external review.

### Derive timing and impedance separately

`tracecad.sim.measurements.metrics` provides calculations, not acceptance
checks. Supply values from your own predeclared window and preserve the raw
observations. The following uses names you must supply; it does not represent
an actual capture:

```python
from tracecad.sim.measurements.metrics import crossing, dc_resistance, ramp_inductance

start_bounds_s = crossing(
    start_times_s, start_values, start_threshold, "rising",
    signal_uncertainty=start_signal_uncertainty, time_uncertainty_s=clock_uncertainty_s,
)
end_bounds_s = crossing(
    end_times_s, end_values, end_threshold, "falling",
    signal_uncertainty=end_signal_uncertainty, time_uncertainty_s=clock_uncertainty_s,
)
duration_bounds_s = (end_bounds_s[0] - start_bounds_s[1], end_bounds_s[1] - start_bounds_s[0])
resistance_ohm = dc_resistance(steady_voltage_v, steady_current_a)
inductance_h = ramp_inductance(
    ramp_mean_voltage_v, ramp_start_current_a, ramp_end_current_a,
    ramp_start_s, ramp_end_s, resistance_ohm,
)
```

`crossing` accepts equal-length tuples of times and values, and returns the
two adjacent sample times expanded by the absolute time uncertainty. It
refuses missing, multiple or wrong-direction sampled transitions and any
sample whose signal uncertainty overlaps the threshold. It does not establish
what happened between samples; noise, bandwidth and unobserved crossings need
independent assessment. The caller must select the declared event window.
Subtracting two intervals as shown gives a conservative duration interval;
assess timebase correlation separately.

`dc_resistance` calculates signed V/I for a caller-verified steady DC
observation. `ramp_inductance` uses the mean voltage over a caller-verified
linear current ramp and the mean of its endpoint currents for
`(V - R*I) / (dI/dt)`. Use consistent voltage and current polarity and
de-embedded values. These functions do not verify steadiness or linearity,
propagate impedance uncertainties, or reject a negative calculated value:
retain and investigate it. They reject invalid numbers, zero DC current,
zero ramp current change and invalid ramp duration. Compare results and their
separately evaluated uncertainties against predeclared predictions and limits;
no calculation approves hardware.

```python
from tracecad.sim.correlation_report import compare
from tracecad.sim.measurements import Limit, Plan, Prediction

plan = Plan(
    model_digest="a" * 64,
    board_digest="b" * 64,
    calibration_ids=(),
    holdout_ids=("holdout-1",),
    conditions=(("temperature", "25 C"), ("supply", "5 V")),
    limits=(Limit("rail", "V", 0.2),),
)
prediction = Prediction(
    model_digest="a" * 64,
    board_digest="b" * 64,
    time_s=(0.0, 1.0),
    signals=(("rail", (5.0, 5.0)),),
    units=(("rail", "V"),),
    conditions=(("temperature", "25 C"), ("supply", "5 V")),
)
report = compare(plan, (capture,), {"holdout-1": prediction})
# This example is incomplete because capture metadata marks it synthetic.
```

Each prediction provides matching model and board digests, exact plan conditions,
an explicit time tuple, immutable pairs of nets and finite-valued signal tuples,
and one explicit unit per signal net. Units must match the corresponding plan
limit and captured channel; mismatched conditions or units fail before any
signal in that capture is scored. Predictions
are indexed by capture ID and their time tuple must equal the capture's aligned
grid exactly; the comparison does not extrapolate. The API cannot independently
verify that the declared prediction times, identities, units or values came
from the claimed simulation. The report includes a plan digest, prediction
digests, capture digests, capture unit IDs, and declared calibration and
holdout IDs. Plan and prediction digests are SHA-256 of their respective
UTF-8 JSON dataclass records with sorted keys and compact separators. These
digests identify records, not independent attestations. The report separates calibration and holdout
results and gives pointwise peak absolute residual and RMS; each net passes
only when peak plus the declared absolute instrument uncertainty is within its
limit. This conservative addition is not a full uncertainty budget.

Every declared capture and net is required. Missing captures, signals or
predictions and any synthetic capture make the comparison incomplete;
identity, conditions, unit, integrity, grid-length or limit mismatches fail
closed. The comparison rejects both a shared raw CSV digest and identical
complete parsed sample sets across calibration and holdout captures, even
when column order, decimal formatting, line endings, metadata or time offsets
differ. Parsed equality uses original unshifted finite time and all sample
vectors, with channel order ignored. It does not detect partial overlaps,
modified or resampled copies, related samples, or reuse during model fitting.
Independent data handling and review are required. Failure takes precedence
over incomplete. Conditions are exact
key/value matches, not a range or interpolation: conclusions apply only to the
declared board, model and conditions, and only to sampled points. No claim
extends to other devices, environments, transients between samples, or
production readiness. Do not use the result as an automatic approval gate.
