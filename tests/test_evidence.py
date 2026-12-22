import copy
import json

import pytest
from pydantic import BaseModel, ValidationError, model_serializer

from tracecad import evidence

GATE_CASES = [
    ("firmware-pulses", "emulated-peripheral", "fixture", ["A1", "A2", "A3", "A4", "A5"], "shape"),
    ("firmware-faults", "emulated-peripheral", "fixture", ["A6", "A7", "A8", "A9"], "shape"),
    ("firmware-network", "emulated-system", "production-image", ["B1", "B2", "B3", "B4", "B5", "B6", "B7"], "outcome"),
    ("firmware-ota", "emulated-system", "test-key-image", ["B8"], "outcome"),
]


def record(method, kind, scenarios, repro):
    return {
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
        "scenarios": [{"id": scenario, "passed": True, "checks": [{"name": "check", "status": "pass",
                       "detail": "ok"}], "pin_trace_sha256": "2" * 64, "shape_sha256": "3" * 64,
                       "cpu_time_spread_ns": 0, "runs": 3, "reproducibility": repro,
                       "closures": [{"fault": "reset", "gpio": 25, "closure_ns": 5, "window_ns": 10}]}
                      for scenario in scenarios],
        "interventions": [], "not_evidence_for": ["other"], "created_at": "2026-12-21T00:00:00+00:00",
    }


@pytest.mark.parametrize("gate,method,kind,scenarios,repro", GATE_CASES)
def test_firmware_gate_happy_paths(gate, method, kind, scenarios, repro):
    result = evidence.evaluate(gate, record(method, kind, scenarios, repro))
    assert result.passed, result.blockers
    assert set(evidence.PHYSICAL_ONLY).issubset(result.not_evidence_for)
    assert "other" in result.not_evidence_for


@pytest.mark.parametrize("gate,method,kind,scenarios,repro", GATE_CASES)
def test_mock_never_satisfies_firmware_gate(gate, method, kind, scenarios, repro):
    data = record(method, kind, scenarios, repro)
    data["method"] = "mock"
    assert not evidence.evaluate(gate, data).passed


@pytest.mark.parametrize("change,field", [
    (lambda r: r.update(method="emulated-system"), "method"),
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
    data = record(*GATE_CASES[1][1:])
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
    data = record(*GATE_CASES[1][1:])
    result = evidence.evaluate("firmware-faults", data)
    assert result.passed and result.closures[0] == {
        "scenario": "A6", "fault": "reset", "gpio": 25, "closure_ns": 5, "window_ns": 10,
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
