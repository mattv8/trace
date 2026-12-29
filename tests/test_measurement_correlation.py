import json
from dataclasses import FrozenInstanceError, replace

import pytest

from tracecad.sim.correlation_report import (
    CampaignDeclaration,
    MetricExpectation,
    MetricObservation,
    campaign,
    compare,
)
from tracecad.sim.measurements import (
    Channel,
    Limit,
    Metadata,
    Plan,
    Prediction,
    import_csv,
    import_points,
)


def metadata(capture_id="holdout", **changes):
    values = {
        "capture_id": capture_id,
        "board_digest": "b" * 64,
        "model_digest": "a" * 64,
        "instrument": "scope",
        "instrument_id": "serial",
        "sampling": "1 Hz",
        "assembly_id": "assembly-1",
        "unit_id": "unit-1",
        "probe": "probe-1",
        "calibration": "calibration-1",
        "measured_at": "2026-01-01T00:00:00Z",
        "reviewer": "reviewer",
        "synthetic": False,
        "conditions": (("temperature", "25 C"),),
        "channels": (Channel("ch1", "out", "V", 0.1),),
    }
    return Metadata(**(values | changes))


def plan():
    return Plan(
        model_digest="a" * 64,
        board_digest="b" * 64,
        calibration_ids=("cal",),
        holdout_ids=("holdout",),
        conditions=(("temperature", "25 C"),),
        limits=(Limit("out", "V", 0.3),),
    )


def prediction(values=(1,), times=(0,), **changes):
    fields = {
        "model_digest": "a" * 64,
        "board_digest": "b" * 64,
        "time_s": times,
        "signals": (("out", values),),
        "units": (("out", "V"),),
        "conditions": (("temperature", "25 C"),),
    }
    return Prediction(**(fields | changes))


def test_import_preserves_raw_metadata_and_fixed_time_offset():
    raw = b"time_s,ch1\n0,1\n1,2\n"
    cap = import_csv(raw, metadata(time_offset_s=0.5))
    assert cap.raw == raw
    assert cap.time_s == (0.5, 1.5)
    assert cap.values == ((1.0, 2.0),)
    assert len(cap.raw_digest) == len(cap.digest) == 64
    assert import_csv(raw, metadata()).digest != cap.digest
    with pytest.raises(FrozenInstanceError):
        cap.raw = b""


def test_manual_points_use_canonical_csv():
    cap = import_points(((0, 1), (1, 2)), metadata())
    assert import_csv(cap.raw, cap.metadata) == cap


@pytest.mark.parametrize(
    "raw",
    [
        b"time_s,ch1,ch1\n0,1,2\n",
        b"time_s,ch1\n0,nan\n",
        b"time_s,ch1\n1,1\n1,2\n",
        b"time_s,ch1\n-1,1\n",
        b"time_s,ch1,extra\n0,1,2\n",
        b"time_s,ch1\n",
        b"\xff",
    ],
)
def test_invalid_csv_is_rejected(raw):
    with pytest.raises(ValueError):
        import_csv(raw, metadata())


def test_logic_values_are_binary():
    meta = metadata(channels=(Channel("ch1", "out", "logic", 0),))
    with pytest.raises(ValueError):
        import_csv(b"time_s,ch1\n0,0.5\n", meta)


def test_report_separates_calibration_and_holdout_with_uncertainty():
    cal = import_csv(b"time_s,ch1\n0,1.05\n1,2.05\n", metadata("cal", unit_id="unit-cal"))
    holdout = import_csv(b"time_s,ch1\n0,1\n1,2\n", metadata())
    report = compare(plan(), (cal, holdout), {
        "cal": prediction((1.15, 2.05), (0, 1)),
        "holdout": prediction((1.2, 2.0), (0, 1)),
    })
    assert report["status"] == "pass"
    assert report["calibration"]["cal"]["out"]["peak_abs"] == pytest.approx(0.1)
    assert report["holdout"]["holdout"]["out"]["rms"] == pytest.approx(0.2 / 2**0.5)
    assert report["capture_digests"]["holdout"] == holdout.digest
    assert report["capture_units"] == {"cal": "unit-cal", "holdout": "unit-1"}
    assert report["calibration_ids"] == ("cal",)
    assert report["holdout_ids"] == ("holdout",)
    assert report["plan_digest"] == plan().digest
    assert report["prediction_digests"]["holdout"] == prediction((1.2, 2.0), (0, 1)).digest
    assert report["approved"] is False


def test_missing_or_synthetic_is_incomplete():
    cap = import_csv(b"time_s,ch1\n0,1\n", metadata(synthetic=True))
    assert compare(plan(), (cap,), {"holdout": prediction()})["status"] == "incomplete"
    assert compare(plan(), (), {})["status"] == "incomplete"


def test_campaign_requires_distinct_holdouts_and_keeps_comparison():
    cap = import_csv(b"time_s,ch1\n0,1\n", metadata())
    report = campaign(plan(), (cap,), {"holdout": prediction()})
    assert report["status"] == "incomplete"
    assert report["comparison"]["holdout"]["holdout"]["out"]["pass"]
    assert report["approved"] is False


def test_campaign_rejects_reused_units_and_samples():
    declared = replace(plan(), calibration_ids=(), holdout_ids=("one", "two", "three"))
    captures = tuple(
        import_csv(b"time_s,ch1\n0,1\n", metadata(name, unit_id=unit))
        for name, unit in (("one", "a"), ("two", "b"), ("three", "a"))
    )
    report = campaign(declared, captures, {name: prediction() for name in declared.holdout_ids})
    assert report["status"] == "incomplete"
    assert "holdouts must use distinct units" in report["issues"]
    assert "holdouts share parsed samples" in report["issues"]


def test_campaign_preserves_failure_and_synthetic_incompleteness():
    declared = replace(plan(), calibration_ids=(), holdout_ids=("one", "two", "three"))
    captures = tuple(
        import_csv(f"time_s,ch1\n0,{value}\n".encode(), metadata(name, unit_id=name, synthetic=name == "two"))
        for name, value in (("one", 1), ("two", 2), ("three", 3))
    )
    report = campaign(declared, captures, {name: prediction() for name in declared.holdout_ids})
    assert report["status"] == "fail"
    assert report["comparison"]["holdout"]["three"]["out"]["pass"] is False
    assert "synthetic capture: two" in report["comparison"]["issues"]


def test_campaign_accepts_three_distinct_declared_units_without_approval():
    declared = replace(plan(), calibration_ids=(), holdout_ids=("one", "two", "three"))
    captures = tuple(
        import_csv(f"time_s,ch1\n0,{value}\n".encode(), metadata(name, unit_id=name))
        for name, value in (("one", 1), ("two", 2), ("three", 3))
    )
    predictions = {name: prediction((value,)) for name, value in (("one", 1), ("two", 2), ("three", 3))}
    declaration = CampaignDeclaration(
        declared.digest, tuple((name, pred.digest) for name, pred in predictions.items()),
        (MetricExpectation("duration", "s", 10, 1),),
    )
    observations = {name: {"duration": MetricObservation(10, "s", 0.1)} for name in predictions}
    report = campaign(declared, captures, predictions, declaration, observations)
    assert report["status"] == "pass"
    assert report["approved"] is False


@pytest.mark.parametrize(
    ("units", "expected_issue"),
    [
        (("cal", "A12", " A12", "A12 "), "holdouts must use distinct units"),
        ((" A12 ", "A12", "B", "C"), "calibration and holdout units must be separate"),
        (("cal", "A12", "a12", "B"), None),
    ],
)
def test_campaign_compares_trimmed_unit_ids_without_changing_records(units, expected_issue):
    declared = replace(plan(), calibration_ids=("cal",), holdout_ids=("one", "two", "three"))
    names = ("cal", "one", "two", "three")
    captures = tuple(
        import_csv(f"time_s,ch1\n0,{value}\n".encode(), metadata(name, unit_id=unit))
        for value, (name, unit) in enumerate(zip(names, units), 1)
    )
    predictions = {name: prediction((value,)) for value, name in enumerate(names, 1)}
    declaration = CampaignDeclaration(
        declared.digest, tuple((name, pred.digest) for name, pred in predictions.items()),
        (MetricExpectation("duration", "s", 10, 1),),
    )
    observations = {name: {"duration": MetricObservation(10, "s", 0.1)} for name in declared.holdout_ids}
    digests = tuple(capture.digest for capture in captures)

    report = campaign(declared, captures, predictions, declaration, observations)

    assert report["status"] == ("incomplete" if expected_issue else "pass")
    if expected_issue:
        assert expected_issue in report["issues"]
    assert tuple(capture.metadata.unit_id for capture in captures) == units
    assert tuple(capture.digest for capture in captures) == digests


def test_campaign_declares_predictions_and_scores_all_holdout_metrics():
    declared = replace(plan(), calibration_ids=(), holdout_ids=("one", "two", "three"))
    predictions = {name: prediction((value,)) for name, value in (("one", 1), ("two", 2), ("three", 3))}
    declaration = CampaignDeclaration(
        declared.digest, tuple((name, pred.digest) for name, pred in reversed(list(predictions.items()))),
        (MetricExpectation("duration", "s", 10, 1),),
    )
    assert declaration.predictions == tuple(sorted((name, pred.digest) for name, pred in predictions.items()))
    assert len(declaration.digest) == 64
    with pytest.raises(FrozenInstanceError):
        declaration.plan_digest = "a" * 64
    captures = tuple(import_csv(f"time_s,ch1\n0,{n}\n".encode(), metadata(name, unit_id=name))
                     for name, n in (("one", 1), ("two", 2), ("three", 3)))
    observations = {
        "one": {"duration": MetricObservation(10, "s", 0.1)},
        "two": {"duration": MetricObservation(12, "s", 0.1)},
        "three": {"duration": MetricObservation(10, "s", 0.1)},
    }
    report = campaign(declared, captures, predictions, declaration, observations)
    assert report["status"] == "fail"
    assert report["declaration_digest"] == declaration.digest
    assert report["metrics"]["two"]["duration"]["pass"] is False
    assert report["metrics"]["three"]["duration"]["pass"] is True
    assert report["approved"] is False
    json.dumps(report, allow_nan=False)


def test_campaign_missing_and_mismatched_declarations_fail_closed():
    declared = replace(plan(), calibration_ids=(), holdout_ids=("one", "two", "three"))
    predictions = {name: prediction((n,)) for name, n in (("one", 1), ("two", 2), ("three", 3))}
    captures = tuple(import_csv(f"time_s,ch1\n0,{n}\n".encode(), metadata(name, unit_id=name))
                     for name, n in (("one", 1), ("two", 2), ("three", 3)))
    declaration = CampaignDeclaration(declared.digest, tuple((k, v.digest) for k, v in predictions.items()),
                                      (MetricExpectation("duration", "s", 10, 1),))
    observations = {name: {"duration": MetricObservation(10, "s", 0.1)} for name in predictions}
    undeclared = campaign(declared, captures, predictions, None, observations)
    assert undeclared["status"] == "incomplete"
    assert undeclared["observations"]["one"]["duration"]["value"] == 10
    assert campaign(declared, captures, predictions, declaration, {})["status"] == "incomplete"
    changed = predictions | {"one": prediction((9,))}
    assert campaign(declared, captures, changed, declaration, observations)["status"] == "fail"
    assert campaign(replace(declared, board_digest="c" * 64), captures, predictions,
                    declaration, observations)["status"] == "fail"
    observations["one"] = {"duration": MetricObservation(10, "V", 0.1)}
    assert campaign(declared, captures, predictions, declaration, observations)["status"] == "fail"


def test_campaign_declaration_digest_and_validation():
    metrics = (MetricExpectation("z", "ohm", 2, 0.1), MetricExpectation("a", "s", 3, 0.2))
    digests = (("z", "a" * 64), ("a", "b" * 64))
    first = CampaignDeclaration(plan().digest, digests, metrics)
    assert first.digest == CampaignDeclaration(plan().digest, tuple(reversed(digests)), tuple(reversed(metrics))).digest
    assert first.digest != replace(first, metrics=(MetricExpectation("a", "s", 3, 0.3), metrics[0])).digest
    for args in (("", "s", 1, 1), ("x", "", 1, 1), ("x", "s", float("nan"), 1),
                 ("x", "s", 1, 0), ("x", "s", 1, float("inf"))):
        with pytest.raises(ValueError):
            MetricExpectation(*args)
    for args in ((float("inf"), "s", 0), (1, "s", -1), (1, "", 0)):
        with pytest.raises(ValueError):
            MetricObservation(*args)
    with pytest.raises(ValueError):
        CampaignDeclaration(plan().digest, (digests[0], digests[0]), metrics)
    with pytest.raises(ValueError):
        CampaignDeclaration(plan().digest, digests, (metrics[0], metrics[0]))


def test_missing_predeclared_prediction_remains_incomplete():
    declared = replace(plan(), calibration_ids=(), holdout_ids=("one", "two", "three"))
    predictions = {name: prediction((n,)) for name, n in (("one", 1), ("two", 2), ("three", 3))}
    captures = tuple(import_csv(f"time_s,ch1\n0,{n}\n".encode(), metadata(name, unit_id=name))
                     for name, n in (("one", 1), ("two", 2), ("three", 3)))
    declaration = CampaignDeclaration(
        declared.digest, (("one", predictions["one"].digest), ("two", predictions["two"].digest)),
        (MetricExpectation("duration", "s", 10, 1),),
    )
    observations = {name: {"duration": MetricObservation(10, "s", 0)} for name in predictions}
    report = campaign(declared, captures, predictions, declaration, observations)
    assert report["status"] == "incomplete"
    assert "missing predeclared predictions" in report["issues"]


def test_limits_identity_conditions_and_grid_fail_closed():
    cap = import_csv(b"time_s,ch1\n0,1\n", metadata())
    assert compare(plan(), (cap,), {"holdout": prediction((1.25,))})["status"] == "fail"
    assert compare(replace(plan(), board_digest="c" * 64), (cap,), {})["status"] == "fail"
    assert compare(replace(plan(), conditions=(("temperature", "90 C"),)), (cap,), {})["status"] == "fail"
    assert compare(plan(), (cap,), {"holdout": prediction((1, 2), (0, 1))})["status"] == "fail"


def test_capture_integrity_and_units_are_checked():
    cap = import_csv(b"time_s,ch1\n0,1\n", metadata())
    forged = replace(cap, values=((2.0,),))
    assert compare(plan(), (forged,), {"holdout": prediction((2,))})["status"] == "fail"
    wrong_unit = replace(plan(), limits=(Limit("out", "A", 1),))
    assert compare(wrong_unit, (cap,), {"holdout": prediction()})["status"] == "fail"


def test_rejects_invalid_limits_and_metadata():
    with pytest.raises(ValueError):
        Limit("out", "V", float("nan"))
    with pytest.raises(ValueError):
        metadata(board_digest="not-a-digest")
    with pytest.raises(ValueError):
        replace(plan(), holdout_ids=("cal",))
    with pytest.raises(ValueError):
        metadata(conditions=(("temperature", "25 C"), ("temperature", "30 C")))


def test_import_limits_and_offset_precision():
    with pytest.raises(ValueError):
        import_csv(b"x" * (8 * 1024 * 1024 + 1), metadata())
    with pytest.raises(ValueError):
        import_csv(b"time_s,ch1\n0,1\n1,2\n", metadata(time_offset_s=1e30))
    with pytest.raises(ValueError):
        metadata(channels=tuple(Channel(f"c{i}", f"n{i}", "V", 0) for i in range(33)))


def test_missing_prediction_and_undeclared_capture():
    cap = import_csv(b"time_s,ch1\n0,1\n", metadata())
    assert compare(plan(), (cap,), {})["status"] == "incomplete"
    extra = import_csv(b"time_s,ch1\n0,1\n", metadata("extra"))
    assert compare(plan(), (cap, extra), {"holdout": prediction()})["status"] == "fail"


def test_identical_raw_capture_cannot_cross_calibration_and_holdout():
    raw = b"time_s,ch1\n0,1\n"
    cal = import_csv(raw, metadata("cal"))
    holdout = import_csv(raw, metadata())
    report = compare(plan(), (cal, holdout), {
        "cal": prediction(),
        "holdout": prediction(),
    })
    assert report["status"] == "fail"
    assert any("share raw capture" in issue for issue in report["issues"])


def test_reformatted_reordered_unshifted_samples_cannot_cross_partitions():
    channels = (Channel("ch1", "out", "V", 0.1), Channel("ch2", "aux", "A", 0.1))
    cal = import_csv(
        b"time_s,ch1,ch2\n0,1,3\n1,2,4\n",
        metadata("cal", channels=channels),
    )
    holdout = import_csv(
        b"ch2,time_s,ch1\r\n3.0,0.00,1.000\r\n4.0,1.00,2.000\r\n",
        metadata(channels=tuple(reversed(channels)), time_offset_s=0.25),
    )
    report = compare(plan(), (cal, holdout), {
        "cal": prediction((1, 2), (0, 1)),
        "holdout": prediction((1, 2), (0.25, 1.25)),
    })
    assert report["status"] == "fail"
    assert any("share parsed samples" in issue for issue in report["issues"])


@pytest.mark.parametrize("field", ["assembly_id", "unit_id", "probe", "calibration", "measured_at", "reviewer"])
def test_required_provenance_fields_are_nonempty(field):
    with pytest.raises(ValueError):
        metadata(**{field: "  "})


def test_synthetic_marker_is_required_and_boolean():
    with pytest.raises(TypeError):
        Metadata(
            capture_id="c", board_digest="b" * 64, model_digest="a" * 64,
            instrument="scope", instrument_id="serial", sampling="1 Hz",
            assembly_id="a", unit_id="u", probe="p", calibration="c",
            measured_at="date", reviewer="reviewer",
            conditions=(("x", "y"),), channels=(Channel("c", "n", "V", 0),),
        )
    with pytest.raises(ValueError):
        metadata(synthetic=None)


def test_prediction_identity_and_same_length_misaligned_times_fail():
    cap = import_csv(b"time_s,ch1\n0,1\n1,2\n", metadata())
    for pred, reason in (
        (prediction((1, 2), (0.1, 1.1)), "time grid mismatch"),
        (prediction((1, 2), (0, 1), model_digest="c" * 64), "prediction identity mismatch"),
        (prediction((1, 2), (0, 1), board_digest="d" * 64), "prediction identity mismatch"),
    ):
        report = compare(plan(), (cap,), {"holdout": pred})
        assert report["status"] == "fail"
        assert any(reason in issue for issue in report["issues"])


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"units": (("out", "A"),)}, "prediction unit mismatch"),
        ({"conditions": (("temperature", "90 C"),)}, "prediction conditions mismatch"),
    ],
)
def test_prediction_units_and_conditions_fail_before_scoring(changes, reason):
    cap = import_csv(b"time_s,ch1\n0,1\n", metadata())
    report = compare(plan(), (cap,), {"holdout": prediction(**changes)})
    assert report["status"] == "fail"
    assert any(reason in issue for issue in report["issues"])
    assert "holdout" not in report["holdout"]


def test_prediction_units_must_cover_exactly_the_signal_nets():
    for units in ((), (("other", "V"),), (("out", "V"), ("out", "A"))):
        with pytest.raises(ValueError):
            prediction(units=units)


def test_any_prediction_unit_mismatch_prevents_all_scoring():
    channels = (Channel("ch1", "out", "V", 0.1), Channel("ch2", "aux", "A", 0.1))
    cap = import_csv(b"time_s,ch1,ch2\n0,1,2\n", metadata(channels=channels))
    comparison_plan = replace(plan(), limits=(*plan().limits, Limit("aux", "A", 0.3)))
    pred = prediction(signals=(("out", (1,)), ("aux", (2,))), units=(("out", "V"), ("aux", "V")))
    report = compare(comparison_plan, (cap,), {"holdout": pred})
    assert report["status"] == "fail"
    assert not report["holdout"]


def test_prediction_is_immutable_and_validated():
    pred = prediction()
    with pytest.raises(FrozenInstanceError):
        pred.time_s = (1,)
    with pytest.raises(ValueError):
        prediction(signals=(("out", (1,)), ("out", (2,))))
    with pytest.raises(ValueError):
        prediction(times=(0, 1), values=(1,))
    with pytest.raises(ValueError):
        prediction(times=(0, float("nan")), values=(1, 2))


def test_plan_and_prediction_digests_change_with_content():
    assert plan().digest != replace(plan(), holdout_ids=("other",)).digest
    assert prediction().digest != prediction((2,)).digest
