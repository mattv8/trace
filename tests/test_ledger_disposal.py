import json

import pytest

from tracecad.firmware import records
from tracecad.firmware.ledger import Ledger


def make_run(ledger, kind, status, *, trace_bytes=0, serial=b""):
    with ledger._db() as db:
        number = db.execute("SELECT count(*) FROM runs").fetchone()[0]
        run_id = f"{number:032x}"
        db.execute(
            """INSERT INTO runs
               (id, revision, design_sha256, ref, target, image, scenario, digest,
                kind, origin, status, checks, engine, trace_bytes)
               VALUES (?, ?, ?, 'U1', 'target', ?, ?, ?, ?, 'local', ?, '[]', '', ?)""",
            (run_id, "a" * 32, "b" * 64, "c" * 64, json.dumps({"id": "case"}),
             "d" * 64, kind, status, trace_bytes),
        )
        if serial:
            db.execute("INSERT INTO serial VALUES (?, ?, ?)", (run_id, serial, len(serial)))
    return run_id


def test_disposable_lists_only_finished_non_evidence_with_lower_estimate(tmp_path):
    ledger = Ledger(tmp_path)
    experiment = make_run(ledger, "experiment", "pass", trace_bytes=12, serial=b"abc")
    recording = make_run(ledger, "start", "error")
    live = make_run(ledger, "live", "unknown")
    make_run(ledger, "qualification", "pass")
    make_run(ledger, "experiment", "queued")
    make_run(ledger, "live", "running")

    records = ledger.disposable()
    assert [(row["id"], row["kind"], row["scenario"], row["estimated_bytes"]) for row in records] == [
        (experiment, "experiment", "case", 15),
        (recording, "start", "case", 0),
        (live, "live", "case", 0),
    ]


def test_clear_selected_is_atomic_and_refuses_stale_or_protected(tmp_path):
    ledger = Ledger(tmp_path)
    disposable = make_run(ledger, "experiment", "pass")
    protected = make_run(ledger, "qualification", "pass")
    active = make_run(ledger, "live", "running")
    for invalid in (protected, active, "missing"):
        with pytest.raises(ValueError):
            ledger.clear_selected([disposable, invalid])
        assert ledger.get(disposable)["id"] == disposable

    before = ledger.retained_bytes()
    freed = ledger.clear_selected([disposable])
    assert freed == before - ledger.retained_bytes()
    with pytest.raises(KeyError):
        ledger.get(disposable)
    assert ledger.get(protected)["id"] == protected
    assert ledger.get(active)["id"] == active


def test_clear_excludes_deferred_purge_without_deleting_images(tmp_path, monkeypatch):
    ledger = Ledger(tmp_path)
    run_id = make_run(ledger, "live", "pass")
    image = tmp_path / "images" / "image"
    image.parent.mkdir()
    image.write_bytes(b"image")
    with ledger._db() as db:
        db.execute("INSERT INTO work (run_id) VALUES (?)", (run_id,))
        records.add_serial(db, run_id, b"x" * 8192)
    monkeypatch.setattr("tracecad.firmware.ledger.LONG_SERIAL_BYTES", 1)
    assert ledger.disposable()[0]["estimated_bytes"] == 8192
    before = ledger.retained_bytes()
    freed = ledger.clear_selected([run_id])
    assert freed == before - ledger.retained_bytes()
    assert image.read_bytes() == b"image"
    assert ledger.disposable() == []
    after = ledger.retained_bytes()
    ledger.purge()
    assert ledger.retained_bytes() == after
