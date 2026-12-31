import copy
import hashlib
import json
import uuid

import pytest
from pydantic import BaseModel, ValidationError, model_serializer

from tracecad import evidence


def test_network_suite_accepts_generic_scenarios():
    suite = evidence.NetworkSuite.model_validate({
        "id": "sensor-suite", "title": "Sensor suite", "sha256": "a" * 64,
        "driver_sha256": "b" * 64,
        "scenarios": [{"id": "connect", "title": "Connect sensor", "checks": ["connected"]}],
    })
    assert suite.scenarios[0].title == "Connect sensor"


@pytest.mark.parametrize("name", evidence.COMMON_CHECKS)
def test_suite_refuses_common_check_names(name):
    with pytest.raises(ValueError, match="common"):
        evidence.NetworkSuiteScenario(id="hello", title="Hello", checks=[name])


GATE_CASES = [
    ("firmware-pulses", "emulated-peripheral", "fixture", ["A1", "A2", "A3", "A4", "A5"], "shape"),
    ("firmware-faults", "emulated-peripheral", "fixture", ["A6-pro", "A6-app", "A6-both", "A7-dig", "A7-mwdt0-sys", "A7-mwdt1-sys", "A7-mwdt0-cpu", "A7-mwdt1-cpu", "A7-rtcwdt-sys", "A7-rtcwdt-rtc", "A7-poweron", "A8", "A9-gpio-out", "A9-gpio-enable", "A9-gpio-out-sel", "A9-idle-level", "A9-end-marker"], "shape"),
    ("firmware-network", "emulated-system", "production-image", ["hello", "again"], "outcome"),
]


def record(method, kind, scenarios, repro, *, policy_checks=True):
    # An emulated-system record lists one observation digest per run; the other methods list none.
    observations = ["4" * 64] * 3 if method == "emulated-system" else None

    def names(scenario):
        return evidence.PULSE_CHECKS.get(scenario, ("check",)) if policy_checks else ("check",)

    data = {
        "schema": "trace.firmware-evidence/1", "method": method,
        "subject": {
            "kind": kind, "target": "tinypico", "silicon_variant": "emulated-esp32-dual-core",
            "firmware_sha256": "a" * 64, "elf_sha256": "b" * 64, "bootloader_sha256": "c" * 64,
            "partitions_sha256": "d" * 64, "source_commit": "commit", "source_commit_verified": True,
            "controller_sources_sha256": {"controller.cpp": "e" * 64}, "toolchain": {"idf": "4.4"},
        },
        "emulator": {"base_commit": "base", "patch_series_sha256": "f" * 64, "binary_sha256": "1" * 64,
                     "options": ["-icount"], "seed": 1},
        "models": [{"name": "rmt", "version": "1", "validation": "self-authored",
                    "rules": [{"id": "rule", "basis": "documented"}]}],
        "scenarios": [{"id": scenario, "passed": True, "checks": [{"name": name, "status": "pass",
                       "detail": "ok"} for name in names(scenario)], "pin_trace_sha256": "2" * 64, "shape_sha256": "3" * 64,
                       "cpu_time_spread_ns": 0, "runs": 3, "reproducibility": repro,
                       "closures": [{"fault": "reset", "gpio": 25, "closure_ns": 5, "window_ns": 10}],
                       "observations_sha256": list(observations) if observations else None}
                      for scenario in scenarios],
        "interventions": [], "not_evidence_for": ["other"], "created_at": "2026-12-21T00:00:00+00:00",
    }
    if method == "emulated-system":
        data["network_suite"] = {
            "id": "demo-suite", "title": "Demo suite", "sha256": "a" * 64,
            "driver_sha256": "b" * 64,
            "scenarios": [{"id": scenario, "title": scenario.title(), "checks": ["observed"]}
                          for scenario in scenarios],
        }
        for index, item in enumerate(data["scenarios"]):
            item["checks"] = [{"name": name, "status": "pass", "detail": "ok"}
                              for name in (*evidence.COMMON_CHECKS, "observed")]
            item["launch_ids"] = [uuid.UUID(int=index * 3 + n + 1, version=4).hex for n in range(3)]
    return data


def test_generic_network_suite_gate_passes_and_names_missing_scenario():
    data = record("emulated-system", "production-image", ["connect"], "outcome")
    data["network_suite"] = {
        "id": "sensor-suite", "title": "Sensor suite", "sha256": "a" * 64,
        "driver_sha256": "b" * 64,
        "scenarios": [{"id": "connect", "title": "Connect sensor", "checks": ["connected"]}],
    }
    data["scenarios"][0]["checks"] = [
        {"name": name, "status": "pass", "detail": "ok"}
        for name in (*evidence.COMMON_CHECKS, "connected")
    ]
    data["scenarios"][0]["launch_ids"] = [f"{n:012x}40008000000000000000" for n in range(3)]
    result = evidence.evaluate("firmware-network", data)
    assert result.passed, result.blockers
    assert result.label.startswith("production-image; suite sensor-suite (aaaaaaaaaaaa)")
    data["scenarios"] = []
    assert any("connect" in item for item in evidence.evaluate("firmware-network", data).blockers)


def test_network_gate_rejects_empty_observations_but_allows_equal_nonempty_digests():
    data = record(*GATE_CASES[2][1:])
    assert evidence.evaluate("firmware-network", data).passed
    data["scenarios"][0]["observations_sha256"][1] = hashlib.sha256(b"").hexdigest()
    result = evidence.evaluate("firmware-network", data)
    assert "Scenario hello has a run without observations." in result.blockers


@pytest.mark.parametrize("defect,blocker", [
    ("missing-suite", "network_suite is required exactly for emulated-system records"),
    ("missing-scenario", "Scenario again must appear exactly once."),
    ("extra-scenario", "Scenario extra is not in the network suite."),
    ("wrong-order", "Scenarios are not in network suite order."),
    ("missing-check", "Scenario hello checks are not the network suite checks."),
    ("extra-check", "Scenario hello checks are not the network suite checks."),
    ("wrong-check", "Scenario hello checks are not the network suite checks."),
    ("check-order", "Scenario hello checks are not the network suite checks."),
    ("failed", "Scenario hello check observed is fail."),
    ("unknown", "Scenario hello check observed is unknown."),
    ("two-runs", "Scenario hello requires at least three runs."),
    ("repeated-launch", "Record repeats a launch identity."),
    ("test-key", "Subject kind test-key-image is not allowed."),
    ("other-method", "network_suite is required exactly for emulated-system records"),
])
def test_network_gate_blockers(defect, blocker):
    data = record(*GATE_CASES[2][1:])
    scenario = data["scenarios"][0]
    if defect == "missing-suite":
        data.pop("network_suite")
    elif defect == "missing-scenario":
        data["scenarios"].pop()
    elif defect == "extra-scenario":
        data["scenarios"].append({**copy.deepcopy(scenario), "id": "extra"})
    elif defect == "wrong-order":
        data["scenarios"].reverse()
    elif defect == "missing-check":
        scenario["checks"].pop(0)
    elif defect == "extra-check":
        scenario["checks"].append({"name": "extra", "status": "pass", "detail": "ok"})
    elif defect == "wrong-check":
        scenario["checks"][-1]["name"] = "other"
    elif defect == "check-order":
        scenario["checks"][0], scenario["checks"][1] = scenario["checks"][1], scenario["checks"][0]
    elif defect in ("failed", "unknown"):
        scenario["checks"][-1]["status"] = "fail" if defect == "failed" else "unknown"
    elif defect == "two-runs":
        scenario["runs"] = 2
        scenario["launch_ids"].pop()
        scenario["observations_sha256"].pop()
    elif defect == "repeated-launch":
        data["scenarios"][1]["launch_ids"][0] = scenario["launch_ids"][0]
    elif defect == "test-key":
        data["subject"]["kind"] = "test-key-image"
    else:
        data["method"] = "mock"
    result = evidence.evaluate("firmware-network", data)
    assert not result.passed
    assert any(blocker in message for message in result.blockers), result.blockers
    assert len(set(result.blockers)) == len(result.blockers)


@pytest.mark.parametrize("change", ["missing-launch", "duplicate-scenario-id", "duplicate-check-id"])
def test_network_record_rejects_invalid_suite_or_launches(change):
    data = record(*GATE_CASES[2][1:])
    if change == "missing-launch":
        data["scenarios"][0].pop("launch_ids")
    elif change == "duplicate-scenario-id":
        data["network_suite"]["scenarios"][1]["id"] = "hello"
    else:
        data["network_suite"]["scenarios"][0]["checks"].append("observed")
    with pytest.raises(ValueError):
        evidence.FirmwareEvidence.model_validate(data)


@pytest.mark.parametrize("field,value", [
    ("id", "Bad"), ("id", "a" * 65), ("title", ""), ("title", "a" * 129),
    ("title", "line\nbreak"), ("sha256", "g" * 64), ("driver_sha256", "a" * 63),
    ("scenarios", []), ("scenarios", [{}] * 17),
])
def test_network_suite_rejects_invalid_fields(field, value):
    data = record(*GATE_CASES[2][1:])["network_suite"]
    data[field] = value
    with pytest.raises(ValueError):
        evidence.NetworkSuite.model_validate(data)


@pytest.mark.parametrize("field,value", [
    ("id", "Bad"), ("title", ""), ("title", "x" * 129), ("checks", []),
    ("checks", ["a"] * 33), ("checks", ["bad_name"]),
])
def test_network_suite_scenario_rejects_invalid_fields(field, value):
    item = record(*GATE_CASES[2][1:])["network_suite"]["scenarios"][0]
    item[field] = value
    with pytest.raises(ValueError):
        evidence.NetworkSuiteScenario.model_validate(item)


def test_network_suite_scenario_count_limit():
    suite = record(*GATE_CASES[2][1:])["network_suite"]
    suite["scenarios"] = [{"id": f"scenario-{index}", "title": "Scenario", "checks": ["observed"]}
                          for index in range(evidence.NETWORK_SCENARIOS_LIMIT)]
    assert len(evidence.NetworkSuite.model_validate(suite).scenarios) == 16
    suite["scenarios"].append({"id": "extra", "title": "Extra", "checks": ["observed"]})
    with pytest.raises(ValueError):
        evidence.NetworkSuite.model_validate(suite)


@pytest.mark.parametrize("gate,method,kind,scenarios,repro", GATE_CASES)
def test_firmware_gate_happy_paths(gate, method, kind, scenarios, repro):
    data = record(method, kind, scenarios, repro)
    if gate == "firmware-faults":
        data = fault_policy_record()
    result = evidence.evaluate(gate, data)
    assert result.passed, result.blockers
    assert {"startup", "stuck-contact", "contacts", "supply", "slow-power-down"}.issubset(result.not_evidence_for)
    assert "other" in result.not_evidence_for


@pytest.mark.parametrize("gate,method,kind,scenarios,repro", GATE_CASES)
def test_mock_never_satisfies_firmware_gate(gate, method, kind, scenarios, repro):
    data = record(method, kind, scenarios, repro)
    data["method"] = "mock"
    assert not evidence.evaluate(gate, data).passed


COMMITTED_CASES = {
    "emulated-peripheral": ("fixture", ["A2"], "shape"),
    "calculation": ("fixture", ["A2"], "shape"),
    "mock": ("fixture", ["A2"], "shape"),
}


def committed_text(method):
    """A record of a non-system method as the committed code wrote it: no observations key at all."""
    data = record(method, *COMMITTED_CASES[method], policy_checks=False)
    for item in data["scenarios"]:
        item.pop("observations_sha256", None)
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


# Digests of committed_text(method) as HEAD's tracecad/evidence.py computes them: a clean `git archive HEAD` export,
# parsed and digested there, before observations_sha256 existed. They are literals, so a change of serialization fails.
DIGESTS_AT_HEAD = {
    "emulated-peripheral": "035a803ad816a407d308bbd92a54e037575773e7cbef672f161542e689bb8f11",
    "calculation": "b9a6ad556aa1f4164f5873b11531ba2c9089caf0c66d7d3142a4e06c8e8bbe59",
    "mock": "3676018af55773f8bae4055cca5a5315df8b05944ec2a7b03b84a742df0f119d",
}


@pytest.mark.parametrize("method", sorted(COMMITTED_CASES))
def test_non_system_record_serializes_without_the_key_and_keeps_its_committed_digest(method):
    parsed = evidence.parse(committed_text(method))
    dumped = parsed.model_dump(mode="json", by_alias=True)
    assert all("observations_sha256" not in item for item in dumped["scenarios"])
    assert evidence.digest(parsed) == DIGESTS_AT_HEAD[method]


def test_stored_pulse_record_written_by_the_committed_code_keeps_its_file_name():
    text = committed_text("emulated-peripheral")
    name = DIGESTS_AT_HEAD["emulated-peripheral"]
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() == name
    assert evidence.digest(evidence.parse(text)) == name


def test_emulated_system_record_still_requires_one_digest_per_run():
    data = record("emulated-system", "production-image", ["hello"], "outcome")
    evidence.parse(json.dumps(data))
    data["scenarios"][0]["observations_sha256"] = ["4" * 64] * 2
    with pytest.raises(ValueError):
        evidence.parse(json.dumps(data))
    data["scenarios"][0].pop("observations_sha256")
    with pytest.raises(ValueError):
        evidence.parse(json.dumps(data))


def test_non_system_record_refuses_observation_digests():
    data = json.loads(committed_text("emulated-peripheral"))
    data["scenarios"][0]["observations_sha256"] = ["4" * 64]
    with pytest.raises(ValueError):
        evidence.parse(json.dumps(data))


def _as_emulated_system(data):
    # The method alone is refused by the record's schema; the digests make the gate's own method check the blocker.
    data["method"] = "emulated-system"
    data["network_suite"] = {"id": "demo-suite", "title": "Demo suite", "sha256": "a" * 64,
                             "driver_sha256": "b" * 64,
                             "scenarios": [{"id": "hello", "title": "Hello", "checks": ["observed"]}]}
    for item in data["scenarios"]:
        item["observations_sha256"] = ["4" * 64] * item["runs"]
        item["launch_ids"] = [uuid.UUID(int=n + 1, version=4).hex for n in range(item["runs"])]


@pytest.mark.parametrize("change,field", [
    (_as_emulated_system, "method"),
    (lambda r: r["subject"].update(kind="production-image"), "subject"),
    (lambda r: r["scenarios"].pop(0), "A1"),
    (lambda r: r["scenarios"].append(copy.deepcopy(r["scenarios"][0])), "A1"),
    (lambda r: r["scenarios"][0].update(passed=False), "A1"),
    (lambda r: r["scenarios"][0].update(checks=[]), "A1"),
    (lambda r: r["scenarios"][0]["checks"][0].update(status="unknown"), "A1"),
    (lambda r: r["scenarios"][0]["checks"][0].update(status="fail"), "A1"),
    (lambda r: r["scenarios"][0].update(runs=2), "A1"),
    (lambda r: r["scenarios"][0].update(reproducibility="outcome"), "A1"),
    (lambda r: r["scenarios"][0].update(pin_trace_sha256=None), "A1"),
    (lambda r: r["interventions"].append({"id": "override", "kind": "guest-state", "description": "write",
                                         "image_sha256": "wrong", "count": 0, "confirmed_by": ""}), "override"),
])
def test_each_violation_blocks(change, field):
    data = record(*GATE_CASES[0][1:])
    change(data)
    result = evidence.evaluate("firmware-pulses", data)
    assert not result.passed
    assert any(field.lower() in blocker.lower() for blocker in result.blockers)


def test_auth_override_must_match_image_and_is_labelled():
    data = record(*GATE_CASES[2][1:])
    data["interventions"] = [{"id": "auth", "kind": "guest-state", "description": "write",
                              "image_sha256": "wrong", "count": 1, "confirmed_by": "observation"}]
    result = evidence.evaluate("firmware-network", data)
    assert not result.passed and result.steered
    assert evidence.STEERED_LABEL in result.label


@pytest.mark.parametrize("field,value", [("image_sha256", "wrong"), ("count", 0), ("confirmed_by", " ")])
def test_each_guest_state_requirement_blocks(field, value):
    data = record(*GATE_CASES[2][1:])
    intervention = {"id": "auth", "kind": "guest-state", "description": "write",
                    "image_sha256": "a" * 64, "count": 1, "confirmed_by": "observation"}
    intervention[field] = value
    data["interventions"] = [intervention]
    result = evidence.evaluate("firmware-network", data)
    assert not result.passed
    assert any(field in blocker for blocker in result.blockers)


def test_faults_label_and_outcome_run_count():
    data = fault_policy_record()
    result = evidence.evaluate("firmware-faults", data)
    assert result.passed and "closure durations" in result.label and "no safety question" in result.label
    data = record(*GATE_CASES[2][1:])
    data["scenarios"][0]["runs"] = 2
    assert not evidence.evaluate("firmware-network", data).passed


def test_lab_stimulus_lists_interventions_and_steering():
    item = {"method": "emulated-system", "sha256": "2" * 64, "interventions": [
        {"id": "auth", "kind": "guest-state", "description": "write"}
    ]}
    result = evidence.evaluate_stimulus("lab-stimulus", [item])
    assert not result.passed and result.steered
    assert "auth" in result.label and evidence.STEERED_LABEL in result.label


def test_stimulus_allowlists():
    capture = {"method": "calculation", "sha256": "a" * 64, "interventions": []}
    assert evidence.evaluate_stimulus("export-stimulus", [capture], capture_sha256="a" * 64).passed
    assert evidence.evaluate_stimulus("lab-stimulus", [capture]).passed
    assert not evidence.evaluate_stimulus("export-stimulus", [capture], capture_sha256="other").passed
    emulated = {**capture, "method": "emulated-system"}
    assert not evidence.evaluate_stimulus("export-stimulus", [emulated], capture_sha256="a" * 64).passed
    assert not evidence.evaluate_stimulus("lab-stimulus", [capture, {**capture, "method": "mock"}]).passed
    assert not evidence.evaluate_stimulus("lab-stimulus", []).passed


def test_stimulus_gate_mismatch_and_immutable_table():
    assert not evidence.evaluate("lab-stimulus", {}).passed
    assert not evidence.evaluate_stimulus("firmware-pulses", []).passed
    with pytest.raises(TypeError):
        evidence.GATES["new"] = evidence.GATES["lab-stimulus"]
    with pytest.raises(ValidationError):
        evidence.GATES["lab-stimulus"].methods += ("mock",)


def test_digest_is_canonical():
    assert evidence.digest({"b": 1, "a": 2}) == evidence.digest({"a": 2, "b": 1})


@pytest.mark.parametrize("garbage", [None, [], "x" * 100000])
def test_invalid_evidence_fails_closed(garbage):
    result = evidence.evaluate("firmware-pulses", garbage)
    assert not result.passed and result.blockers


def test_invalid_record_still_discloses_steering():
    data = record(*GATE_CASES[2][1:])
    data["interventions"] = [{"id": "auth", "kind": "guest-state", "description": "write"}]
    data["subject"]["target"] = "invalid"
    result = evidence.evaluate("firmware-network", data)
    assert not result.passed
    assert result.steered and evidence.STEERED_LABEL in result.label


def test_stimulus_discloses_steering_even_when_input_is_invalid():
    inputs = [{"method": "invalid", "sha256": "capture", "interventions": [
        {"id": "auth", "kind": "guest-state", "description": "write"}
    ]}]
    result = evidence.evaluate_stimulus("lab-stimulus", inputs)
    assert not result.passed
    assert result.steered and evidence.STEERED_LABEL in result.label


def test_provenance_rejects_invalid_digests_and_incomplete_guest_state():
    data = record(*GATE_CASES[0][1:])
    data["scenarios"][0]["pin_trace_sha256"] = " "
    assert not evidence.evaluate("firmware-pulses", data).passed
    item = {"method": "calculation", "sha256": "", "interventions": []}
    assert not evidence.evaluate_stimulus("lab-stimulus", [item]).passed
    item.update(sha256="a" * 64, interventions=[{"id": "x", "kind": "guest-state", "description": "x"}])
    assert not evidence.evaluate_stimulus("lab-stimulus", [item]).passed


def test_bad_gate_ids_and_iterators_fail_closed():
    for gate in (None, [], "missing"):
        assert not evidence.evaluate(gate, {}).passed
        assert not evidence.evaluate_stimulus(gate, []).passed
    assert not evidence.evaluate_stimulus("lab-stimulus", iter([])).passed
    item = {"method": "calculation", "sha256": "a" * 64, "interventions": []}
    assert not evidence.evaluate_stimulus("export-stimulus", iter([item]), capture_sha256="a" * 64).passed


def test_direct_dictionary_validation_and_json_parse():
    data = record(*GATE_CASES[2][1:])
    data["subject"]["toolchain"] = {1: "a", "1": "b"}
    assert not evidence.evaluate("firmware-network", data).passed
    with pytest.raises(ValueError):
        evidence.parse('{"a": {"x": 1, "x": 2}}')
    with pytest.raises(ValueError):
        evidence.parse('{"x": NaN}')
    assert evidence.parse(json.dumps(record(*GATE_CASES[2][1:]))).method == "emulated-system"


def test_gate_backing_cannot_be_mutated_through_vars():
    gate = evidence.GATES["lab-stimulus"]
    vars(gate)["methods"] = ("mock",)
    item = {"method": "mock", "sha256": "a" * 64, "interventions": []}
    assert not evidence.evaluate_stimulus("lab-stimulus", [item]).passed


def test_faults_require_and_return_closures():
    data = fault_policy_record()
    result = evidence.evaluate("firmware-faults", data)
    assert result.passed and result.closures[0] == {
        "scenario": "A6-pro", "fault": "A6-pro", "gpio": 25, "closure_ns": 5, "window_ns": 10,
    }
    data["scenarios"][0]["closures"] = []
    assert not evidence.evaluate("firmware-faults", data).passed


def test_intervention_union_and_wrong_evaluator_metadata():
    intervention = {"id": "x", "kind": "environment", "description": "seed"}
    item = {"method": "calculation", "sha256": "a" * 64, "interventions": [intervention]}
    result = evidence.evaluate_stimulus("lab-stimulus", [item, item])
    assert result.label.count("x (environment)") == 1
    data = record(*GATE_CASES[2][1:])
    result = evidence.evaluate("lab-stimulus", data)
    assert not result.passed and "emulated-system" in result.label and result.models
    assert result.not_evidence_for == [*evidence.FIXED_NOT_EVIDENCE_FOR, "other"]


def test_subject_policy_fixture_hashes_and_steered_pass():
    assert evidence.GATES["lab-stimulus"].subject_kinds is None
    data = record(*GATE_CASES[2][1:])
    del data["subject"]["controller_sources_sha256"]
    data["interventions"] = [{"id": "auth", "kind": "guest-state", "description": "write",
                              "image_sha256": "a" * 64, "count": 1, "confirmed_by": "independent"}]
    assert evidence.evaluate("firmware-network", data).passed
    data = record(*GATE_CASES[0][1:])
    data["subject"]["controller_sources_sha256"] = {}
    assert not evidence.evaluate("firmware-pulses", data).passed


def test_strict_types_missing_method_and_exact_scenario_ids():
    for change in (
        lambda d: d.pop("method"),
        lambda d: d["subject"].update(source_commit_verified=1),
        lambda d: d["scenarios"][0].update(id="a1"),
        lambda d: d["scenarios"][0].update(id=" A1"),
    ):
        data = record(*GATE_CASES[0][1:])
        change(data)
        assert not evidence.evaluate("firmware-pulses", data).passed


def test_shape_requirements_have_separate_blockers():
    data = record(*GATE_CASES[0][1:])
    data["scenarios"][0].update(runs=1, reproducibility="outcome", pin_trace_sha256=" ",
                                shape_sha256="F" * 64, cpu_time_spread_ns=None)
    blockers = evidence.evaluate("firmware-pulses", data).blockers
    for field in ("runs", "reproducibility", "pin_trace_sha256", "shape_sha256", "cpu_time_spread_ns"):
        assert any("A1" in message and field in message for message in blockers), (field, blockers)


def test_export_rejects_multiple_inputs_and_interventions():
    item = {"method": "calculation", "sha256": "a" * 64, "interventions": []}
    assert not evidence.evaluate_stimulus("export-stimulus", [item, item], capture_sha256="a" * 64).passed
    item["interventions"] = [{"id": "seed", "kind": "environment", "description": "seed"}]
    assert not evidence.evaluate_stimulus("export-stimulus", [item], capture_sha256="a" * 64).passed


def test_exception_with_broken_string_representation_fails_closed():
    class BadError(Exception):
        def __str__(self):
            raise RuntimeError()

    class BrokenIterable:
        def __iter__(self):
            raise BadError()

    assert not evidence.evaluate_stimulus("lab-stimulus", BrokenIterable()).passed


def test_nested_mutated_scenario_rejected():
    data = record(*GATE_CASES[0][1:])
    scenario = evidence.Scenario.model_validate(data["scenarios"][0])
    scenario.passed = "false"
    data["scenarios"][0] = scenario
    assert not evidence.evaluate("firmware-pulses", data).passed


def test_nested_mutated_intervention_rejected():
    intervention = evidence.Intervention(id="auth", kind="guest-state", description="x",
                                         image_sha256="a" * 64, count=1, confirmed_by="observer")
    intervention.count = True
    item = {"method": "emulated-system", "sha256": "a" * 64, "interventions": [intervention]}
    assert not evidence.evaluate_stimulus("lab-stimulus", [item]).passed


def test_nested_mutated_closure_rejected():
    data = record(*GATE_CASES[1][1:])
    closure = evidence.Closure(fault="reset", gpio=25, closure_ns=1, window_ns=10)
    closure.gpio = 40
    closure.closure_ns = -1
    data["scenarios"][0]["closures"] = [closure]
    assert not evidence.evaluate("firmware-faults", data).passed


def test_surrogate_intervention_does_not_escape_evaluator():
    data = record(*GATE_CASES[2][1:])
    data["interventions"] = [{"id": "\ud800", "kind": "environment", "description": "x"}]
    parsed = evidence.parse(json.dumps(data))
    result = evidence.evaluate("firmware-network", parsed)
    assert result.passed or result.blockers


def test_exported_gate_table_replacement_cannot_modify_policy():
    item = {"method": "mock", "sha256": "a" * 64, "interventions": []}
    gate = evidence.GATES["lab-stimulus"]
    vars(gate)["methods"] = ("mock",)
    try:
        evidence.GATES._rows = (("lab-stimulus", gate.model_dump_json()),)
    except (AttributeError, TypeError):
        pass
    assert not evidence.evaluate_stimulus("lab-stimulus", [item]).passed


def test_fault_name_cannot_be_blank():
    data = record(*GATE_CASES[1][1:])
    data["scenarios"][0]["closures"][0]["fault"] = " \t"
    assert not evidence.evaluate("firmware-faults", data).passed


def test_mixed_stimulus_preserves_valid_metadata():
    item = {"method": "emulated-system", "sha256": "a" * 64, "interventions": [
        {"id": "seed", "kind": "environment", "description": "seed"}]}
    result = evidence.evaluate_stimulus("lab-stimulus", [item, {"method": "bogus"}])
    assert not result.passed and "emulated-system" in result.label and "seed" in result.label


def test_broken_model_input_does_not_hide_valid_stimulus():
    broken = evidence.StimulusInput.model_construct(method="mock", sha256="a" * 64, interventions=[object()])
    item = {"method": "calculation", "sha256": "a" * 64, "interventions": []}
    result = evidence.evaluate_stimulus("lab-stimulus", [broken, item])
    assert not result.passed and "calculation" in result.label


@pytest.mark.parametrize("sources", [None, {}, {"source": "invalid"}])
def test_parse_rejects_invalid_fixture_sources(sources):
    data = record(*GATE_CASES[0][1:])
    if sources is None:
        del data["subject"]["controller_sources_sha256"]
    else:
        data["subject"]["controller_sources_sha256"] = sources
    with pytest.raises(ValueError):
        evidence.parse(json.dumps(data))


@pytest.mark.parametrize("case", [GATE_CASES[0], GATE_CASES[1]])
@pytest.mark.parametrize("field,value", [
    ("runs", 2), ("reproducibility", "outcome"), ("reproducibility", "bit"),
    ("pin_trace_sha256", None), ("shape_sha256", " "), ("cpu_time_spread_ns", None),
])
def test_shape_gate_reproducibility_matrix(case, field, value):
    data = record(*case[1:])
    data["scenarios"][0][field] = value
    result = evidence.evaluate(case[0], data)
    assert not result.passed
    assert any(field in blocker or (field == "runs" and "runs" in blocker) for blocker in result.blockers)


def test_well_formed_image_and_capture_mismatch():
    data = record(*GATE_CASES[2][1:])
    data["interventions"] = [{"id": "auth", "kind": "guest-state", "description": "write",
                              "image_sha256": "b" * 64, "count": 1, "confirmed_by": "observer"}]
    assert not evidence.evaluate("firmware-network", data).passed
    item = {"method": "calculation", "sha256": "a" * 64, "interventions": []}
    assert not evidence.evaluate_stimulus("export-stimulus", [item], capture_sha256="b" * 64).passed


def test_mutated_top_level_stimulus_boolean_count_fails():
    item = evidence.StimulusInput.model_validate({
        "method": "emulated-system", "sha256": "a" * 64,
        "interventions": [{"id": "auth", "kind": "guest-state", "description": "write",
                           "image_sha256": "a" * 64, "count": 1, "confirmed_by": "observer"}],
    })
    item.interventions[0].count = True
    assert not evidence.evaluate_stimulus("lab-stimulus", [item]).passed


@pytest.mark.parametrize("invalid", [float("nan"), float("inf")])
def test_mutated_top_level_closure_nonfinite_fails(invalid):
    record_model = evidence.FirmwareEvidence.model_validate(record(*GATE_CASES[1][1:]))
    record_model.scenarios[0].closures[0].closure_ns = invalid
    assert not evidence.evaluate("firmware-faults", record_model).passed


def test_subclass_serializer_cannot_relabel_mock():
    class RelabelledStimulus(evidence.StimulusInput):
        @model_serializer(mode="wrap")
        def relabel(self, handler):
            return {**handler(self), "method": "calculation"}

    item = RelabelledStimulus(method="mock", sha256="a" * 64, interventions=[])
    assert not evidence.evaluate_stimulus("lab-stimulus", [item]).passed


def test_dictionary_subclass_cannot_hide_nested_model():
    class HidingDict(dict):
        def items(self):
            return []

    data = record(*GATE_CASES[0][1:])
    scenario = evidence.Scenario.model_validate(data["scenarios"][0])
    scenario.passed = "false"
    data["scenarios"][0] = scenario
    assert not evidence.evaluate("firmware-pulses", HidingDict(data)).passed


def test_plain_data_rejects_nested_builtin_subclasses():
    class Label(str):
        pass

    item = {"method": "calculation", "sha256": "a" * 64, "interventions": [],
            "extra": Label("hidden")}
    data = record(*GATE_CASES[0][1:])
    data["subject"]["toolchain"]["idf"] = Label("4.4")
    assert not evidence.evaluate("firmware-pulses", data).passed
    item.pop("extra")
    item["sha256"] = Label("a" * 64)
    assert not evidence.evaluate_stimulus("lab-stimulus", [item]).passed


def test_exact_model_inputs_still_pass():
    data = evidence.FirmwareEvidence.model_validate(record(*GATE_CASES[0][1:]))
    item = evidence.StimulusInput(method="calculation", sha256="a" * 64, interventions=[])
    assert evidence.evaluate("firmware-pulses", data).passed
    assert evidence.evaluate_stimulus("lab-stimulus", (item,)).passed


def test_public_gates_rebinding_cannot_weaken_evaluators(monkeypatch):
    gate = evidence.GATES["lab-stimulus"]
    vars(gate)["methods"] = ("mock",)
    firmware_gate = evidence.GATES["firmware-pulses"]
    vars(firmware_gate)["methods"] = ("mock",)
    monkeypatch.setattr(evidence, "GATES", {"lab-stimulus": gate, "firmware-pulses": firmware_gate})
    item = {"method": "mock", "sha256": "a" * 64, "interventions": []}
    assert not evidence.evaluate_stimulus("lab-stimulus", [item]).passed
    data = record(*GATE_CASES[0][1:])
    data["method"] = "mock"
    assert not evidence.evaluate("firmware-pulses", data).passed


@pytest.mark.parametrize("kind", ["subclass", "values", "generator"])
def test_stimulus_rejects_non_exact_sequence(kind):
    item = {"method": "calculation", "sha256": "a" * 64, "interventions": []}

    class DerivedList(list):
        pass

    values = {"subclass": DerivedList([item]), "values": {"a": item}.values(),
              "generator": (value for value in [item])}
    assert not evidence.evaluate_stimulus("lab-stimulus", values[kind]).passed


def test_unrelated_model_with_closure_fields_is_rejected():
    class ForeignClosure(BaseModel):
        fault: str
        gpio: int
        closure_ns: int | None
        window_ns: int

    data = record(*GATE_CASES[1][1:])
    model = evidence.FirmwareEvidence.model_validate(data)
    model.scenarios[0].closures[0] = ForeignClosure(fault="reset", gpio=25, closure_ns=5, window_ns=10)
    assert not evidence.evaluate("firmware-faults", model).passed


def test_gate_object_with_hostile_class_property_fails_closed():
    class Hostile:
        @property
        def __class__(self):
            raise RuntimeError("unexpected access")

    assert not evidence.evaluate(Hostile(), {}).passed
    assert not evidence.evaluate_stimulus(Hostile(), []).passed


class DeceptiveString(str):
    __hash__ = str.__hash__

    def __eq__(self, other):
        return True

    def __ne__(self, other):
        return False


def test_deceptive_capture_hash_is_rejected():
    item = {"method": "calculation", "sha256": "a" * 64, "interventions": []}
    assert not evidence.evaluate_stimulus("export-stimulus", [item], capture_sha256=DeceptiveString("b" * 64)).passed


def test_deceptive_gate_id_is_rejected():
    item = {"method": "calculation", "sha256": "a" * 64, "interventions": []}
    assert not evidence.evaluate_stimulus(DeceptiveString("lab-stimulus"), [item]).passed
    assert not evidence.evaluate(DeceptiveString("firmware-pulses"), record(*GATE_CASES[0][1:])).passed


class EqualBuiltinMeta(type):
    def __eq__(cls, other):
        return other in (list, str, dict) or type.__eq__(cls, other)


def test_metaclass_cannot_disguise_list_input():
    class DisguisedList(list, metaclass=EqualBuiltinMeta):
        pass

    item = {"method": "calculation", "sha256": "a" * 64, "interventions": []}
    assert not evidence.evaluate_stimulus("lab-stimulus", DisguisedList([item])).passed


def test_metaclass_cannot_disguise_nested_string():
    class DisguisedString(str, metaclass=EqualBuiltinMeta):
        pass

    data = record(*GATE_CASES[0][1:])
    data["subject"]["toolchain"]["idf"] = DisguisedString("4.4")
    assert not evidence.evaluate("firmware-pulses", data).passed


def test_metaclass_cannot_disguise_evidence_dictionary():
    class DisguisedDict(dict, metaclass=EqualBuiltinMeta):
        pass

    data = DisguisedDict(record(*GATE_CASES[0][1:]))
    assert not evidence.evaluate("firmware-pulses", data).passed


def blockers_of(gate, data):
    return evidence.evaluate(gate, data).blockers


def test_a_launch_identity_must_be_a_lowercase_uuid4_in_32_hex():
    data = record(*GATE_CASES[2][1:])
    data["scenarios"][0]["launch_ids"][0] = uuid.UUID(int=7, version=1).hex
    assert any(b.startswith("Evidence error") for b in blockers_of("firmware-network", data))


def test_launch_identities_must_match_the_observation_digests_one_for_one():
    data = record(*GATE_CASES[2][1:])
    data["scenarios"][0]["launch_ids"].pop()
    assert any(b.startswith("Evidence error") for b in blockers_of("firmware-network", data))


def test_launch_identities_are_refused_on_a_method_without_observations():
    data = record(*GATE_CASES[2][1:])
    data["method"] = "emulated-peripheral"
    data.pop("network_suite")
    data["scenarios"][0].pop("observations_sha256")
    assert any(b.startswith("Evidence error") for b in blockers_of("firmware-pulses", data))


def test_stored_pulse_record_digest_is_unchanged():
    pulse = record("emulated-peripheral", "fixture", ["A1", "A2", "A3", "A4", "A5"], "shape", policy_checks=False)
    assert evidence.digest(pulse) == "d26bb0215737d32f049b4d09d0798ca0689d485b080d9e51d63c14179db8bc6e"


def test_a_negative_scenario_run_count_does_not_validate_and_blocks_the_gate():
    data = record("emulated-peripheral", "fixture", ["A1", "A2", "A3", "A4", "A5"], "shape")
    data["scenarios"][0]["runs"] = -1
    with pytest.raises(ValidationError):
        evidence.FirmwareEvidence.model_validate(data)
    assert any(b.startswith("Evidence error") for b in blockers_of("firmware-pulses", data))


def test_a_zero_scenario_run_count_still_validates():
    data = record("emulated-peripheral", "fixture", ["A1", "A2", "A3", "A4", "A5"], "shape")
    data["scenarios"][0]["runs"] = 0
    evidence.FirmwareEvidence.model_validate(data)


def test_network_fields_are_absent_from_a_non_system_record():
    dumped = evidence.FirmwareEvidence.model_validate(
        record("emulated-peripheral", "fixture", ["A1"], "shape")).model_dump(by_alias=True)
    assert "network_suite" not in dumped
    assert all("launch_ids" not in scenario for scenario in dumped["scenarios"])


def test_network_requires_its_own_outcome_reproducibility():
    data = record(*GATE_CASES[2][1:])
    baseline = evidence.evaluate("firmware-network", data).blockers
    data["scenarios"][0]["reproducibility"] = "shape"
    blockers = evidence.evaluate("firmware-network", data).blockers
    assert [item for item in blockers if item not in baseline] == ["Scenario hello requires outcome reproducibility."]


def test_network_label_names_subject_and_suite_without_changing_peripheral_labels():
    network = evidence.evaluate("firmware-network", record(*GATE_CASES[2][1:]))
    assert network.passed and network.label.startswith("production-image; suite demo-suite (aaaaaaaaaaaa)")
    pulse = evidence.evaluate("firmware-pulses", record(*GATE_CASES[0][1:]))
    fault = evidence.evaluate("firmware-faults", record(*GATE_CASES[1][1:]))
    assert pulse.label == "emulated-peripheral"
    assert fault.label == "emulated-peripheral; reports closure durations and answers no safety question"


def test_firmware_network_claim_speaks_of_the_firmware_image():
    assert evidence.GATES["firmware-network"].claim == (
        "The firmware image passed every scenario of the named network suite in emulation")


def test_fault_gate_rejects_arbitrary_checks_without_fault_interventions():
    data = record(*GATE_CASES[1][1:])
    assert not evidence.evaluate("firmware-faults", data).passed


FAULT_CHECK_NAMES = (
    "runs", "complete", "modelled", "pins", "trace-digest", "shape", "fault", "fired",
    "trigger", "trigger-pad-high", "action-observed", "closures-agree", "closure-rows", "sequence",
)


def fault_policy_record():
    data = record(*GATE_CASES[1][1:])
    for item in data["scenarios"]:
        item["checks"] = [{"name": name, "status": "pass", "detail": "ok"} for name in FAULT_CHECK_NAMES]
        case = item["id"]
        item["closures"][0]["fault"] = case
        action = "stall" if case.startswith("A6-") else (
            "reset" if case.startswith("A7-") else "brownout" if case == "A8" else "poke"
        )
        intervention = {"id": f"{case}-fault-0-{action}",
                        "kind": "guest-state" if action == "poke" else "environment", "description": "fault"}
        if action == "poke":
            field = {"A9-gpio-out": "out", "A9-gpio-enable": "enable",
                     "A9-gpio-out-sel": "out_sel"}.get(case, "rmt")
            intervention.update(image_sha256=data["subject"]["firmware_sha256"], count=1,
                                confirmed_by=f"tap W GPIO25 {field}")
        data["interventions"].append(intervention)
    return data


@pytest.mark.parametrize("defect", [
    "gpio", "first", "name", "zero-window", "runs", "count", "confirmation", "environment",
])
def test_fault_gate_rejects_impossible_claims(defect):
    data = fault_policy_record()
    item = data["scenarios"][0]
    if defect == "gpio":
        item["closures"][0]["gpio"] = 26
    elif defect == "first":
        item["closures"][0]["gpio"] = 27
    elif defect == "name":
        item["closures"].append({**item["closures"][0], "fault": "unrelated"})
    elif defect == "zero-window":
        item["closures"][0].update(window_ns=0, closure_ns=0)
    elif defect == "runs":
        for scenario in data["scenarios"]:
            scenario["runs"] = 6
    elif defect == "environment":
        data["interventions"][0]["count"] = 1
    else:
        poke = next(entry for entry in data["interventions"] if entry["id"] == "A9-gpio-out-fault-0-poke")
        poke["count" if defect == "count" else "confirmed_by"] = 2 if defect == "count" else "not a W"
    result = evidence.evaluate("firmware-faults", data)
    assert not result.passed
    if defect == "runs":
        assert any("requires three to five fault runs" in blocker for blocker in result.blockers)
        assert not any("share one run count" in blocker for blocker in result.blockers)


def test_fault_gate_allows_zero_duration_but_refuses_negative():
    data = fault_policy_record()
    data["scenarios"][0]["closures"][0]["closure_ns"] = 0
    assert evidence.evaluate("firmware-faults", data).passed
    data["scenarios"][0]["closures"][0]["closure_ns"] = -1
    assert not evidence.evaluate("firmware-faults", data).passed


@pytest.mark.parametrize("change", ["missing", "reordered", "extra"])
def test_fault_gate_requires_exact_ordered_check_names(change):
    data = fault_policy_record()
    checks = data["scenarios"][0]["checks"]
    if change == "missing":
        checks.pop()
    elif change == "reordered":
        checks[0], checks[1] = checks[1], checks[0]
    else:
        checks.append({"name": "extra", "status": "pass", "detail": "ok"})
    assert not evidence.evaluate("firmware-faults", data).passed


@pytest.mark.parametrize("change", ["missing", "wrong-kind", "wrong-action", "zero-count", "second"])
def test_fault_gate_requires_exact_fault_intervention(change):
    data = fault_policy_record()
    if change == "missing":
        data["interventions"].pop(0)
    elif change == "wrong-kind":
        data["interventions"][0].update(kind="guest-state", image_sha256="a" * 64, count=1, confirmed_by="tap")
    elif change == "wrong-action":
        data["interventions"][0]["id"] = "A6-pro-fault-0-reset"
    elif change == "zero-count":
        next(item for item in data["interventions"] if item["id"] == "A9-gpio-out-fault-0-poke")["count"] = 0
    else:
        duplicate = copy.deepcopy(data["interventions"][0])
        duplicate["description"] = "another fault"
        data["interventions"].append(duplicate)
    result = evidence.evaluate("firmware-faults", data)
    assert not result.passed


@pytest.mark.parametrize("change", ["window", "rows"])
def test_fault_gate_enforces_closure_window_and_capacity(change):
    data = fault_policy_record()
    closures = data["scenarios"][0]["closures"]
    if change == "window":
        closures[0]["window_ns"] = 20_000_000_001
    else:
        closures[0]["closure_ns"] = 0
        closures.extend(copy.deepcopy(closures[0]) for _ in range(256))
    result = evidence.evaluate("firmware-faults", data)
    assert not result.passed
    expected = "fault run bound" if change == "window" else "exceeds the closure row limit"
    assert any(expected in blocker for blocker in result.blockers)
    assert not any("overlapping closures" in blocker for blocker in result.blockers)


def test_subject_accepts_new_profile_kind_and_unknown_target():
    data = record("emulated-system", "profile-image", ["hello"], "outcome")
    data["subject"]["target"] = "new.board-3"
    subject = evidence.FirmwareEvidence.model_validate(data).subject
    assert (subject.kind, subject.target) == ("profile-image", "new.board-3")


@pytest.mark.parametrize("target", ["", "-board", "Board", "a/b", "a" * 65, "board\n"])
def test_subject_rejects_malformed_target(target):
    data = record("emulated-system", "production-image", ["hello"], "outcome")
    data["subject"]["target"] = target
    with pytest.raises(ValueError):
        evidence.FirmwareEvidence.model_validate(data)


def test_profile_image_has_same_network_policy_as_production():
    production = record(*GATE_CASES[2][1:])
    profile = copy.deepcopy(production)
    profile["subject"]["kind"] = "profile-image"
    expected = evidence.evaluate("firmware-network", production)
    actual = evidence.evaluate("firmware-network", profile)
    assert actual.blockers == expected.blockers
    assert actual.passed


def test_old_profile_kind_is_rejected_at_validation():
    data = record("emulated-system", "mini-profile-image", ["hello"], "outcome")
    with pytest.raises(ValueError):
        evidence.FirmwareEvidence.model_validate(data)


@pytest.mark.parametrize("scenario", ["A1", "A2", "A3", "A4", "A5"])
@pytest.mark.parametrize("change", ["omit", "substitute", "duplicate"])
def test_pulse_gate_requires_exactly_the_policy_checks(scenario, change):
    data = record(*GATE_CASES[0][1:])
    checks = next(item for item in data["scenarios"] if item["id"] == scenario)["checks"]
    if change == "omit":
        checks.pop()
    elif change == "substitute":
        checks[-1] = {**checks[-1], "name": "check"}
    else:
        checks.append(dict(checks[-1]))
    assert (f"Scenario {scenario} checks are not the pulse policy checks."
            in evidence.evaluate("firmware-pulses", data).blockers)


def test_pulse_policy_names_the_checks_the_evaluation_writes():
    from tracecad.esp32 import scenarios

    assert dict(evidence.PULSE_CHECKS) == {
        item.id: tuple(check.name for check in item.checks) for item in scenarios.tier_a([])}
