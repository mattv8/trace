"""Release choices never change the saved design or the underlying solver or emulator result."""

import json
import shutil
import zipfile

import pytest
from fastapi.testclient import TestClient

from tracecad.api import create_app
from tracecad.cli import example
from tracecad.firmware.qualification import circuit_digest, digest
from tracecad.firmware.service import ledger_for
from tracecad.jobs import Jobs
from tracecad.store import Store


@pytest.fixture
def board(tmp_path):
    store = Store(tmp_path)
    project = store.save(example("led-circuit"), None)
    return Jobs(store), project


def test_manufacturing_evaluates_the_current_warning_set(board, monkeypatch):
    jobs, project = board
    seen = []

    def run(source, output, kind, **options):
        seen.append(options.get("decisions"))
        return {"status": "partial", "findings": []}

    monkeypatch.setattr("tracecad.jobs.run_job", run)
    jobs.submit(project["name"], project["revision"], "manufacturing")
    assert jobs.run_once()
    assert seen[0] and seen[0]["revision"] == project["revision"]
    assert seen[0]["items"] == []


@pytest.fixture
def warning(monkeypatch):
    from tracecad.sim import qualification

    item = {"id": "simulation:parameter:U6:delay", "kind": "simulation",
            "title": "Reset delay", "detail": "280 ms above max 270 ms"}
    monkeypatch.setattr(qualification, "release_warnings", lambda design: [item])
    return item


def test_api_records_and_withdraws_only_current_waivable_results(board, warning):
    jobs, project = board
    name, rev = project["name"], project["revision"]
    client = TestClient(create_app(jobs.store, None), base_url="http://localhost")
    url = f"/api/projects/{name}/release-decisions"
    state = client.get(url).json()
    request = {"expected": rev, "fingerprint": state["fingerprint"], "item_id": warning["id"],
               "kind": "false_positive", "reason": "Wrong device family in test metadata"}
    for invalid in ({"kind": "override"}, {"reason": "   "}, {"item_id": "drc"}):
        assert client.post(url, json={**request, **invalid}).status_code == 400
    response = client.post(url, json=request)
    assert response.status_code == 200, response.text
    accepted = response.json()
    decision = accepted["items"][0]["decision"]
    assert decision["author"]["kind"] == "person"
    assert client.post(url, json=request).status_code == 409
    withdrawn = client.post(url, json={"expected": rev, "fingerprint": accepted["fingerprint"],
                                       "withdraw": decision["id"]}).json()
    assert withdrawn["items"][0]["decision"] is None
    assert withdrawn["history"][0]["withdrawn"] is True
    assert jobs.store.inspect(name)["revision"] == rev


def test_bypass_only_belongs_to_next_build_and_remains_withdrawable(board, warning, monkeypatch):
    from tracecad import release_decisions

    jobs, project = board
    name, rev = project["name"], project["revision"]
    jobs.submit(name, rev, "manufacturing")
    initial = release_decisions.read(jobs, name)
    release_decisions.decide(jobs, name, rev, initial["fingerprint"], warning["id"],
                             "bypass", "Compare one package", agent=True)
    builds = []

    def run(source, output, kind, **options):
        builds.append(options["decisions"]["items"][0]["decision"])
        return {"status": "partial", "findings": []}

    monkeypatch.setattr("tracecad.jobs.run_job", run)
    assert jobs.run_once()
    assert builds == [None]  # Already queued when the decision was recorded.
    first = jobs.submit(name, rev, "manufacturing")
    jobs.submit(name, rev, "manufacturing")
    assert jobs.run_once() and jobs.run_once()
    assert [d["job_id"] for d in builds if d] == [first["id"]]
    live = release_decisions.read(jobs, name)
    assert live["items"][0]["decision"] is None
    decision = live["history"][0]
    assert decision["author"]["kind"] == "agent"
    release_decisions.withdraw(jobs, name, rev, live["fingerprint"], decision["id"], agent=False)
    snapshot = release_decisions.view(jobs._project_jobs(name), project["design"], rev,
                                      jobs._firmware(name, rev), job_id=first["id"])
    assert snapshot["items"][0]["decision"] is None


def test_failed_queue_publication_keeps_the_bypass_available(board, warning, monkeypatch):
    from tracecad import release_decisions

    jobs, project = board
    name, rev = project["name"], project["revision"]
    state = release_decisions.read(jobs, name)
    release_decisions.decide(jobs, name, rev, state["fingerprint"], warning["id"],
                             "bypass", "For the next queued build", agent=False)

    def fail_publication(path, record):
        raise OSError("Failed to publish job metadata")

    monkeypatch.setattr("tracecad.jobs._write_job", fail_publication)
    with pytest.raises(OSError):
        jobs.submit(name, rev, "manufacturing")
    assert release_decisions.read(jobs, name)["items"][0]["decision"] is not None


def test_withdrawal_during_generation_never_publishes_ready(board, warning, monkeypatch):
    from tracecad import release_decisions

    jobs, project = board
    name, rev = project["name"], project["revision"]
    state = release_decisions.read(jobs, name)
    saved = release_decisions.decide(jobs, name, rev, state["fingerprint"], warning["id"],
                                     "risk", "Fixture", agent=False)

    def run(source, output, kind, *, decisions, firmware, **kwargs):
        release_decisions.withdraw(jobs, name, rev, saved["fingerprint"], saved["history"][0]["id"], agent=True)
        (output / "manufacturing-submission.zip").write_bytes(b"stale")
        return {"status": "ready", "findings": [], "gate": {
            "status": "eligible", "revision": rev, "firmware_binding": firmware,
            "firmware": firmware["evaluation"], "release_decisions": decisions,
            "submission_files": ["manufacturing-submission.zip"],
        }}

    monkeypatch.setattr("tracecad.jobs.run_job", run)
    build = jobs.submit(name, rev, "manufacturing")
    assert jobs.run_once()
    directory = jobs.store.job_dir(name, build["id"])
    persisted = json.loads((directory / "job.json").read_text())
    assert persisted["status"] == "partial"
    assert persisted["gate"]["status"] == "blocked"
    assert not (directory / "files" / "manufacturing-submission.zip").exists()


def test_firmware_override_cannot_clear_a_later_failure_or_another_image(board):
    from tracecad import release_decisions

    jobs, project = board
    name, rev, design = project["name"], project["revision"], project["design"]
    ledger = ledger_for(jobs.store, name)
    ledger.save_scenario(rev, "U1", {"id": "functional", "end_ns": 100, "checks": [{"kind": "level"}]})

    def fail(image):
        ledger.assign(rev, "U1", "esp32-mini-1-n4", image)
        run = ledger.enqueue(rev, digest(design), "U1", "functional", "qualification", "local",
                             circuit_sha256=circuit_digest(design))
        ledger.claim("local")
        ledger.finish(run["id"], "fail", [{"status": "fail"}], "engine")

    fail("a" * 64)
    initial = release_decisions.read(jobs, name)
    approved = release_decisions.decide(jobs, name, rev, initial["fingerprint"], initial["items"][0]["id"],
                                        "override", "Emulated fixture only", agent=True)
    firmware = jobs._firmware(name, rev)
    assert firmware["evaluation"]["rows"][0]["status"] == "fail"
    assert release_decisions.firmware_overridden(firmware, approved)
    fail("a" * 64)
    assert not release_decisions.firmware_overridden(jobs._firmware(name, rev), approved)
    assert release_decisions.read(jobs, name)["items"][0]["decision"] is None
    fail("b" * 64)
    current = release_decisions.read(jobs, name)
    assert len(current["items"]) == 2
    partial = release_decisions.decide(jobs, name, rev, current["fingerprint"], current["items"][0]["id"],
                                       "override", "One failure only", agent=False)
    assert not release_decisions.firmware_overridden(jobs._firmware(name, rev), partial)


def test_editing_agents_and_people_share_the_same_decision_history(tmp_path, identity_db, warning):
    from test_project_acl import _grant, _user

    from tracecad import release_decisions
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.scoped_store import ScopedStore

    for user in ("owner", "viewer", "editor"):
        _user(identity_db, user)
    store = ScopedStore(Store(tmp_path))
    jobs = Jobs(store)
    name = "led-circuit"
    owner = Principal(identity_db, "owner", "member", "web")
    with bind(owner):
        rev = store.save(example(name), None)["revision"]
    for role in ("editor", "viewer"):
        _grant(identity_db, name, role, role)

    def accept():
        state = release_decisions.read(jobs, name, rev)
        return release_decisions.decide(jobs, name, rev, state["fingerprint"], warning["id"],
                                        "risk", "Intentional timing stress", agent=True)

    with bind(Principal(identity_db, "viewer", "member", "mcp")), pytest.raises(PermissionError):
        accept()
    with bind(Principal(identity_db, "editor", "member", "mcp", client="Test tool")):
        saved = accept()
    item = saved["items"][0]["decision"]
    assert item["author"] == {"kind": "agent", "name": "editor", "client": "Test tool"}
    with bind(owner):
        state = release_decisions.withdraw(jobs, name, rev, saved["fingerprint"], item["id"], agent=False)
        assert state["history"][0]["withdrawn_by"] == {"kind": "person", "name": "owner"}
        new_head = store.save({**example(name), "notes": ["New board revision"]}, rev)
        assert release_decisions.read(jobs, name)["history"] == []
        with pytest.raises(RuntimeError):
            release_decisions.decide(jobs, name, rev, state["fingerprint"], warning["id"], "risk",
                                     "Outdated", agent=False)
        assert store.inspect(name)["revision"] == new_head["revision"]


@pytest.mark.kicad("KICAD10_FOOTPRINT_DIR")
@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_real_download_requires_current_decisions_and_keeps_failed_result(tmp_path, warning):
    from test_submission import passive_design

    from tracecad import release_decisions

    store = Store(tmp_path)
    jobs = Jobs(store)
    design = passive_design()
    design["evidence"] = [{"id": f"advisory-{n}", "status": "open", "category": "question",
                           "text": "Unresolved advisory"} for n in range(20)]
    project = store.save(design, None)
    name, rev = project["name"], project["revision"]
    ledger = ledger_for(store, name)
    ledger.assign(rev, "U1", "esp32-mini-1-n4", "b" * 64)
    ledger.save_scenario(rev, "U1", {"id": "boot", "end_ns": 100, "checks": [{"kind": "quiet"}]})
    run = ledger.enqueue(rev, digest(project["design"]), "U1", "boot", "qualification", "local",
                         circuit_sha256=circuit_digest(project["design"]))
    ledger.claim("local")
    ledger.finish(run["id"], "fail", [{"status": "fail"}], "test engine")
    state = release_decisions.read(jobs, name)
    for item in state["items"]:
        kind = "bypass" if item["id"] == warning["id"] else "override"
        state = release_decisions.decide(jobs, name, rev, state["fingerprint"], item["id"],
                                         kind, "Deliberate test fixture", agent=True)
    job_id = jobs.submit(name, rev, "manufacturing")["id"]
    assert jobs.run_once()
    job = jobs.get(name, job_id)
    assert job["gate"]["status"] == "eligible", job["gate"]["blockers"]
    with jobs.open_submission(name, job_id) as handle, zipfile.ZipFile(handle) as archive:
        records = json.loads(archive.read("release-decisions.json"))
        assert {row["decision"]["kind"] for row in records["items"]} == {"bypass", "override"}
        assert "history" not in records
        checklist = archive.read("manufacturing-checklist.md").decode()
        assert "override by agent" in checklist and "bypass by agent" in checklist
        assert "Deliberate test fixture" in checklist
        assert json.loads(archive.read("firmware-qualification.json"))["evaluation"]["rows"][0]["status"] == "fail"
    live = release_decisions.read(jobs, name)
    consumed = next(d for d in live["history"] if d["kind"] == "bypass")
    release_decisions.withdraw(jobs, name, rev, live["fingerprint"], consumed["id"], agent=False)
    assert jobs.get(name, job_id)["gate"]["status"] == "blocked"
    with pytest.raises(FileNotFoundError):
        jobs.open_submission(name, job_id)
