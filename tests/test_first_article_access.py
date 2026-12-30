import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_first_article import entry

from tracecad.api import create_app
from tracecad.cli import example
from tracecad.identity.auth import bootstrap
from tracecad.identity.db import connect
from tracecad.jobs import Jobs
from tracecad.store import Store

BASE = "/api/projects/led-circuit"
APPROVAL = BASE + "/first-article"


def test_shared_token_cannot_approve_or_request_an_unapproved_prototype(tmp_path):
    store = Store(tmp_path)
    head = store.save(example("led-circuit"), None)["revision"]
    client = TestClient(create_app(store, "token"), base_url="http://localhost",
                        headers={"Authorization": "Bearer token", "X-Trace-Request": "1"})
    proposal = client.get(APPROVAL).json()
    assert not proposal["can_approve"]
    assert client.post(APPROVAL, json={"expected": head, "fingerprint": proposal["fingerprint"]}).status_code == 403
    assert client.post(BASE + "/jobs", json={"revision": head, "kind": "manufacturing",
                                             "release": "first_article"}).status_code == 409
    assert store.inspect("led-circuit")["jobs"] == []


def test_only_an_interactive_owner_can_approve_the_current_proposal(identity_db, tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    password = "a synthetic test password"
    user = bootstrap(identity_db, "owner@example.org", password, "Owner")
    store = Store(tmp_path)
    app = create_app(store, None, identity_db=identity_db)
    owner, editor = [TestClient(app, base_url="http://localhost", headers={"X-Trace-Request": "1"}) for _ in range(2)]
    assert owner.post("/api/auth/login", json={"email": "owner@example.org", "password": password}).is_success
    invite = owner.post("/api/admin/invitations", json={"email": "editor@example.org"}).json()
    assert editor.post("/api/auth/accept", json={
        "token": invite["token"], "password": password, "display_name": "Editor"
    }).is_success
    assert editor.post("/api/auth/login", json={"email": "editor@example.org", "password": password}).is_success
    design = {**example("led-circuit"), "evidence": [entry()]}
    head = owner.post("/api/snapshots", json={"design": design, "expected": None}).json()["revision"]
    assert owner.post(BASE + "/members", json={"email": "editor@example.org", "role": "editor"}).is_success
    proposal = owner.get(APPROVAL, params={"revision": head}).json()
    assert proposal["can_approve"] and proposal["deferred"][0]["id"] == "scope"
    assert not editor.get(APPROVAL).json()["can_approve"]
    payload = {"expected": head, "fingerprint": proposal["fingerprint"]}
    assert editor.post(APPROVAL, json=payload).status_code == 403
    assert owner.post(APPROVAL, json={**payload, "fingerprint": "0" * 64}).status_code == 409
    assert owner.post(APPROVAL, json={**payload, "approved_by": "me"}).status_code == 400
    approved = owner.post(APPROVAL, json=payload)
    assert approved.is_success, approved.text
    assert approved.json()["approved_by"] == "Owner"
    with connect(identity_db) as conn:
        event = conn.execute("SELECT * FROM audit_events WHERE action='first_article.approve'").fetchone()
        assert event["actor_user_id"] == user and event["target_id"] == head
    request = {"revision": head, "kind": "manufacturing", "release": "first_article"}
    job = owner.post(BASE + "/jobs", json=request)
    assert job.is_success, job.text
    assert job.json()["release"] == "first_article"
    approval_file = store.job_dir("led-circuit", "0" * 32).parent / ".first-article.json"
    original_bytes = approval_file.read_bytes()
    original_stat = approval_file.stat()
    retry = owner.post(APPROVAL, json=payload)
    assert retry.is_success and retry.json() == approved.json()
    assert job.json()["first_article"] == {key: value for key, value in retry.json().items() if key != "can_approve"}
    assert approval_file.read_bytes() == original_bytes
    assert approval_file.stat().st_mtime_ns == original_stat.st_mtime_ns
    assert editor.post(APPROVAL, json=payload).status_code == 403
    assert owner.post(APPROVAL, json={**payload, "fingerprint": "0" * 64}).status_code == 409
    with connect(identity_db) as conn:
        assert conn.execute("SELECT count(*) AS n FROM audit_events WHERE action='first_article.approve'").fetchone()["n"] == 1
    assert owner.post(BASE + "/jobs", json={**request, "kind": "checks"}).status_code == 400
    current = store.save({**design, "notes": ["new revision"]}, head)
    assert current["revision"] != head
    assert owner.post(APPROVAL, json=payload).status_code == 409
    assert approval_file.read_bytes() == original_bytes
    assert owner.get(APPROVAL).json()["approved_by"] is None
    assert Jobs(store).run_once()
    stale = Jobs(store).get("led-circuit", job.json()["id"])
    assert stale["status"] == "failed" and not stale["files"]


def test_prototype_download_cannot_use_the_generic_file_route(tmp_path: Path):
    store = Store(tmp_path)
    revision = store.save(example("led-circuit"), None)["revision"]
    jobs = Jobs(store)
    job = jobs.submit("led-circuit", revision, "manufacturing")
    with pytest.raises(FileNotFoundError):
        jobs.file("led-circuit", job["id"], "manufacturing-first-article.zip")


def test_approval_is_audited_and_still_holds_the_project_lock_at_publication(identity_db, tmp_path, monkeypatch):
    import fcntl

    from tracecad import jobs

    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    password = "a synthetic test password"
    bootstrap(identity_db, "owner@example.org", password, "Owner")
    store = Store(tmp_path)
    owner = TestClient(create_app(store, None, identity_db=identity_db), base_url="http://localhost",
                       headers={"X-Trace-Request": "1"})
    assert owner.post("/api/auth/login", json={"email": "owner@example.org", "password": password}).is_success
    design = {**example("led-circuit"), "evidence": [entry()]}
    head = owner.post("/api/snapshots", json={"design": design, "expected": None}).json()["revision"]
    fingerprint = owner.get(APPROVAL).json()["fingerprint"]
    publish = jobs._write_job

    def check_publication(path, record):
        with connect(identity_db) as conn:
            assert conn.execute("SELECT 1 FROM audit_events WHERE action='first_article.approve' AND target_id=%s",
                                (head,)).fetchone()
        with (store.root / "locks" / "led-circuit").open("a") as competing_save, pytest.raises(BlockingIOError):
            fcntl.flock(competing_save, fcntl.LOCK_EX | fcntl.LOCK_NB)
        publish(path, record)

    monkeypatch.setattr(jobs, "_write_job", check_publication)
    assert owner.post(APPROVAL, json={"expected": head, "fingerprint": fingerprint}).is_success
    with pytest.raises(ValueError, match="measurement"):
        store.save(example("led-circuit"), head)


def test_unapproved_board_measurement_can_be_corrected_or_discarded(tmp_path):
    store = Store(tmp_path)
    design = example("led-circuit")
    base = store.save(design, None)["revision"]
    pending = store.save({**design, "evidence": [entry()]}, base)["revision"]
    installation = entry()
    installation["disposition"]["needs"] = "measurement"
    corrected = store.save({**design, "evidence": [installation]}, pending)
    assert corrected["design"]["evidence"] == [installation]
    draft = store.save({**design, "evidence": [entry()]}, corrected["revision"])
    restored = store.restore(design["name"], base, draft["revision"])
    assert restored["design"]["evidence"] == store.inspect(design["name"], base)["design"]["evidence"]


def _approve_measurement(store, project):
    from tracecad.first_article import proposal

    record = proposal(project["design"], project["revision"], {})
    path = store.job_dir(project["name"], "0" * 32).parent / ".first-article.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({**record, "approved_by": "Owner", "approved_at": "2026-12-27T10:00:00Z"}))


def test_first_board_outcome_cannot_be_erased_by_replacement_or_restore(tmp_path):
    store = Store(tmp_path)
    design = example("led-circuit")
    base = store.save(design, None)["revision"]
    draft = store.save({**design, "evidence": [entry()]}, base)
    _approve_measurement(store, draft)
    pending = store.save({**draft["design"], "notes": ["Board ordered"]}, draft["revision"])["revision"]
    with pytest.raises(ValueError, match="measurement"):
        store.save(design, pending)
    with pytest.raises(ValueError, match="measurement"):
        store.restore(design["name"], base, pending)
    failed = {"id": "scope", "category": "measurement", "status": "resolved",
              "text": "Exceeds limit", "source": "Capture 1", "result": "fail"}
    rev = store.save({**design, "evidence": [failed]}, pending)["revision"]
    with pytest.raises(ValueError, match="measurement"):
        store.restore(design["name"], base, rev)
    with pytest.raises(ValueError, match="measurement"):
        store.save({**design, "evidence": [entry()]}, rev)
    with pytest.raises(ValueError, match="measurement"):
        store.save({**design, "evidence": [dict(failed, result="pass", source=" Capture 1 ")]}, rev)
    corrected = dict(failed, result="pass", source="Capture 2", text="Within limit")
    saved = store.save({**design, "evidence": [corrected]}, rev)
    assert not any(f["code"] == "failed_measurement" for f in saved["findings"])


def test_board_measurement_reopens_on_hardware_change_and_needs_a_fresh_capture(tmp_path):
    from test_submission import passive_design

    from tracecad import fabrication

    store = Store(tmp_path)
    design = passive_design()
    design["evidence"].append(entry())
    draft = store.save(design, None)
    _approve_measurement(store, draft)
    measured = {"id": "scope", "category": "measurement", "status": "resolved",
                "source": "Startup capture A", "result": "pass", "text": "4.9 V peak"}
    design["evidence"][-1] = measured
    passed = store.save(design, draft["revision"])
    notes = store.save({**passed["design"], "notes": ["Report filed"]}, passed["revision"])
    assert notes["design"]["evidence"][-1] == measured
    design["components"][0]["value"] = "2k"
    changed = store.save(design, notes["revision"])
    reopened = changed["design"]["evidence"][-1]
    assert reopened["status"] == "open" and "result" not in reopened and "source" not in reopened
    assert reopened["disposition"] == entry()["disposition"]
    assert any("open_measurement" in reason for reason in fabrication._finding_reasons(changed["findings"], set()))
    with pytest.raises(ValueError, match="measurement"):
        store.save(design, changed["revision"])
    with pytest.raises(ValueError, match="measurement"):
        store.restore(design["name"], passed["revision"], changed["revision"])
    design["evidence"][-1] = {**measured, "source": "Startup capture B"}
    fresh = store.save(design, changed["revision"])
    assert not any(f.get("evidence") == "scope" for f in fresh["findings"])
    design["components"][0]["value"] = "3k"
    third = store.save(design, fresh["revision"])
    design["evidence"][-1] = measured
    with pytest.raises(ValueError, match="measurement"):
        store.save(design, third["revision"])


def test_old_pass_cannot_clear_a_later_failure_on_the_same_hardware(tmp_path):
    store = Store(tmp_path)
    design = {**example("led-circuit"), "evidence": [entry()]}
    pending = store.save(design, None)
    _approve_measurement(store, pending)
    passed = {"id": "scope", "category": "measurement", "status": "resolved", "text": "Peak in range",
              "source": "Capture A", "result": "pass"}
    first = store.save({**design, "evidence": [passed]}, pending["revision"])
    failed = {**passed, "text": "Peak above limit", "result": "fail", "source": "Capture B"}
    latest = store.save({**design, "evidence": [failed]}, first["revision"])
    with pytest.raises(ValueError, match="measurement"):
        store.save({**design, "evidence": [passed]}, latest["revision"])
    corrected = store.save({**design, "evidence": [{**passed, "source": "Capture C"}]}, latest["revision"])
    assert corrected["design"]["evidence"][0]["result"] == "pass"


def test_changed_characterizations_require_a_new_owner_decision(monkeypatch):
    from tracecad.first_article import proposal

    design = {"simulation_spec": {"bindings": {}}, "components": []}
    monkeypatch.setattr("tracecad.sim.qualification.prototype_review", lambda _: ([], "operator"))
    initial = proposal(design, "r", {})
    monkeypatch.setattr("tracecad.sim.qualification.prototype_review", lambda _: (["U1 missing characterization"], "operator"))
    updated = proposal(design, "r", {})
    assert updated["fingerprint"] != initial["fingerprint"]
    assert updated["exploratory"] == ["U1 missing characterization"]


def test_operator_policy_change_invalidates_approval_even_with_identical_model_labels(monkeypatch):
    from tracecad.first_article import proposal

    design = {"simulation_spec": {"bindings": {}}, "components": []}
    policy = {"solver_version": "ngspice-45", "compiled_sha256": ["a" * 64]}
    monkeypatch.setattr("tracecad.sim.qualification._approval_for", lambda _: (policy, ""))
    first = proposal(design, "r", {})
    policy["solver_version"] = "ngspice-47"
    newer = proposal(design, "r", {})
    assert newer["exploratory"] == first["exploratory"]
    assert newer["fingerprint"] != first["fingerprint"]
    policy["compiled_sha256"] = ["b" * 64]
    assert proposal(design, "r", {})["fingerprint"] != newer["fingerprint"]


@pytest.mark.parametrize(("operator", "has_deferral", "expected"), [
    ("missing", False, False),
    ("other design", False, False),
    ("matching", False, True),
    ("characterized", False, False),
    ("missing", True, True),
])
def test_first_article_is_required_only_when_an_owner_can_release_it(tmp_path, monkeypatch, operator, has_deferral, expected):
    from test_sim_gate import JobStore, approval, characterization, packaged_design

    from tracecad import first_article
    from tracecad.sim.qualification import APPROVALS_ENV

    design = packaged_design()
    if has_deferral:
        design["evidence"].append(entry())
    approvals = {
        "missing": [], "other design": [approval(design, design_sha256="0" * 64)], "matching": [approval(design)],
        "characterized": [approval(design, characterized={"U7": characterization(design)})],
    }[operator]
    policy = tmp_path / "approvals.json"
    policy.write_text(json.dumps(approvals))
    policy.chmod(0o600)
    root = tmp_path / "store"
    root.mkdir()
    monkeypatch.chdir(root)  # the policy must lie outside the project directory
    monkeypatch.setenv(APPROVALS_ENV, str(policy))
    jobs = Jobs(JobStore(root, design))
    review = jobs.first_article_review("project")
    assert ("U7 tps389001dser: missing characterization" in review["exploratory"]) is (operator != "characterized")
    assert review["requires_first_article"] is expected

    proposed = first_article.proposal(design, review["revision"], jobs._firmware("project", review["revision"]))
    assert "requires_first_article" not in proposed
    record = {**proposed, "approved_by": "Owner", "approved_at": "2026-01-01T00:00:00Z"}
    jobs._project_jobs("project").mkdir(parents=True, exist_ok=True)
    (jobs._project_jobs("project") / ".first-article.json").write_text(json.dumps(record))
    assert first_article.approved(jobs._project_jobs("project"), proposed) == record
    approved = jobs.first_article_review("project")
    assert approved["approved_by"] == "Owner"
    assert approved["requires_first_article"] is expected


def test_boundary_ports_alone_do_not_require_a_first_article(monkeypatch):
    from tracecad import jobs

    monkeypatch.setattr("tracecad.sim.qualification.has_operator_approval", lambda _: True)
    assert not jobs._requires_first_article({}, {"deferred": [], "exploratory": ["J1 port: boundary port"]})


@pytest.mark.parametrize("status", ["signed_off", "needs_sign_off"])
def test_past_owner_signoff_is_preserved_but_cannot_release_a_zip(tmp_path, status):
    store = Store(tmp_path)
    saved = store.save(example("led-circuit"), None)
    jobs = Jobs(store)
    project, revision = saved["name"], saved["revision"]
    job = jobs.submit(project, revision, "manufacturing")
    archive = "manufacturing-submission.zip"
    decision = {"name": "Previous owner", "note": "First board only"} if status == "signed_off" else None
    job.update(status="ready", files=[archive, "manufacturing-review.zip"],
               gate={"revision": revision, "status": status, "submission_files": [archive],
                     "steps": [{"id": "simulation", "status": "open"}], "sign_off": decision})
    (store.job_dir(project, job["id"]) / "job.json").write_text(json.dumps(job))
    for result in (jobs.get(project, job["id"]), jobs.refreshed(store.inspect(project))["jobs"][0]):
        assert result["gate"]["status"] == "blocked"
        assert result["gate"]["sign_off"] == decision
        assert not result["gate"]["submission_files"]
        assert result["files"] == ["manufacturing-review.zip"]
        assert result["gate"]["steps"][0]["status"] == "unverified"
    with pytest.raises(FileNotFoundError):
        jobs.open_submission(project, job["id"])


def test_first_board_risk_survives_a_revision_and_proposal(tmp_path):
    from tracecad.first_article import deferrals

    store = Store(tmp_path)
    record = entry()
    record["disposition"]["risk"] = "Relay may energize during reset"
    head = store.save({**example("led-circuit"), "evidence": [record]}, None)
    saved = store.save({**head["design"], "notes": ["Updated notes"]}, head["revision"])
    assert deferrals(saved["design"])[0]["risk"] == record["disposition"]["risk"]


def test_manufacturing_rechecks_a_revision_saved_under_the_old_review_policy(tmp_path, monkeypatch):
    from test_submission import passive_design

    store = Store(tmp_path)
    design = passive_design()
    design["evidence"] = [record for record in design["evidence"] if record["id"] != "engineering-review"]
    head = store.save(design, None)
    jobs = Jobs(store)
    original = store.inspect
    prior_warning = {"severity": "warning", "code": "routing_stale", "message": "stale copper"}
    monkeypatch.setattr(store, "inspect", lambda *args: {**original(*args), "findings": [prior_warning]})
    seen = []

    def worker(source, output, kind, *, generation_findings, revision, firmware, decisions):
        seen.extend(generation_findings)
        return {"status": "partial", "findings": generation_findings}

    monkeypatch.setattr("tracecad.jobs.run_job", worker)
    jobs.submit(head["name"], head["revision"], "manufacturing")
    assert jobs.run_once()
    assert prior_warning in seen
    assert any(finding.get("evidence") == "engineering-review" for finding in seen)
