import pytest

from tracecad import engineering, review


def test_pad_spacing_has_its_own_sourced_decision():
    finding = {"severity": "warning", "code": engineering.PAD_SPACING_CODE, "ref": "IC1"}
    assert engineering.settled_by(finding) == "pad-spacing-ic1"
    assert engineering.built_in_review("pad-spacing-ic1").categories == ("decision",)
    records = {"evidence": [
        {"id": "assembly-mask-ic1", "status": "resolved", "category": "decision", "text": "ok", "source": "doc"},
        {"id": "pad-spacing-ic1", "status": "resolved", "category": "decision", "text": "ok"},
    ]}
    assert not engineering.accepts(finding, engineering.accepted_records(records))
    records["evidence"][1]["source"] = "doc"
    assert engineering.accepts(finding, engineering.accepted_records(records))


PCBWAY_SOURCE = '{"layers": 2, "components": [], "fabrication": {"profile": "pcbway", "scope": "assembly"}}'
SPACING = {"severity": "warning", "code": engineering.PAD_SPACING_CODE, "ref": "IC1", "message": "stored"}
FRESH = {**SPACING, "message": "fresh", "pad_spacing": {"status": "below"}}


def reviewed(monkeypatch, stored, jobs):
    """The pad spacing messages of a review, with the jobs newest first."""
    project = {"revision": "r", "name": "board", "design": {}, "findings": stored,
               "jobs": [{"id": f"{index:032x}", "revision": "r", "status": "ready", "findings": [], **job}
                        for index, job in enumerate(jobs)]}

    class Store:
        def inspect(self, *args):
            return project

        def designs(self, *args):
            return []

    class Jobs:
        def file(self, *args):
            raise OSError

        def get(self, name, identifier):
            return next(job for job in project["jobs"] if job["id"] == identifier)

    monkeypatch.setattr(review, "reconcile_release_simulation", lambda *args: None)
    monkeypatch.setattr(review, "recorded_qualification", lambda *args: None)
    monkeypatch.setattr(review, "release_firmware_summary", lambda *args: {"valid": False})
    items = review.read(Store(), Jobs(), "board")["items"]
    return [row["message"] for item in items for row in item["findings"] if row["code"] == engineering.PAD_SPACING_CODE]


CHECKED = {"kind": "checks", "pad_spacing_checked": True}


@pytest.mark.parametrize("stored,jobs,shown", [
    ([SPACING], [], ["stored"]),
    ([SPACING], [{"kind": "preview"}], ["stored"]),
    ([SPACING], [{**CHECKED, "findings": [FRESH]}], ["fresh"]),
    ([SPACING], [{"kind": "preview"}, {**CHECKED, "findings": [FRESH]}], ["fresh"]),
    ([], [{"kind": "preview"}, {**CHECKED, "findings": [FRESH]}], ["fresh"]),
    ([], [{"kind": "checks", "status": "failed"}, {**CHECKED, "findings": [FRESH]}], ["fresh"]),
    ([SPACING], [CHECKED], []),
    ([SPACING], [{**CHECKED, "kind": "manufacturing", "findings": [FRESH]}, {**CHECKED, "findings": [SPACING]}],
     ["fresh"]),
], ids=["stored", "later preview", "checks", "preview after checks", "revision from before the check",
        "failed retry", "clean check", "manufacturing after checks"])
def test_review_shows_the_latest_evaluation_once(monkeypatch, stored, jobs, shown):
    assert reviewed(monkeypatch, stored, jobs) == shown


def test_first_article_does_not_repeat_open_spacing_blocker(monkeypatch):
    blocker = {"step": "checks", "severity": "warning", "code": engineering.PAD_SPACING_CODE,
               "ref": "IC1", "message": "narrow"}
    job = {"id": "job", "gate": {"status": "blocked", "release": "first_article", "release_decisions": {},
                                  "steps": [], "blockers": [blocker], "required_evidence": []}}
    item = {"id": "pad-spacing-ic1", "state": "open", "findings": [{**blocker, "accepted": False}]}
    monkeypatch.setattr(review, "recorded_qualification", lambda *args: None)
    monkeypatch.setattr(review, "release_firmware_summary", lambda *args: {"valid": False})
    store = type("Store", (), {"inspect": lambda *args: {"design": {}}})()
    assert review._package(store, "board", "r", job, [item], [])["blockers"] == []


@pytest.mark.parametrize("kind", ["checks", "manufacturing"])
def test_worker_spacing_is_fresh_and_checks_stay_ready(tmp_path, monkeypatch, kind):
    from tracecad import worker
    from tracecad.store import SOURCE_FILES

    source = tmp_path / "source"
    source.mkdir()
    for filename in SOURCE_FILES:
        (source / filename).write_text(PCBWAY_SOURCE if filename == "design.json" else "{}")
    monkeypatch.setattr(worker.shutil, "which", lambda _: "/fake/kicad")
    monkeypatch.setattr(worker, "prepare_libraries", lambda _: None)
    monkeypatch.setattr(worker._Job, "checks", lambda job: setattr(job, "board_filled", True))
    monkeypatch.setattr(worker._Job, "manufacturing", lambda *args: None)
    monkeypatch.setattr(worker, "_ground_plane_findings", lambda *args: [])
    monkeypatch.setattr(worker, "board_findings", lambda *args: [])
    monkeypatch.setattr(worker, "assembly_findings", lambda *args: [])
    fresh = {"severity": "warning", "code": engineering.PAD_SPACING_CODE, "ref": "IC1", "message": "fresh"}
    stale = {**fresh, "message": "stale"}
    monkeypatch.setattr(worker, "pad_spacing_findings", lambda *args: [fresh])
    monkeypatch.setattr(worker, "qualify", lambda artifacts, design, revision, findings, **kwargs:
                        {"status": "blocked", "findings": list(findings)})
    result = worker.run_job(source, tmp_path / "out", kind, [stale] if kind == "manufacturing" else [])
    assert fresh in result["findings"] and stale not in result["findings"]
    if kind == "manufacturing":
        assert fresh in result["gate"]["findings"] and stale not in result["gate"]["findings"]
    else:
        assert result["status"] == "ready"
    assert result["pad_spacing_checked"] is True


def test_checks_with_drc_errors_still_report_spacing(tmp_path, monkeypatch):
    from tracecad import worker
    from tracecad.store import SOURCE_FILES

    source = tmp_path / "source"
    source.mkdir()
    for filename in SOURCE_FILES:
        (source / filename).write_text(PCBWAY_SOURCE if filename == "design.json" else "{}")

    def failed_checks(job):
        job.board_filled = job.failed = True

    finding = {"severity": "warning", "code": engineering.PAD_SPACING_CODE, "ref": "IC1", "message": "narrow"}
    monkeypatch.setattr(worker.shutil, "which", lambda _: "/fake/kicad")
    monkeypatch.setattr(worker, "prepare_libraries", lambda _: None)
    monkeypatch.setattr(worker._Job, "checks", failed_checks)
    monkeypatch.setattr(worker, "_ground_plane_findings", lambda *args: [])
    monkeypatch.setattr(worker, "pad_spacing_findings", lambda *args: [finding])
    result = worker.run_job(source, tmp_path / "out", "checks")
    assert result["status"] == "failed" and result["findings"] == [finding]


@pytest.mark.parametrize("change", ["green", "generic"])
def test_save_retires_disappeared_finding_and_restore(tmp_path, monkeypatch, change):
    from tracecad import engine, evidence_history
    from tracecad.cli import example
    from tracecad.jobs import Jobs
    from tracecad.store import Store

    def findings(design, board):
        target = design.get("fabrication", {})
        if target.get("profile") != "pcbway" or target.get("pcbway", {}).get("solder_mask_color") == "green":
            return []
        return [{"severity": "warning", "code": engineering.PAD_SPACING_CODE, "ref": "IC1",
                 "evidence": "pad-spacing-ic1", "message": "narrow"}]

    monkeypatch.setattr(engine, "pad_spacing_findings", findings)
    store = Store(tmp_path)
    design = example("led-circuit")
    design["name"] = "board"
    design["fabrication"] = {"profile": "pcbway", "scope": "assembly", "pcbway": {
        "process": "standard", "outer_copper_oz": 1, "solder_mask_color": "black"}}
    design["evidence"] = [{"id": "pad-spacing-ic1", "category": "decision", "status": "resolved",
                           "text": "approved", "source": "datasheet"}]
    first = store.save(design, None)["revision"]
    design = store.inspect("board")["design"]
    if change == "green":
        design["fabrication"]["pcbway"]["solder_mask_color"] = "green"
    else:
        design["fabrication"] = {"profile": "generic", "scope": "assembly"}
    second = store.save(design, first)["revision"]
    project = store.inspect("board", second)
    assert not any(row["id"] == "pad-spacing-ic1" for row in project["design"]["evidence"])
    assert not any(row.get("evidence") == "pad-spacing-ic1" for row in project["findings"])
    assert store.inspect("board", first)["design"]["evidence"][0]["status"] == "resolved"
    histories, _ = evidence_history.resolutions(store.designs("board", first))
    assert "pad-spacing-ic1" in histories
    result = review.read(store, Jobs(store), "board", second)
    assert not any(item["id"] == "pad-spacing-ic1" for item in result["items"])
    restored = store.restore("board", first, second)["revision"]
    assert store.inspect("board", restored)["design"]["evidence"][0]["status"] == "resolved"
    design = store.inspect("board", second)["design"]
    design["fabrication"] = store.inspect("board", first)["design"]["fabrication"]
    again = store.save(design, restored)["revision"]
    assert any(item["id"] == "pad-spacing-ic1" and item["state"] == "open"
               for item in review.read(store, Jobs(store), "board", again)["items"])


def saved_board(store, evidence, **changes):
    from tracecad.cli import example

    design = {**example("led-circuit"), "name": "board", "evidence": evidence, **changes}
    return store.save(design, None)["revision"]


def test_own_record_with_the_same_prefix_survives_every_save(tmp_path):
    from tracecad.store import Store

    store = Store(tmp_path)
    record = {"id": "pad-spacing-connector-rework", "category": "decision", "status": "resolved",
              "text": "Rework approved", "source": "Mail"}
    first = saved_board(store, [record], fabrication={"profile": "pcbway", "scope": "assembly"})
    for number, source in enumerate(("Mail", "Mail of 3 May")):
        design = store.inspect("board")["design"]
        design["evidence"][0]["source"] = source
        design["width"] += 1
        first = store.save(design, first)["revision"]
        kept = store.inspect("board")["design"]["evidence"]
        assert [(row["id"], row["source"]) for row in kept] == [(record["id"], source)], number


@pytest.mark.parametrize("edited,ruled,kept", [
    ({}, False, False), ({"source": "Mail of 3 May"}, False, True), ({}, True, True),
    ({"status": "open", "disposition": {"needs": "vendor", "responsible": "Bob", "action": "Ask again"}}, False, True),
], ids=["inherited", "new source", "named by a rule", "new assignee"])
def test_retires_only_an_inherited_record_of_a_finding_that_is_gone(tmp_path, monkeypatch, edited, ruled, kept):
    from tracecad import engine
    from tracecad.store import Store

    def findings(design, board):
        color = (design["fabrication"].get("pcbway") or {}).get("solder_mask_color")
        return [] if color == "green" else [SPACING]

    monkeypatch.setattr(engine, "pad_spacing_findings", findings)
    store = Store(tmp_path)
    rules = {"rules": {"evidence": [{"id": "pad-spacing-ic1", "about": "Spacing", "categories": ["decision"]}]}}
    first = saved_board(store, [{"id": "pad-spacing-ic1", "category": "decision", "status": "resolved",
                                 "text": "approved", "source": "Mail"}],
                        fabrication={"profile": "pcbway", "scope": "assembly"}, **(rules if ruled else {}))
    design = store.inspect("board")["design"]
    design["fabrication"]["pcbway"] = {"solder_mask_color": "green"}
    design["evidence"][0].update(edited)
    store.save(design, first)
    assert [row["id"] for row in store.inspect("board")["design"]["evidence"]] == (["pad-spacing-ic1"] if kept else [])


@pytest.mark.parametrize("change", ["copper", "move"])
def test_real_generated_spacing_reopens_on_target_or_geometry_change(tmp_path, change):
    from tracecad.jobs import Jobs
    from tracecad.store import Store

    design = {
        "name": "board", "width": 20, "height": 20, "layers": 2,
        "fabrication": {"profile": "pcbway", "scope": "assembly", "pcbway": {
            "process": "standard", "outer_copper_oz": 1, "solder_mask_color": "black"}},
        "components": [{"ref": "IC1", "value": "test", "footprint": "Project:part",
                        "x": 5, "y": 5, "pins": {"1": "N", "2": "M"}}],
        "project_footprints": {"part": {
            "source": "Datasheet page 1",
            "courtyard": {"x": -2, "y": -2, "width": 4, "height": 4},
            "outline": {"x": -1, "y": -1, "width": 2, "height": 2},
            "pads": [{"number": "1", "x": 0, "y": 0, "width": 1, "height": 1, "shape": "rect"},
                     {"number": "2", "x": 1.2, "y": 0, "width": 1, "height": 1, "shape": "rect"}]}},
        "evidence": [{"id": "pad-spacing-ic1", "category": "decision", "status": "resolved",
                      "text": "approved", "source": "datasheet"}],
    }
    store = Store(tmp_path)
    first = store.save(design, None)["revision"]
    assert any(row["code"] == engineering.PAD_SPACING_CODE for row in store.inspect("board")["findings"])
    design = store.inspect("board")["design"]
    if change == "copper":
        design["fabrication"]["pcbway"]["outer_copper_oz"] = 3
    else:
        design["components"][0]["x"] += 1
    second = store.save(design, first)["revision"]
    entry = next(row for row in store.inspect("board")["design"]["evidence"] if row["id"] == "pad-spacing-ic1")
    assert entry["status"] == "open" and entry["text"] == "approved"
    item = next(item for item in review.read(store, Jobs(store), "board", second)["items"]
                if item["id"] == "pad-spacing-ic1")
    assert item["state"] == "open"
    assert next(row for row in store.inspect("board", first)["design"]["evidence"]
                if row["id"] == "pad-spacing-ic1")["status"] == "resolved"
