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


def test_visual_enrichment_preserves_snapshot_and_scope(board, warning, monkeypatch):
    from tracecad import release_decisions
    from tracecad.sim import qualification

    jobs, project = board
    name, rev = project["name"], project["revision"]
    visual = {"type": "parameter_range"}
    monkeypatch.setattr(qualification, "release_warning_visuals", lambda design: {warning["id"]: visual, "inactive": {}})

    def check(state):
        plain = release_decisions.view(jobs._project_jobs(name), project["design"], rev, jobs._firmware(name, rev))
        assert "visuals" not in plain
        assert {key: value for key, value in state.items() if key != "visuals"} == plain
        assert state["visuals"] == {warning["id"]: visual}
        return state

    initial = check(release_decisions.read(jobs, name))
    saved = check(release_decisions.decide(jobs, name, rev, initial["fingerprint"], warning["id"],
                                           "risk", "Reviewed", agent=False))
    assert saved["history"][0]["scope"] == initial["items"][0]["scope"]
    check(release_decisions.withdraw(jobs, name, rev, saved["fingerprint"], saved["history"][0]["id"], agent=False))


def test_firmware_visuals_merge_and_sort_checks(board):
    from tracecad import release_decisions

    item = {"id": "firmware:item", "kind": "firmware", "ref": "U1", "image": "abc", "scenario": "test"}
    scenario = {"id": "test", "end_ns": 100, "observe_from_ns": 5, "checks": [
        {"kind": "level", "gpio": 4}, {"kind": "serial", "contains": "READY", "after_ns": 10}]}
    design = board[1]["design"]
    run = {"kind": "qualification", "design_sha256": digest(design),
           "ref": "U1", "image": "abc", "scenario": scenario, "status": "fail", "seq": 1,
           "checks": [{"status": "pass", "detail": "ok"}, {"status": "fail", "detail": "missing"}]}
    visuals = release_decisions._firmware_visuals(design, {"snapshot": {"runs": [run]}}, [item], None)
    rows = visuals[item["id"]]["checks"]
    assert [row["status"] for row in rows] == ["fail", "pass"]
    assert rows[0]["serial_match"] == {"mode": "contains", "text": "READY"}
    assert rows[0]["after_ns"] == 10
    assert rows[1]["gpio"] == 4
    run["checks"] = [{"status": "fail"}]
    assert release_decisions._firmware_visuals(design, {"snapshot": {"runs": [run]}}, [item], None) == {}


def test_untimed_serial_observes_from_power_on():
    from tracecad.release_decisions import _firmware_rows

    run = {"scenario": {"end_ns": 20000000, "observe_from_ns": 10000000, "checks": [
        {"kind": "level", "gpio": 4}, {"kind": "serial", "contains": "READY"}]},
        "checks": [{"status": "fail", "detail": "gpio"}, {"status": "pass", "detail": "serial"}]}
    end, observe, rows = _firmware_rows(run)
    assert (end, observe) == (20000000, 10000000)
    assert rows[0]["observe_from_ns"] == 10000000
    assert rows[1]["observe_from_ns"] == 0
    assert rows[1]["after_ns"] is None


def test_read_uses_one_ledger_snapshot_and_rejects_mismatched_visuals(board, monkeypatch):
    from tracecad import release_decisions
    from tracecad.firmware.ledger import Ledger
    from tracecad.jobs import _firmware_binding

    jobs, project = board
    name, rev, design = project["name"], project["revision"], project["design"]
    ledger = ledger_for(jobs.store, name)
    ledger.assign(rev, "U1", "esp32-mini-1-n4", "a" * 64)
    ledger.save_scenario(rev, "U1", {"id": "functional", "end_ns": 100,
                                      "checks": [{"kind": "level", "gpio": 4}]})
    run = ledger.enqueue(rev, digest(design), "U1", "functional", "qualification", "local",
                         circuit_sha256=circuit_digest(design))
    ledger.claim("local")
    ledger.finish(run["id"], "fail", [{"status": "fail", "detail": "failed"}], "engine")
    original = Ledger.snapshot
    calls = []

    def snapshot_once(self, revision):
        calls.append(revision)
        return original(self, revision)

    monkeypatch.setattr(Ledger, "snapshot", snapshot_once)
    state = release_decisions.read(jobs, name, rev)
    assert calls == [rev]
    item = next(item for item in state["items"] if item["kind"] == "firmware")
    assert state["visuals"][item["id"]]["checks"][0]["detail"] == "failed"

    snapshot = original(ledger, rev)
    firmware = _firmware_binding(design, rev, snapshot)
    mismatched = {**snapshot, "assignments": {}}
    assert release_decisions._with_visuals(state, design, firmware, mismatched)["visuals"] == {}


def test_firmware_visual_ignores_cleared_newer_failure(board):
    from tracecad import release_decisions
    from tracecad.firmware.qualification import evaluate

    design = board[1]["design"]
    item = {"id": "fw", "kind": "firmware", "ref": "U1", "image": "abc", "scenario": "test"}
    scenario = {"id": "test", "end_ns": 100, "checks": [{"kind": "level", "gpio": 4}]}
    common = {"kind": "qualification", "design_sha256": digest(design), "ref": "U1", "target": "target",
              "image": "abc", "scenario": scenario}
    old = {**common, "digest": "old", "status": "fail", "finished_order": 1,
           "checks": [{"status": "fail", "detail": "old failure"}]}
    new = {**common, "digest": "new", "status": "fail", "finished_order": 2,
           "checks": [{"status": "fail", "detail": "cleared failure"}]}
    passed = {**common, "digest": "new", "status": "pass", "started_order": 3,
              "checks": [{"status": "pass", "detail": "passed"}]}
    ledger = {"assignments": {}, "history": [old, new, passed]}
    firmware = {"revision": "rev", "evaluation": evaluate(design, "rev", ledger)}
    visuals = release_decisions._firmware_visuals(design, firmware, [item], ledger)
    assert visuals["fw"]["checks"][0]["detail"] == "old failure"


def test_firmware_visual_uses_circuit_equivalent_previous_revision(board):
    from tracecad import release_decisions
    from tracecad.firmware.qualification import evaluate

    old_design = board[1]["design"]
    design = {**old_design, "silkscreen": {"notes": "updated"}}
    assert digest(design) != digest(old_design)
    assert circuit_digest(design) == circuit_digest(old_design)
    item = {"id": "fw", "kind": "firmware", "ref": "U1", "image": "abc", "scenario": "test"}
    run = {"kind": "qualification", "design_sha256": digest(old_design), "circuit_sha256": circuit_digest(old_design),
           "revision": "rev1", "ref": "U1", "target": "target", "image": "abc", "digest": "old",
           "status": "fail", "finished_order": 1,
           "scenario": {"id": "test", "end_ns": 100, "checks": [{"kind": "level", "gpio": 4}]},
           "checks": [{"status": "fail", "detail": "previous revision"}]}
    ledger = {"assignments": {}, "history": [run]}
    firmware = {"revision": "rev2", "evaluation": evaluate(design, "rev2", ledger)}
    visuals = release_decisions._firmware_visuals(design, firmware, [item], ledger)
    assert visuals["fw"]["checks"][0]["detail"] == "previous revision"
    assert visuals["fw"]["target"] == "target"


def test_firmware_visual_omits_target_when_run_has_none(board):
    from tracecad import release_decisions
    from tracecad.firmware.qualification import evaluate

    design = board[1]["design"]
    item = {"id": "fw", "kind": "firmware", "ref": "U9", "image": "abc", "scenario": "test"}
    run = {"kind": "qualification", "design_sha256": digest(design), "circuit_sha256": circuit_digest(design),
           "revision": "rev1", "ref": "U9", "image": "abc", "digest": "old",
           "status": "fail", "finished_order": 1,
           "scenario": {"id": "test", "end_ns": 100, "checks": [{"kind": "level", "gpio": 4}]},
           "checks": [{"status": "fail", "detail": "classic run"}]}
    ledger = {"assignments": {}, "history": [run]}
    firmware = {"revision": "rev2", "evaluation": evaluate(design, "rev2", ledger)}
    visuals = release_decisions._firmware_visuals(design, firmware, [item], ledger)
    assert visuals["fw"]["checks"][0]["detail"] == "classic run"
    assert "target" not in visuals["fw"]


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


@pytest.mark.parametrize("withdraw", [False, True])
def test_withdrawal_during_generation_never_publishes_ready(board, warning, monkeypatch, withdraw):
    from tracecad import release_decisions

    jobs, project = board
    name, rev = project["name"], project["revision"]
    state = release_decisions.read(jobs, name)
    saved = release_decisions.decide(jobs, name, rev, state["fingerprint"], warning["id"],
                                     "risk", "Fixture", agent=False)

    def run(source, output, kind, *, decisions, firmware, **kwargs):
        erc = {"sheets": [{"violations": []}]}
        drc = {"violations": [], "unconnected_items": [], "schematic_parity": []}
        for filename, report in (("erc.json", erc), ("drc.json", drc), ("parity.json", drc)):
            (output / filename).write_text(json.dumps(report))
        if withdraw:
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
    archive = directory / "files" / "manufacturing-submission.zip"
    if withdraw:
        assert persisted["status"] == "partial"
        assert persisted["gate"]["status"] == "blocked"
        assert any("Release inputs changed during the build" in blocker["message"]
                   for blocker in persisted["gate"]["blockers"])
        assert not archive.exists()
    else:
        assert persisted["status"] == "ready"
        assert persisted["gate"]["status"] == "eligible"
        assert archive.read_bytes() == b"stale"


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
    assert initial["visuals"] == {}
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
