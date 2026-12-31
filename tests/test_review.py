import json
from collections import Counter

import pytest

from tracecad.cli import example
from tracecad.fabrication import required_evidence
from tracecad.jobs import Jobs
from tracecad.manufacturing import qualify
from tracecad.store import Store


def assert_never_greener(gate, review, counted=()):
    open_items = [item for item in review["items"] if item["state"] == "open"]
    identifiers = {item["id"] for item in open_items}
    findings = {(finding["code"], finding["message"]) for item in open_items for finding in item["findings"]
                if not finding["accepted"]}
    if review["kicad"]["state"] != "unknown":
        findings.update((finding["code"], finding["message"]) for finding in counted)
    messages = {blocker["message"] for blocker in review["package"]["blockers"]}
    for blocker in gate["blockers"]:
        assert (blocker.get("evidence") in identifiers or blocker["message"] in messages
                or (blocker.get("step") == "checks" and (blocker["code"], blocker["message"]) in findings))
    if gate["status"] == "blocked":
        assert review["package"]["state"] != "eligible"


def assert_nothing_lost(findings, review, counted=()):
    expected = Counter((finding["code"], finding["message"]) for finding in findings)
    shown = Counter((finding["code"], finding["message"]) for item in review["items"] for finding in item["findings"])
    if review["kicad"]["state"] != "unknown":
        shown.update((finding["code"], finding["message"]) for finding in counted)
    assert not expected - shown, expected - shown


@pytest.fixture
def project(tmp_path):
    store = Store(tmp_path / "store")
    design = example("led-circuit")
    design["name"] = "board"
    revision = store.save(design, None)["revision"]
    return store, Jobs(store), revision


def save_job(store, revision, **changes):
    identifier = "a" * 32
    folder = store.job_dir("board", identifier)
    (folder / "files").mkdir(parents=True)
    job = {"id": identifier, "revision": revision, "kind": "checks", "status": "ready",
           "created_at": "2026-01-01", "findings": [], "files": []}
    job.update(changes)
    (folder / "job.json").write_text(json.dumps(job))
    return folder


def reports(folder, erc=None, drc=None):
    erc = erc if erc is not None else {"sheets": [{"violations": []}]}
    drc = drc if drc is not None else {"violations": [], "unconnected_items": [], "schematic_parity": []}
    for name, value in (("erc.json", erc), ("drc.json", drc)):
        (folder / "files" / name).write_text(json.dumps(value))
    path = folder / "job.json"
    job = json.loads(path.read_text())
    job["files"] = ["erc.json", "drc.json"]
    path.write_text(json.dumps(job))


def test_no_finished_job_is_unknown(project):
    from tracecad.review import read

    store, jobs, revision = project
    result = read(store, jobs, "board")
    assert result["revision"] == revision
    assert result["kicad"]["state"] == "unknown"
    assert result["kicad"]["erc"] is None
    assert result["package"]["state"] == "not_run"


def test_project_evidence_required_before_and_after_export(project):
    from tracecad.review import read

    store, jobs, revision = project
    design = store.inspect("board")["design"]
    design["rules"] = {"evidence": [
        {"id": f"requirement-{index}", "about": f"Requirement {index}", "categories": ["decision"],
         "required": index < 5} for index in range(6)
    ]}
    design["evidence"] = [record("placement-origin", "decision", "open")]
    revision = store.save(design, revision)["revision"]

    def items():
        result = read(store, jobs, "board")
        return result, {item["id"]: item for item in result["items"]}

    result, rows = items()
    assert result["package"]["state"] == "not_run"
    for index in range(6):
        item = rows[f"requirement-{index}"]
        assert item["required"] is (index < 5)
        assert item["project_required"] is (index < 5)
        assert item["profile_required"] is None
        assert item["accepts_sources"] == ["project_rule"]
    origin = rows["placement-origin"]
    assert origin["accepts"] == ["decision"]
    assert origin["accepts_sources"] == ["profile"]
    assert origin["profile_required"] is None

    design = store.inspect("board")["design"]
    design["rules"]["evidence"].append(
        {"id": "placement-origin", "about": "Origin", "categories": ["decision"]}
    )
    revision = store.save(design, revision)["revision"]
    _, rows = items()
    assert rows["placement-origin"]["accepts_sources"] == ["project_rule", "profile"]
    assert rows["placement-origin"]["project_required"] is True

    gate = {"status": "blocked", "steps": [], "blockers": [], "required_evidence": [
        {"id": "placement-origin", "about": "Origin", "categories": ["decision"], "satisfied": False}
    ]}
    save_job(store, revision, kind="manufacturing", gate=gate)
    _, rows = items()
    assert rows["placement-origin"]["profile_required"] is True
    assert rows["requirement-0"]["profile_required"] is False

    design = store.inspect("board")["design"]
    design["evidence"].append(record("another-record", "decision", "open"))
    store.save(design, revision)
    result, rows = items()
    assert result["package"]["state"] == "not_run"
    origin = rows["placement-origin"]
    assert origin["project_required"] is True
    assert origin["profile_required"] is None
    assert origin["accepts_sources"] == ["project_rule", "profile"]


def test_profile_categories_refuse_wrong_pre_export_record():
    from tracecad.review import _items

    design = {"evidence": [record("placement-origin", "datasheet")]}
    item = _items({"design": design}, [], None, {}, True)[0]
    assert item["accepts"] == ["decision"]
    assert item["why"] == "refused"
    assert item["refusal"] == "only a decision resolves it"


def test_empty_category_intersection_is_not_blamed_on_one_rule():
    from tracecad.review import _items

    design = {"rules": {"evidence": [{"id": "placement-origin", "about": "Origin", "categories": ["datasheet"]}]},
              "evidence": [record("placement-origin", "decision")]}
    gate = {"required_evidence": [{"id": "placement-origin", "about": "Origin",
                                   "categories": ["decision"], "satisfied": False}]}
    item = next(row for row in _items({"design": design}, [], gate, {}, True) if row["id"] == "placement-origin")
    assert item["accepts"] == []
    assert (item["why"], item["refusal"]) == ("refused", "no category resolves it")


def test_project_footprint_and_failed_measurement_remain_open():
    from tracecad.review import _items

    design = {"components": [{"footprint": "Project:sensor"}],
              "project_footprints": {"sensor": {"source": "Drawing 123"}},
              "evidence": [{"id": "bench", "status": "resolved", "category": "measurement",
                            "text": "Too high", "source": "Scope", "result": "fail"}]}
    items = {item["id"]: item for item in _items({"design": design}, [], None, {}, True)}
    assert items["footprint-sensor"]["why"] == "missing"
    assert items["footprint-sensor"]["footprint_source"] == "Drawing 123"
    assert items["bench"]["state"] == "open"
    design["evidence"].append({"id": "footprint-sensor", "status": "resolved", "category": "decision",
                               "text": "Checked", "source": "Drawing 123"})
    items = {item["id"]: item for item in _items({"design": design}, [], None, {}, True)}
    assert items["footprint-sensor"]["state"] == "resolved"
    design["evidence"][-1]["source"] = None
    items = {item["id"]: item for item in _items({"design": design}, [], None, {}, True)}
    assert items["footprint-sensor"]["why"] == "refused"


def test_first_article_package_is_not_a_production_submission(project):
    from tracecad.review import _package
    from tracecad.review_handoff import handoff

    store, _, revision = project
    gate = {"status": "eligible", "release": "first_article", "steps": [], "blockers": [],
            "actions": [{"step": "checks", "action": "Review"}],
            "required_evidence": [], "submission_files": ["manufacturing-first-article.zip"]}
    package = _package(store, "board", revision, {"status": "ready", "gate": gate}, [], [])
    assert package["output"] == "first article"
    assert package["actions"] == gate["actions"]
    review = {"revision": revision, "kicad": {"state": "unknown"}, "package": package, "items": []}
    assert "first article" in handoff("board", review)


def test_failed_job_without_reports_is_unknown(project):
    from tracecad.review import read

    store, jobs, revision = project
    termination = {"kind": "timeout", "step": "parity.json", "transient": True}
    save_job(store, revision, status="failed", termination=termination)
    result = read(store, jobs, "board")
    assert result["kicad"]["state"] == "unknown"
    assert result["kicad"]["termination"] == termination
    assert all(result["kicad"][key] is None for key in ("erc", "drc", "parity"))
    assert result["kicad"]["problems"]


@pytest.mark.parametrize("evidence", [
    [],
    [{"id": "engineering-review", "category": "decision", "text": "Reviewed", "status": "open"}],
    [{"id": "engineering-review", "category": "datasheet", "text": "Reviewed", "source": "sheet", "status": "resolved"}],
    [{"id": "engineering-review", "category": "decision", "text": "Reviewed", "source": "review", "status": "resolved"}],
    [{"id": "pin-review", "category": "decision", "text": "Reviewed", "source": "review", "status": "resolved"}],
])
def test_gate_blockers_remain_visible(project, tmp_path, evidence):
    from tracecad.review import read

    store, jobs, revision = project
    if evidence:
        design = store.inspect("board")["design"]
        design["evidence"] = evidence
        revision = store.save(design, revision)["revision"]
    inspected = store.inspect("board")
    gate = qualify(tmp_path, inspected["design"], revision, [dict(finding) for finding in inspected["findings"]])
    save_job(store, revision, kind="manufacturing", gate=gate)
    result = read(store, jobs, "board")
    assert_never_greener(gate, result)
    assert_nothing_lost(inspected["findings"], result)


@pytest.mark.parametrize("problem", ["parity_unavailable", "invalid_report"])
def test_report_that_cannot_check_parity_is_not_clean(project, problem):
    from tracecad.review import read

    store, jobs, revision = project
    folder = save_job(store, revision, findings=[{"severity": "error", "code": problem, "message": "incomplete"}])
    reports(folder)
    result = read(store, jobs, "board")
    assert result["kicad"]["state"] == "unknown"
    assert result["kicad"]["parity"] is None
    assert result["kicad"]["problems"] == ["incomplete"]


def test_violation_counts_are_separate_and_not_duplicated_as_items(project):
    from tracecad.review import read

    store, jobs, revision = project
    finding = {"severity": "error", "code": "overlap", "message": "Collision"}
    folder = save_job(store, revision, findings=[finding])
    reports(folder, drc={"violations": [{"type": "overlap", "description": "Collision"}],
                         "unconnected_items": [], "schematic_parity": []})
    result = read(store, jobs, "board")
    assert (result["kicad"]["erc"], result["kicad"]["drc"], result["kicad"]["parity"]) == (0, 1, 0)
    assert all(f["code"] != "overlap" for item in result["items"] for f in item["findings"])


def test_informational_exclusions_do_not_count_as_actionable_kicad_violations(project):
    from tracecad.review import read

    store, jobs, revision = project
    reports(save_job(store, revision), erc={"sheets": [{"violations": [{"type": "pin", "severity": "exclusion"}]}]})
    state = read(store, jobs, "board")["kicad"]
    assert (state["state"], state["erc"]) == ("clean", 0)


def test_violation_details_are_grouped_by_check_with_errors_first(project):
    from tracecad.review import read

    store, jobs, revision = project
    reports(save_job(store, revision),
            erc={"sheets": [{"violations": [{"type": "pin_open", "description": "Open pin", "severity": "warning"}]}]},
            drc={"violations": [{"type": "silk", "description": "Clipped", "severity": "warning"},
                                *[{"type": "overlap", "description": "Collision"}] * 2],
                 "unconnected_items": [{"type": "unconnected_items", "description": "Missing connection"}],
                 "schematic_parity": [{"type": "net_conflict", "description": "Wrong net"}]})
    result = read(store, jobs, "board")
    kicad = result["kicad"]
    assert (kicad["erc"], kicad["drc"], kicad["parity"]) == (1, 4, 1)
    assert kicad["violations"] == {
        "erc": [{"severity": "warning", "code": "pin_open", "message": "Open pin", "count": 1}],
        "drc": [{"severity": "error", "code": "overlap", "message": "Collision", "count": 2},
                {"severity": "error", "code": "unconnected_items", "message": "Missing connection", "count": 1},
                {"severity": "warning", "code": "silk", "message": "Clipped", "count": 1}],
        "parity": [{"severity": "error", "code": "net_conflict", "message": "Wrong net", "count": 1}],
    }
    assert "Schematic parity error `net_conflict`: Wrong net" in result["handoff"]


def test_violation_details_are_bounded_but_counts_are_not(project):
    from tracecad.review import MAX_VIOLATIONS, read

    store, jobs, revision = project
    violations = [{"type": "overlap", "description": f"Collision {index}"} for index in range(MAX_VIOLATIONS + 5)]
    reports(save_job(store, revision),
            drc={"violations": violations, "unconnected_items": [], "schematic_parity": []})
    result = read(store, jobs, "board")
    assert len(result["kicad"]["violations"]["drc"]) == MAX_VIOLATIONS
    assert result["kicad"]["drc"] == MAX_VIOLATIONS + 5
    assert f"DRC: and {MAX_VIOLATIONS + 5 - 12} more" in result["handoff"]


def test_foreign_required_evidence_is_visible(project):
    from tracecad.review import read

    store, jobs, revision = project
    gate = {"status": "blocked", "steps": [], "blockers": [{"step": "audit", "message": "Need audit", "evidence": "audit"}],
            "required_evidence": [{"id": "audit", "about": "Outside audit", "categories": ["decision"], "satisfied": False}]}
    save_job(store, revision, kind="manufacturing", gate=gate)
    result = read(store, jobs, "board")
    item = next(row for row in result["items"] if row["id"] == "audit")
    assert (item["state"], item["why"], item["accepts"], item["required"]) == ("open", "missing", ["decision"], True)
    assert result["package"]["blockers"] == []


def test_old_gate_requires_rebuilding(project):
    from tracecad.review import read

    store, jobs, revision = project
    save_job(store, revision, kind="manufacturing", gate={"status": "blocked", "steps": [], "blockers": []})
    result = read(store, jobs, "board")
    assert "does not say which records" in result["package"]["blockers"][0]["message"]


def test_superseded_package_is_not_eligible(project):
    from tracecad.fabrication import REQUIRED_STEPS, target_of
    from tracecad.review import read

    store, jobs, revision = project
    design = store.inspect("board")["design"]
    firmware = jobs._firmware("board", revision)
    gate = {"status": "eligible", "steps": [
        {"id": step, "status": "pass", "revision": revision} for step in REQUIRED_STEPS
    ], "blockers": [], "required_evidence": [], "fabrication": target_of(design),
        "firmware_binding": firmware, "firmware": firmware["evaluation"]}
    save_job(store, revision, kind="manufacturing", gate=gate)
    assert read(store, jobs, "board", revision)["package"]["state"] == "eligible"
    design["notes"] = ["another revision"]
    store.save(design, revision)
    package = read(store, jobs, "board", revision)["package"]
    assert package["state"] == "blocked"
    assert any("newer revision" in item["message"] for item in package["blockers"])


def test_prior_resolution_is_shown_when_a_record_reopens(project):
    from tracecad.review import read

    store, jobs, revision = project
    design = store.inspect("board")["design"]
    design["evidence"] = [{"id": "engineering-review", "category": "decision", "text": "Reviewed",
                           "status": "resolved", "source": "review"}]
    resolved = store.save(design, revision)["revision"]
    design = store.inspect("board")["design"]
    design["components"][0]["value"] += " changed"
    store.save(design, resolved)
    item = next(row for row in read(store, jobs, "board")["items"] if row["id"] == "engineering-review")
    assert item["why"] == "reopened"
    assert item["resolution"]["revision"] == resolved
    assert item["resolution"]["changes"]["changed"]


def test_a_corrupt_report_is_unknown(project):
    from tracecad.review import read

    store, jobs, revision = project
    folder = save_job(store, revision)
    reports(folder)
    (folder / "files" / "erc.json").write_text("{broken")
    assert read(store, jobs, "board")["kicad"]["state"] == "unknown"


def test_job_on_another_revision_is_not_used(project):
    from tracecad.review import read

    store, jobs, revision = project
    folder = save_job(store, revision)
    reports(folder)
    design = store.inspect("board")["design"]
    design["notes"] = ["new revision"]
    store.save(design, revision)
    assert read(store, jobs, "board")["kicad"]["state"] == "unknown"


def test_manufacturing_job_does_not_repeat_stored_findings(project):
    from tracecad.review import read

    store, jobs, revision = project
    stored = store.inspect("board")["findings"]
    extra = {"severity": "warning", "code": "ground_plane", "message": "Plane is split"}
    save_job(store, revision, kind="manufacturing", findings=[*stored, extra],
             gate={"status": "blocked", "steps": [], "blockers": [], "required_evidence": []})
    items = read(store, jobs, "board")["items"]
    actual = [(f["code"], f["message"]) for item in items for f in item["findings"]]
    for finding in stored:
        assert actual.count((finding["code"], finding["message"])) == sum(
            row["code"] == finding["code"] and row["message"] == finding["message"] for row in stored
        )
    assert actual.count((extra["code"], extra["message"])) == 1


def test_unreadable_history_is_not_reported_as_complete(project, monkeypatch):
    from tracecad.review import read

    store, jobs, revision = project
    design = store.inspect("board")["design"]
    design["evidence"] = [{"id": "engineering-review", "category": "decision", "text": "Review needed", "status": "open"}]
    revision = store.save(design, revision)["revision"]
    first = next(store.designs("board", revision))
    monkeypatch.setattr(store, "designs", lambda *_: iter([first, ("unreadable", None, {})]))
    item = next(row for row in read(store, jobs, "board")["items"] if row["id"] == "engineering-review")
    assert item["why"] == "not_resolved"
    assert not item["history_complete"]


@pytest.mark.parametrize(("category", "text", "refusal"), [
    ("calculation", "12 V 0.1 A", "only a measurement resolves it"),
    ("measurement", "49 V 0.1 A", "48 V voltage limit exceeded"),
])
def test_refused_measurements_remain_open(project, category, text, refusal):
    from tracecad.review import read

    store, jobs, revision = project
    design = store.inspect("board")["design"]
    design["rules"] = {"evidence": [{"id": "supply", "about": "Supply measurement", "categories": ["measurement"],
                                     "max_voltage_v": 48, "max_current_a": 0.5}]}
    design["evidence"] = [{"id": "supply", "category": category, "text": text, "status": "resolved", "source": "lab"}]
    store.save(design, revision)
    item = next(row for row in read(store, jobs, "board")["items"] if row["id"] == "supply")
    assert (item["why"], item["refusal"]) == ("refused", refusal)


def test_identical_open_record_texts_keep_their_own_findings(project):
    from tracecad.review import read

    store, jobs, revision = project
    design = store.inspect("board")["design"]
    design["evidence"] = [{"id": identifier, "category": "decision", "text": "Same text", "status": "open"}
                          for identifier in ("first", "second")]
    store.save(design, revision)
    items = {row["id"]: row for row in read(store, jobs, "board")["items"]}
    assert [row["code"] for row in items["first"]["findings"]] == ["open_decision"]
    assert [row["code"] for row in items["second"]["findings"]] == ["open_decision"]


def test_combined_rule_finding_is_shown_on_each_affected_record(project):
    from tracecad.review import read

    store, jobs, revision = project
    design = store.inspect("board")["design"]
    design["rules"] = {"evidence": [{"id": identifier, "about": identifier, "categories": ["measurement"]}
                                     for identifier in ("first", "second")]}
    store.save(design, revision)
    items = {row["id"]: row for row in read(store, jobs, "board")["items"]}
    for identifier in ("first", "second"):
        assert "unverified_assumptions" in [finding["code"] for finding in items[identifier]["findings"]]


def test_finding_label_keeps_the_code_unchanged(project):
    from tracecad.review import read

    store, jobs, _ = project
    items = read(store, jobs, "board")["items"]
    item = next(item for item in items if item["id"].startswith("finding:"))
    assert item["label"] == item["id"].removeprefix("finding:")


@pytest.mark.parametrize("problem", ["parity_unavailable", "invalid_report"])
def test_uncounted_kicad_violation_remains_visible(project, problem):
    from tracecad.review import read

    store, jobs, revision = project
    violation = {"severity": "error", "code": "overlap", "message": "Collision"}
    folder = save_job(store, revision, findings=[violation, {"severity": "error", "code": problem, "message": "incomplete"}])
    reports(folder, drc={"violations": [{"type": "overlap", "description": "Collision"}],
                         "unconnected_items": [], "schematic_parity": []})
    review = read(store, jobs, "board")
    assert review["kicad"]["state"] == "unknown"
    assert review["kicad"]["drc"] is None
    assert any(finding["code"] == "overlap" for item in review["items"] for finding in item["findings"])


@pytest.mark.parametrize("identifier", ["engineering-review", "not-in-design"])
def test_gate_blocker_is_listed_unless_its_evidence_item_is_open(project, identifier):
    from tracecad.review import read

    store, jobs, revision = project
    design = store.inspect("board")["design"]
    design["evidence"] = [{"id": "engineering-review", "category": "decision", "text": "Done",
                           "status": "resolved", "source": "review"}]
    revision = store.save(design, revision)["revision"]
    gate = {"status": "blocked", "steps": [], "required_evidence": [],
            "blockers": [{"step": "audit", "message": "Needs attention", "evidence": identifier}]}
    save_job(store, revision, kind="manufacturing", gate=gate)
    result = read(store, jobs, "board")
    assert any(blocker["message"] == "Needs attention" for blocker in result["package"]["blockers"])


@pytest.mark.parametrize(("rows", "expected"), [
    ([{"status": "pass"}], "pass"),
    ([{"status": "exception", "exception": {"reason": "bench"}}], "exception"),
    ([{"status": "pass"}, {"status": "fail"}], "fail"),
    ([{"status": "missing"}], "skipped"),
    ([{"status": "unrecognised"}], None),
])
def test_firmware_status_uses_recorded_qualification(project, monkeypatch, rows, expected):
    from tracecad.review import read

    store, jobs, _ = project
    monkeypatch.setattr("tracecad.review.recorded_qualification", lambda *_: {"fingerprint": "f" * 64, "rows": rows})
    monkeypatch.setattr(jobs, "_firmware", lambda *_: {"evaluation": {"status": "blocked"}})
    assert read(store, jobs, "board")["package"]["firmware"] == expected


def record(identifier, category, status="resolved", text="Reviewed"):
    result = {"id": identifier, "category": category, "status": status, "text": text}
    if status == "resolved":
        result["source"] = "review"
    return result


@pytest.mark.parametrize("case", [
    "overhang-datasheet", "overhang-decision", "overhang-open", "pin-open", "pin-resolved",
    "measurement-calculation", "measurement-limit", "required-missing", "required-open",
    "required-wrong", "required-resolved", "amplifier", "led", "garage", "general",
])
@pytest.mark.parametrize("old", [False, True], ids=["current", "legacy"])
def test_real_gates_and_findings_are_accounted_for(tmp_path, monkeypatch, case, old):
    from tracecad.review import read

    example_name = {"garage": "garage-controller", "amplifier": "amplifier"}.get(case, "led-circuit")
    design = example(example_name)
    if case == "general":
        from test_sim_gate import base_design, lock_bindings

        design = base_design()
        for component in design["components"]:
            component["footprint"] = "Resistor_SMD:R_0402_1005Metric"
            component.pop("mpn", None)
        lock_bindings(design)
    if case == "garage":
        def unavailable(*_args):
            raise RuntimeError("solver unavailable in review test")

        monkeypatch.setattr("tracecad.lab._analyze", unavailable)
    design["name"] = "board"
    design["evidence"] = [] if case != "garage" else design.get("evidence", [])
    additions = []
    if case.startswith("overhang"):
        category = "datasheet" if case == "overhang-datasheet" else "decision"
        status = "open" if case == "overhang-open" else "resolved"
        design["evidence"].append(record("overhang-u1", category, status))
        additions.append({"severity": "warning", "code": "courtyard_overhang", "message": "Overhang", "ref": "U1"})
    if case.startswith("pin"):
        design["evidence"].append(record("pin-review", "decision", "open" if case == "pin-open" else "resolved"))
        additions.append({"severity": "warning", "code": "generic_symbols", "message": "Check pins"})
    if case.startswith("measurement"):
        design["rules"] = {"evidence": [{"id": "supply", "about": "Supply", "categories": ["measurement"],
                                         "max_voltage_v": 48, "max_current_a": 0.5}]}
        category = "calculation" if case == "measurement-calculation" else "measurement"
        design["evidence"].append(record("supply", category, text="49 V, 0.1 A"))
    if case in {"required-open", "required-wrong", "required-resolved"}:
        category = "datasheet" if case == "required-wrong" else "decision"
        status = "open" if case == "required-open" else "resolved"
        design["evidence"].append(record("placement-origin", category, status))
    store = Store(tmp_path / "store")
    jobs = Jobs(store)
    revision = store.save(design, None)["revision"]
    manifest_path = store._project("board") / "revisions" / revision / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["findings"].extend(additions)
    current = [dict(finding) for finding in manifest["findings"]]
    inspected = store.inspect("board")
    inspected["findings"] = current
    gate = qualify(tmp_path, inspected["design"], revision, [dict(finding) for finding in current])
    manifest_path.write_text(json.dumps(manifest))
    folder = save_job(store, revision, kind="manufacturing", gate=gate, findings=manifest["findings"])
    original = read(store, jobs, "board")
    if old:
        for finding in manifest["findings"]:
            evidence = finding.pop("evidence", None)
            if evidence and finding["code"] == "physical_only_evidence":
                finding["ref"] = evidence
        gate.pop("required_evidence", None)
        for blocker in gate["blockers"]:
            blocker.pop("evidence", None)
        manifest_path.write_text(json.dumps(manifest))
        job_path = folder / "job.json"
        job = json.loads(job_path.read_text())
        job.update(gate=gate, findings=manifest["findings"])
        job_path.write_text(json.dumps(job))
    result = read(store, jobs, "board")
    assert_never_greener(gate, result)
    assert_nothing_lost(current, result)
    def finding_owners(review):
        return Counter((item["id"], finding["code"], finding["message"])
                       for item in review["items"] for finding in item["findings"])
    assert finding_owners(result) == finding_owners(original)


def test_resolved_record_can_be_refused_by_gate_or_finding(project):
    from tracecad.review import read

    store, jobs, revision = project
    design = store.inspect("board")["design"]
    design["evidence"] = [record("custom", "decision"), record("pin-review", "decision")]
    revision = store.save(design, revision)["revision"]
    gate = {"status": "blocked", "steps": [], "blockers": [],
            "required_evidence": [{"id": "custom", "about": "Custom", "categories": None, "satisfied": False}]}
    warning = {"severity": "error", "code": "pin_fault", "message": "Still broken", "evidence": "pin-review"}
    save_job(store, revision, kind="manufacturing", gate=gate, findings=[warning])
    items = {item["id"]: item for item in read(store, jobs, "board")["items"]}
    assert items["custom"]["refusal"] == "the release package does not accept it"
    assert items["pin-review"]["refusal"] == "the finding is still there"


def test_manufacturing_job_keeps_new_findings_and_counts_kicad_once(project):
    from tracecad.review import read

    store, jobs, revision = project
    stored = store.inspect("board")["findings"]
    additions = [{"severity": "warning", "code": "ground_plane", "message": "Split"},
                 {"severity": "warning", "code": "unlisted_pads", "message": "Verify pads"},
                 {"severity": "error", "code": "overlap", "message": "Collision"}]
    gate = {"status": "blocked", "steps": [], "blockers": [{**additions[2], "step": "checks"}],
            "required_evidence": []}
    folder = save_job(store, revision, kind="manufacturing", gate=gate, findings=[*stored, *additions])
    reports(folder, drc={"violations": [{"type": "overlap", "description": "Collision"}],
                         "unconnected_items": [], "schematic_parity": []})
    result = read(store, jobs, "board")
    assert_nothing_lost([*stored, *additions], result, additions[2:])
    assert_never_greener(gate, result, additions[2:])
    assert result["kicad"]["drc"] == 1
    assert not any(finding["code"] == "overlap" for item in result["items"] for finding in item["findings"])


def test_gate_checks_blocker_is_not_hidden_by_an_accepted_finding(project):
    from tracecad.review import read

    store, jobs, revision = project
    design = store.inspect("board")["design"]
    design["evidence"] = [record("pin-review", "decision")]
    revision = store.save(design, revision)["revision"]
    finding = {"severity": "warning", "code": "unlisted_pads", "message": "Verify pads"}
    gate = {"status": "blocked", "steps": [], "required_evidence": [],
            "blockers": [{**finding, "step": "checks"}]}
    save_job(store, revision, kind="manufacturing", gate=gate, findings=[finding])
    result = read(store, jobs, "board")
    assert_never_greener(gate, result)
    assert any(blocker["message"] == "Verify pads" for blocker in result["package"]["blockers"])


def test_multiple_allowed_categories_use_shared_refusal_wording(project):
    from tracecad.review import read

    store, jobs, revision = project
    design = store.inspect("board")["design"]
    design["evidence"] = [record("custom", "question")]
    revision = store.save(design, revision)["revision"]
    gate = {"status": "blocked", "steps": [], "blockers": [],
            "required_evidence": [{"id": "custom", "about": "Custom", "satisfied": False,
                                   "categories": ["decision", "datasheet", "calculation"]}]}
    save_job(store, revision, kind="manufacturing", gate=gate)
    item = next(item for item in read(store, jobs, "board")["items"] if item["id"] == "custom")
    assert item["refusal"] == "only a decision, a datasheet or a calculation resolves it"


def test_check_blockers_match_the_whole_finding_and_only_once(project):
    from tracecad.review import read

    store, jobs, revision = project
    finding = {"severity": "error", "code": "overlap", "message": "Collision", "ref": "U2"}
    blocker = {**finding, "ref": "U1", "step": "checks"}
    gate = {"status": "blocked", "steps": [], "required_evidence": [],
            "blockers": [blocker, {**finding, "step": "checks"}, {**finding, "step": "checks"}]}
    save_job(store, revision, kind="manufacturing", findings=[finding], gate=gate)
    result = read(store, jobs, "board")
    assert [row["message"] for row in result["package"]["blockers"]].count("Collision") == 2


def test_newer_check_cannot_cover_a_different_component_blocker(project):
    from tracecad.review import read

    store, jobs, revision = project
    finding = {"severity": "error", "code": "overlap", "message": "Collision", "ref": "U2"}
    gate = {"status": "blocked", "steps": [], "required_evidence": [],
            "blockers": [{**finding, "ref": "U1", "step": "checks"}]}
    save_job(store, revision, kind="manufacturing", gate=gate)
    identifier = "b" * 32
    folder = store.job_dir("board", identifier)
    folder.mkdir()
    job = {"id": identifier, "revision": revision, "kind": "checks", "status": "ready",
           "created_at": "2026-01-02", "findings": [finding], "files": []}
    (folder / "job.json").write_text(json.dumps(job))
    review = read(store, jobs, "board")
    assert any(row["message"] == "Collision" for row in review["package"]["blockers"])


def test_checks_blocker_is_not_covered_by_evidence_alone(project):
    from tracecad.review import read

    store, jobs, revision = project
    design = store.inspect("board")["design"]
    design["evidence"] = [record("pin-review", "decision", "open")]
    revision = store.save(design, revision)["revision"]
    gate = {"status": "blocked", "steps": [], "required_evidence": [],
            "blockers": [{"severity": "error", "code": "different", "message": "Missing",
                          "evidence": "pin-review", "step": "checks"}]}
    save_job(store, revision, kind="manufacturing", gate=gate)
    assert any(blocker["message"] == "Missing" for blocker in read(store, jobs, "board")["package"]["blockers"])


def test_old_physical_finding_identity_matches_new_format():
    from tracecad.review import _key

    finding = {"severity": "error", "code": "physical_only_evidence", "message": "Measure"}
    assert _key({**finding, "ref": "supply"}) == _key({**finding, "evidence": "supply"})


@pytest.mark.parametrize("gate", [None, []])
def test_finished_manufacturing_with_invalid_gate_is_unknown(project, gate):
    from tracecad.review import read

    store, jobs, revision = project
    save_job(store, revision, kind="manufacturing", gate=gate)
    package = read(store, jobs, "board")["package"]
    assert package["state"] == "unknown"
    assert package["blockers"][0]["message"] == "The finished run has no release gate."


def test_review_does_not_create_firmware_files(project):
    from tracecad.review import read

    store, jobs, _ = project
    root = store._project("board")
    before = {path.relative_to(root) for path in root.rglob("*")}
    read(store, jobs, "board")
    assert {path.relative_to(root) for path in root.rglob("*")} == before


def test_corrupt_firmware_ledger_does_not_hide_review(project):
    from tracecad.review import read

    store, jobs, _ = project
    root = store._project("board") / "firmware-lab"
    root.mkdir()
    (root / "ledger.sqlite3").write_bytes(b"not a database")
    result = read(store, jobs, "board")
    assert result["package"]["firmware"] is None
    assert result["items"]


def test_review_firmware_matches_existing_qualification_without_writing(project):
    from tracecad.firmware.service import Lab
    from tracecad.review import read

    store, jobs, revision = project
    assert Lab(store, "local").qualification("board", revision)["rows"] == []
    root = store._project("board")
    before = {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}
    assert read(store, jobs, "board")["package"]["firmware"] == "skipped"
    assert {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()} == before


def routed_finding(rule_id):
    return {"severity": "error", "code": "routed_path", "rule_id": rule_id, "ref": "U17",
            "message": "Routed path U17.3 to C33.1 measures 6 mm and 0 vias; the rule allows 5 mm and 0 vias.",
            "routed_path": {"rule_id": rule_id, "status": "fail", "length_mm": 6.0,
                            "geometry": {"segments": [{"from_mm": [0, 0], "to_mm": [2, 0], "layer": "F.Cu",
                                                       "width_mm": 0.2}], "vias": [], "pads": []}}}


def test_routed_paths_with_one_message_stay_separate_and_keep_their_geometry(project):
    from tracecad.review import read

    store, jobs, revision = project
    folder = save_job(store, revision, findings=[routed_finding("supply"), routed_finding("ground")])
    reports(folder)
    result = read(store, jobs, "board")
    shown = [finding for item in result["items"] for finding in item["findings"] if finding["code"] == "routed_path"]
    assert sorted(finding["rule_id"] for finding in shown) == ["ground", "supply"]
    assert all(finding["routed_path"]["geometry"]["segments"] for finding in shown)
    groups = [item["id"] for item in result["items"] if item["id"].startswith("finding:routed_path")]
    assert len(set(groups)) == 2
    assert (result["kicad"]["erc"], result["kicad"]["drc"], result["kicad"]["parity"]) == (0, 0, 0)


def test_release_coverage_keeps_affected_benches(project):
    from tracecad.review import read

    store, jobs, revision = project
    finding = {"severity": "warning", "code": "release_coverage",
               "message": "Release coverage changed: power.", "benches": ["power"]}
    folder = save_job(store, revision, findings=[finding])
    reports(folder)
    item = next(item for item in read(store, jobs, "board")["items"] if item["id"] == "release-coverage")
    assert item["findings"][0]["benches"] == ["power"]


def test_placement_origin_requires_a_decision_record():
    evidence = {item["id"]: item for item in required_evidence({"components": [], "evidence": []})}
    assert evidence["placement-origin"]["categories"] == ["decision"]


def test_bare_board_scope_requires_only_fabrication_evidence():
    design = {"components": [], "evidence": [], "fabrication": {"profile": "generic", "scope": "bare_board"}}
    assert {item["id"] for item in required_evidence(design)} == {"board-stackup", "land-patterns", "pinout-polarity"}


def test_bare_board_open_assembly_records_are_not_review_items(project):
    from tracecad.review import read

    store, jobs, revision = project
    design = store.inspect("board")["design"]
    design["fabrication"] = {"profile": "generic", "scope": "bare_board"}
    kept = [entry for entry in design["evidence"] if entry["id"] not in {"assembly-process", "placement-origin"}]
    design["evidence"] = [*kept, {"id": "assembly-process", "category": "decision", "status": "open",
                                  "text": "Assembly process not reviewed"},
                          {"id": "placement-origin", "category": "decision", "status": "open",
                           "text": "Placement origin not reviewed"}]
    revision = store.save(design, revision)["revision"]
    result = read(store, jobs, "board", revision)
    assert not {item["id"] for item in result["items"]} & {"assembly-process", "placement-origin"}
    stored = {entry["id"]: entry["status"] for entry in store.inspect("board", revision)["design"]["evidence"]}
    assert stored["assembly-process"] == stored["placement-origin"] == "open"
