import pytest

from tracecad.cli import example
from tracecad.firmware.inventory import inventory
from tracecad.firmware.ledger import Ledger
from tracecad.firmware.qualification import (
    circuit_digest,
    digest,
    evaluate,
    record_exception,
)
from tracecad.store import Store

REV = "a" * 32
IMAGE = "b" * 64
DESIGN = {"name": "board", "components": [
    {"ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"11": "signal"},
     "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "11"}, "source": "https://example.com/mcu"}}
]}
SCENARIO = {"id": "functional", "end_ns": 100, "checks": [{"kind": "level"}]}


@pytest.fixture
def ledger(tmp_path):
    return Ledger(tmp_path / "lab")


def setup(ledger):
    ledger.assign(REV, "U1", "esp32-mini-1-n4", IMAGE)
    ledger.save_scenario(REV, "U1", SCENARIO)


def run(ledger, status, scenario=SCENARIO, kind="qualification"):
    ledger.save_scenario(REV, "U1", scenario)
    item = ledger.enqueue(REV, digest(DESIGN), "U1", scenario["id"], kind, "local")
    assert ledger.claim("local")["id"] == item["id"]
    ledger.finish(item["id"], status, [{"status": status}], "engine")


def result(ledger):
    return evaluate(DESIGN, REV, ledger.snapshot(REV))


def test_missing_coverage_requires_scoped_exception(ledger):
    setup(ledger)
    before = result(ledger)
    assert before["status"] == "blocked"
    assert before["rows"][0]["status"] == "missing"
    assert before["rows"][0]["can_except"]
    after = record_exception(ledger, DESIGN, REV, "U1", "functional", "hardware",
                             "bench verified", "owner", before["fingerprint"])
    assert after["status"] == "exception"
    assert after["rows"][0]["exception"]["actor"] == "owner"


def test_failure_survives_changed_scenario_and_error(ledger):
    setup(ledger)
    run(ledger, "fail")
    changed = {**SCENARIO, "end_ns": 200}
    run(ledger, "error", changed)
    outcome = result(ledger)
    assert outcome["status"] == "blocked"
    assert any(row["status"] == "fail" for row in outcome["rows"])
    with pytest.raises(ValueError):
        record_exception(ledger, DESIGN, REV, "U1", "functional", "risk",
                         "accepted", "owner", outcome["fingerprint"])


def test_only_identical_pass_clears_failure(ledger):
    setup(ledger)
    run(ledger, "fail")
    run(ledger, "pass", {**SCENARIO, "end_ns": 200})
    assert result(ledger)["status"] == "blocked"
    run(ledger, "pass")
    assert result(ledger)["status"] == "pass"


@pytest.mark.parametrize("status", ["fail", "error", "queued"])
def test_failed_errored_or_pending_runs_cannot_be_excepted(ledger, status):
    setup(ledger)
    if status == "queued":
        ledger.enqueue(REV, digest(DESIGN), "U1", "functional", "qualification", "local")
    else:
        run(ledger, status)
    before = result(ledger)
    assert not before["rows"][0]["can_except"]
    with pytest.raises(ValueError):
        record_exception(ledger, DESIGN, REV, "U1", "functional", "risk",
                         "accepted", "owner", before["fingerprint"])


def test_stale_and_invalid_exceptions_are_rejected(ledger):
    setup(ledger)
    before = result(ledger)
    for kind, reason, actor, expected in [
        ("risk", "reason", "owner", "0" * 64),
        ("other", "reason", "owner", before["fingerprint"]),
        ("risk", " ", "owner", before["fingerprint"]),
        ("risk", "reason", "", before["fingerprint"]),
    ]:
        with pytest.raises(ValueError):
            record_exception(ledger, DESIGN, REV, "U1", "functional", kind, reason, actor, expected)
    assert not ledger.snapshot(REV)["exceptions"]


def test_experiments_cannot_qualify(ledger):
    setup(ledger)
    run(ledger, "pass", kind="experiment")
    assert result(ledger)["status"] == "blocked"


def test_no_mcu_is_not_applicable(ledger):
    assert evaluate({"components": []}, REV, ledger.snapshot(REV))["status"] == "not-applicable"


def test_missing_image_and_inventory_issues_cannot_be_excepted(ledger):
    assert not result(ledger)["rows"][0]["can_except"]
    ledger.assign(REV, "U1", "unsupported", IMAGE)
    assert not result(ledger)["rows"][0]["can_except"]
    unknown = {"components": [{"ref": "U2", "mpn": "unreviewed"}]}
    ledger.assign(REV, "U2", "unsupported", IMAGE)
    assert not evaluate(unknown, REV, ledger.snapshot(REV))["rows"][0]["can_except"]


def test_unknown_exception_is_invalidated_by_new_failure(ledger):
    setup(ledger)
    run(ledger, "unknown")
    before = result(ledger)
    assert before["rows"][0]["can_except"]
    record_exception(ledger, DESIGN, REV, "U1", "functional", "risk",
                     "documented risk", "owner", before["fingerprint"])
    run(ledger, "fail")
    assert result(ledger)["rows"][0]["status"] == "fail"


def test_failure_cleared_only_by_passing_retest_of_corrected_firmware(ledger):
    setup(ledger)
    run(ledger, "fail")
    ledger.assign(REV, "U1", "esp32-mini-1-n4", "c" * 64)
    assert result(ledger)["status"] == "blocked"
    run(ledger, "pass")
    outcome = result(ledger)
    assert outcome["status"] == "pass"


def test_empty_passing_checks_cannot_clear_failure(ledger):
    setup(ledger)
    run(ledger, "fail")
    item = ledger.enqueue(REV, digest(DESIGN), "U1", "functional", "qualification", "local")
    ledger.claim("local")
    ledger.finish(item["id"], "pass", [], "engine")
    assert result(ledger)["rows"][0]["status"] == "fail"


def test_pending_older_run_prevents_exception_after_later_run_finishes(ledger):
    setup(ledger)
    ledger.enqueue(REV, digest(DESIGN), "U1", "functional", "qualification", "hosted")
    run(ledger, "unknown")
    outcome = result(ledger)
    assert not outcome["rows"][0]["can_except"]
    with pytest.raises(ValueError):
        record_exception(ledger, DESIGN, REV, "U1", "functional", "risk",
                         "reason", "owner", outcome["fingerprint"])


def test_earlier_queued_attempt_started_after_failure_is_a_retest(ledger):
    setup(ledger)
    retest = ledger.enqueue(REV, digest(DESIGN), "U1", "functional", "qualification", "hosted")
    failed = ledger.enqueue(REV, digest(DESIGN), "U1", "functional", "qualification", "local")
    ledger.claim("local")
    ledger.finish(failed["id"], "fail", [{"status": "fail"}], "engine")
    ledger.claim("hosted")
    ledger.finish(retest["id"], "pass", [{"status": "pass"}], "engine")
    assert result(ledger)["status"] == "pass"


def test_exception_receipt_records_image_and_timestamp(ledger):
    setup(ledger)
    before = result(ledger)
    after = record_exception(ledger, DESIGN, REV, "U1", "functional", "risk",
                             "reason", "owner", before["fingerprint"])
    receipt = after["rows"][0]["exception"]
    assert receipt["image"] == IMAGE
    assert receipt["actor"] == "owner"
    assert receipt["reason"] == "reason"
    assert receipt["timestamp"]


def test_restored_identical_store_design_retains_failure(tmp_path):
    store = Store(tmp_path / "store")
    fixture = example("garage-controller")
    fixture["components"][0]["mcu"] = {
        "target": "esp32-mini-1-n4", "pads": {"32": "11"}, "required": ["pulses"],
        "source": "https://example.com/mcu",
    }
    created = store.save(fixture, None)
    original = created["revision"]
    design = created["design"]
    mcu = next(item for item in inventory(design) if item["target"] == "esp32-mini-1-n4")
    ledger = Ledger(tmp_path / "ledger")
    ledger.assign(original, mcu["ref"], mcu["target"], IMAGE)
    scenario = {**SCENARIO, "id": "pulses"}
    ledger.save_scenario(original, mcu["ref"], scenario)
    item = ledger.enqueue(original, digest(design), mcu["ref"], "pulses", "qualification", "local")
    ledger.claim("local")
    ledger.finish(item["id"], "fail", [{"status": "fail"}], "engine")
    restored = store.restore("garage-controller", original, original)
    revision = restored["revision"]
    assert restored["design"] == design
    ledger.assign(revision, mcu["ref"], mcu["target"], IMAGE)
    outcome = evaluate(design, revision, ledger.snapshot(revision))
    assert any(row["status"] == "fail" for row in outcome["rows"])
    with pytest.raises(ValueError):
        record_exception(ledger, design, revision, mcu["ref"], "pulses", "risk",
                         "reason", "owner", outcome["fingerprint"])


def test_requirement_only_edit_preserves_failures(ledger):
    first = {"name": "board", "components": [{
        **DESIGN["components"][0],
        "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "11"}, "required": ["functional"],
                "source": "https://example.com/mcu"},
    }]}
    edited = {"name": "board", "components": [{
        **first["components"][0],
        "mcu": {**first["components"][0]["mcu"], "required": ["new"]},
    }]}
    assert circuit_digest(first) == circuit_digest(edited)
    changed = {"name": "board", "components": [{**first["components"][0], "pins": {"11": "other"}}]}
    assert circuit_digest(first) != circuit_digest(changed)
    ledger.assign(REV, "U1", "esp32-mini-1-n4", IMAGE)
    ledger.save_scenario(REV, "U1", SCENARIO)
    item = ledger.enqueue(REV, digest(first), "U1", "functional", "qualification", "local",
                          circuit_sha256=circuit_digest(first))
    ledger.claim("local")
    ledger.finish(item["id"], "fail", [{"status": "fail"}], "engine")
    revision = "d" * 32
    ledger.assign(revision, "U1", "esp32-mini-1-n4", IMAGE)
    assert any(row["status"] == "fail" for row in evaluate(edited, revision, ledger.snapshot(revision))["rows"])


def test_corrected_pass_does_not_erase_old_image_failure(ledger):
    setup(ledger)
    run(ledger, "fail")
    ledger.assign(REV, "U1", "esp32-mini-1-n4", "c" * 64)
    run(ledger, "pass")
    assert result(ledger)["status"] == "pass"
    ledger.assign(REV, "U1", "esp32-mini-1-n4", IMAGE)
    assert result(ledger)["status"] == "blocked"
    assert result(ledger)["rows"][0]["status"] == "fail"
    revision = "d" * 32
    ledger.assign(revision, "U1", "esp32-mini-1-n4", IMAGE)
    assert any(row["status"] == "fail" for row in evaluate(DESIGN, revision, ledger.snapshot(revision))["rows"])


def test_historical_failures_keep_order_and_missing_image_default_without_quadratic_comparisons():
    class ScenarioId(str):
        comparisons = 0
        __hash__ = str.__hash__

        def __eq__(self, other):
            type(self).comparisons += 1
            return super().__eq__(other)

    base = {"kind": "qualification", "design_sha256": digest(DESIGN), "revision": REV,
            "ref": "U1", "target": "esp32-mini-1-n4", "digest": "scenario",
            "status": "fail", "finished_order": 1}
    runs = [{**base, "image": IMAGE, "scenario": {"id": ScenarioId(f"old-{n}")}}
            for n in range(100)]
    runs += [runs[0], {**base, "scenario": {"id": "missing"}},
             {**base, "scenario": {"id": "missing"}}]
    outcome = evaluate(DESIGN, REV, {"history": runs})
    assert [(row["scenario"], row["image"]) for row in outcome["rows"][-102:]] == (
        [(f"old-{n}", IMAGE) for n in range(100)] + [("missing", ""), ("missing", "")])
    assert len(outcome["blockers"]) == len(outcome["rows"])
    assert ScenarioId.comparisons < 500


@pytest.mark.parametrize("scenario_id", [["malformed"], {"id": "malformed"}])
def test_historical_failures_with_unhashable_scenario_ids_keep_existing_deduplication(scenario_id):
    failure = {"kind": "qualification", "design_sha256": digest(DESIGN), "revision": REV,
               "ref": "U1", "target": "esp32-mini-1-n4", "digest": "scenario", "image": IMAGE,
               "status": "fail", "finished_order": 1, "scenario": {"id": scenario_id}}
    outcome = evaluate(DESIGN, REV, {"history": [failure, failure]})
    rows = [row for row in outcome["rows"] if row["scenario"] == scenario_id]
    assert rows == [{"ref": "U1", "scenario": scenario_id, "image": IMAGE, "status": "fail",
                     "detail": "Unresolved historical failed test", "exception": None, "can_except": False}]


def test_pending_retest_blocks_old_pass(ledger):
    setup(ledger)
    run(ledger, "pass")
    ledger.enqueue(REV, digest(DESIGN), "U1", "functional", "qualification", "local")
    outcome = result(ledger)
    assert outcome["status"] == "blocked"
    assert not outcome["rows"][0]["can_except"]


def test_passing_row_includes_exact_run_provenance(ledger):
    setup(ledger)
    item = ledger.enqueue(REV, digest(DESIGN), "U1", "functional", "qualification", "hosted")
    ledger.claim("hosted")
    ledger.finish(item["id"], "pass", [{"status": "pass"}], "engine-tag")
    row = result(ledger)["rows"][0]
    assert (row["run_id"], row["engine"], row["origin"], row["scenario_digest"]) == (
        item["id"], "engine-tag", "hosted", item["digest"])


@pytest.mark.parametrize("evidence, expected", [
    (None, "unknown"), ({"app_ns": None, "terminal_ns": 100}, "unknown"),
    ({"app_ns": 12, "terminal_ns": 99}, "unknown"), ({"app_ns": 12, "terminal_ns": 100}, "pass"),
])
def test_c6_qualification_requires_application_evidence_and_discloses_limits(ledger, evidence, expected):
    target = "esp32-c6-mini-1-n4"
    design = {"components": [{"ref": "U1", "mpn": "ESP32-C6-MINI-1-N4", "pins": {"6": "signal"},
                              "footprint": "RF_Module:ESP32-C6-MINI-1",
                              "mcu": {"target": target, "pads": {"3": "6"}, "source": "https://example.com/mcu"}}]}
    ledger.assign(REV, "U1", target, IMAGE)
    ledger.save_scenario(REV, "U1", {**SCENARIO, "checks": [{"kind": "level", "gpio": 3}]})
    item = ledger.enqueue(REV, digest(design), "U1", "functional", "qualification", "hosted")
    ledger.claim("hosted")
    ledger.finish(item["id"], "pass", [{"status": "pass", "kind": "level", "gpio": 3,
                                        "c6_evidence": evidence}], "engine")
    row = evaluate(design, REV, ledger.snapshot(REV))["rows"][0]
    assert row["status"] == expected
    for term in ("Wi-Fi", "Bluetooth", "802.15.4", "USB", "LP CPU", "advanced peripherals", "coupling"):
        assert term in row["detail"]


def test_label_does_not_clear_failure(ledger):
    setup(ledger)
    item = ledger.enqueue(REV, digest(DESIGN), "U1", "functional", "qualification", "local",
                          circuit_sha256=circuit_digest(DESIGN))
    ledger.claim("local")
    ledger.finish(item["id"], "fail", [{"status": "fail"}], "engine")
    labelled = {**DESIGN, "silkscreen": [{"id": "led", "text": "LED", "x": 1, "y": 2}]}
    assert circuit_digest(labelled) == circuit_digest(DESIGN)
    revision = "d" * 32
    ledger.assign(revision, "U1", "esp32-mini-1-n4", IMAGE)
    outcome = evaluate(labelled, revision, ledger.snapshot(revision))
    assert outcome["status"] == "blocked"
    assert outcome["rows"][0]["status"] == "fail"


@pytest.mark.parametrize("large", [False, True])
def test_trace_reserve_covers_event_storage(ledger, large):
    import json

    from tracecad.firmware.ledger import MAX_TRACE_BYTES
    from tracecad.identity.accounting import RUN_RESERVE_BYTES

    setup(ledger)
    item = ledger.enqueue(REV, digest(DESIGN), "U1", "functional", "qualification", "local")
    ledger.claim("local")
    if large:
        events = [{"data": "x" * (MAX_TRACE_BYTES // 9 - 11)} for _ in range(9)]
    else:
        events = [{"data": "x" * (MAX_TRACE_BYTES // 10000 - 11)} for _ in range(10000)]
    encoded = sum(len(json.dumps(event, separators=(",", ":")).encode()) for event in events)
    events[-1]["data"] += "x" * (MAX_TRACE_BYTES - encoded)
    assert sum(len(json.dumps(event, separators=(",", ":")).encode()) for event in events) == MAX_TRACE_BYTES
    before = ledger.retained_bytes()
    ledger.append(item["id"], events)
    assert ledger.retained_bytes() - before <= RUN_RESERVE_BYTES


def test_trace_reserve_covers_mixed_event_sizes(ledger):
    from tracecad.firmware.ledger import MAX_TRACE_BYTES
    from tracecad.identity.accounting import RUN_RESERVE_BYTES

    setup(ledger)
    item = ledger.enqueue(REV, digest(DESIGN), "U1", "functional", "qualification", "local")
    ledger.claim("local")
    events = [{"data": ""} for _ in range(10000)]
    remaining = MAX_TRACE_BYTES - 11 * len(events)
    for event in events:
        size = min(1991, remaining)
        event["data"] = "x" * size
        remaining -= size
        if not remaining:
            break
    assert remaining == 0
    before = ledger.retained_bytes()
    ledger.append(item["id"], events)
    assert ledger.retained_bytes() - before <= RUN_RESERVE_BYTES


def test_reclaim_keeps_qualification_and_current_image(ledger):
    setup(ledger)
    images = ledger.root / "images"
    images.mkdir()
    (images / IMAGE).write_bytes(b"assigned")
    unused = images / ("c" * 64)
    unused.write_bytes(b"unused")
    qualified = ledger.enqueue(REV, digest(DESIGN), "U1", "functional", "qualification", "local")
    ledger.claim("local")
    ledger.append(qualified["id"], [{"kind": "observation"}])
    ledger.finish(qualified["id"], "pass", [{"status": "pass"}], "engine")
    experiment = ledger.enqueue(REV, digest(DESIGN), "U1", "functional", "experiment", "local")
    ledger.claim("local")
    ledger.finish(experiment["id"], "unknown", [], "engine")
    before = result(ledger)
    ledger.reclaim(REV, len(b"unused"))
    if unused.exists():
        ledger.reclaim(REV, len(b"unused"))
    assert result(ledger) == before
    assert (images / IMAGE).exists()
    assert not unused.exists()
    assert ledger.trace(qualified["id"])["events"] == [{"kind": "observation"}]
    with pytest.raises(KeyError):
        ledger.get(experiment["id"])
