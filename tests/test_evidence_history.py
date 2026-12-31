import copy
import json

import pytest

from tracecad.cli import example
from tracecad.evidence_history import Changes, resolutions
from tracecad.store import Store


def test_resolution_starts_at_oldest_revision_in_contiguous_run():
    def design(status, text="checked"):
        return {"evidence": [{"id": "review", "status": status, "category": "decision", "text": text}],
                "components": []}

    history = [("c", design("open"), {}), ("b", design("resolved"), {}),
               ("a", design("resolved"), {})]
    found, complete = resolutions(history)
    assert complete
    assert found["review"].revision == "a"
    assert found["review"].same_text


def test_unreadable_history_does_not_stop_search_for_unresolved_records():
    current = {"evidence": [{"id": "x", "status": "open", "text": "ok"}]}
    resolved = {"evidence": [{"id": "x", "status": "resolved", "text": "ok"}]}
    found, complete = resolutions([("c", current, {}), ("b", None, {}), ("a", resolved, {})])
    assert not complete
    assert found["x"].revision == "a"


def test_shared_revision_computes_changes_once_without_sharing_lists(monkeypatch):
    from tracecad import evidence_history

    records = [{"id": name, "status": "resolved", "text": name} for name in ("x", "y")]
    current = {"evidence": [{**record, "status": "open"} for record in records],
               "components": [{"ref": "R2"}, {"ref": "R1"}]}
    old = {"evidence": records, "components": []}
    original = evidence_history._changes
    calls = []

    def counted(*args):
        calls.append(args)
        return original(*args)

    monkeypatch.setattr(evidence_history, "_changes", counted)
    found, complete = resolutions([("current", current, {}), ("old", old, {})])
    assert complete and len(calls) == 1
    assert found["x"].changes == found["y"].changes == original(current, old, {}, {})
    found["x"].changes.added.clear()
    assert found["y"].changes.added == ["R1", "R2"]


def test_changes_and_early_stop():
    record = {"id": "x", "status": "resolved", "category": "decision", "text": "ok"}
    old = {"evidence": [record], "components": [{"ref": "R10"}, {"ref": "R9", "value": "old"}], "width": 10}
    current = {"evidence": [record], "components": [{"ref": "R9", "value": "new"}, {"ref": "R2"}], "width": 20}
    reads = []

    def history():
        for item in [("c", current, {"board.kicad_pcb": "new"}), ("b", old, {"board.kicad_pcb": "old"}),
                     ("a", {"evidence": []}, {}), ("unused", {}, {})]:
            reads.append(item[0])
            yield item

    found, complete = resolutions(history())
    changes = found["x"].changes
    assert complete and reads == ["c", "b", "a"]
    assert (changes.added, changes.removed, changes.changed, changes.other, changes.generated) == (
        ["R2"], ["R10"], ["R9"], ["width"], True)


@pytest.mark.parametrize("part_changed", [False, True], ids=["statement-only", "statement-and-part"])
def test_non_programmable_statement_changes_are_separate_from_part_changes(part_changed):
    record = {"id": "review", "status": "resolved", "text": "Reviewed"}
    old = {"evidence": [record], "components": [{"ref": "U1", "value": "chip"}]}
    current = copy.deepcopy(old)
    current["evidence"][0]["status"] = "open"
    part = current["components"][0]
    part["non_programmable"] = {"mpn": "chip", "reason": "No firmware", "source": "https://example.com"}
    if part_changed:
        part["value"] = "other chip"
    found, complete = resolutions([("current", current, {}), ("old", old, {})])
    assert complete
    assert found["review"].revision == "old"
    assert found["review"].changes.changed == (["U1"] if part_changed else [])
    assert found["review"].changes.other == ["non_programmable"]


def test_real_statement_only_change_reopens_review_without_changed_part(tmp_path):
    store = Store(tmp_path)
    design = example("led-circuit")
    design["components"][0]["mpn"] = "TEST-CHIP"
    design["evidence"] = [{"id": "engineering-review", "category": "decision", "text": "Reviewed",
                           "status": "resolved", "source": "test"}]
    first = store.save(design, None)
    updated = copy.deepcopy(first["design"])
    updated["components"][0]["non_programmable"] = {
        "mpn": "TEST-CHIP", "reason": "No firmware", "source": "https://example.com/chip",
    }
    second = store.save(updated, first["revision"])
    assert second["design"]["evidence"][0]["status"] == "open"
    found, complete = resolutions(store.designs(second["name"], second["revision"]))
    assert complete
    assert found["engineering-review"].revision == first["revision"]
    assert found["engineering-review"].changes.changed == []
    assert found["engineering-review"].changes.other == ["non_programmable"]


def test_statement_on_a_new_part_is_not_a_separate_change():
    record = {"id": "review", "status": "resolved", "text": "Reviewed"}
    old = {"evidence": [record], "components": []}
    current = {"evidence": [{**record, "status": "open"}],
               "components": [{"ref": "U1", "non_programmable": {"reason": "No firmware"}}]}
    found, complete = resolutions([("current", current, {}), ("old", old, {})])
    assert complete
    assert found["review"].changes.added == ["U1"]
    assert found["review"].changes.other == []


def test_unreadable_revision_ends_running_resolution():
    record = {"id": "x", "status": "resolved", "text": "ok"}
    design = {"evidence": [record, record], "components": [None, {}]}
    found, complete = resolutions([("c", design, {}), ("b", None, {}), ("a", design, {})])
    assert not complete
    assert found["x"].revision == "c"


def test_conflicting_old_records_do_not_hide_an_older_resolution():
    opened = {"id": "x", "status": "open", "text": "ok"}
    resolved = {**opened, "status": "resolved"}
    found, complete = resolutions([
        ("current", {"evidence": [opened]}, {}),
        ("ambiguous", {"evidence": [opened, resolved]}, {}),
        ("older", {"evidence": [resolved]}, {}),
    ])
    assert not complete
    assert found["x"].revision == "older"


def test_conflicting_current_records_cannot_produce_a_resolution():
    opened = {"id": "x", "status": "open", "text": "ok"}
    resolved = {**opened, "status": "resolved"}
    found, complete = resolutions([("current", {"evidence": [opened, resolved]}, {})])
    assert found == {}
    assert not complete


def test_conflict_ends_only_its_own_run_and_identical_duplicates_are_clear():
    x = {"id": "x", "status": "resolved", "text": "ok"}
    y = {"id": "y", "status": "resolved", "text": "ok"}
    found, complete = resolutions([
        ("current", {"evidence": [x, y]}, {}),
        ("ambiguous", {"evidence": [x, {**x, "text": "different"}, y, copy.deepcopy(y)]}, {}),
        ("older", {"evidence": [x, y]}, {}),
    ])
    assert not complete
    assert found["x"].revision == "current"
    assert found["y"].revision == "older"


@pytest.mark.parametrize("invalid_digest", [None, 123])
def test_history_rejects_missing_or_nontext_native_digest(tmp_path, invalid_digest):
    store = Store(tmp_path)
    first = store.save(example("led-circuit"), None)
    second = store.save(first["design"], first["revision"])
    manifest_path = store.root / "projects" / first["name"] / "revisions" / first["revision"] / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    if invalid_digest is None:
        del manifest["digests"]["board.kicad_pcb"]
    else:
        manifest["digests"]["board.kicad_pcb"] = invalid_digest
    manifest_path.write_text(json.dumps(manifest))
    assert list(store.designs(first["name"], second["revision"]))[1] == (first["revision"], None, {})
    with pytest.raises(ValueError):
        store.inspect(first["name"], first["revision"])


def test_real_store_history_checks_integrity_and_limit(tmp_path):
    store = Store(tmp_path)
    first = store.save(example("led-circuit"), None)
    second = store.save(first["design"], first["revision"])
    entries = list(store.designs("led-circuit", second["revision"], 1))
    assert entries[0][0] == second["revision"]
    assert entries[1] == (first["revision"], None, {})
    with pytest.raises(FileNotFoundError):
        store.designs("led-circuit", "0" * 32)
    (store.root / "projects" / "led-circuit" / "revisions" / first["revision"] / "design.json").write_text("{}")
    assert list(store.designs("led-circuit", second["revision"]))[1] == (first["revision"], None, {})


@pytest.fixture
def resolved_board(tmp_path):
    store = Store(tmp_path)
    design = example("led-circuit")
    design["evidence"] = [
        {"id": identifier, "category": "decision", "text": "Reviewed", "status": "resolved", "source": "test"}
        for identifier in ("engineering-review", "independent")
    ]
    return store, store.save(design, None)


def _history(store, project):
    found, complete = resolutions(store.designs(project["name"], project["revision"]))
    assert complete
    return found


def test_real_part_change_reopens_review_and_lists_changed_part(resolved_board):
    store, first = resolved_board
    design = copy.deepcopy(first["design"])
    ref = design["components"][0]["ref"]
    design["components"][0]["x"] += 1
    second = store.save(design, first["revision"])
    found = _history(store, second)
    for identifier in ("engineering-review", "independent"):
        assert found[identifier].revision == first["revision"]
        assert found[identifier].changes.changed == [ref]
    assert next(record for record in second["design"]["evidence"] if record["id"] == "engineering-review")["status"] == "open"
    assert next(record for record in second["design"]["evidence"] if record["id"] == "independent")["status"] == "resolved"


def test_real_width_change_is_an_other_change(resolved_board):
    store, first = resolved_board
    design = copy.deepcopy(first["design"])
    design["width"] += 1
    second = store.save(design, first["revision"])
    result = _history(store, second)["engineering-review"]
    assert result.revision == first["revision"]
    assert result.changes.other == ["width"]
    assert not (result.changes.added or result.changes.removed or result.changes.changed)


@pytest.mark.parametrize("field", ["evidence", "notes"])
def test_real_unreviewed_edits_do_not_change_resolution_or_design_changes(resolved_board, field):
    store, first = resolved_board
    design = copy.deepcopy(first["design"])
    if field == "evidence":
        design["evidence"].append({"id": "another", "category": "task", "text": "todo", "status": "open"})
    else:
        design["notes"] = ["A note"]
    second = store.save(design, first["revision"])
    result = _history(store, second)["engineering-review"]
    assert result.revision == first["revision"]
    assert result.same_text
    assert result.changes == Changes([], [], [], [], False)


def test_real_restore_reports_last_resolution_in_publication_order(resolved_board):
    store, first = resolved_board
    design = copy.deepcopy(first["design"])
    design["components"][0]["x"] += 1
    second = store.save(design, first["revision"])
    restored = store.restore(first["name"], first["revision"], second["revision"])
    result = _history(store, restored)["engineering-review"]
    assert result.revision == restored["revision"]
    assert result.changes == Changes([], [], [], [], False)


def test_real_generated_only_change_is_reported(resolved_board, monkeypatch):
    from tracecad import engine

    store, first = resolved_board
    generate = engine.generate_schematic

    def altered_schematic(data, destination):
        generate(data, destination)
        with destination.open("a") as stream:
            stream.write("\n")

    monkeypatch.setattr(engine, "generate_schematic", altered_schematic)
    second = store.save(first["design"], first["revision"])
    result = _history(store, second)["engineering-review"]
    assert result.revision == first["revision"]
    assert result.changes == Changes([], [], [], [], True)


def test_real_reopen_then_resolve_new_text_starts_new_run(resolved_board):
    store, first = resolved_board
    design = copy.deepcopy(first["design"])
    design["components"][0]["x"] += 1
    second = store.save(design, first["revision"])
    design = copy.deepcopy(second["design"])
    review = next(record for record in design["evidence"] if record["id"] == "engineering-review")
    review.update(status="resolved", text="Reviewed again")
    third = store.save(design, second["revision"])
    result = _history(store, third)["engineering-review"]
    assert result.revision == third["revision"] and result.same_text
    design = copy.deepcopy(third["design"])
    next(record for record in design["evidence"] if record["id"] == "engineering-review").update(
        status="open", text="Edited later")
    fourth = store.save(design, third["revision"])
    result = _history(store, fourth)["engineering-review"]
    assert result.revision == third["revision"] and not result.same_text
