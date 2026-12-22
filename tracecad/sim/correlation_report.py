"""Compare declared captures to predictions without approving hardware."""

import hashlib
import math
from dataclasses import replace

from tracecad.sim.measurements import Capture, Plan, Prediction, import_csv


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
