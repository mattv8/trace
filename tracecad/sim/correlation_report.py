"""Compare declared captures to predictions without approving hardware."""

import hashlib
import json
import math
from dataclasses import asdict, dataclass, replace

from tracecad.sim.measurements import Capture, Plan, Prediction, import_csv


def _nonempty(value: str) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _finite(value: float) -> bool:
    try:
        return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
    except OverflowError:
        return False


def _sha256(value: str) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


@dataclass(frozen=True)
class MetricExpectation:
    name: str
    unit: str
    expected: float
    allowed_error: float

    def __post_init__(self) -> None:
        if (not _nonempty(self.name) or not _nonempty(self.unit) or not _finite(self.expected)
                or not _finite(self.allowed_error) or self.allowed_error <= 0):
            raise ValueError("invalid metric expectation")


@dataclass(frozen=True)
class MetricObservation:
    value: float
    unit: str
    uncertainty: float

    def __post_init__(self) -> None:
        if (not _finite(self.value) or not _nonempty(self.unit) or not _finite(self.uncertainty)
                or self.uncertainty < 0):
            raise ValueError("invalid metric observation")


@dataclass(frozen=True)
class CampaignDeclaration:
    plan_digest: str
    predictions: tuple[tuple[str, str], ...]
    metrics: tuple[MetricExpectation, ...]

    def __post_init__(self) -> None:
        if not _sha256(self.plan_digest) or not isinstance(self.predictions, tuple) or not isinstance(self.metrics, tuple):
            raise ValueError("invalid campaign declaration")
        for item in self.predictions:
            if not isinstance(item, tuple) or len(item) != 2 or not _nonempty(item[0]) or not _sha256(item[1]):
                raise ValueError("invalid prediction declaration")
        if (len({name for name, _ in self.predictions}) != len(self.predictions)
                or not all(isinstance(metric, MetricExpectation) for metric in self.metrics)
                or len({metric.name for metric in self.metrics}) != len(self.metrics)):
            raise ValueError("duplicate or invalid declarations")
        object.__setattr__(self, "predictions", tuple(sorted(self.predictions)))
        object.__setattr__(self, "metrics", tuple(sorted(self.metrics, key=lambda metric: metric.name)))

    @property
    def digest(self) -> str:
        data = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        return hashlib.sha256(data.encode("utf-8")).hexdigest()


def compare(plan: Plan, captures: tuple[Capture, ...], predictions: dict) -> dict:
    """Compare pointwise predictions on each capture's already-aligned grid."""
    if not isinstance(plan, Plan) or not isinstance(captures, tuple) or not isinstance(predictions, dict):
        raise TypeError("invalid comparison inputs")
    report = {
        "status": "incomplete",
        "approved": False,
        "calibration": {},
        "holdout": {},
        "model_digest": plan.model_digest,
        "board_digest": plan.board_digest,
        "conditions": plan.conditions,
        "plan_digest": plan.digest,
        "calibration_ids": plan.calibration_ids,
        "holdout_ids": plan.holdout_ids,
        "capture_digests": {},
        "capture_units": {},
        "prediction_digests": {},
        "issues": [],
    }
    errors: list[str] = []
    incomplete: list[str] = []
    declared = set(plan.calibration_ids + plan.holdout_ids)
    by_id: dict[str, Capture] = {}
    for capture in captures:
        if not isinstance(capture, Capture):
            raise TypeError("invalid capture")
        capture_id = capture.metadata.capture_id
        if capture_id in by_id:
            errors.append(f"duplicate capture: {capture_id}")
        by_id[capture_id] = capture
        if capture_id not in declared:
            errors.append(f"undeclared capture: {capture_id}")
    if set(predictions) - declared:
        errors.append("predictions contain undeclared captures")
    calibration_raw = {
        hashlib.sha256(by_id[capture_id].raw).hexdigest()
        for capture_id in plan.calibration_ids
        if capture_id in by_id and isinstance(by_id[capture_id].raw, bytes)
    }
    holdout_raw = {
        hashlib.sha256(by_id[capture_id].raw).hexdigest()
        for capture_id in plan.holdout_ids
        if capture_id in by_id and isinstance(by_id[capture_id].raw, bytes)
    }
    if calibration_raw & holdout_raw:
        errors.append("calibration and holdout share raw capture data")
    calibration_samples: set[tuple] = set()
    for capture_id in plan.calibration_ids + plan.holdout_ids:
        capture = by_id.get(capture_id)
        if capture is None:
            incomplete.append(f"missing capture: {capture_id}")
            continue
        meta = capture.metadata
        try:
            valid_capture = import_csv(capture.raw, meta) == capture
        except (ValueError, TypeError):
            valid_capture = False
        if not valid_capture:
            errors.append(f"capture integrity mismatch: {capture_id}")
            continue
        unshifted = import_csv(capture.raw, replace(meta, time_offset_s=0))
        samples = (unshifted.time_s, tuple(sorted(unshifted.values)))
        if capture_id in plan.calibration_ids:
            calibration_samples.add(samples)
        elif samples in calibration_samples:
            errors.append("calibration and holdout share parsed samples")
        report["capture_digests"][capture_id] = capture.digest
        report["capture_units"][capture_id] = meta.unit_id
        if meta.model_digest != plan.model_digest or meta.board_digest != plan.board_digest:
            errors.append(f"identity mismatch: {capture_id}")
            continue
        if dict(meta.conditions) != dict(plan.conditions):
            errors.append(f"conditions mismatch: {capture_id}")
            continue
        if meta.synthetic:
            incomplete.append(f"synthetic capture: {capture_id}")
        prediction = predictions.get(capture_id)
        if prediction is None:
            incomplete.append(f"missing predictions: {capture_id}")
            continue
        if not isinstance(prediction, Prediction):
            errors.append(f"invalid predictions: {capture_id}")
            continue
        report["prediction_digests"][capture_id] = prediction.digest
        if prediction.model_digest != plan.model_digest or prediction.board_digest != plan.board_digest:
            errors.append(f"prediction identity mismatch: {capture_id}")
            continue
        if dict(prediction.conditions) != dict(plan.conditions):
            errors.append(f"prediction conditions mismatch: {capture_id}")
            continue
        if prediction.time_s != capture.time_s:
            errors.append(f"prediction time grid mismatch: {capture_id}")
            continue
        signals = dict(prediction.signals)
        units = dict(prediction.units)
        channels = {channel.net: (channel, values) for channel, values in zip(meta.channels, capture.values, strict=True)}
        limits = {limit.net: limit for limit in plan.limits}
        if set(signals) - limits.keys():
            errors.append(f"undeclared prediction nets: {capture_id}")
            continue
        if any(
            unit != limits[net].unit or (net in channels and unit != channels[net][0].unit)
            for net, unit in units.items()
        ):
            errors.append(f"prediction unit mismatch: {capture_id}")
            continue
        if any(net in channels and channels[net][0].unit != limit.unit for net, limit in limits.items()):
            errors.append(f"capture unit mismatch: {capture_id}")
            continue
        group = "calibration" if capture_id in plan.calibration_ids else "holdout"
        results = report[group].setdefault(capture_id, {})
        for limit in plan.limits:
            if limit.net not in channels or limit.net not in signals:
                incomplete.append(f"missing net {limit.net}: {capture_id}")
                continue
            channel, measured = channels[limit.net]
            predicted = signals[limit.net]
            residuals = tuple(a - b for a, b in zip(measured, predicted, strict=True))
            if not all(math.isfinite(value) for value in residuals):
                errors.append(f"nonfinite residual for {limit.net}: {capture_id}")
                continue
            peak = max(map(abs, residuals))
            rms = math.hypot(*residuals) / math.sqrt(len(residuals))
            passed = peak + channel.uncertainty <= limit.absolute
            results[limit.net] = {
                "unit": limit.unit,
                "peak_abs": peak,
                "rms": rms,
                "uncertainty": channel.uncertainty,
                "limit": limit.absolute,
                "pass": passed,
            }
            if not passed:
                errors.append(f"limit exceeded for {limit.net}: {capture_id}")
    report["issues"] = errors + incomplete
    report["status"] = "fail" if errors else "incomplete" if incomplete else "pass"
    return report


def campaign(
    plan: Plan,
    captures: tuple[Capture, ...],
    predictions: dict,
    declaration: CampaignDeclaration | None = None,
    observations: dict | None = None,
) -> dict:
    """Apply the three-unit evidence requirement without changing pointwise comparison."""
    comparison = compare(plan, captures, predictions)
    issues = []
    errors = []
    if len(plan.holdout_ids) < 3:
        issues.append("at least three holdout captures are required")

    by_id = {capture.metadata.capture_id: capture for capture in captures}
    holdouts = [by_id[capture_id] for capture_id in plan.holdout_ids if capture_id in by_id]
    calibration = [by_id[capture_id] for capture_id in plan.calibration_ids if capture_id in by_id]
    holdout_units = [capture.metadata.unit_id.strip() for capture in holdouts]
    calibration_units = {capture.metadata.unit_id.strip() for capture in calibration}
    if len(set(holdout_units)) != len(holdout_units):
        issues.append("holdouts must use distinct units")
    if calibration_units.intersection(holdout_units):
        issues.append("calibration and holdout units must be separate")

    samples = set()
    for capture in holdouts:
        try:
            unshifted = import_csv(capture.raw, replace(capture.metadata, time_offset_s=0))
        except (ValueError, TypeError):
            continue
        signature = (unshifted.time_s, tuple(sorted(unshifted.values)))
        if signature in samples:
            issues.append("holdouts share parsed samples")
        samples.add(signature)
    metrics = {}
    supplied = {}
    if observations is None:
        observations = {}
    if not isinstance(observations, dict):
        errors.append("invalid metric observations")
        observations = {}
    for capture_id, entries in observations.items():
        if not _nonempty(capture_id) or not isinstance(entries, dict):
            errors.append("invalid metric observation group")
            continue
        supplied[capture_id] = {}
        for name, observation in entries.items():
            if not _nonempty(name) or not isinstance(observation, MetricObservation):
                errors.append(f"invalid metric observation: {capture_id}")
                continue
            supplied[capture_id][name] = asdict(observation)
    if set(observations) - set(plan.holdout_ids):
        errors.append("metric observations contain undeclared holdouts")
    if declaration is None:
        issues.append("missing campaign declaration")
    elif not isinstance(declaration, CampaignDeclaration):
        errors.append("invalid campaign declaration")
    else:
        if declaration.plan_digest != plan.digest:
            errors.append("campaign plan digest mismatch")
        declared_predictions = dict(declaration.predictions)
        ids = set(plan.calibration_ids + plan.holdout_ids)
        if set(declared_predictions) - ids:
            errors.append("undeclared prediction identities in campaign declaration")
        if ids - set(declared_predictions):
            issues.append("missing predeclared predictions")
        for capture_id, predicted_digest in declared_predictions.items():
            prediction = predictions.get(capture_id)
            if isinstance(prediction, Prediction) and prediction.digest != predicted_digest:
                errors.append(f"predeclared prediction mismatch: {capture_id}")
        if not declaration.metrics:
            issues.append("missing predeclared metrics")
        expected = {metric.name: metric for metric in declaration.metrics}
        for capture_id in plan.holdout_ids:
            entries = observations.get(capture_id, {})
            if not isinstance(entries, dict):
                errors.append(f"invalid metric observations: {capture_id}")
                continue
            if set(entries) - expected.keys():
                errors.append(f"undeclared metrics: {capture_id}")
            results = metrics.setdefault(capture_id, {})
            for name, metric in expected.items():
                observation = entries.get(name)
                if observation is None:
                    issues.append(f"missing metric {name}: {capture_id}")
                    continue
                if not isinstance(observation, MetricObservation):
                    errors.append(f"invalid metric {name}: {capture_id}")
                    continue
                result = {
                    "value": observation.value, "unit": observation.unit, "uncertainty": observation.uncertainty,
                    "expected": metric.expected, "expected_unit": metric.unit, "allowed_error": metric.allowed_error,
                }
                results[name] = result
                if observation.unit != metric.unit:
                    errors.append(f"metric unit mismatch for {name}: {capture_id}")
                    result["pass"] = False
                    continue
                error = abs(observation.value - metric.expected)
                passed = math.isfinite(error) and error + observation.uncertainty <= metric.allowed_error
                result["pass"] = passed
                if not passed:
                    errors.append(f"metric limit exceeded for {name}: {capture_id}")
    status = comparison["status"]
    if errors:
        status = "fail"
    elif issues and status != "fail":
        status = "incomplete"
    return {
        "status": status, "approved": False, "issues": errors + issues, "comparison": comparison,
        "declaration": asdict(declaration) if isinstance(declaration, CampaignDeclaration) else None,
        "declaration_digest": declaration.digest if isinstance(declaration, CampaignDeclaration) else None,
        "metrics": metrics, "observations": supplied,
    }
