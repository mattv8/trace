"""Predeclared, non-qualifying comparison of garage predictions and captures."""

import hashlib
import json
import math
from bisect import bisect_left
from dataclasses import asdict, dataclass
from itertools import pairwise

from tracecad.sim.correlation_report import compare
from tracecad.sim.measurements import MAX_ROWS, Capture, Channel, Plan, Prediction

KINDS = {
    "supply": "V", "handover": "V", "en": "V", "gpio": "V",
    "contact": "V", "contact_current": "A", "converter_input_voltage": "V", "converter_input_current": "A",
    "converter_output_voltage": "V", "converter_output_current": "A",
}
MAX_LIMIT = {"V": 100.0, "A": 100.0, "logic": 1.0}


@dataclass(frozen=True)
class CaptureDeclaration:
    capture_id: str
    channels: tuple[tuple[str, Channel], ...]
    prediction_digest: str
    time_offset_s: float = 0.0

    def __post_init__(self) -> None:
        if not isinstance(self.capture_id, str) or not self.capture_id.strip():
            raise ValueError("invalid capture ID")
        if (not isinstance(self.prediction_digest, str) or len(self.prediction_digest) != 64
                or any(c not in "0123456789abcdef" for c in self.prediction_digest)):
            raise ValueError("invalid prediction digest")
        if (isinstance(self.time_offset_s, bool) or not isinstance(self.time_offset_s, (int, float))
                or not math.isfinite(self.time_offset_s)):
            raise ValueError("invalid time offset")
        if not isinstance(self.channels, tuple) or not self.channels:
            raise ValueError("channels must be a nonempty tuple")
        for entry in self.channels:
            if not isinstance(entry, tuple) or len(entry) != 2:
                raise ValueError("invalid channel mapping")
            kind, channel = entry
            if not isinstance(channel, Channel) or kind not in KINDS:
                raise ValueError("unsupported channel mapping")
            allowed = (KINDS[kind], "logic") if kind in ("en", "gpio", "contact") else (KINDS[kind],)
            if channel.unit not in allowed or channel.uncertainty > MAX_LIMIT[channel.unit]:
                raise ValueError("unsupported channel unit or uncertainty")
        if len({channel.net for _, channel in self.channels}) != len(self.channels):
            raise ValueError("duplicate channel net")
        if len({channel.column for _, channel in self.channels}) != len(self.channels):
            raise ValueError("duplicate channel column")


@dataclass(frozen=True)
class GaragePlan:
    plan: Plan
    declarations: tuple[CaptureDeclaration, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.plan, Plan) or not isinstance(self.declarations, tuple):
            raise TypeError("invalid plan")
        if not all(isinstance(item, CaptureDeclaration) for item in self.declarations):
            raise ValueError("invalid declaration")
        ids = self.plan.calibration_ids + self.plan.holdout_ids
        if len(self.declarations) != len(ids) or {d.capture_id for d in self.declarations} != set(ids):
            raise ValueError("declare every capture exactly once")
        limits = {limit.net: limit for limit in self.plan.limits}
        if any(limit.absolute > MAX_LIMIT[limit.unit] for limit in limits.values()):
            raise ValueError("limit exceeds supported bound")
        for declaration in self.declarations:
            channels = {channel.net: channel for _, channel in declaration.channels}
            if set(channels) != set(limits) or any(
                channels[net].unit != limit.unit for net, limit in limits.items()
            ):
                raise ValueError("channel mappings must match declared limits")

    @property
    def digest(self) -> str:
        body = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(body.encode()).hexdigest()


def sample_prediction(prediction: Prediction, grid: tuple[float, ...]) -> Prediction:
    """Linearly sample a native prediction; never extrapolate."""
    if not isinstance(prediction, Prediction) or not isinstance(grid, tuple) or not 1 <= len(grid) <= MAX_ROWS:
        raise ValueError("invalid prediction or grid")
    # Prediction validates finite, strictly increasing grid values.
    Prediction(prediction.model_digest, prediction.board_digest, grid, (), (), prediction.conditions)
    if grid[0] < prediction.time_s[0] or grid[-1] > prediction.time_s[-1]:
        raise ValueError("prediction extrapolation is not allowed")
    sampled = []
    units = dict(prediction.units)
    for net, values in prediction.signals:
        if units[net] == "logic" and any(value not in (0, 1) for value in values):
            raise ValueError("logic predictions must be binary")
        output = []
        for time in grid:
            index = bisect_left(prediction.time_s, time)
            if prediction.time_s[index] == time:
                output.append(values[index])
            else:
                left = index - 1
                if units[net] == "logic" and values[left] != values[index]:
                    raise ValueError("cannot interpolate a logic transition")
                fraction = (time - prediction.time_s[left]) / (prediction.time_s[index] - prediction.time_s[left])
                output.append(values[left] + fraction * (values[index] - values[left]))
        sampled.append((net, tuple(output)))
    return Prediction(prediction.model_digest, prediction.board_digest, grid, tuple(sampled),
                      prediction.units, prediction.conditions)


def compare_garage(
    frozen: GaragePlan, captures: tuple[Capture, ...], predictions: dict[str, Prediction], *, expected_digest: str
) -> dict:
    """Compare against predeclared native prediction digests and channel mappings."""
    if not isinstance(frozen, GaragePlan) or not isinstance(captures, tuple) or not isinstance(predictions, dict):
        raise TypeError("invalid comparison")
    if not isinstance(expected_digest, str) or expected_digest != frozen.digest:
        raise ValueError("garage plan digest mismatch")
    declarations = {item.capture_id: item for item in frozen.declarations}
    if set(predictions) != set(declarations):
        raise ValueError("predictions must match declared captures")
    for capture_id, prediction in predictions.items():
        if not isinstance(prediction, Prediction) or prediction.digest != declarations[capture_id].prediction_digest:
            raise ValueError("prediction differs from frozen declaration")
        if set(dict(prediction.signals)) != {channel.net for _, channel in declarations[capture_id].channels}:
            raise ValueError("prediction signals differ from declaration")
    sampled = {}
    acquisitions: dict[str, set[tuple[str, str, str, str]]] = {"calibration": set(), "holdout": set()}
    for capture in captures:
        if not isinstance(capture, Capture) or capture.metadata.capture_id not in declarations:
            raise ValueError("undeclared capture")
        declaration = declarations[capture.metadata.capture_id]
        if capture.metadata.channels != tuple(channel for _, channel in declaration.channels):
            raise ValueError("capture channels differ from declaration")
        if capture.metadata.time_offset_s != declaration.time_offset_s:
            raise ValueError("capture time offset differs from declaration")
        if capture.metadata.synthetic:
            raise ValueError("synthetic capture is not independent evidence")
        meta = capture.metadata
        group = "calibration" if meta.capture_id in frozen.plan.calibration_ids else "holdout"
        acquisitions[group].add((meta.instrument_id, meta.assembly_id, meta.unit_id, meta.measured_at))
        sampled[capture.metadata.capture_id] = sample_prediction(predictions[capture.metadata.capture_id], capture.time_s)
    if acquisitions["calibration"] & acquisitions["holdout"]:
        raise ValueError("calibration and holdout share acquisition identity")
    report = compare(frozen.plan, captures, sampled)
    report["comparison_scope"] = "pointwise_samples_only"
    report["scope_limitation"] = (
        "Only sampled instants are compared; no event timing or whole-transient conclusion is established."
    )
    report["prediction_origin"] = "unverified"
    report["sample_coverage"] = {
        capture.metadata.capture_id: {
            "samples": len(capture.time_s),
            "interval_s": (capture.time_s[0], capture.time_s[-1]),
            "max_gap_s": max((b - a for a, b in pairwise(capture.time_s)), default=None),
        }
        for capture in captures
    }
    report["origin_independence"] = "unverified"
    report["garage_plan_digest"] = frozen.digest
    report["native_prediction_digests"] = {
        item.capture_id: item.prediction_digest for item in frozen.declarations
    }
    return report
