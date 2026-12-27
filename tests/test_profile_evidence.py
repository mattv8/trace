import ast
import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest
from test_evidence import record

from tracecad import evidence
from tracecad.esp32.acceptance_profile import parse_profile
from tracecad.esp32.scenarios import pulse_checks


def test_generic_evidence_has_no_direct_garage_import():
    tree = ast.parse(Path("tracecad/evidence.py").read_text())
    assert not any(isinstance(node, ast.ImportFrom) and (node.module or "").startswith("tracecad.circuits.garage")
                   for node in ast.walk(tree))


@pytest.mark.parametrize("first", ["tracecad.evidence", "tracecad.esp32.faults", "tracecad.circuits.registry"])
def test_legacy_policy_import_order_and_exports(first):
    script = (
        "import importlib; "
        f"importlib.import_module({first!r}); "
        "from tracecad import evidence; "
        "from tracecad.circuits.garage import firmware; "
        "assert evidence.FAULT_RELAY_PINS == firmware.RELAY_PINS; "
        "assert evidence.FAULT_TRIGGER_PIN == firmware.TRIGGER_PIN; "
        "assert dict(evidence.FAULT_ACTIONS) == "
        "{name: action.split('=')[0] for name, action in firmware.FAULT_CASES}; "
        "assert evidence.GATES['firmware-faults'].scenarios == tuple(name for name, _ in firmware.FAULT_CASES)"
    )
    subprocess.run([sys.executable, "-c", script], check=True)


def profile():
    return parse_profile(Path("firmware/esp32_profile_example/acceptance.json").read_bytes())


def pulse_record():
    from tracecad.esp32.record import BuildRecord, build_record_intervention

    contract = profile()
    checks = pulse_checks(contract)
    data = record("emulated-peripheral", "fixture", list(checks), "shape", policy_checks=False)
    data["subject"]["target"] = "fixture-profile-rmt"
    data["subject"]["controller_sources_sha256"] = {name: "e" * 64 for name in contract.sources}
    for scenario in data["scenarios"]:
        scenario["checks"] = [{"name": name, "status": "pass", "detail": "ok"}
                              for name in checks[scenario["id"]]]
    data.update(acceptance_profile=contract.model_dump(mode="json"), acceptance_profile_sha256=contract.sha256,
                acceptance_kind="pulses")
    data["interventions"] = [
        build_record_intervention(BuildRecord("a" * 64, None, True, True, True, "fixture",
                                              acceptance_profile=contract)).model_dump(mode="json"),
        {"id": "acceptance-profile", "kind": "acceptance-profile", "description": "profile",
         "image_sha256": contract.sha256},
    ]
    return data


def test_profile_gate_uses_profile_fault_ids():
    contract = profile()
    gate = evidence.profile_gate(contract, "faults")
    assert gate.id == "firmware-profile-faults"
    assert gate.scenarios == tuple(fault.id for fault in contract.faults)
    assert json.dumps(contract.model_dump(mode="json"))


def test_profile_pulses_pass_and_reject_legacy_gate():
    data = pulse_record()
    result = evidence.evaluate("firmware-profile-pulses", data)
    assert result.passed, result.blockers
    assert not evidence.evaluate("firmware-pulses", data).passed
    assert not evidence.evaluate("firmware-profile-faults", data).passed


@pytest.mark.parametrize("sources", [{"other.cpp": "e" * 64}, {"src/main.cpp": "e" * 64, "extra.cpp": "f" * 64}])
def test_profile_source_set_must_match_subject_sources(sources):
    data = pulse_record()
    data["subject"]["controller_sources_sha256"] = sources
    assert not evidence.evaluate("firmware-profile-pulses", data).passed


def test_legacy_build_record_may_say_no_acceptance_profile_was_used():
    data = record("emulated-peripheral", "fixture", list(evidence.PULSE_CHECKS), "shape")
    data["interventions"] = [{"id": "build-record", "kind": "environment",
                              "description": "no acceptance profile was used"}]
    assert evidence.evaluate("firmware-pulses", data).passed


def test_malformed_build_profile_digest_is_still_a_marker():
    data = record("emulated-peripheral", "fixture", list(evidence.PULSE_CHECKS), "shape")
    data["interventions"] = [{"id": "build-record", "kind": "environment",
                              "description": "acceptance profile sha256 malformed;"}]
    assert not evidence.evaluate("firmware-pulses", data).passed


@pytest.mark.parametrize("gate", ["firmware-pulses", "firmware-faults"])
def test_firmware_gates_cannot_evaluate_stimulus(gate):
    item = {"method": "emulated-peripheral", "sha256": "a" * 64, "interventions": []}
    assert not evidence.evaluate_stimulus(gate, [item]).passed


def test_profile_tampering_with_rewritten_profile_digests_rejects_original_build_binding():
    data = pulse_record()
    data["acceptance_profile"]["pulses"][0]["width_ns"] += 3125
    changed = evidence.FirmwareEvidence.model_validate(data).acceptance_profile.sha256
    data["acceptance_profile_sha256"] = changed
    data["interventions"][1]["image_sha256"] = changed
    assert not evidence.evaluate("firmware-profile-pulses", data).passed


@pytest.mark.parametrize("change", ["missing", "overlong", "duplicate"])
def test_profile_requires_one_exact_build_profile_digest(change):
    data = pulse_record()
    token = f" and acceptance profile sha256 {profile().sha256}"
    data["interventions"][0]["description"] = {
        "missing": "no profile digest", "overlong": token + "0;", "duplicate": token + "; " + token + ";",
    }[change]
    assert not evidence.evaluate("firmware-profile-pulses", data).passed


def test_stripped_profile_with_only_build_digest_rejects_legacy_gate():
    data = record("emulated-peripheral", "fixture", list(evidence.PULSE_CHECKS), "shape")
    data["interventions"] = [{"id": "build-record", "kind": "environment",
                              "description": f"checked against it, acceptance profile sha256 {profile().sha256};"}]
    assert not evidence.evaluate("firmware-pulses", data).passed


@pytest.mark.parametrize("change", ["profile", "digest", "kind", "intervention", "target", "checks"])
def test_profile_pulses_reject_inconsistent_binding(change):
    data = copy.deepcopy(pulse_record())
    if change == "profile":
        data.pop("acceptance_profile")
    elif change == "digest":
        data["acceptance_profile_sha256"] = "a" * 64
    elif change == "kind":
        data["acceptance_kind"] = "faults"
    elif change == "intervention":
        data["interventions"].pop()
    elif change == "target":
        data["subject"]["target"] = "tinypico"
    else:
        data["scenarios"][0]["checks"].pop()
    assert not evidence.evaluate("firmware-profile-pulses", data).passed


def test_stripped_profile_marker_in_target_rejects_legacy_gate():
    data = pulse_record()
    for key in ("acceptance_profile", "acceptance_profile_sha256", "acceptance_kind"):
        data.pop(key)
    data["interventions"].pop()
    assert not evidence.evaluate("firmware-pulses", data).passed


def fault_record():
    contract = profile()
    data = pulse_record()
    data["acceptance_kind"] = "faults"
    data["scenarios"] = record("emulated-peripheral", "fixture",
                               [case.id for case in contract.faults], "shape")["scenarios"]
    for scenario, case in zip(data["scenarios"], contract.faults, strict=True):
        scenario["checks"] = [{"name": name, "status": "pass", "detail": "ok"} for name in evidence.FAULT_CHECKS]
        scenario["closures"] = [{"fault": case.id, "gpio": contract.trigger_gpio, "closure_ns": 5, "window_ns": 10}]
        action = case.action.split("=")[0]
        item = {"id": f"{case.id}-fault-0-{action}",
                "kind": "guest-state" if action == "poke" else "environment",
                "description": f"schedule={contract.trigger}:{case.action}"}
        if action == "poke":
            item.update(image_sha256=data["subject"]["firmware_sha256"], count=1, confirmed_by="tap W GPIO18 enable")
        data["interventions"].append(item)
    return data


def test_profile_faults_pass_and_reject_wrong_trigger_closure():
    data = fault_record()
    result = evidence.evaluate("firmware-profile-faults", data)
    assert result.passed, result.blockers
    data["scenarios"][0]["closures"][0]["gpio"] = 19
    assert not evidence.evaluate("firmware-profile-faults", data).passed


@pytest.mark.parametrize("field", ["id", "description", "confirmed_by", "image_sha256"])
def test_profile_faults_reject_altered_intervention(field):
    data = fault_record()
    data["interventions"][-1][field] = "wrong"
    assert not evidence.evaluate("firmware-profile-faults", data).passed
