import json
import shutil
import sqlite3
import zlib
from types import SimpleNamespace

import pytest
from test_fabrication import write_artifacts
from test_sim_gate import approval, base_design, packaged_design

from tracecad import engineering, lab_results, manufacturing, review
from tracecad.review_handoff import _item, handoff
from tracecad.sim import qualification, service


def test_open_disposition_preserves_action_and_finding():
    design = {"evidence": [{"id": "connector", "status": "open", "disposition": {
        "responsible": "Owner", "action": "Inspect connector. Record the result.",
        "needs": "measurement", "limit": "48 V peak, 0.25 A",
    }}]}
    blockers = [{"step": "checks", "code": "open_item", "evidence": "connector",
                 "message": "Connector rated 100 V."}]
    _, actions = manufacturing._actions(blockers, design, [{"id": "connector", "about": "Connector rated 100 V."}])
    action = actions[0]
    assert action["action"] == "Inspect connector. Record the result."
    assert action["responsible"] == "Owner"
    assert action["needs"] == "measurement"
    assert action["limit"] == "48 V peak, 0.25 A"
    assert action["source"] == "disposition"
    assert action["finding"] == "Connector rated 100 V."


def test_handoff_does_not_double_punctuate_disposition():
    item = {"id": "x", "disposition": {"responsible": "Owner", "action": "Inspect.",
                                      "limit": "48 V.", "risk": "Damage."}}
    assert ".." not in _item(item)


def test_resolved_record_does_not_reuse_disposition():
    design = {"evidence": [{"id": "connector", "status": "resolved", "category": "decision", "source": "review",
                            "disposition": {"responsible": "Old owner", "action": "Old action."}}]}
    blocker = {"step": "checks", "code": "other", "evidence": "connector", "message": "New finding."}
    _, actions = manufacturing._actions([blocker], design, [])
    assert actions[0]["source"] == "finding"
    assert actions[0]["action"] == "New finding."
    assert "responsible" not in actions[0]


def test_blocker_without_evidence_still_has_an_action():
    blocker = {"step": "checks", "code": "native", "message": "Fix the board. Run the check again."}
    _, actions = manufacturing._actions([blocker], {}, [])
    assert actions[0]["action"] == "Fix the board."


def test_refused_engineering_review_keeps_disposition():
    design = base_design()
    design["evidence"][0].pop("source")
    design["evidence"][0]["disposition"] = {"responsible": "Owner", "action": "Add the source."}
    finding = next(row for row in engineering.validate(design) if row["code"] == "no_validation_profile")
    _, actions = manufacturing._actions([{**finding, "step": "checks"}], design, [])
    assert actions[0]["action"] == "Add the source."


def test_unresolved_footprint_finding_keeps_disposition():
    design = base_design()
    design["components"][0]["footprint"] = "Project:custom"
    design["project_footprints"] = {"custom": {}}
    design["evidence"].append({"id": "footprint-custom", "status": "resolved", "category": "decision",
                               "text": "reviewed", "source": "memo",
                               "disposition": {"responsible": "Owner", "action": "Find the drawing."}})
    finding = next(row for row in engineering.validate(design) if row["code"] == "footprint_review")
    _, actions = manufacturing._actions([{**finding, "step": "checks"}], design, [])
    assert actions[0]["action"] == "Find the drawing."


def _store(tmp_path):
    (tmp_path / "evidence").mkdir()
    return SimpleNamespace(evidence_dir=lambda _: tmp_path / "evidence" / "board",
                           designs=lambda *_: iter(()))


def _save_result(store, revision, settings, compiled, *, purpose="release", check="pass"):
    report = {"purpose": purpose, "settings": settings, "status": "simulated", "engine": "ngspice",
              "compiled_sha256": compiled["compiled_sha256"], "models": compiled["models"],
              "checks": [{"name": "voltage", "status": check}]}
    lab_results.remember(store, "board", revision, "page", json.dumps(report))


def test_latest_manufacturing_gate_handles_missing_and_malformed_candidates():
    from tracecad.lab_reconciliation import (
        latest_manufacturing_gate,
        latest_manufacturing_gate_readonly,
    )

    project = {"revision": "rev", "jobs": []}
    assert latest_manufacturing_gate(object(), None, "board", project) == (None, None)
    for job_id in (None, 5, "invalid"):
        project["jobs"] = [{"revision": "rev", "kind": "manufacturing", "status": "ready", "id": job_id}]
        with pytest.raises(ValueError, match="manufacturing gate metadata is invalid"):
            latest_manufacturing_gate(object(), None, "board", project)
        with pytest.raises(ValueError, match="manufacturing gate metadata is invalid"):
            latest_manufacturing_gate_readonly(object(), "board", project)


def test_latest_manufacturing_gate_refreshes_latest_and_propagates_missing_metadata():
    from tracecad.lab_reconciliation import latest_manufacturing_gate

    candidate = {"id": "a" * 32, "revision": "rev", "kind": "manufacturing"}
    project = {"revision": "rev", "jobs": [candidate, {**candidate, "id": "b" * 32}]}
    gate = {"revision": "rev"}
    jobs = SimpleNamespace(get=lambda name, job_id: {"id": job_id, "status": "ready", "gate": gate})
    manufacturing, refreshed_gate = latest_manufacturing_gate(object(), jobs, "board", project)
    assert manufacturing["id"] == "a" * 32
    assert refreshed_gate == gate

    def missing_job(*_):
        raise FileNotFoundError("/private/job.json")

    jobs.get = missing_job
    with pytest.raises(ValueError, match="^manufacturing gate metadata is unavailable$"):
        latest_manufacturing_gate(object(), jobs, "board", project)

    def denied_job(*_):
        raise PermissionError("denied")

    jobs.get = denied_job
    with pytest.raises(PermissionError, match="denied"):
        latest_manufacturing_gate(object(), jobs, "board", project)


@pytest.mark.parametrize(("step", "probe_count", "stage", "estimate", "cap"), [
    (12.5e-6, 30, "preflight binary output estimate", "19443448", "16.0 MiB"),
    (1e-6, 1, "preflight transient sample budget", "1000001", "100000"),
])
def test_reconciliation_scopes_qualification_budget_to_affected_cases(
        tmp_path, step, probe_count, stage, estimate, cap):
    from tracecad.lab_reconciliation import reconcile_release_simulation
    from tracecad.sim.contracts import excess

    design, revision = base_design(), "a" * 32
    base = design["simulation_spec"]["testbenches"][0]
    for i in range(probe_count):
        ref = f"RX{i}"
        design["components"].append({**design["components"][0], "ref": ref, "pins": {"1": f"N{i}", "2": "GND"}})
        design["simulation_spec"]["bindings"][ref] = dict(design["simulation_spec"]["bindings"]["R1"])
    wide = {**base, "id": "wide", "analysis": "tran", "duration_s": 0.98 if probe_count == 30 else 1.0,
            "step_s": step, "solver": {"max_step_s": step},
            "sources": [{"id": f"S{i}", "net": f"N{i}", "kind": "dc", "value": 1.0}
                        for i in range(probe_count)],
            "probes": [{"id": f"v{i}", "kind": "voltage", "net": f"N{i}"} for i in range(probe_count)],
            "assertions": [{**base["assertions"][0], "probe": "v0", "effect": "tran"}],
            "corners": [{"id": "nominal"}, {"id": "hot"}]}
    design["simulation_spec"]["testbenches"].append(wide)
    if probe_count == 30:
        assert excess(wide) is None
    store = _store(tmp_path)
    for settings in ({"bench": "dc"}, {"bench": "wide", "corner": "nominal"}):
        compiled = service.compile_report(design, settings)
        assert compiled["status"] == "compiled", compiled.get("limitations")
        _save_result(store, revision, settings, compiled)

    result = reconcile_release_simulation(store, "board", design, revision)
    prerequisites = {row["id"]: row for row in result["prerequisites"]}
    budget = prerequisites["simulation-output-budget"]
    assert budget["cases"] == ["wide/nominal", "wide/hot"]
    assert budget["case_count"] == 2
    assert budget["next_actor"] == "editor"
    assert budget["applies_to"] == "both"
    assert all(text in budget["cause"] for text in (stage, estimate, cap))
    assert "coverage" not in prerequisites
    cases = {f"{row['bench']}/{row['corner']}": row for row in result["cases"]}
    assert cases["dc/nominal"]["status"] == "matched_pass"
    assert cases["dc/nominal"]["allowance_exceeded"] is False
    assert "reason" not in cases["dc/nominal"]
    assert cases["wide/nominal"]["status"] == "matched_pass"
    assert cases["wide/nominal"]["allowance_exceeded"] is True
    assert all(text in cases["wide/nominal"]["reason"] for text in ("wide/nominal", stage, estimate, cap))
    assert result["qualification_status"] == "not_run"
    assert result["qualification_skipped"] == 3
    gate = {"revision": revision, "steps": [{"id": "simulation", "status": "skipped",
            "skipped": [{"cause": "budget", "cases": ["wide/nominal", "wide/hot"]}]}]}
    result = reconcile_release_simulation(store, "board", design, revision, gate)
    budget = next(row for row in result["prerequisites"] if row["id"] == "simulation-output-budget")
    assert budget["cases"] == ["wide/nominal", "wide/hot"]
    assert budget["case_count"] == 2
    assert result["qualification_state"] == "not_run"
    assert result["qualification_skipped"] == 3


def test_reconciliation_counts_only_release_cases_skipped_after_timeout(tmp_path):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    design = base_design()
    bench = design["simulation_spec"]["testbenches"][0]
    design["simulation_spec"]["testbenches"].append({
        **bench, "id": "wide", "corners": [{"id": "nominal"}, {"id": "hot"}],
    })
    gate = {"revision": "rev", "steps": [{
        "id": "simulation", "status": "fail", "qualification_status": "failed",
        "failed_cases": {"failed": 0, "total": 3, "cases": []},
        "skipped": [{"cause": qualification.NOT_RUN, "cases": ["wide/nominal", "wide/hot", "other/nominal"]}],
    }]}
    result = reconcile_release_simulation(_store(tmp_path), "board", design, "rev", gate)
    assert result["qualification_state"] == "ran"
    assert result["qualification_status"] == "failed"
    assert result["qualification_skipped"] == 2


def test_reconciliation_handles_extreme_transient_ratio(tmp_path):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    design = base_design()
    bench = design["simulation_spec"]["testbenches"][0]
    bench.update(analysis="tran", duration_s=1e5, step_s=1e-308)
    bench["assertions"][0]["effect"] = "tran"
    result = reconcile_release_simulation(_store(tmp_path), "board", design, "rev")
    assert any(row["id"] == "simulation-output-budget" for row in result["prerequisites"])


def test_budget_blockers_are_not_misclassified_as_coverage(monkeypatch):
    from tracecad.lab_reconciliation import _prerequisites
    from tracecad.sim import qualification

    design = base_design()
    bench = design["simulation_spec"]["testbenches"][0]
    design["simulation_spec"]["testbenches"].append({
        **bench, "id": "wide", "analysis": "tran", "duration_s": 1.0, "step_s": 1e-6,
        "assertions": [{**bench["assertions"][0], "effect": "tran"}],
    })
    names = ["dc/nominal", "wide/nominal"]
    monkeypatch.setattr(qualification, "preflight", lambda _: {
        "blockers": ["bench wide: transient sample budget exceeded", "oversized bench diagnostic"],
        "oversized_cases": [{"message": "oversized bench diagnostic"}],
    })
    rows = _prerequisites(design, "missing", [], names, legacy=False)
    assert [row["id"] for row in rows] == ["simulation-output-budget"]
    assert rows[0]["cases"] == ["wide/nominal"]


def test_budget_prerequisite_cause_is_bounded_for_many_benches(monkeypatch):
    from tracecad.lab_reconciliation import _prerequisites
    from tracecad.sim import qualification

    design = base_design()
    bench = design["simulation_spec"]["testbenches"][0]
    design["simulation_spec"]["testbenches"] = [
        {**bench, "id": f"wide{i}", "analysis": "tran", "duration_s": 1.0, "step_s": 1e-6,
         "assertions": [{**bench["assertions"][0], "effect": "tran"}]}
        for i in range(32)
    ]
    monkeypatch.setattr(qualification, "preflight", lambda _: {"blockers": []})
    names = [f"wide{i}/nominal" for i in range(32)]
    budget = _prerequisites(design, "missing", [], names, legacy=False)[0]
    assert len(budget["cause"]) <= 500
    assert "wide0/nominal" in budget["cause"]
    assert "+31 more" in budget["cause"]
    assert budget["cases"] == names


def test_automatic_reconciliation_does_not_require_operator_policy(tmp_path, monkeypatch):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    monkeypatch.delenv("TRACE_SIM_APPROVALS", raising=False)
    design = packaged_design()
    result = reconcile_release_simulation(_store(tmp_path), "board", design, "rev")
    assert result["operator_policy_state"] == "missing"
    assert not any(row["id"].startswith("operator-") for row in result["prerequisites"])
    assert result["qualification_state"] == "not_run"
    paths = {row["id"]: row for row in result["release_paths"]}
    assert "required" not in paths["operator_approval"]["production"].lower()
    assert "required" not in paths["model_characterization"]["production"].lower()


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_passing_solver_matrix_with_undecided_warning_is_blocked_but_qualified(tmp_path):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    design = packaged_design("tps3808g01", parameters={"release_delay": 0.04})
    directory = tmp_path / "artifacts"
    write_artifacts(directory, design)
    gate = manufacturing.qualify(directory, design, "a" * 32, [])
    report = json.loads((directory / "simulation.json").read_text())
    step = next(row for row in gate["steps"] if row["id"] == "simulation")
    assert report["qualification_state"] == "ran"
    assert report["passed"] is True
    assert report["runs"] and all(run["passed"] for run in report["runs"])
    assert any(item["kind"] == "simulation" and item["decision"] is None
               for item in gate["release_decisions"]["items"])
    assert gate["status"] == "blocked"
    assert step["status"] == "fail"
    assert step["qualification_status"] == "pass"
    store = _store(tmp_path)
    result = reconcile_release_simulation(store, "board", design, "a" * 32, gate)
    assert result["qualification_state"] == "ran"
    assert result["qualification_status"] == "pass"
    assert result["qualification_failed"] == 0
    stale = reconcile_release_simulation(store, "board", design, "b" * 32, gate)
    assert stale["qualification_status"] == "not_run"


@pytest.mark.parametrize(("state", "runs", "outcome"), [
    ("ran", [{"passed": False, "settings": {"bench": "dc"}}], "failed"),
    ("not_run", [], "not_run"),
])
def test_general_gate_preserves_failed_and_not_run_outcomes(tmp_path, monkeypatch, state, runs, outcome):
    from tracecad import qualification as legacy_qualification
    from tracecad.lab_reconciliation import reconcile_release_simulation

    design = base_design()
    directory = tmp_path / "artifacts"
    write_artifacts(directory, design)
    report = {"qualification_state": state, "passed": False, "blockers": ["simulation unavailable"], "runs": runs}
    monkeypatch.setattr(legacy_qualification, "simulate", lambda *_: report)
    gate = manufacturing.qualify(directory, design, "rev", [])
    step = next(row for row in gate["steps"] if row["id"] == "simulation")
    assert gate["status"] == "blocked"
    assert step["qualification_status"] == outcome
    result = reconcile_release_simulation(_store(tmp_path), "board", design, "rev", gate)
    assert result["qualification_status"] == outcome
    assert result["qualification_state"] == state
    if runs:
        assert result["failed_cases"] == ["dc/nominal"]


def test_automatic_reconciliation_ignores_obsolete_skipped_policy_causes(tmp_path, monkeypatch):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    monkeypatch.delenv("TRACE_SIM_APPROVALS", raising=False)
    design = base_design()
    gate = {"revision": "rev", "steps": [{"id": "simulation", "status": "skipped", "skipped": [
        {"cause": "No operator approval matches this design revision.", "cases": ["dc/nominal"]},
        {"cause": "The engineering review is missing or names no source.", "cases": ["dc/nominal"]},
    ]}]}
    result = reconcile_release_simulation(_store(tmp_path), "board", design, "rev", gate)
    assert not {row["id"] for row in result["prerequisites"]} & {"operator-approval", "engineering-review"}
    assert result["qualification_state"] == "not_run"


def test_reconciliation_reports_lab_passes_separately_from_skipped_gate(tmp_path, monkeypatch):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    design, revision = base_design(), "a" * 32
    design["evidence"] = []
    store = _store(tmp_path)
    compiled = service.compile_report(design, {"bench": "dc"})
    _save_result(store, revision, {"bench": "dc"}, compiled)
    _save_result(store, revision, {"bench": "dc"}, compiled, purpose="diagnostic")
    monkeypatch.delenv("TRACE_SIM_APPROVALS", raising=False)
    gate = {"revision": revision, "release": "first_article", "steps": [{"id": "simulation", "status": "skipped",
             "skipped": [{"cause": "The engineering review is missing or names no source.", "cases": ["dc/nominal"]}]}]}
    result = reconcile_release_simulation(store, "board", design, revision, gate)
    assert result["lab_matched_pass"] == 1
    assert result["passing_assertions"] == 1
    assert result["excluded_diagnostics"] == 1
    assert result["qualification_state"] == "not_run"
    assert result["qualification_skipped"] == 1
    assert result["operator_policy_state"] == "missing"
    prerequisites = {entry["id"]: entry for entry in result["prerequisites"]}
    assert prerequisites["engineering-review"]["next_actor"] == "reviewer"
    assert prerequisites["operator-approval"]["next_actor"] == "operator"
    assert len(prerequisites) == len(result["prerequisites"])


def test_first_article_timeout_is_not_a_prerequisite(tmp_path):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    design = base_design()
    design["simulation_spec"]["testbenches"][0]["id"] = "wide"
    skipped = [{"cause": qualification.NOT_RUN, "cases": ["wide/nominal"]}]
    gate = {"revision": "rev", "release": "first_article",
            "steps": [{"id": "simulation", "status": "fail", "skipped": skipped}]}
    result = reconcile_release_simulation(_store(tmp_path), "board", design, "rev", gate)
    assert result["qualification_skipped"] == 1
    assert "simulation-prerequisites" not in {row["id"] for row in result["prerequisites"]}


def test_first_article_requires_model_limits_and_matching_operator_policy(tmp_path, monkeypatch):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    design = packaged_design()
    design["simulation_spec"]["bindings"]["U7"].pop("operating_limits")
    policy = tmp_path / "policy.json"
    policy.write_text("[]")
    monkeypatch.setenv("TRACE_SIM_APPROVALS", str(policy))
    result = reconcile_release_simulation(_store(tmp_path), "board", design, "rev",
                                          {"revision": "rev", "release": "first_article"})
    prerequisites = {row["id"]: row for row in result["prerequisites"]}
    assert result["operator_policy_state"] == "configured"
    assert prerequisites["operator-approval"]["applies_to"] == "both"
    assert "matches this design" in prerequisites["operator-approval"]["cause"]
    assert prerequisites["binding-operating-limits"]["next_actor"] == "editor"
    assert prerequisites["binding-operating-limits"]["applies_to"] == "both"
    paths = {row["id"]: row for row in result["release_paths"]}
    assert paths["built_board_measurements"]["applies_to"] == "production_only"
    assert "matching" in paths["operator_approval"]["first_article"].lower()


def test_storage_unavailable_is_not_claimed_as_missing(tmp_path, monkeypatch):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    store = _store(tmp_path)
    monkeypatch.setattr(lab_results, "list_results", lambda *_: (_ for _ in ()).throw(sqlite3.DatabaseError("private")))
    result = reconcile_release_simulation(store, "board", base_design(), "rev")
    assert result["lab_results_available"] is False
    assert result["available"] is False
    assert "private" not in str(result)


def test_eviction_query_failure_marks_storage_unavailable(tmp_path, monkeypatch):
    from tracecad import lab_reconciliation

    store = _store(tmp_path)
    monkeypatch.setattr(lab_reconciliation, "_unretained", lambda *_: (_ for _ in ()).throw(sqlite3.Error("private")))
    result = lab_reconciliation.reconcile_release_simulation(store, "board", base_design(), "rev")
    assert result["lab_results_available"] is False
    assert result["available"] is False
    assert "private" not in str(result)


def test_corrupt_one_result_does_not_stop_other_cases(tmp_path, monkeypatch):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    design, revision = base_design(), "a" * 32
    bench = design["simulation_spec"]["testbenches"][0]
    design["simulation_spec"]["testbenches"].append({**bench, "id": "second"})
    store = _store(tmp_path)
    _save_result(store, revision, {"bench": "dc"}, service.compile_report(design, {"bench": "dc"}))
    _save_result(store, revision, {"bench": "second"}, service.compile_report(design, {"bench": "second"}))
    bad_id = next(row["id"] for row in lab_results.list_results(store, "board") if row["settings"]["bench"] == "dc")
    original = lab_results.get_result
    def corrupt(store, name, identifier):
        if identifier == bad_id:
            raise zlib.error("private")
        return original(store, name, identifier)
    monkeypatch.setattr(lab_results, "get_result", corrupt)
    result = reconcile_release_simulation(store, "board", design, revision)
    assert result["cases"][0]["status"] == "stale"
    assert result["cases"][0]["reason"] == "stored Lab report could not be read"
    assert result["cases"][1]["status"] == "matched_pass"
    assert "private" not in str(result)


def test_recursive_policy_is_invalid(tmp_path, monkeypatch):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    monkeypatch.setenv("TRACE_SIM_APPROVALS", "private")
    monkeypatch.setattr(qualification, "load_approvals", lambda: (_ for _ in ()).throw(RecursionError("private")))
    result = reconcile_release_simulation(_store(tmp_path), "board", base_design(), "rev")
    assert result["operator_policy_state"] == "invalid"
    assert "private" not in str(result)


def test_matching_policy_waives_only_operator_characterization_on_first_article(tmp_path, monkeypatch):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    design = packaged_design()
    path = tmp_path / "policy.json"
    path.write_text(json.dumps([approval(design)]))
    path.chmod(0o600)
    monkeypatch.setenv("TRACE_SIM_APPROVALS", str(path))
    gate = {"revision": "rev", "release": "first_article", "steps": [{"id": "simulation", "status": "skipped",
            "skipped": [{"cause": "Packaged models without a characterization in the operator's approval: U7.",
                         "cases": ["dc/nominal"]}]}]}
    result = reconcile_release_simulation(_store(tmp_path), "board", design, "rev", gate)
    prerequisites = {row["id"]: row for row in result["prerequisites"]}
    assert "operator-approval" not in prerequisites
    assert prerequisites["operator-characterization"]["applies_to"] == "production_only"
    assert prerequisites["operator-characterization"]["next_actor"] == "operator"


def _qualified_gate(design: dict, revision: str) -> dict:
    report = qualification.qualify_first_article(design, revision)
    return {"revision": revision, "release": "first_article",
            "steps": [{"id": "simulation", "status": "skipped", "skipped": report["skipped"]}]}


def _policy(tmp_path, monkeypatch, approvals: list[dict]) -> None:
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(approvals))
    path.chmod(0o600)
    monkeypatch.setenv("TRACE_SIM_APPROVALS", str(path))


def test_absent_operator_approval_is_one_operator_prerequisite(tmp_path, monkeypatch):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    design = packaged_design()
    _policy(tmp_path, monkeypatch, [])
    result = reconcile_release_simulation(_store(tmp_path), "board", design, "rev", _qualified_gate(design, "rev"))
    prerequisites = {row["id"]: row for row in result["prerequisites"]}
    assert prerequisites["operator-approval"]["cause"] == "No operator approval in the configured policy matches this design revision."
    assert prerequisites["operator-approval"]["next_actor"] == "operator"
    assert prerequisites["operator-approval"]["applies_to"] == "both"
    assert "operator-approval-scope" not in prerequisites


def test_scope_mismatched_operator_approval_keeps_its_own_cause(tmp_path, monkeypatch):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    design = packaged_design()
    digests = {ref: "f" * 64 for ref in design["simulation_spec"]["bindings"]}
    _policy(tmp_path, monkeypatch, [approval(design, models=digests)])
    result = reconcile_release_simulation(_store(tmp_path), "board", design, "rev", _qualified_gate(design, "rev"))
    prerequisites = {row["id"]: row for row in result["prerequisites"]}
    assert "operator-approval" not in prerequisites
    scope = prerequisites["operator-approval-scope"]
    assert "stale or incomplete" in scope["cause"]
    assert scope["next_actor"] == "operator"
    assert scope["applies_to"] == "both"


def test_invalid_operator_characterization_makes_policy_invalid(tmp_path, monkeypatch):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    design = packaged_design()
    record = {"evidence": "datasheet", "limitations_sha256": "0" * 64, "operating_limits": {}, "parameters": {}}
    _policy(tmp_path, monkeypatch, [approval(design, characterized={"U7": record})])
    result = reconcile_release_simulation(_store(tmp_path), "board", design, "rev", _qualified_gate(design, "rev"))
    prerequisites = {row["id"]: row for row in result["prerequisites"]}
    assert result["operator_policy_state"] == "invalid"
    assert prerequisites["operator-approval"]["cause"] == "Operator approval policy is invalid or does not match this design."
    assert prerequisites["operator-approval"]["next_actor"] == "operator"


def test_unknown_operator_characterization_names_are_an_operator_issue(tmp_path, monkeypatch):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    design = packaged_design()
    limits = {"temperature_c": [-40, 85], "bogus": [0, 1]}
    record = {"evidence": "datasheet", "limitations_sha256": "0" * 64, "operating_limits": limits, "parameters": {}}
    _policy(tmp_path, monkeypatch, [approval(design, characterized={"U7": record})])
    result = reconcile_release_simulation(_store(tmp_path), "board", design, "rev", _qualified_gate(design, "rev"))
    prerequisites = {row["id"]: row for row in result["prerequisites"]}
    names = prerequisites["operator-characterization-names"]
    assert names["next_actor"] == "operator"
    assert names["applies_to"] == "both"
    assert "No operator approval" not in names["cause"]
    assert "operator-approval" not in prerequisites


def test_reconciliation_compiles_case_without_whole_design_inspection(tmp_path, monkeypatch):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    design, revision = base_design(), "a" * 32
    store = _store(tmp_path)
    _save_result(store, revision, {"bench": "dc"}, service.compile_report(design, {"bench": "dc"}))
    monkeypatch.setattr(service, "compile_report", lambda *_: (_ for _ in ()).throw(AssertionError("redundant inspection")))
    result = reconcile_release_simulation(store, "board", design, revision)
    assert result["lab_matched_pass"] == 1


def test_reconciliation_stale_missing_failed_and_invalid_policy(tmp_path, monkeypatch):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    design, revision = base_design(), "a" * 32
    bench = design["simulation_spec"]["testbenches"][0]
    design["simulation_spec"]["testbenches"] = [{**bench, "id": name} for name in ("stale", "missing", "failed")]
    store = _store(tmp_path)
    compiled = service.compile_report(design, {"bench": "stale"})
    _save_result(store, revision, {"bench": "stale"}, {**compiled, "models": {"R1": "old"}})
    _save_result(store, revision, {"bench": "failed"}, service.compile_report(design, {"bench": "failed"}), check="fail")
    path = tmp_path / "private-policy"
    path.write_text('[{"secret": "sensitive-reviewer"}]')
    monkeypatch.setenv("TRACE_SIM_APPROVALS", str(path))
    result = reconcile_release_simulation(store, "board", design, revision)
    assert (result["lab_stale"], result["lab_missing"], result["lab_matched_fail"]) == (1, 1, 1)
    assert result["operator_policy_state"] == "invalid"
    assert "sensitive-reviewer" not in str(result)
    assert str(path) not in str(result)
    assert "approval 1:" not in str(result)


def test_handoff_reports_unreadable_lab_archive_without_zero_counts(tmp_path, monkeypatch):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    design, revision = base_design(), "a" * 32
    monkeypatch.delenv("TRACE_SIM_APPROVALS", raising=False)
    monkeypatch.setattr(lab_results, "list_results", lambda *_: (_ for _ in ()).throw(sqlite3.DatabaseError("private")))
    gate = {"revision": revision, "steps": [{"id": "simulation", "status": "pass"}]}
    reconciliation = reconcile_release_simulation(_store(tmp_path), "board", design, revision, gate)
    text = handoff("board", {"revision": revision, "kicad": {"state": "unknown"}, "items": [],
                             "package": {"state": "not_run", "firmware": None, "blockers": []},
                             "simulation_reconciliation": reconciliation})
    assert "- Lab release comparison unavailable." in text
    assert "matched passes" not in text
    assert "- Simulation qualification: ran; 0 skipped, 0 failed." in text
    assert "private" not in text


def test_package_handoff_removes_duplicate_simulation_prefix(monkeypatch):
    monkeypatch.setattr(review, "recorded_qualification", lambda *_: {})
    monkeypatch.setattr(review, "release_firmware_summary", lambda *_: {"valid": False})
    store = SimpleNamespace(inspect=lambda *_: {"design": {}})
    gate = {"status": "blocked", "steps": [{"id": "simulation", "label": "Simulation"}],
            "blockers": [{"step": "simulation", "message": "simulation: not approved"}], "required_evidence": []}
    package = review._package(store, "board", "rev", {"status": "failed", "gate": gate}, [], [])
    text = handoff("board", {"revision": "rev", "kicad": {"state": "unknown"}, "items": [], "package": package})
    assert "- Simulation: not approved" in text
    assert "- Simulation: simulation:" not in text


def test_review_attaches_reconciliation_to_review_and_package(tmp_path, monkeypatch):
    design, revision = base_design(), "a" * 32
    store = _store(tmp_path)
    store.inspect = lambda *_: {"name": "board", "revision": revision, "design": design, "jobs": [], "findings": []}
    monkeypatch.setattr(review, "_kicad", lambda *_: ({"state": "unknown"}, []))
    monkeypatch.setattr(review, "_stored_findings", lambda *_: [])
    monkeypatch.setattr(review, "_job_findings", lambda *_: [])
    monkeypatch.setattr(review, "_package", lambda *_: {
        "state": "not_run", "firmware": None, "blockers": []})
    result = review.read(store, None, "board")
    assert result["simulation_reconciliation"] is result["package"]["simulation_reconciliation"]
    assert "- Lab release cases:" in result["handoff"]
    assert "- Simulation qualification: not run" in result["handoff"]


def test_absent_and_invalid_spec_have_no_cases(tmp_path, monkeypatch):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    store = _store(tmp_path)
    monkeypatch.delenv("TRACE_SIM_APPROVALS", raising=False)
    assert reconcile_release_simulation(store, "board", {}, "rev") is None
    result = reconcile_release_simulation(store, "board", {"simulation_spec": {}}, "rev")
    assert result["available"] is False
    assert result["release_cases_total"] == 0
    assert result["cases"] == []


def test_eviction_count_and_nonrelease_runs_are_not_attributed(tmp_path, monkeypatch):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    design, revision = base_design(), "a" * 32
    store = _store(tmp_path)
    compiled = service.compile_report(design, {"bench": "dc"})
    _save_result(store, revision, {"bench": "dc", "gen_type": "pulse"}, compiled)
    _save_result(store, "b" * 32, {"bench": "dc"}, compiled)
    with sqlite3.connect(lab_results._path(store, "board")) as db:
        db.execute("INSERT INTO evicted_results VALUES (?, ?)", ("c" * 64, 1))
    monkeypatch.delenv("TRACE_SIM_APPROVALS", raising=False)
    result = reconcile_release_simulation(store, "board", design, revision)
    assert result["lab_missing"] == 1
    assert result["unretained_results_count"] == 1


def test_qualification_summary_only_uses_matching_revision(tmp_path, monkeypatch):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    store = _store(tmp_path)
    monkeypatch.delenv("TRACE_SIM_APPROVALS", raising=False)
    design = base_design()
    gate = {"revision": "rev", "steps": [{"id": "simulation", "status": "fail",
            "failed_cases": {"failed": 1, "cases": ["dc/nominal"]}}]}
    matched = reconcile_release_simulation(store, "board", design, "rev", gate)
    assert matched["qualification_state"] == "ran"
    assert matched["qualification_status"] == "failed"
    assert matched["qualification_failed"] == 1
    assert matched["failed_cases"] == ["dc/nominal"]
    unmatched = reconcile_release_simulation(store, "board", design, "other", gate)
    assert unmatched["qualification_state"] == "not_run"
    assert unmatched["qualification_failed"] == 0


@pytest.mark.parametrize(("outcome", "state"), [("failed", "ran"), ("not_run", "not_run")])
def test_explicit_qualification_outcome_is_independent_of_gate_status(tmp_path, outcome, state):
    from tracecad.lab_reconciliation import reconcile_release_simulation

    gate = {"revision": "rev", "steps": [{"id": "simulation", "status": "fail",
                                           "qualification_status": outcome}]}
    result = reconcile_release_simulation(_store(tmp_path), "board", base_design(), "rev", gate)
    assert result["qualification_status"] == outcome
    assert result["qualification_state"] == state
