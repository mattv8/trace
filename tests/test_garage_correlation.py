"""Synthetic-only tests; these fixtures are not hardware measurements."""

from dataclasses import replace

import pytest

from tracecad.circuits.garage.correlation import (
    CaptureDeclaration,
    GaragePlan,
    compare_garage,
    sample_prediction,
)
from tracecad.sim.measurements import (
    Channel,
    Limit,
    Metadata,
    Plan,
    Prediction,
    import_csv,
)


def test_samples_native_prediction_on_grid_without_extrapolation():
    raw = Prediction("a" * 64, "b" * 64, (0.0, 1.0, 2.0),
                     (("supply", (0.0, 2.0, 4.0)),),
                     (("supply", "V"),), (("scenario", "startup"),))
    sampled = sample_prediction(raw, (0.5, 1.5))
    assert sampled.time_s == (0.5, 1.5)
    assert sampled.signals == (("supply", (1.0, 3.0)),)
    with pytest.raises(ValueError, match="extrapolat"):
        sample_prediction(raw, (-0.1, 1.0))


def test_frozen_predictions_mappings_and_synthetic_capture_are_enforced():
    channel = Channel("ch1", "rail", "V", 0.01)
    plan = Plan("a" * 64, "b" * 64, (), ("holdout",), (("scenario", "startup"),),
                (Limit("rail", "V", 0.1),))
    raw = Prediction(plan.model_digest, plan.board_digest, (0.0, 1.0),
                     (("rail", (1.0, 2.0)),), (("rail", "V"),), plan.conditions)
    frozen = GaragePlan(plan, (CaptureDeclaration("holdout", (("supply", channel),), raw.digest),))
    metadata = Metadata("holdout", plan.board_digest, plan.model_digest, "synthetic fixture",
                        "test", "test", "test", "test", "test", "test", "test", "test",
                        True, plan.conditions, (channel,))
    capture = import_csv(b"time_s,ch1\n0,1\n1,2\n", metadata)
    with pytest.raises(ValueError, match="synthetic"):
        compare_garage(frozen, (capture,), {"holdout": raw}, expected_digest=frozen.digest)
    with pytest.raises(ValueError, match="frozen"):
        compare_garage(frozen, (), {"holdout": replace(raw, signals=(("rail", (2.0, 2.0)),))},
                       expected_digest=frozen.digest)
    changed = import_csv(capture.raw, replace(metadata, synthetic=False,
                                               channels=(replace(channel, uncertainty=0.02),)))
    with pytest.raises(ValueError, match="channels"):
        compare_garage(frozen, (changed,), {"holdout": raw}, expected_digest=frozen.digest)


def test_invalid_mapping_and_excessive_limits_rejected():
    channel = Channel("ch", "rail", "V", 0)
    with pytest.raises(ValueError, match="unsupported"):
        CaptureDeclaration("capture", (("unknown", channel),), "a" * 64)
    plan = Plan("a" * 64, "b" * 64, (), ("capture",), (("scenario", "startup"),),
                (Limit("rail", "V", 101),))
    with pytest.raises(ValueError, match="bound"):
        GaragePlan(plan, (CaptureDeclaration("capture", (("supply", channel),), "a" * 64),))


def synthetic_partitions():
    """Fake captures labeled non-synthetic solely to exercise the comparison path."""
    channel = Channel("ch", "current", "A", 0.0)
    plan = Plan("a" * 64, "b" * 64, ("cal",), ("hold",), (("scenario", "door"),),
                (Limit("current", "A", 0.1),))
    raw = Prediction(plan.model_digest, plan.board_digest, (0.0, 1.0, 2.0),
                     (("current", (0.0, 1.0, 2.0)),), (("current", "A"),), plan.conditions)
    declarations = tuple(CaptureDeclaration(capture_id, (("contact_current", channel),), raw.digest)
                         for capture_id in ("cal", "hold"))
    frozen = GaragePlan(plan, declarations)
    metadata = Metadata("cal", plan.board_digest, plan.model_digest, "fixture", "instrument",
                        "fixture", "assembly", "unit", "fixture", "fixture", "t1", "fixture",
                        False, plan.conditions, (channel,))
    captures = (
        import_csv(b"time_s,ch\n0,0\n1,1\n", metadata),
        import_csv(b"time_s,ch\n0,0\n1.5,1.5\n", replace(metadata, capture_id="hold", measured_at="t2")),
    )
    return frozen, captures, {"cal": raw, "hold": raw}


def test_two_partitions_compare_with_external_digest():
    frozen, captures, predictions = synthetic_partitions()
    result = compare_garage(frozen, captures, predictions, expected_digest=frozen.digest)
    assert result["status"] == "pass"
    assert result["approved"] is False
    assert result["origin_independence"] == "unverified"


def test_shifted_capture_and_replacement_plan_are_rejected():
    frozen, captures, predictions = synthetic_partitions()
    shifted = import_csv(captures[1].raw, replace(captures[1].metadata, time_offset_s=0.1))
    with pytest.raises(ValueError, match="offset"):
        compare_garage(frozen, (captures[0], shifted), predictions, expected_digest=frozen.digest)
    modified = replace(frozen, declarations=(frozen.declarations[0],
                                               replace(frozen.declarations[1], time_offset_s=0.1)))
    with pytest.raises(ValueError, match="digest"):
        compare_garage(modified, captures, predictions, expected_digest=frozen.digest)
    result = compare_garage(modified, (captures[0], shifted), predictions, expected_digest=modified.digest)
    assert result["garage_plan_digest"] == modified.digest
    with pytest.raises(TypeError, match="expected_digest"):
        compare_garage(frozen, captures, predictions)


def test_shared_acquisition_identity_is_rejected():
    frozen, captures, predictions = synthetic_partitions()
    shared = import_csv(captures[1].raw, replace(captures[1].metadata, measured_at="t1"))
    with pytest.raises(ValueError, match="acquisition"):
        compare_garage(frozen, (captures[0], shared), predictions, expected_digest=frozen.digest)


def test_declaration_rejects_duplicate_columns_and_nonfinite_offset():
    first = Channel("ch", "net1", "V", 0)
    second = Channel("ch", "net2", "V", 0)
    with pytest.raises(ValueError, match="column"):
        CaptureDeclaration("id", (("supply", first), ("handover", second)), "a" * 64)
    with pytest.raises(ValueError, match="offset"):
        CaptureDeclaration("id", (("supply", first),), "a" * 64, time_offset_s=float("nan"))
