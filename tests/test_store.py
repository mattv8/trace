import errno
import json
import shutil
import sys
import threading
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tracecad.store import RevisionConflict, Store


def test_earlier_no_connects_are_lazy_distinct_and_bounded(tmp_path, monkeypatch):
    from tracecad import store as module

    store = Store(tmp_path)
    revisions = [f"{i:032x}" for i in range(35)]
    project = tmp_path / "projects" / "board"
    (project / "revisions").mkdir(parents=True)
    (project / "head.json").write_text(json.dumps({"revision": revisions[0], "history": revisions}))
    for index, revision in enumerate(revisions):
        folder = project / "revisions" / revision
        folder.mkdir()
        value = index if index != 1 else 0
        (folder / "design.json").write_text(json.dumps({
            "components": [{"ref": "J1", "pins": {str(value): ""}}],
        }))
    (project / "revisions" / revisions[2] / "design.json").write_text("{")
    (project / "revisions" / revisions[4] / "design.json").write_text("[" * 100_000)
    reads = []
    read = module._read_json

    def record(path):
        reads.append(path)
        return read(path)

    monkeypatch.setattr(module, "_read_json", record)
    hints = store._earlier_no_connects("board", revisions[0])
    assert not reads
    listings = list(hints)
    assert listings[0] == frozenset({("J1", "0")})
    assert listings[1] == frozenset({("J1", "3")})
    assert frozenset({("J1", "4")}) not in listings
    assert len(listings) == 29
    assert frozenset({("J1", "32")}) not in listings
    reads.clear()
    assert list(store._earlier_no_connects("board", None)) == []
    assert not reads


def test_routing_recovers_through_no_connect_history(tmp_path, monkeypatch):
    import sexpdata
    from shapely.geometry import box

    from tracecad.routed import Fingerprints

    library = tmp_path / "library" / "X.pretty"
    library.mkdir(parents=True)
    library.joinpath("Y.kicad_mod").write_text(
        '(footprint "Y" (layer "F.Cu") '
        + " ".join(f'(pad "{n}" smd rect (at {2 * (n - 1)} 0) (size 1 1) (layers "F.Cu"))'
                   for n in range(1, 6))
        + ")"
    )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(library.parent))
    pads = [
        {"ref": "R1", "number": str(n), "net": "A" if n <= 2 else "", "no_connect": n == 3,
         "shape": box(4.5 + 2 * (n - 1), 4.5, 5.5 + 2 * (n - 1), 5.5),
         "center": (5 + 2 * (n - 1), 5), "front": True, "through": False, "stencil_only": False}
        for n in range(1, 6)
    ]
    fingerprints = Fingerprints(pads, [], 20, 20)
    stamp = fingerprints.naming({("R1", "3")})
    design = {
        "name": "board", "width": 20, "height": 20, "layers": 4, "autoroute": True,
        "components": [{"ref": "R1", "value": "R", "footprint": "X:Y", "x": 5, "y": 5,
                        "pins": {"1": "A", "2": "A", "3": ""}}],
        "routing": {"fingerprint": stamp, "segments": [["A", 5, 5, 7, 5, "F.Cu"]], "vias": []},
    }
    store = Store(tmp_path / "projects")

    def stale(result):
        return any(finding["code"] == "routing_stale" for finding in result["findings"])

    first = store.save(design, None)
    assert not stale(first)
    assert first["design"]["routing"]["fingerprint"] == stamp
    design["components"][0]["pins"]["4"] = ""
    second = store.save(design, first["revision"])
    assert not stale(second)
    assert second["design"]["routing"]["fingerprint"] == fingerprints.current
    first_board = (store.source("board", first["revision"]) / "board.kicad_pcb").read_text()
    second_board = (store.source("board", second["revision"]) / "board.kicad_pcb").read_text()
    board_nodes = sexpdata.loads(first_board)
    [segment] = [part for part in board_nodes if isinstance(part, list) and str(part[0]) == "segment"]
    fields = {str(part[0]): part[1:] for part in segment[1:] if isinstance(part, list)}
    assert fields["start"] == [5, 5]
    assert fields["end"] == [7, 5]
    assert fields["layer"] == ["F.Cu"]
    [net] = [part for part in board_nodes if isinstance(part, list) and str(part[0]) == "net" and part[2] == "A"]
    assert fields["net"] == [net[1]]
    for node in ("segment", "via"):
        assert [part for part in sexpdata.loads(first_board) if isinstance(part, list) and str(part[0]) == node] == [
            part for part in sexpdata.loads(second_board) if isinstance(part, list) and str(part[0]) == node
        ]
    store._revision("board", second["revision"])
    repeated = store.save(second["design"], second["revision"])
    assert repeated["design"]["routing"]["fingerprint"] == fingerprints.current
    assert repeated["findings"] == second["findings"]
    resubmitted = store.save(design, repeated["revision"])
    assert not stale(resubmitted)
    assert resubmitted["design"]["routing"]["fingerprint"] == fingerprints.current
    with monkeypatch.context() as context:
        context.setattr(store, "_earlier_no_connects", lambda name, expected: iter(()))
        stale_head = store.save(design, resubmitted["revision"])
    assert stale(stale_head)
    recovered_head = store.save(design, stale_head["revision"])
    assert not stale(recovered_head)
    assert recovered_head["design"]["routing"]["fingerprint"] == fingerprints.current
    moved = json.loads(json.dumps(design))
    moved["components"][0]["x"] += 1
    detour = store.save(moved, recovered_head["revision"])
    assert stale(detour)
    design["components"][0]["pins"]["5"] = ""
    recovered = store.save(design, detour["revision"])
    assert not stale(recovered)
    changed = json.loads(json.dumps(design))
    changed["components"][0]["pins"]["2"] = "B"
    assert stale(store.save(changed, recovered["revision"]))


@pytest.fixture
def store(tmp_path, monkeypatch):
    def generate(design, dest, earlier_no_connects=()):
        (dest / "design.json").write_text(json.dumps(design))
        for name in ("board.kicad_pro", "board.kicad_sch", "board.kicad_pcb"):
            (dest / name).write_text(f"{name}:{design.get('width')}")
        return [{"severity": "info", "code": "generated", "message": "ok"}]

    monkeypatch.setitem(sys.modules, "tracecad.engine", types.SimpleNamespace(generate=generate))
    return Store(tmp_path)


def test_stale_save_raises_revision_conflict(store):
    store.save({"name": "board"}, None)
    with pytest.raises(RevisionConflict, match="^revision conflict$") as error:
        store.save({"name": "board"}, "0" * 32)
    assert isinstance(error.value, RuntimeError)


def test_inspect_revision_creation_times_cover_history_and_are_opt_in(store, monkeypatch):
    from tracecad import store as module

    revisions = []
    for width in range(13):
        revisions.append(store.save({"name": "board", "width": width}, revisions[-1] if revisions else None)["revision"])
    oldest = revisions[0]
    legacy = store.source("board", revisions[-2])
    manifest_path = legacy / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest.pop("created_at")
    manifest_path.write_text(json.dumps(manifest))
    (legacy / "attribution.json").write_text('{"created_at": 1600000000}')
    broken = store.source("board", revisions[-3])
    manifest_path = broken / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["created_at"] = "invalid"
    manifest_path.write_text(json.dumps(manifest))
    (broken / "attribution.json").write_text("{")
    malformed = store.source("board", revisions[-4])
    (malformed / "manifest.json").write_text("{")
    head_path = store._project("board") / "head.json"
    head = json.loads(head_path.read_text())
    for revision in revisions[-4:-1]:
        head["created_at"].pop(revision)
    head_path.write_text(json.dumps(head))

    assert "revision_created_at" not in store.inspect("board")
    reads = []
    read_json = module._read_json

    def record_read(path):
        if path.name == "manifest.json":
            reads.append(path.parent.name)
        return read_json(path)

    monkeypatch.setattr(module, "_read_json", record_read)
    result = store.inspect("board", oldest, include_revision_created_at=True)
    times = result["revision_created_at"]
    assert result["history"] == revisions[::-1]
    assert set(times) == set(revisions)
    assert times[revisions[-1]] is not None
    assert times[revisions[-2]] == "2020-09-13T12:26:40+00:00"
    assert times[revisions[-3]] is None
    assert times[revisions[-4]] is None
    assert times[oldest] is not None
    assert set(reads) == {oldest, *revisions[-4:-1]}
    assert len(reads) == 4


def test_inspect_ignores_invalid_sibling_ids_in_creation_times(store):
    revision = store.save({"name": "board"}, None)["revision"]
    head_path = store.root / "projects" / "board" / "head.json"
    history = [revision, "../bad", None, ["not-an-id"]]
    head_path.write_text(json.dumps({"revision": revision, "history": history}))

    result = store.inspect("board", include_revision_created_at=True)
    assert result["history"] == history
    assert set(result["revision_created_at"]) == {revision}


def test_list_overflow_does_not_use_attribution_but_picker_does(store):
    revision = store.save({"name": "board"}, None)["revision"]
    directory = store.source("board", revision)
    manifest_path = directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["created_at"] = "0001-01-01T00:00:00+01:00"
    manifest_path.write_text(json.dumps(manifest))
    (directory / "attribution.json").write_text('{"created_at": 1600000000}')
    head_path = store._project("board") / "head.json"
    head = json.loads(head_path.read_text())
    head["created_at"].pop(revision)
    head_path.write_text(json.dumps(head))

    assert store.list()[0]["modified_at"] is None
    assert store.inspect("board", include_revision_created_at=True)["revision_created_at"][revision] == (
        "2020-09-13T12:26:40+00:00"
    )


@pytest.mark.parametrize("legacy", [False, True])
def test_revision_creation_time_reads_are_bounded(store, monkeypatch, legacy):
    from tracecad import store as module

    revisions = []
    for width in range(225):
        revisions.append(store.save({"name": "board", "width": width}, revisions[-1] if revisions else None)["revision"])
    if legacy:
        head_path = store._project("board") / "head.json"
        head = json.loads(head_path.read_text())
        head.pop("created_at")
        head_path.write_text(json.dumps(head))
    reads = []
    read_json = module._read_json

    def record_read(path):
        if path.name == "manifest.json":
            reads.append(path)
        return read_json(path)

    monkeypatch.setattr(module, "_read_json", record_read)
    result = store.inspect("board", revisions[0], include_revision_created_at=True)
    assert len(reads) == (module.HISTORY_LIMIT + 1 if legacy else 1)
    assert len(result["revision_created_at"]) == (module.HISTORY_LIMIT + 1 if legacy else 225)
    reads.clear()
    store.inspect("board", revisions[0], include_revision_created_at=True)
    assert len(reads) == 1


@pytest.mark.parametrize("entry", ["manifest.json", "attribution.json", "directory"])
def test_revision_creation_time_rejects_symlinks(tmp_path, entry):
    from tracecad.store import _revision_created_at

    directory = tmp_path / "revision"
    directory.mkdir()
    manifest = {"digests": {}, "findings": []}
    if entry != "attribution.json":
        manifest["created_at"] = "2020-09-13T12:26:40+00:00"
    (directory / "manifest.json").write_text(json.dumps(manifest))
    if entry == "attribution.json":
        (directory / entry).write_text('{"created_at": 1600000000}')
    assert _revision_created_at(directory) == "2020-09-13T12:26:40+00:00"
    target = tmp_path / "target"
    if entry == "directory":
        directory.rename(target)
        directory.symlink_to(target, target_is_directory=True)
    else:
        path = directory / entry
        path.rename(target)
        path.symlink_to(target)
    assert _revision_created_at(directory) is None


@pytest.mark.parametrize("entry", ["manifest.json", "attribution.json"])
def test_revision_creation_time_rejects_non_regular_files(tmp_path, entry):
    import os

    from tracecad.store import _revision_created_at

    directory = tmp_path / "revision"
    directory.mkdir()
    (directory / "manifest.json").write_text('{"digests": {}, "findings": []}')
    path = directory / entry
    path.unlink(missing_ok=True)
    os.mkfifo(path)
    assert _revision_created_at(directory) is None


def test_legacy_revision_creation_time_cache_invalidates(store):
    revisions = []
    for width in range(2):
        revisions.append(store.save({"name": "board", "width": width}, revisions[-1] if revisions else None)["revision"])
    head_path = store._project("board") / "head.json"
    head = json.loads(head_path.read_text())
    head["created_at"].pop(revisions[0])
    head_path.write_text(json.dumps(head))
    assert store.inspect("board", include_revision_created_at=True)["revision_created_at"][revisions[0]]
    manifest_path = store._project("board") / "revisions" / revisions[0] / "manifest.json"
    manifest_path.write_text("{")
    assert store.inspect("board", include_revision_created_at=True)["revision_created_at"][revisions[0]] is None


def test_firmware_write_rejects_superseded_or_damaged_design(store):
    previous = store.save({"name": "board", "width": 1}, None)["revision"]
    current = store.save({"name": "board", "width": 2}, previous)["revision"]
    with pytest.raises(RuntimeError, match="revision conflict"), store.firmware_write("board", previous, "run"):
        pytest.fail("accepted a stale simulation")
    with store.firmware_write("board", current, "write") as design:
        assert design["width"] == 2
    (store.source("board", current) / "design.json").write_text("{}")
    with pytest.raises(ValueError), store.firmware_write("board", current, "run"):
        pytest.fail("accepted a modified design")


def test_agent_cannot_approve_firmware_exceptions_even_as_owner(store):
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.scoped_store import ScopedStore

    revision = store.save({"name": "board"}, None)["revision"]
    with (
        bind(Principal("unused", "owner", "admin", "mcp")),
        pytest.raises(PermissionError),
        ScopedStore(store).firmware_write("board", revision, "share"),
    ):
        pytest.fail("agent opened the approval boundary")


def test_save_history_and_restore(store):
    first = store.save({"name": "example", "width": 1}, None)
    second = store.save({"name": "example", "width": 2}, first["revision"])
    restored = store.restore("example", first["revision"], second["revision"])
    assert len({first["revision"], second["revision"], restored["revision"]}) == 3
    assert restored["design"]["width"] == 1
    assert restored["history"] == [restored["revision"], second["revision"], first["revision"]]
    assert store.inspect("example", first["revision"])["design"]["width"] == 1
    assert store.list() == [{"name": "example", "revision": restored["revision"],
                             "modified_at": json.loads((store.source("example", restored["revision"]) /
                                                        "manifest.json").read_text())["created_at"]}]


def test_release_coverage_persists_until_followup_decision(store, monkeypatch):
    from tracecad import store as module
    from tracecad.sim import diagnostic_suite

    monkeypatch.setattr(module, "_reopen_reviews", lambda design, previous, **kwargs: design)
    design = {
        "name": "board", "components": [{"ref": "R1", "value": "1k", "pins": {"1": "OUT", "2": "GND"}}],
        "simulation_spec": {"version": 1, "ground": "GND",
                            "bindings": {"R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}},
                            "testbenches": [{"id": "power", "analysis": "op"}]},
    }

    def manifest(result):
        return json.loads((store.source("board", result["revision"]) / "manifest.json").read_text())

    first = store.save(design, None)
    assert "release_coverage" not in manifest(first)
    diagnostic_suite.apply(store, "board", first["revision"], {})
    assert "release_coverage" not in manifest(first)
    design["simulation_spec"]["testbenches"] = []
    design["evidence"] = [{"id": "release-coverage", "status": "resolved", "category": "decision",
                           "text": "Accepted", "source": "review"}]
    reduced = store.save(design, first["revision"])
    assert reduced["design"]["evidence"][0]["status"] == "open"
    pending = manifest(reduced)["release_coverage"]
    assert pending["benches"] == ["power"]
    assert next(f for f in reduced["findings"] if f["code"] == "release_coverage")["severity"] == "warning"
    diagnostic_suite.apply(store, "board", reduced["revision"], {})
    assert manifest(reduced)["release_coverage"] == pending
    followup_design = reduced["design"]
    followup_design["notes"] = "unrelated"
    followup = store.save(followup_design, reduced["revision"])
    assert manifest(followup)["release_coverage"] == pending
    assert any(f["code"] == "release_coverage" for f in followup["findings"])
    followup["design"]["evidence"][0]["status"] = "resolved"
    settled = store.save(followup["design"], followup["revision"])
    assert "release_coverage" not in manifest(settled)
    assert not any(f["code"] == "release_coverage" for f in settled["findings"])


def test_restore_detects_release_coverage_reduction(store):
    design = {"name": "board", "simulation_spec": {"testbenches": []}}
    first = store.save(design, None)
    design["simulation_spec"]["testbenches"].append({"id": "power"})
    second = store.save(design, first["revision"])
    original = store.source("board", first["revision"])
    before = {path.name: path.read_bytes() for path in original.iterdir()}
    restored = store.restore("board", first["revision"], second["revision"])
    manifest = json.loads((store.source("board", restored["revision"]) / "manifest.json").read_text())
    assert manifest["release_coverage"]["benches"] == ["power"]
    assert any(f["code"] == "release_coverage" for f in restored["findings"])
    assert {path.name: path.read_bytes() for path in original.iterdir()} == before


def test_release_coverage_merges_successive_weakenings(store):
    design = {"name": "board", "simulation_spec": {"testbenches": [
        {"id": "one", "assertions": [{"id": "a", "minimum": 4}]},
        {"id": "two"},
    ]}}
    first = store.save(design, None)
    design["simulation_spec"]["testbenches"][0]["assertions"][0]["minimum"] = 3
    weakened = store.save(design, first["revision"])
    design["simulation_spec"]["testbenches"].pop()
    reduced = store.save(design, weakened["revision"])
    manifest = json.loads((store.source("board", reduced["revision"]) / "manifest.json").read_text())
    assert manifest["release_coverage"]["benches"] == ["one", "two"]
    assert [f["benches"] for f in reduced["findings"] if f["code"] == "release_coverage"] == [["one", "two"]]


def test_restore_reopens_historical_coverage_decision(store, monkeypatch):
    from tracecad import store as module

    monkeypatch.setattr(module, "_reopen_reviews", lambda design, previous, **kwargs: design)
    decision = {"id": "release-coverage", "status": "resolved", "category": "decision",
                "text": "Accepted", "source": "review"}
    design = {"name": "board", "evidence": [decision], "simulation_spec": {"testbenches": []}}
    first = store.save(design, None)
    original = (store.source("board", first["revision"]) / "design.json").read_bytes()
    design["simulation_spec"]["testbenches"] = [{"id": "power"}]
    added = store.save(design, first["revision"])
    design["simulation_spec"]["testbenches"] = []
    reduced = store.save(design, added["revision"])
    restored = store.restore("board", first["revision"], reduced["revision"])
    assert restored["design"]["evidence"][0]["status"] == "open"
    assert any(f["code"] == "release_coverage" for f in restored["findings"])
    assert (store.source("board", first["revision"]) / "design.json").read_bytes() == original
    restored["design"]["notes"] = "unrelated"
    followup = store.save(restored["design"], restored["revision"])
    assert any(f["code"] == "release_coverage" for f in followup["findings"])


def test_coverage_fingerprint_change_reopens_decision(store, monkeypatch):
    from tracecad import store as module

    monkeypatch.setattr(module, "_reopen_reviews", lambda design, previous, **kwargs: design)
    design = {"name": "board", "simulation_spec": {"testbenches": [{"id": "power"}]}}
    first = store.save(design, None)
    design["simulation_spec"]["testbenches"] = []
    reduced = store.save(design, first["revision"])
    changed = reduced["design"]
    changed["simulation_spec"]["testbenches"].append({"id": "new"})
    changed["evidence"] = [{"id": "release-coverage", "status": "resolved", "category": "decision",
                            "text": "Accepted", "source": "review"}]
    updated = store.save(changed, reduced["revision"])
    assert updated["design"]["evidence"][0]["status"] == "open"
    updated["design"]["notes"] = "unrelated"
    followup = store.save(updated["design"], updated["revision"])
    assert any(f["code"] == "release_coverage" for f in followup["findings"])


@pytest.mark.parametrize("matching_digest", [False, True])
def test_restore_carries_pending_coverage_over_damaged_head(store, matching_digest):
    import hashlib

    design = {"name": "board", "simulation_spec": {"testbenches": [{"id": "power"}]}}
    first = store.save(design, None)
    design["simulation_spec"]["testbenches"] = []
    reduced = store.save(design, first["revision"])
    head = store.source("board", reduced["revision"])
    (head / "design.json").write_text('{"simulation_spec": {"testbenches": [null]}}')
    if matching_digest:
        manifest_path = head / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["digests"]["design.json"] = hashlib.sha256((head / "design.json").read_bytes()).hexdigest()
        manifest_path.write_text(json.dumps(manifest))
    restored = store.restore("board", first["revision"], reduced["revision"])
    manifest = json.loads((store.source("board", restored["revision"]) / "manifest.json").read_text())
    assert manifest["release_coverage"]["benches"] == ["power"]
    assert any(f["code"] == "release_coverage" for f in restored["findings"])


@pytest.mark.parametrize("damaged_benches", [None, "power", {"power": True}, ["power", None], [""], []])
def test_restore_recovers_coverage_from_damaged_manifest(store, damaged_benches):
    design = {"name": "board", "simulation_spec": {"testbenches": [{"id": "power"}]}}
    first = store.save(design, None)
    design["simulation_spec"]["testbenches"] = []
    reduced = store.save(design, first["revision"])
    path = store.source("board", reduced["revision"]) / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["release_coverage"]["benches"] = damaged_benches
    manifest["findings"].append({"severity": "warning", "code": "release_coverage", "benches": [None, "", "backup"]})
    path.write_text(json.dumps(manifest))
    restored = store.restore("board", first["revision"], reduced["revision"])
    restored_manifest = json.loads((store.source("board", restored["revision"]) / "manifest.json").read_text())
    assert restored_manifest["release_coverage"]["benches"] == ["power", "backup"]
    assert any(f["code"] == "release_coverage" for f in restored["findings"])


def test_restore_ignores_unusable_coverage_findings(store):
    design = {"name": "board", "simulation_spec": {"testbenches": [{"id": "power"}]}}
    first = store.save(design, None)
    design["simulation_spec"]["testbenches"] = []
    reduced = store.save(design, first["revision"])
    path = store.source("board", reduced["revision"]) / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["release_coverage"]["benches"] = None
    manifest["findings"] = None
    path.write_text(json.dumps(manifest))
    restored = store.restore("board", first["revision"], reduced["revision"])
    restored_manifest = json.loads((store.source("board", restored["revision"]) / "manifest.json").read_text())
    assert "release_coverage" not in restored_manifest


def test_real_engine_coverage_survives_native_change_and_checked_route(tmp_path, monkeypatch):
    import hashlib

    from tests.support.kicad_fixtures import write_single_pad_library
    from tracecad.engine import generate_route_candidate
    from tracecad.store import SOURCE_FILES

    write_single_pad_library(tmp_path, monkeypatch)
    store = Store(tmp_path / "store")
    design = {
        "name": "board", "width": 20, "height": 20, "layers": 4,
        "components": [{"ref": "R1", "value": "1k", "footprint": "X:Y", "x": 5, "y": 5, "pins": {"1": ""}}],
        "simulation_spec": {"version": 1, "ground": "GND", "testbenches": [{"id": "power", "analysis": "op"}]},
        "evidence": [{"id": "pin-review", "status": "resolved", "category": "decision",
                      "text": "Reviewed", "source": "datasheet"}],
    }
    first = store.save(design, None)
    changed = first["design"]
    changed["simulation_spec"]["testbenches"] = []
    reduced = store.save(changed, first["revision"])
    reviewed = reduced["design"]
    reviewed["evidence"][0]["status"] = "resolved"
    reviewed_result = store.save(reviewed, reduced["revision"])
    (tmp_path / "X.pretty" / "Y.kicad_mod").write_text(
        '(footprint "Y" (layer "F.Cu") (pad "1" smd rect (at 0.2 0) (size 1 1) (layers "F.Cu")))'
    )
    regenerated = store.save(reviewed_result["design"], reviewed_result["revision"])
    assert regenerated["design"]["evidence"][0]["status"] == "open"
    assert any(f["code"] == "release_coverage" for f in regenerated["findings"])
    moved = regenerated["design"]
    moved["components"][0]["x"] += 1
    moved["evidence"][0]["status"] = "resolved"
    moved_result = store.save(moved, regenerated["revision"])
    assert ((store.source("board", regenerated["revision"]) / "board.kicad_pcb").read_bytes()
            != (store.source("board", moved_result["revision"]) / "board.kicad_pcb").read_bytes())
    assert moved_result["design"]["evidence"][0]["status"] == "open"
    assert any(f["code"] == "release_coverage" for f in moved_result["findings"])
    directory = tmp_path / "candidate"
    directory.mkdir()
    findings = generate_route_candidate(moved_result["design"], {"segments": [], "vias": []}, directory)
    assert not [finding for finding in findings if finding["severity"] == "error"]
    checked = json.loads((directory / "design.json").read_text())
    digests = {name: hashlib.sha256((directory / name).read_bytes()).hexdigest() for name in SOURCE_FILES}
    applied = store.save(checked, moved_result["revision"], checked_route=digests)
    assert any(f["code"] == "release_coverage" for f in applied["findings"])
    for name in SOURCE_FILES[1:]:
        assert hashlib.sha256((store.source("board", applied["revision"]) / name).read_bytes()).hexdigest() == digests[name]


def test_restore_verifies_selected_source_once(store, monkeypatch):
    engine = sys.modules["tracecad.engine"]
    generate = engine.generate

    def generate_distinct_findings(design, dest, earlier_no_connects=()):
        findings = generate(design, dest, earlier_no_connects)
        return [{**finding, "message": str(design["width"])} for finding in findings]

    monkeypatch.setattr(engine, "generate", generate_distinct_findings)
    first = store.save({"name": "example", "width": 1}, None)
    second = store.save({"name": "example", "width": 2}, first["revision"])
    assert first["findings"] != second["findings"]
    original_source = store.source("example", first["revision"])
    original_bytes = {path.name: path.read_bytes() for path in original_source.iterdir()
                      if path.name != "manifest.json"}
    original_revision = store._revision
    verified = []

    def record_revision(name, revision):
        verified.append(revision)
        return original_revision(name, revision)

    monkeypatch.setattr(store, "_revision", record_revision)
    restored = store.restore("example", first["revision"], second["revision"])
    assert verified.count(first["revision"]) == 1
    assert restored["findings"] == first["findings"]
    assert restored["history"] == [restored["revision"], second["revision"], first["revision"]]
    restored_source = store.source("example", restored["revision"])
    assert {name: (restored_source / name).read_bytes() for name in original_bytes} == original_bytes


def test_restore_rejects_revision_outside_history(store):
    first = store.save({"name": "example"}, None)
    source = store.source("example", first["revision"])
    unlisted = "a" * 32 if first["revision"] != "a" * 32 else "b" * 32
    shutil.copytree(source, source.parent / unlisted)
    store._revision("example", unlisted)
    before = store.inspect("example")
    with pytest.raises(FileNotFoundError, match=unlisted):
        store.restore("example", unlisted, first["revision"])
    assert store.inspect("example") == before


def test_restore_recovers_from_damaged_current_revision(store):
    first = store.save({"name": "example", "width": 1}, None)
    second = store.save({"name": "example", "width": 2}, first["revision"])
    (store.source("example", second["revision"]) / "design.json").write_text("damaged")

    with pytest.raises(RuntimeError, match="revision conflict"):
        store.restore("example", first["revision"], first["revision"])
    with pytest.raises(ValueError):
        store.save({"name": "example", "width": 3}, second["revision"])

    restored = store.restore("example", first["revision"], second["revision"])
    assert restored["design"]["width"] == 1
    assert restored["history"] == [restored["revision"], second["revision"], first["revision"]]


def test_concurrent_compare_and_swap(store):
    revision = store.save({"name": "example"}, None)["revision"]
    barrier = threading.Barrier(2)

    def save(width):
        barrier.wait()
        try:
            return store.save({"name": "example", "width": width}, revision)
        except RevisionConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, [1, 2]))
    assert sum(result is not None for result in results) == 1
    [winner] = [result for result in results if result is not None]
    head = store.inspect("example")
    assert head["revision"] == winner["revision"]
    assert head["design"] == winner["design"]
    assert head["history"] == [winner["revision"], revision]


def test_failed_generation_preserves_head(store, monkeypatch):
    first = store.save({"name": "example"}, None)

    def fail(design, dest, earlier_no_connects=()):
        (dest / "design.json").write_text("incomplete")
        raise ValueError("invalid design")

    monkeypatch.setitem(sys.modules, "tracecad.engine", types.SimpleNamespace(generate=fail))
    with pytest.raises(ValueError):
        store.save({"name": "example"}, first["revision"])
    assert store.inspect("example")["revision"] == first["revision"]
    assert store.inspect("example")["history"] == [first["revision"]]


def test_existing_project_cannot_be_created_again(store):
    store.save({"name": "example"}, None)
    with pytest.raises(RuntimeError):
        store.save({"name": "example"}, None)


@pytest.mark.parametrize("name", ["../outside", "Upper", "", "a/b", ".hidden", "a--b"])
def test_invalid_names_rejected(store, name):
    with pytest.raises(ValueError):
        store.save({"name": name}, None)
    with pytest.raises(ValueError):
        store.inspect(name)


def test_missing_and_invalid_revision_or_job(store):
    with pytest.raises(FileNotFoundError):
        store.inspect("missing")
    with pytest.raises(FileNotFoundError):
        store.save({"name": "missing"}, "a" * 32)
    with pytest.raises(ValueError):
        store.source("example", "../elsewhere")
    with pytest.raises(ValueError):
        store.job_dir("example", "../elsewhere")
    with pytest.raises(FileNotFoundError):
        store.source("example", "a" * 32)


@pytest.mark.parametrize("filename", ["design.json", "board.kicad_pro", "board.kicad_sch", "board.kicad_pcb"])
def test_detects_changed_source_files(store, filename):
    saved = store.save({"name": "example"}, None)
    path = store.source("example", saved["revision"])
    (path / filename).write_text("manually changed")
    with pytest.raises(ValueError):
        store.inspect("example")
    with pytest.raises(ValueError):
        store.source("example", saved["revision"])
    with pytest.raises(ValueError):
        store.restore("example", saved["revision"], saved["revision"])


def test_inspect_jobs_newest_first_and_filter_revision(store):
    first = store.save({"name": "example"}, None)
    second = store.save({"name": "example", "width": 2}, first["revision"])
    for job_id, revision, timestamp in [
        ("a" * 32, first["revision"], "2024-01-01T00:00:00Z"),
        ("b" * 32, second["revision"], "2025-01-01T00:00:00Z"),
    ]:
        directory = store.job_dir("example", job_id)
        directory.mkdir(parents=True)
        (directory / "job.json").write_text(json.dumps({
            "id": job_id, "revision": revision, "created_at": timestamp,
            "kind": "preview", "status": "queued", "findings": [], "files": [],
        }))
    store.job_dir("example", "c" * 32).mkdir()  # A job directory can exist before its metadata is written.
    assert [job["id"] for job in store.inspect("example")["jobs"]] == ["b" * 32, "a" * 32]
    assert [job["id"] for job in store.inspect("example", first["revision"])["jobs"]] == ["a" * 32]


def test_inspect_rejects_unreadable_job_metadata_without_exposing_its_path(store, monkeypatch):
    revision = store.save({"name": "example"}, None)["revision"]
    older_id, newer_id = "a" * 32, "b" * 32
    for job_id, timestamp in [(older_id, "2026-01-01T00:00:00Z"), (newer_id, "2026-01-02T00:00:00Z")]:
        directory = store.job_dir("example", job_id)
        directory.mkdir(parents=True)
        (directory / "job.json").write_text(json.dumps({
            "id": job_id, "revision": revision, "created_at": timestamp,
            "kind": "manufacturing", "status": "ready", "gate": {"status": "ready"},
        }))
    unreadable = store.job_dir("example", newer_id) / "job.json"
    read_text = Path.read_text

    def deny_job_read(path, *args, **kwargs):
        if path == unreadable:
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny_job_read)
    with pytest.raises(ValueError, match=r"^project job metadata is unavailable$"):
        store.inspect("example", revision)
