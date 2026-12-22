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
