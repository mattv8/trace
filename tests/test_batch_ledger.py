import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from tracecad.sim.batch_ledger import BatchLedger
from tracecad.sim.campaign_ledger import CampaignLedger


def source():
    return {"campaign_id": "original", "changes": [], "spec_digest": "digest",
            "manifest": {"id": "execution", "revision": "rev", "cases": [
                {"bench": "a", "corner": "nominal"}, {"bench": "b", "corner": "cold"}]},
            "ordinals": [1, 0]}


def test_idempotence_claim_fencing_and_resume(tmp_path):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    selection = {"revision": "rev", "cases": None}
    batch, created = book.create("key", selection, [source()], "owner")
    assert created and book.lookup("key", selection) == batch
    assert book.create("key", selection, [], "other") == (batch, False)
    with pytest.raises(ValueError):
        book.lookup("key", {"revision": "other"})
    with pytest.raises(ValueError):
        book.create("second", {}, [source()], "other")
    first = book.claim(batch, "owner", "run1")
    assert (first["ordinal"], first["case_index"], first["bench"]) == (0, 1, "b")
    book.finish(batch, "run1", "fail", [{"status": "fail"}], "result", "failure")
    book.finish(batch, "run1", "pass")
    assert book.case(batch, 0)["status"] == "fail"
    assert book.cases(batch, filter="fail")[0]["result_id"] == "result"
    book.stop(batch)
    assert book.claim(batch, "owner", "run2") is None
    book.close(batch, "owner", "stopped")
    book.resume(batch, "new-owner")
    assert book.claim(batch, "new-owner", "run2")["ordinal"] == 1
    book.finish(batch, "run2", "error", reason="broken")
    summary = book.summary(batch)
    assert (summary["total"], summary["completed"], summary["failed"], summary["errors"]) == (2, 2, 1, 1)
    assert summary["state"] == "running" and summary["qualifying"] is False
    assert book.sources(batch) == [source()]
    assert book.campaigns() == []


def test_owner_fenced_finish_and_stop_distinguish_none_from_unspecified(tmp_path):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    batch, _ = book.create("key", {}, [source()], "first")
    book.claim(batch, "first", "run")
    book.finish(batch, "run", "pass", owner=None)
    book.stop(batch, owner=None)
    assert book.case(batch, 0)["status"] == "running"
    assert book.summary(batch)["state"] == "running"
    book.close(batch, "first", "interrupted")
    book.finish(batch, "run", "pass", owner=None)
    assert book.case(batch, 0)["status"] == "pass"
    book.resume(batch, "next")
    book.stop(batch)
    assert book.summary(batch)["state"] == "stopping"


def test_close_expected_state_cannot_overwrite_stop(tmp_path):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    batch, _ = book.create("key", {}, [source()], "owner")
    book.stop(batch)
    assert book.close(batch, "owner", "interrupted", expected_state="running") is False
    assert book.summary(batch)["state"] == "stopping"
    assert book.close(batch, "owner", "stopped", expected_state="stopping") is True


def test_release_does_not_allow_old_run_to_finish_new_attempt(tmp_path):
    book = BatchLedger(tmp_path / "ledger.sqlite3")
    batch, _ = book.create("key", {}, [source()], "owner")
    book.claim(batch, "owner", "old")
    book.finish(batch, "old", "pending")
    with pytest.raises(ValueError):
        book.claim(batch, "owner", "old")
    book.claim(batch, "owner", "new")
    book.finish(batch, "old", "pass")
    assert book.case(batch, 0)["run_id"] == "new"
    book.close(batch, "owner", "interrupted")
    assert book.active(batch)[0]["run_id"] == "new"
    book.resume(batch, "next")
    book.finish(batch, "new", "unknown")
    assert book.case(batch, 0)["status"] == "unknown"


def test_legacy_campaign_summaries_are_independent(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    old = CampaignLedger(path)
    old.add(source()["manifest"])
    book = BatchLedger(path)
    assert book.campaigns() == [{"id": "execution", "revision": "rev", "total": 2,
                                 "completed": 0, "status": "incomplete"}]
    batch, _ = book.create("key", {}, [source()], "owner")
    book.claim(batch, "owner", "run")
    book.finish(batch, "run", "pass")
    assert old.status("execution")["completed"] == 0


def test_summaries_do_not_decode_full_manifests_or_checks(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    old = CampaignLedger(path)
    old.add(source()["manifest"])
    book = BatchLedger(path)
    batch, _ = book.create("key", {}, [source()], "owner")
    with sqlite3.connect(path) as db:
        db.execute("UPDATE batches SET sources='not json' WHERE id=?", (batch,))
        db.execute("UPDATE campaigns SET manifest='not json'")
        db.execute("UPDATE cases SET checks='not json',status='fail' WHERE ordinal=0")
        db.execute("UPDATE cases SET status='unknown' WHERE ordinal=1")
    assert book.summary(batch)["sources"][0]["manifest_id"] == "execution"
    assert book.listed()[0]["id"] == batch
    assert book.campaigns()[0]["status"] == "fail"


def test_existing_ledger_opens_during_other_writer(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    book = BatchLedger(path)
    batch, _ = book.create("key", {}, [source()], "owner")
    with sqlite3.connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        assert BatchLedger(path, timeout=0.05).summary(batch)["id"] == batch


def test_closed_history_and_dependent_rows_are_pruned(tmp_path):
    book = BatchLedger(tmp_path / "ledger.sqlite3")
    ids = []
    for index in range(34):
        batch, _ = book.create(str(index), {}, [source()], "owner")
        ids.append(batch)
        book.claim(batch, "owner", f"run-{index}")
        book.finish(batch, f"run-{index}", "pass")
        book.close(batch, "owner", "stopped")
    assert len(book.listed()) == 32
    assert book.lookup("0", {}) == ids[0]
    assert book.summary(ids[0]) == {"id": ids[0], "state": "expired", "qualifying": False,
                                    "owner": None, "reason": "Batch history expired"}
    assert book.create("0", {}, [], "owner") == (ids[0], False)
    with pytest.raises(ValueError):
        book.lookup("0", {"different": True})
    with pytest.raises(ValueError):
        book.create("0", {"different": True}, [source()], "owner")
    with pytest.raises(ValueError, match="expired"):
        book.cases(ids[0])
    with pytest.raises(ValueError, match="expired"):
        book.resume(ids[0], "owner")
    with sqlite3.connect(book.path) as db:
        for table in ("batches", "batch_cases", "batch_used_runs"):
            key = "id" if table == "batches" else "batch"
            assert db.execute(f"SELECT count(*) FROM {table} WHERE {key}=?", (ids[0],)).fetchone()[0] == 0
        assert [row[1] for row in db.execute("PRAGMA table_info(batch_receipts)")] == [
            "request_id", "selection_digest", "id"]
    assert book.lookup("1", {}) == ids[1]


def test_close_rejects_unfinished_done_and_non_interrupted_running(tmp_path):
    book = BatchLedger(tmp_path / "ledger.sqlite3")
    batch, _ = book.create("key", {}, [source()], "owner")
    with pytest.raises(ValueError):
        book.close(batch, "owner", "done")
    book.claim(batch, "owner", "run")
    for state in ("done", "stopped", "stale"):
        with pytest.raises(ValueError):
            book.close(batch, "owner", state)
    book.close(batch, "owner", "interrupted")
    assert book.active(batch)[0]["run_id"] == "run"
    book.resume(batch, "new")
    book.finish(batch, "run", "pass")
    book.claim(batch, "new", "run2")
    book.finish(batch, "run2", "unknown")
    book.close(batch, "new", "done")
    assert book.summary(batch)["state"] == "done"


@pytest.mark.parametrize("release", [False, True])
def test_interrupted_running_claim_survives_history_pruning(tmp_path, release):
    book = BatchLedger(tmp_path / "ledger.sqlite3")
    for index in range(32):
        other, _ = book.create(str(index), {}, [source()], "owner")
        book.close(other, "owner", "stopped")
    batch, _ = book.create("kept", {}, [source()], "owner")
    book.claim(batch, "owner", "run")
    book.claim(batch, "owner", "run2")
    book.close(batch, "owner", "interrupted")
    with sqlite3.connect(book.path) as db:
        db.execute("UPDATE batches SET closed_seq=0 WHERE id=?", (batch,))
        db.execute("INSERT INTO batches SELECT 'extra', 'extra', selection, sources, state, owner, reason, "
                   "1000, source_metadata FROM batches WHERE id=?", (batch,))
    assert all(item["id"] != batch for item in book.listed())
    assert book.unsettled() == [{"id": batch, "owner": None, "state": "interrupted"}]
    assert book.active(batch)[0]["run_id"] == "run"
    book.finish(batch, "run2", "unknown")
    assert book.lookup("kept", {}) == batch
    if release:
        book.release_unpublished(batch, "run")
    else:
        book.finish(batch, "run", "pass")
    assert book.lookup("kept", {}) == batch
    assert book.summary(batch)["state"] == "expired"
    with sqlite3.connect(book.path) as db:
        assert db.execute("SELECT count(*) FROM batch_used_runs WHERE batch=?", (batch,)).fetchone()[0] == 0


def test_interrupted_running_claim_blocks_other_batches_until_settled(tmp_path):
    book = BatchLedger(tmp_path / "ledger.sqlite3")
    earlier, _ = book.create("earlier", {}, [source()], "owner")
    book.close(earlier, "owner", "stopped")
    batch, _ = book.create("key", {}, [source()], "owner")
    assert book.unsettled() == [{"id": batch, "owner": "owner", "state": "running"}]
    book.claim(batch, "owner", "run")
    book.close(batch, "owner", "interrupted")
    for _ in range(3):
        with pytest.raises(ValueError, match=batch):
            book.create("other", {}, [source()], "owner")
        with pytest.raises(ValueError, match=batch):
            book.resume(earlier, "owner")
    assert book.lookup("other", {}) is None
    book.resume(batch, "new")
    assert book.summary(batch)["state"] == "running"


def test_unpublished_release_discards_only_matching_live_attempt(tmp_path):
    book = BatchLedger(tmp_path / "ledger.sqlite3")
    batch, _ = book.create("key", {}, [source()], "owner")
    for index in range(100):
        run = f"retry-{index}"
        book.claim(batch, "owner", run)
        book.release_unpublished(batch, run)
    with sqlite3.connect(book.path) as db:
        assert db.execute("SELECT count(*) FROM batch_used_runs").fetchone()[0] == 0
    book.claim(batch, "owner", "published")
    book.release_unpublished(batch, "not-this-run")
    assert book.case(batch, 0)["run_id"] == "published"
    book.finish(batch, "published", "pass")
    book.release_unpublished(batch, "published")
    with sqlite3.connect(book.path) as db:
        assert db.execute("SELECT run_id FROM batch_used_runs").fetchone()[0] == "published"
    assert book.case(batch, 0)["status"] == "pass"


def test_owned_active_fences_owner_changes(tmp_path):
    book = BatchLedger(tmp_path / "ledger.sqlite3")
    batch, _ = book.create("key", {}, [source()], "first")
    book.claim(batch, "first", "run")
    assert book.owned_active(batch, "first")[0]["run_id"] == "run"
    assert book.owned_active(batch, None) == []
    book.close(batch, "first", "interrupted")
    assert book.owned_active(batch, None)[0]["run_id"] == "run"
    book.resume(batch, "second")
    assert book.owned_active(batch, None) == []
    assert book.owned_active(batch, "first") == []
    assert book.owned_active(batch, "second")[0]["run_id"] == "run"


@pytest.mark.parametrize("method", ["sources", "cases", "active", "case"])
def test_reads_keep_snapshot_when_batch_is_removed(tmp_path, monkeypatch, method):
    path = tmp_path / "ledger.sqlite3"
    book = BatchLedger(path)
    batch, _ = book.create("key", {}, [source()], "owner")
    book.claim(batch, "owner", "run")
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA journal_mode=WAL")
    original = BatchLedger._batch

    def remove_after_lookup(db, id):
        row = original(db, id)
        with sqlite3.connect(path) as writer:
            writer.execute("DELETE FROM batch_cases WHERE batch=?", (id,))
            writer.execute("DELETE FROM batches WHERE id=?", (id,))
        return row

    monkeypatch.setattr(BatchLedger, "_batch", staticmethod(remove_after_lookup))
    result = book.case(batch, 0) if method == "case" else getattr(book, method)(batch)
    if method == "sources":
        assert result == [source()]
    elif method == "case":
        assert result["run_id"] == "run"
    else:
        assert result[0]["run_id"] == "run"


def test_oversized_offset_validates_batch_then_returns_empty(tmp_path):
    book = BatchLedger(tmp_path / "ledger.sqlite3")
    batch, _ = book.create("key", {}, [source()], "owner")
    assert book.cases(batch, offset=10**100) == []
    with pytest.raises(ValueError):
        book.cases("missing", offset=10**100)


def test_distinct_keys_compete_for_single_active_batch(tmp_path):
    book = BatchLedger(tmp_path / "ledger.sqlite3")

    def create(index):
        try:
            return book.create(str(index), {}, [source()], "owner")
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(create, range(8)))
    assert sum(result is not None for result in results) == 1


def test_concurrent_creates_and_claims_are_atomic(tmp_path):
    book = BatchLedger(tmp_path / "ledger.sqlite3")
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: book.create("key", {}, [source()], "owner"), range(8)))
    assert len({result[0] for result in results}) == 1
    assert sum(created for _, created in results) == 1
    batch = results[0][0]
    with ThreadPoolExecutor(max_workers=8) as pool:
        claimed = list(pool.map(lambda n: book.claim(batch, "owner", f"run-{n}"), range(8)))
    assert sorted(item["ordinal"] for item in claimed if item is not None) == [0, 1]
