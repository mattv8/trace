import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest

from tracecad.firmware.ledger import Ledger, Reader

REVISION = "a" * 32
DESIGN = "b" * 64
IMAGE = "c" * 64


def test_build_cache_keeps_architectures_separate(tmp_path):
    ledger = Ledger(tmp_path)
    boot, partitions, app = ("1" * 64, "2" * 64, "3" * 64)
    base_parts = [("partitions", partitions, 0x8000, 32), ("firmware", app, 0x10000, 48)]
    classic, c6 = "4" * 64, "5" * 64
    ledger.assign(REVISION, "U1", "esp32-mini-1-n4", classic,
                  parts=[("bootloader", boot, 0x1000, 48), *base_parts])
    ledger.assign("f" * 32, "U1", "esp32-c6-mini-1-n4", c6,
                  parts=[("bootloader", boot, 0, 48), *base_parts])

    reader = Reader(tmp_path)
    assert reader.find_assembled_image(boot, partitions, app) == [classic]
    assert reader.find_assembled_image(boot, partitions, app, profile="qemu-esp32c6") == [c6]
    assert reader.find_build_part("partitions", partitions, 32) == [
        {"image": classic, "offset": 0x8000, "size": 32},
    ]
    assert reader.find_build_part("partitions", partitions, 32, profile="qemu-esp32c6") == [
        {"image": c6, "offset": 0x8000, "size": 32},
    ]


def prepared(tmp_path):
    ledger = Ledger(tmp_path)
    ledger.assign(REVISION, "U1", "esp32-mini-1-n4", IMAGE)
    scenario = {"id": "é", "end_ns": 10}
    digest = ledger.save_scenario(REVISION, "U1", scenario)
    assert digest == hashlib.sha256(
        json.dumps(scenario, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return ledger


def test_scenario_note_partial_updates_and_clearing(tmp_path):
    ledger = prepared(tmp_path)
    scenario = {"id": "é", "end_ns": 10}
    digest = ledger.save_scenario(REVISION, "U1", scenario, title="Boot check", summary="Checks LED")
    assert ledger.save_scenario(REVISION, "U1", scenario) == digest
    assert ledger.scenario_notes(REVISION)["U1"]["é"] == {"title": "Boot check", "summary": "Checks LED"}
    ledger.save_scenario(REVISION, "U1", scenario, title="Updated")
    assert ledger.scenario_notes(REVISION)["U1"]["é"] == {"title": "Updated", "summary": "Checks LED"}
    ledger.save_scenario(REVISION, "U1", scenario, title="")
    assert ledger.scenario_notes(REVISION)["U1"]["é"] == {"summary": "Checks LED"}
    ledger.save_scenario(REVISION, "U1", scenario, title="Updated")
    ledger.save_scenario(REVISION, "U1", scenario, summary="Updated summary")
    assert ledger.scenario_notes(REVISION)["U1"]["é"] == {"title": "Updated", "summary": "Updated summary"}
    ledger.save_scenario(REVISION, "U1", scenario, title="", summary="")
    assert ledger.scenario_notes(REVISION) == {}


def test_scenario_note_failure_rolls_back_scenario_and_note(tmp_path, monkeypatch):
    from tracecad.firmware import ledger as module

    ledger = prepared(tmp_path)
    ledger.save_scenario(REVISION, "U1", {"id": "é", "end_ns": 10}, title="Before")
    before = ledger.snapshot(REVISION)
    notes = ledger.scenario_notes(REVISION)

    def fail(*args):
        raise sqlite3.OperationalError("write failed")

    monkeypatch.setattr(module, "_save_scenario_note", fail)
    with pytest.raises(sqlite3.OperationalError):
        ledger.save_scenario(REVISION, "U1", {"id": "é", "end_ns": 20}, title="After")
    assert ledger.snapshot(REVISION) == before
    assert ledger.scenario_notes(REVISION) == notes


def test_scenario_note_rejects_surrogates_before_save(tmp_path):
    ledger = prepared(tmp_path)
    before = ledger.snapshot(REVISION)
    with pytest.raises(ValueError):
        ledger.save_scenario(REVISION, "U1", {"id": "é", "end_ns": 20}, title="\ud800")
    assert ledger.snapshot(REVISION) == before


def test_scenario_notes_reader_propagates_other_sqlite_errors(tmp_path, monkeypatch):
    from tracecad.firmware import ledger as module

    prepared(tmp_path)

    def fail(*args):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(module, "_scenario_notes", fail)
    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        module.Reader(tmp_path).scenario_notes(REVISION)


def test_pending_cross_kind_commands_are_refused_on_shared_net(tmp_path):
    from tracecad.firmware.refusals import Refusal

    ledger = prepared(tmp_path)
    run = ledger.enqueue_session(REVISION, DESIGN, "U1", {"id": "live", "end_ns": 100}, "live", "local")
    ledger.claim("local")
    pins = {"32": "shared", "33": "shared"}
    ledger.inject(run["id"], 32, mv=1234, pins=pins)
    with pytest.raises(Refusal, match="GPIO cannot"):
        ledger.inject(run["id"], 33, 1, pins=pins)
    assert ledger.commands(run["id"]) == [{"gpio": 32, "mv": 1234}]
    with pytest.raises(Refusal, match="GPIO cannot"):
        ledger.inject(run["id"], 33, 1, pins=pins)
    other = ledger.enqueue_session(REVISION, DESIGN, "U1", {"id": "live", "end_ns": 100}, "live", "local")
    ledger.claim("local")
    ledger.inject(other["id"], 32, 1, pins=pins)
    with pytest.raises(Refusal, match="GPIO cannot"):
        ledger.inject(other["id"], 33, mv=900, pins=pins)


def test_scenario_notes_are_separate_from_snapshot_and_adopted(tmp_path):
    from tracecad.firmware.ledger import Reader

    ledger = prepared(tmp_path)
    before = ledger.snapshot(REVISION)
    ledger.save_scenario(REVISION, "U1", {"id": "é", "end_ns": 10}, title="  Title ", summary=" summary ")
    assert ledger.snapshot(REVISION) == before
    assert Reader(tmp_path).scenario_notes(REVISION) == {"U1": {"é": {"title": "Title", "summary": "summary"}}}
    new = "d" * 32
    ledger.adopt(new, "U1", "esp32-mini-1-n4", IMAGE, [{"id": "é", "end_ns": 10}],
                 from_revision=REVISION, notes=ledger.scenario_notes(REVISION)["U1"])
    assert ledger.scenario_notes(new) == ledger.scenario_notes(REVISION)
    with pytest.raises(ValueError):
        ledger.save_scenario(REVISION, "U1", {"id": "é", "end_ns": 10}, title="x" * 121)
    ledger.save_scenario(REVISION, "U1", {"id": "é", "end_ns": 10}, title="  ", summary="")
    assert ledger.scenario_notes(REVISION) == {}
    with sqlite3.connect(ledger.path) as db:
        db.execute("DROP TABLE scenario_notes")
    assert Reader(tmp_path).scenario_notes(REVISION) == {}


def test_live_analog_commands_are_fifo_and_experiment_is_rejected(tmp_path):
    ledger = prepared(tmp_path)
    experiment = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    ledger.claim("local")
    with pytest.raises(ValueError):
        ledger.inject(experiment["id"], 32, mv=1)
    ledger.finish(experiment["id"], "error", [], "engine")
    run = ledger.enqueue_session(REVISION, DESIGN, "U1", {"id": "live", "end_ns": 10}, "live", "local")
    ledger.claim("local")
    with pytest.raises(ValueError):
        ledger.inject(run["id"], 32)
    with pytest.raises(ValueError):
        ledger.inject(run["id"], 32, 1, mv=1)
    for gpio, mv in ((31, 1), (32, -1), (32, 3301), (32, True)):
        with pytest.raises(ValueError):
            ledger.inject(run["id"], gpio, mv=mv)
    ledger.inject(run["id"], 32, mv=3300)
    ledger.inject(run["id"], 2, 1)
    assert ledger.commands(run["id"]) == [{"gpio": 32, "mv": 3300}, {"gpio": 2, "level": 1}]
    with pytest.raises(ValueError, match="unexpected interactive"):
        ledger.acknowledge(run["id"], 2, 1)
    ledger.acknowledge(run["id"], 32, mv=3300)
    ledger.acknowledge(run["id"], 2, 1)


def test_retained_usage_deduplicates_image_inodes(tmp_path):
    ledger = prepared(tmp_path)
    images = tmp_path / "images"
    images.mkdir()
    image = images / IMAGE
    image.write_bytes(b"firmware")
    (images / ("d" * 64)).hardlink_to(image)
    (images / ("e" * 64)).symlink_to(image)
    stat = image.stat()

    database_bytes, inodes = ledger.retained_usage()

    assert inodes == {(stat.st_dev, stat.st_ino): len(b"firmware")}
    assert ledger.retained_bytes() == database_bytes + len(b"firmware")


def test_reader_retained_usage_does_not_create_or_migrate(tmp_path):
    import sqlite3

    from tracecad.firmware.ledger import Reader

    missing = tmp_path / "missing"
    assert Reader(missing).retained_usage() == (0, {})
    assert not missing.exists()
    ledger = prepared(tmp_path / "existing")
    with sqlite3.connect(ledger.path) as db:
        db.execute("ALTER TABLE uploads DROP COLUMN source_ref")
    assert Reader(ledger.root).retained_usage() == ledger.retained_usage()
    with sqlite3.connect(ledger.path) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(uploads)")}
    assert "source_ref" not in columns


def test_stage_image_link_and_copy(tmp_path, monkeypatch):
    import errno
    import os

    from tracecad.firmware.ledger import stage_image_transfer

    source = tmp_path / "source"
    source.write_bytes(b"firmware")
    source.chmod(0o444)
    digest = hashlib.sha256(b"firmware").hexdigest()
    (tmp_path / "first").mkdir()
    staged, linked, present, key = stage_image_transfer(tmp_path / "first", source, digest, 8)
    assert staged is not None and staged.read_bytes() == b"firmware"
    assert linked and not present
    assert key == (source.stat().st_dev, source.stat().st_ino)
    assert staged.stat().st_ino == key[1]
    assert source.stat().st_mode & 0o777 == 0o444

    def cross_device(*args):
        raise OSError(errno.EXDEV, "cross-device link")

    monkeypatch.setattr(os, "link", cross_device)
    (tmp_path / "second").mkdir()
    staged_copy, linked_copy, present_copy, copy_key = stage_image_transfer(tmp_path / "second", source, digest, 8)
    assert staged_copy is not None and not linked_copy and not present_copy
    assert copy_key == key
    assert staged_copy.stat().st_ino != source.stat().st_ino
    source.unlink()
    assert staged.read_bytes() == b"firmware"
    assert staged_copy.read_bytes() == b"firmware"


def test_stage_present_image_is_reported_not_restaged(tmp_path):
    from tracecad.firmware.ledger import stage_image_transfer

    digest = hashlib.sha256(b"firmware").hexdigest()
    images = tmp_path / "dest" / "images"
    images.mkdir(parents=True)
    (images / digest).write_bytes(b"firmware")
    source = tmp_path / "source"
    source.write_bytes(b"firmware")
    staged, linked, present, _ = stage_image_transfer(tmp_path / "dest", source, digest, 8)
    assert staged is None and linked and present
    assert [path.name for path in (tmp_path / "dest").iterdir()] == ["images"]


def test_stage_copies_writable_source_without_changing_its_mode(tmp_path):
    from tracecad.firmware.ledger import stage_image_transfer

    source = tmp_path / "source"
    source.write_bytes(b"firmware")
    source.chmod(0o600)
    digest = hashlib.sha256(b"firmware").hexdigest()
    (tmp_path / "dest").mkdir()
    staged, linked, _, _ = stage_image_transfer(tmp_path / "dest", source, digest, 8)
    assert staged is not None and not linked
    assert source.stat().st_mode & 0o777 == 0o600
    assert staged.stat().st_mode & 0o777 == 0o444
    assert staged.stat().st_ino != source.stat().st_ino


def test_stage_image_rejects_tampered_source(tmp_path):
    from tracecad.firmware.ledger import stage_image_transfer

    source = tmp_path / "source"
    source.write_bytes(b"tampered")
    digest = hashlib.sha256(b"firmware").hexdigest()
    with pytest.raises(ValueError, match="mismatch"):
        stage_image_transfer(tmp_path / "dest", source, digest, 8)
    assert not (tmp_path / "dest").exists()


def test_stage_image_falls_back_on_permission_error(tmp_path, monkeypatch):
    import errno
    import os

    from tracecad.firmware.ledger import stage_image_transfer

    source = tmp_path / "source"
    source.write_bytes(b"firmware")
    source.chmod(0o444)
    digest = hashlib.sha256(b"firmware").hexdigest()

    def denied(*args):
        raise OSError(errno.EPERM, "link denied")

    (tmp_path / "dest").mkdir()
    monkeypatch.setattr(os, "link", denied)
    staged, linked, present, _ = stage_image_transfer(tmp_path / "dest", source, digest, 8)
    assert staged is not None and not linked and not present
    assert staged.read_bytes() == b"firmware"
    assert staged.stat().st_mode & 0o777 == 0o444
    assert source.stat().st_mode & 0o777 == 0o444


def test_stage_image_propagates_unexpected_link_error(tmp_path, monkeypatch):
    import errno
    import os

    from tracecad.firmware.ledger import stage_image_transfer

    source = tmp_path / "source"
    source.write_bytes(b"firmware")
    source.chmod(0o444)
    digest = hashlib.sha256(b"firmware").hexdigest()
    root = tmp_path / "dest"
    root.mkdir()

    def failure(*args):
        raise OSError(errno.EIO, "I/O failure")

    monkeypatch.setattr(os, "link", failure)
    with pytest.raises(OSError) as error:
        stage_image_transfer(root, source, digest, 8)
    assert error.value.errno == errno.EIO
    assert source.stat().st_mode & 0o777 == 0o444
    assert list(root.iterdir()) == []


def test_retained_usage_reads_pre_work_legacy_ledger(tmp_path):
    from tracecad.firmware.ledger import Reader

    ledger = prepared(tmp_path)
    images = tmp_path / "images"
    images.mkdir()
    (images / IMAGE).write_bytes(b"firmware")
    with sqlite3.connect(ledger.path) as db:
        db.execute("DROP TABLE work")
        expected_database = Ledger._database_bytes(db)
    database_bytes, inodes = Reader(tmp_path).retained_usage()
    assert database_bytes == expected_database
    assert sum(inodes.values()) == len(b"firmware")


@pytest.mark.parametrize("use_shared_inodes", [False, True])
def test_reclaim_skips_shared_image_before_unshared(tmp_path, use_shared_inodes):
    import os

    ledger = Ledger(tmp_path / "ledger")
    images = ledger.root / "images"
    images.mkdir()
    shared = images / "shared"
    shared.write_bytes(b"firmware")
    outside = tmp_path / "outside"
    outside.hardlink_to(shared)
    unshared = images / "unshared"
    unshared.write_bytes(b"unshared")
    os.utime(shared, (1, 1))
    os.utime(unshared, (2, 2))
    info = shared.stat()
    keys = {(info.st_dev, info.st_ino)} if use_shared_inodes else None

    assert ledger.reclaim(REVISION, 8, shared_inodes=keys) == 8
    assert shared.read_bytes() == b"firmware"
    assert outside.read_bytes() == b"firmware"
    assert not unshared.exists()


def test_reclaim_counts_owned_shared_links_and_independent_owners(tmp_path):
    first = Ledger(tmp_path / "first")
    second = Ledger(tmp_path / "second")
    for ledger in (first, second):
        (ledger.root / "images").mkdir()
    image = first.root / "images" / IMAGE
    image.write_bytes(b"firmware")
    other = second.root / "images" / IMAGE
    other.hardlink_to(image)
    info = image.stat()
    key = (info.st_dev, info.st_ino)
    # A shared inode cannot satisfy a request from the same owner.
    assert first.reclaim(REVISION, 8, shared_inodes={key}) == 0
    assert image.exists()
    # After transfer, each owner's accounting is independent despite the hardlink.
    assert first.reclaim(REVISION, 8, shared_inodes=set()) == 8
    assert second.reclaim(REVISION, 8, shared_inodes=set()) == 8


def test_upload_provenance_migrates_existing_ledger(tmp_path):
    import sqlite3

    from tracecad.firmware.ledger import Reader

    ledger = Ledger(tmp_path)
    ledger.assign(REVISION, "U1", "target", IMAGE)
    with sqlite3.connect(ledger.path) as db:
        for column in ("source_project_id", "source_project", "source_revision", "source_ref"):
            db.execute(f"ALTER TABLE uploads DROP COLUMN {column}")
    assert Ledger.read_assignments(tmp_path, REVISION) == {"U1": IMAGE}
    assert Reader(tmp_path).open_and_recent() == []
    assert Reader(tmp_path).snapshot(REVISION) == ledger.snapshot(REVISION)
    with sqlite3.connect(ledger.path) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(uploads)")}
    assert columns == {"revision", "ref", "image", "uploaded", "from_revision"}
    ledger = Ledger(tmp_path)
    provenance = {"source_project_id": "id", "source_project": "source",
                  "source_revision": REVISION, "source_ref": "U2"}
    ledger.adopt(REVISION, "U1", "target", IMAGE, [], from_revision=REVISION, provenance=provenance)
    assert {key: ledger.uploads_of(REVISION)["U1"][key] for key in provenance} == provenance
    assert Reader(tmp_path).snapshot(REVISION) == ledger.snapshot(REVISION)


def test_reader_snapshot_populated_and_missing(tmp_path):
    from tracecad.firmware.ledger import Reader

    missing = tmp_path / "missing"
    assert Reader(missing).snapshot(REVISION) == {
        "assignments": {}, "scenarios": {}, "runs": [], "history": [],
    }
    assert not missing.exists()
    ledger = prepared(tmp_path / "populated")
    ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "hosted")
    assert Reader(ledger.root).snapshot(REVISION) == ledger.snapshot(REVISION)


def test_run_captures_immutable_inputs_and_complete_history(tmp_path):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "hosted")
    ledger.save_scenario(REVISION, "U1", {"id": "é", "end_ns": 20})
    ledger.assign(REVISION, "U1", "tinypico", "d" * 64)
    assert ledger.get(run["id"])["scenario"]["end_ns"] == 10
    assert ledger.get(run["id"])["image"] == IMAGE
    assert ledger.claim("hosted")["id"] == run["id"]
    ledger.append(run["id"], [{"at_ns": 0}, {"at_ns": 1}])
    assert ledger.trace(run["id"], limit=1) == {
        "events": [{"at_ns": 0}], "next": 1, "more": True
    }
    ledger.finish(run["id"], "pass", [{"status": "pass"}], "engine")
    with pytest.raises(ValueError):
        ledger.finish(run["id"], "fail", [], "engine")
    assert ledger.snapshot(REVISION)["runs"][0]["status"] == "pass"


def test_c6_experiment_cannot_queue_or_dispatch_interactive_commands(tmp_path):
    ledger = Ledger(tmp_path)
    ledger.assign(REVISION, "U1", "esp32-c6-mini-1-n4", IMAGE)
    ledger.save_scenario(REVISION, "U1", {"id": "test", "end_ns": 100})
    run = ledger.enqueue(REVISION, DESIGN, "U1", "test", "experiment", "local")
    ledger.claim("local")
    with pytest.raises(ValueError):
        ledger.inject(run["id"], 2, 1)
    with pytest.raises(ValueError):
        ledger.commands(run["id"])
    with pytest.raises(ValueError):
        ledger.acknowledge(run["id"], 2, 1)


def test_claim_is_atomic_and_experiments_are_separate(tmp_path):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = list(pool.map(lambda _: Ledger(tmp_path).claim("local"), range(8)))
    assert [claim["id"] for claim in claims if claim] == [run["id"]]
    ledger.inject(run["id"], 2, 1)
    assert ledger.commands(run["id"]) == [{"gpio": 2, "level": 1}]
    assert ledger.commands(run["id"]) == []
    assert ledger.snapshot(REVISION)["runs"] == []


def test_exceptions_and_invalid_states(tmp_path):
    ledger = prepared(tmp_path)
    ledger.exception({"revision": REVISION, "ref": "U1"})
    assert ledger.snapshot(REVISION)["exceptions"] == [{"revision": REVISION, "ref": "U1"}]
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "hosted")
    with pytest.raises(ValueError):
        ledger.inject(run["id"], 2, 1)
    with pytest.raises(ValueError):
        ledger.finish(run["id"], "pass", [], "engine")


def test_experiment_pins_source_configuration(tmp_path):
    ledger = prepared(tmp_path)
    assert ledger.root == tmp_path
    source = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "hosted")
    ledger.assign(REVISION, "U1", source["target"], "d" * 64)
    ledger.save_scenario(REVISION, "U1", {"id": "é", "end_ns": 20})
    experiment = ledger.enqueue(
        REVISION, DESIGN, "U1", "é", "experiment", "local", source_run=source["id"]
    )
    assert (experiment["image"], experiment["scenario"], experiment["digest"]) == (
        source["image"], source["scenario"], source["digest"]
    )
    ledger.assign("f" * 32, "U1", source["target"], IMAGE)
    ledger.assign(REVISION, "U2", source["target"], IMAGE)
    for revision, design, ref, scenario, kind in [
        (REVISION, DESIGN, "U1", "é", "qualification"),
        ("f" * 32, DESIGN, "U1", "é", "experiment"),
        (REVISION, "e" * 64, "U1", "é", "experiment"),
        (REVISION, DESIGN, "U2", "é", "experiment"),
        (REVISION, DESIGN, "U1", "other", "experiment"),
    ]:
        with pytest.raises((ValueError, KeyError)):
            ledger.enqueue(revision, design, ref, scenario, kind, "local", source_run=source["id"])
    ledger.assign(REVISION, "U1", "tinypico", "d" * 64)
    with pytest.raises(ValueError):
        ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local", source_run=source["id"])
    with pytest.raises(KeyError):
        ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local", source_run="missing")


def test_pending_capacity_is_atomic_and_released_on_finish(tmp_path):
    ledger = prepared(tmp_path)

    def enqueue(_):
        try:
            return Ledger(tmp_path).enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(enqueue, range(12)))
    assert sum(result is not None for result in results) == 8
    run = ledger.claim("local")
    with pytest.raises(ValueError):
        ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
    ledger.finish(run["id"], "unknown", [], "engine")
    assert ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")


def test_scenario_and_exception_capacities(tmp_path):
    ledger = prepared(tmp_path)
    for number in range(63):
        ledger.save_scenario(REVISION, "U1", {"id": str(number)})
    ledger.save_scenario(REVISION, "U1", {"id": "0", "updated": True})
    with pytest.raises(ValueError):
        ledger.save_scenario(REVISION, "U1", {"id": "overflow"})
    ledger.save_scenario(REVISION, "U2", {"id": "separate"})
    for number in range(1024):
        ledger.exception({"revision": REVISION, "number": number})
    with pytest.raises(ValueError):
        ledger.exception({"revision": REVISION})
    ledger.exception({"revision": "f" * 32})
    assert len(ledger.snapshot(REVISION)["exceptions"]) == 1024


def test_stale_claim_is_preserved_as_error_and_late_finish_rejected(tmp_path, monkeypatch):
    ledger = prepared(tmp_path)
    monkeypatch.setattr("tracecad.firmware.ledger.time.time", lambda: 1000)
    old = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
    ledger.claim("local")
    new = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
    monkeypatch.setattr("tracecad.firmware.ledger.time.time", lambda: 1899)
    assert ledger.claim("hosted") is None
    assert ledger.get(old["id"])["status"] == "running"
    monkeypatch.setattr("tracecad.firmware.ledger.time.time", lambda: 1901)
    assert ledger.claim("local") is None
    ledger.expire({old["id"]})
    assert ledger.get(old["id"])["status"] == "running"
    ledger.expire(set())
    assert ledger.claim("local")["id"] == new["id"]
    assert ledger.get(old["id"])["status"] == "error"
    with pytest.raises(ValueError):
        ledger.finish(old["id"], "pass", [], "old engine")
    assert len(ledger.snapshot(REVISION)["runs"]) == 2


def test_qualifying_attempts_for_same_test_do_not_run_concurrently(tmp_path):
    ledger = prepared(tmp_path)
    first = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
    second = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "hosted")
    assert ledger.claim("local")["id"] == first["id"]
    assert ledger.claim("hosted") is None
    ledger.finish(first["id"], "fail", [{"status": "fail"}], "engine")
    assert ledger.claim("hosted")["id"] == second["id"]


def test_exception_decision_holds_write_lock_through_insertion(tmp_path):
    ledger = prepared(tmp_path)
    entered, release, attempted, written = (Event() for _ in range(4))

    def decide(snapshot):
        assert snapshot["assignments"]["U1"]["image"] == IMAGE
        entered.set()
        assert release.wait(5)
        return {"revision": REVISION, "image": IMAGE}

    def assign():
        attempted.set()
        ledger.assign(REVISION, "U1", "esp32-mini-1-n4", "d" * 64)
        written.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        decision = pool.submit(ledger.decide_exception, REVISION, decide)
        assert entered.wait(5)
        mutation = pool.submit(assign)
        assert attempted.wait(5)
        assert not written.wait(0.1)
        release.set()
        assert decision.result(timeout=5)["exceptions"][0]["image"] == IMAGE
        mutation.result(timeout=5)
    assert ledger.snapshot(REVISION)["assignments"]["U1"]["image"] == "d" * 64


@pytest.mark.parametrize("dispatched", [False, True])
def test_unobserved_accepted_command_fails_experiment(tmp_path, dispatched):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    ledger.claim("local")
    ledger.inject(run["id"], 2, 1)
    if dispatched:
        assert ledger.commands(run["id"]) == [{"gpio": 2, "level": 1}]
        assert ledger.commands(run["id"]) == []
    ledger.finish(run["id"], "pass", [{"status": "pass"}], "engine")
    assert ledger.get(run["id"])["status"] == "error"


def test_unmatched_live_observation_permanently_fails_experiment(tmp_path):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    ledger.claim("local")
    ledger.inject(run["id"], 2, 1)
    ledger.inject(run["id"], 2, 0)
    ledger.commands(run["id"])
    with pytest.raises(ValueError):
        ledger.acknowledge(run["id"], 2, 0)
    ledger.acknowledge(run["id"], 2, 1)
    ledger.acknowledge(run["id"], 2, 0)
    ledger.finish(run["id"], "pass", [{"status": "pass"}], "engine")
    assert ledger.get(run["id"])["status"] == "error"


def test_ordered_live_observations_acknowledge_commands(tmp_path):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    ledger.claim("local")
    ledger.inject(run["id"], 2, 1)
    ledger.inject(run["id"], 2, 0)
    ledger.commands(run["id"])
    ledger.acknowledge(run["id"], 2, 1)
    ledger.acknowledge(run["id"], 2, 0)
    ledger.finish(run["id"], "pass", [{"status": "pass"}], "engine")
    assert ledger.get(run["id"])["status"] == "pass"


def test_generic_scripted_or_pull_events_do_not_acknowledge_commands(tmp_path):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    ledger.claim("local")
    ledger.inject(run["id"], 2, 1)
    ledger.commands(run["id"])
    ledger.append(run["id"], [{"kind": "input", "gpio": 2, "level": 1, "at_ns": 0}])
    ledger.finish(run["id"], "pass", [{"status": "pass"}], "engine")
    assert ledger.get(run["id"])["status"] == "error"


def test_concurrent_first_access_adds_each_column_once(tmp_path):
    def first_access(root, barrier):
        barrier.wait()
        return Ledger(root)

    with ThreadPoolExecutor(8) as pool:
        for attempt in range(20):
            root = tmp_path / str(attempt)
            old = Ledger(root)
            with sqlite3.connect(old.path) as db:
                db.execute("ALTER TABLE runs DROP COLUMN submitted")
            barrier = Barrier(8)
            opened = [pool.submit(first_access, root, barrier) for _ in range(8)]
            for result in opened:
                ledger = result.result()
                with sqlite3.connect(ledger.path) as db:
                    columns = [row[1] for row in db.execute("PRAGMA table_info(runs)")]
                    assert columns.count("submitted") == 1


def test_abandon_and_usage_record_finished_run(tmp_path, monkeypatch):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    monkeypatch.setattr("tracecad.firmware.ledger.time.time", lambda: 1000.5)
    ledger.claim("local")
    monkeypatch.setattr("tracecad.firmware.ledger.time.time", lambda: 1002.5)
    ledger.abandon(run["id"])
    assert ledger.usage(run["id"]) == {
        "status": "error", "started_at": 1000, "finished_at": 1002, "duration_ms": 2000
    }
    assert ledger.get(run["id"])["checks"] == [
        {"status": "error", "detail": "worker stopped before the run ended"}
    ]
    ledger.abandon(run["id"])
    with ledger._db() as db:
        assert db.execute("SELECT count(*) FROM run_transitions WHERE transition='finish'").fetchone()[0] == 1


def test_trace_byte_capacity(tmp_path, monkeypatch):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    ledger.claim("local")
    monkeypatch.setattr("tracecad.firmware.ledger.MAX_TRACE_BYTES", 20, raising=False)
    ledger.append(run["id"], [{"v": "12345"}])
    with pytest.raises(ValueError, match="trace capacity reached"):
        ledger.append(run["id"], [{"v": "12345"}])


def test_reclaim_preserves_qualification_and_active_images(tmp_path):
    ledger = prepared(tmp_path)
    images = tmp_path / "images"
    images.mkdir()
    (images / IMAGE).write_bytes(b"a" * 100)
    orphan = images / ("d" * 64)
    orphan.write_bytes(b"b" * 100000)
    experiment = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    ledger.claim("local")
    ledger.append(experiment["id"], [{"x": "y" * 10000}])
    ledger.finish(experiment["id"], "pass", [], "")
    qualification = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
    before = ledger.retained_bytes()
    freed = ledger.reclaim(REVISION, 100000)
    assert freed == before - ledger.retained_bytes()
    with pytest.raises(KeyError):
        ledger.get(experiment["id"])
    assert ledger.get(qualification["id"])["status"] == "queued"
    assert (images / IMAGE).exists()
    assert not orphan.exists()


@pytest.mark.parametrize(("content", "text", "total", "truncated"), [
    (b"hello \xff", "hello \ufffd", 7, False),
    (b"x" * 65536, "x" * 65536, 65536, False),
    (b"x" * 65537, "x" * 65536, 65537, True),
    (b"x" * 65535 + "é".encode(), "x" * 65535 + "\ufffd", 65537, True),
    (b"", "", 0, False),
])
def test_serial_round_trip_and_byte_limit(tmp_path, content, text, total, truncated):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
    ledger.claim("local")
    ledger.finish(run["id"], "pass", [], "engine", serial=content)
    assert ledger.serial(run["id"]) == {"text": text, "bytes": total, "truncated": truncated}
    with ledger._db() as db:
        assert db.execute("SELECT 1 FROM serial WHERE run_id=?", (run["id"],)).fetchone()


@pytest.mark.parametrize("mode", ["none", "error", "command"])
def test_serial_is_not_stored_without_evaluation(tmp_path, mode):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    ledger.claim("local")
    if mode == "command":
        ledger.inject(run["id"], 2, 1)
    ledger.finish(run["id"], "error" if mode == "error" else "pass", [], "engine",
                  serial=None if mode == "none" else b"secret")
    assert ledger.serial(run["id"]) == {"text": "", "bytes": 0, "truncated": False}
    with ledger._db() as db:
        assert db.execute("SELECT 1 FROM serial WHERE run_id=?", (run["id"],)).fetchone() is None
    if mode == "command":
        assert ledger.get(run["id"])["status"] == "error"
    with pytest.raises(KeyError, match="run not found"):
        ledger.serial("missing")


def test_old_database_adds_serial_table(tmp_path):
    ledger = prepared(tmp_path)
    with ledger._db() as db:
        db.execute("DROP TABLE serial")
    ledger = Ledger(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
    ledger.claim("local")
    ledger.finish(run["id"], "fail", [], "engine", serial=b"old db")
    assert ledger.serial(run["id"])["text"] == "old db"


def test_reclaim_removes_serial_and_counts_freed_space(tmp_path):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "experiment", "local")
    ledger.claim("local")
    ledger.finish(run["id"], "pass", [], "engine", serial=b"x" * 65536)
    before = ledger.retained_bytes()
    freed = ledger.reclaim(REVISION, 1)
    assert freed > 0
    assert freed == before - ledger.retained_bytes()
    with ledger._db() as db:
        assert db.execute("SELECT 1 FROM serial WHERE run_id=?", (run["id"],)).fetchone() is None
    with pytest.raises(KeyError, match="run not found"):
        ledger.serial(run["id"])


def test_serial_content_is_not_in_other_views(tmp_path):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
    ledger.claim("local")
    ledger.finish(run["id"], "unknown", [], "engine", serial=b"private-serial-marker")
    views = [ledger.get(run["id"]), ledger.recent(REVISION),
             ledger.snapshot(REVISION), ledger.trace(run["id"])]
    with ledger.frozen(REVISION) as frozen:
        views.append(frozen)
    assert "private-serial-marker" not in json.dumps(views)


@pytest.mark.parametrize("value", ["text", bytearray(b"text"), 0, False])
def test_serial_rejects_invalid_types_before_database_access(tmp_path, monkeypatch, value):
    ledger = prepared(tmp_path)
    def unexpected_db():
        raise AssertionError("database accessed")
    monkeypatch.setattr(ledger, "_db", unexpected_db)
    with pytest.raises(ValueError):
        ledger.finish("missing", "pass", [], "engine", serial=value)


def test_serial_and_result_roll_back_together(tmp_path):
    ledger = prepared(tmp_path)
    run = ledger.enqueue(REVISION, DESIGN, "U1", "é", "qualification", "local")
    ledger.claim("local")
    with ledger._db() as db:
        db.execute("""CREATE TRIGGER fail_finish BEFORE INSERT ON run_transitions
                   WHEN NEW.transition='finish' BEGIN SELECT RAISE(ABORT, 'failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="failure"):
        ledger.finish(run["id"], "pass", [{"status": "pass"}], "engine", serial=b"secret")
    assert ledger.get(run["id"])["status"] == "running"
    assert ledger.get(run["id"])["checks"] == []
    with ledger._db() as db:
        assert db.execute("SELECT 1 FROM serial WHERE run_id=?", (run["id"],)).fetchone() is None
