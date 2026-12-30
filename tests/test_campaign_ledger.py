import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from tracecad.sim.campaign_ledger import (
    MAX_SUMMARY_BYTES,
    CampaignLedger,
    read_case_by_result,
    read_manifest_readonly,
)


def manifest(number=0, count=2):
    return {
        "id": f"{number:064x}",
        "revision": "a" * 32,
        "cases": [{"bench": "bench", "corner": str(i)} for i in range(count)],
    }


def test_persistence_immutable_and_limit(tmp_path):
    path = tmp_path / "ledger.sqlite"
    ledger = CampaignLedger(path)
    first = manifest()
    ledger.add(first)
    ledger.add(first)
    with pytest.raises(ValueError):
        ledger.add({**first, "revision": "b" * 32})
    for i in range(1, 32):
        ledger.add(manifest(i))
    with pytest.raises(ValueError):
        ledger.add(manifest(32))
    reopened = CampaignLedger(path)
    assert reopened.manifest(first["id"]) == first
    assert len(reopened.list(first["revision"])) == 32


def test_atomic_claim_and_interrupted_run(tmp_path):
    path = tmp_path / "ledger.sqlite"
    ledger = CampaignLedger(path)
    item = manifest()
    ledger.add(item)
    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = list(pool.map(lambda i: CampaignLedger(path).claim(item["id"], str(i)), range(8)))
    assert claims.count(0) == 1
    assert claims.count(None) == 7
    run_id, claimed = CampaignLedger(path).running(item["id"])
    assert claimed > 0
    ledger.finish(item["id"], run_id, "missing", [])
    assert ledger.claim(item["id"], "retry") == 0
    with pytest.raises(ValueError):
        ledger.finish(item["id"], run_id, "pass", [])
    ledger.finish(item["id"], "retry", "pass", [{"name": "ok"}], "result")
    with pytest.raises(ValueError):
        ledger.finish(item["id"], "retry", "fail", [])
    assert ledger.claim(item["id"], "next") == 1
    ledger.finish(item["id"], "next", "unknown", [])
    status = ledger.status(item["id"])
    assert status["status"] == "unknown"
    assert status["completed"] == 2
    assert status["cases"][0]["result_id"] == "result"


def test_failure_after_first_32_cases_is_not_lost(tmp_path):
    ledger = CampaignLedger(tmp_path / "ledger.sqlite")
    item = manifest(count=33)
    ledger.add(item)
    for ordinal in range(33):
        run = f"run-{ordinal}"
        assert ledger.claim(item["id"], run) == ordinal
        ledger.finish(item["id"], run, "fail" if ordinal == 32 else "pass", [])
    assert ledger.status(item["id"])["status"] == "fail"


def test_checks_are_bounded_and_do_not_store_waveforms(tmp_path):
    ledger = CampaignLedger(tmp_path / "ledger.sqlite")
    item = manifest()
    ledger.add(item)
    ledger.claim(item["id"], "run")
    for checks in ([{"waveform": [1, 2]}], [{"detail": "x" * 100_000}]):
        with pytest.raises(ValueError):
            ledger.finish(item["id"], "run", "pass", checks)
    assert ledger.running(item["id"])[0] == "run"


def _legacy_database(path, item):
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE campaigns (id TEXT PRIMARY KEY, revision TEXT NOT NULL, manifest TEXT NOT NULL);
            CREATE TABLE cases (campaign TEXT NOT NULL, ordinal INTEGER NOT NULL, status TEXT NOT NULL,
                run_id TEXT, claimed REAL, result_id TEXT, checks TEXT,
                PRIMARY KEY (campaign, ordinal));
        """)
        db.execute("INSERT INTO campaigns VALUES (?, ?, ?)", (item["id"], item["revision"], json.dumps(item)))
        db.execute("INSERT INTO cases VALUES (?, 0, 'pass', 'run', NULL, 'result', ?)",
                   (item["id"], json.dumps([{"name": "ok"}])))


def test_read_only_legacy_lookup_and_migration(tmp_path):
    path = tmp_path / "legacy.sqlite"
    item = manifest()
    _legacy_database(path, item)
    expected = {"campaign_id": item["id"], "revision": item["revision"], "ordinal": 0,
                "case": item["cases"][0], "status": "pass", "result_id": "result",
                "checks": [{"name": "ok"}], "summary": None}
    assert read_case_by_result(path, "result") == expected
    assert read_manifest_readonly(path, item["id"]) == item
    CampaignLedger(path)
    assert read_case_by_result(path, "result") == expected
    with sqlite3.connect(path) as db:
        assert "summary" in {row[1] for row in db.execute("PRAGMA table_info(cases)")}


def test_concurrent_legacy_migration_adds_summary_once(tmp_path):
    path = tmp_path / "legacy.sqlite"
    _legacy_database(path, manifest())
    with ThreadPoolExecutor(max_workers=2) as pool:
        ledgers = list(pool.map(CampaignLedger, [path, path]))
    assert all(isinstance(ledger, CampaignLedger) for ledger in ledgers)
    with sqlite3.connect(path) as db:
        columns = [row[1] for row in db.execute("PRAGMA table_info(cases)")]
    assert columns.count("summary") == 1


def test_summary_persistence_and_status_shape(tmp_path):
    path = tmp_path / "ledger.sqlite"
    ledger = CampaignLedger(path)
    item = manifest()
    ledger.add(item)
    ledger.claim(item["id"], "run")
    summary = {"traces": ["output"], "probe_summaries": [{"peak": 3.0}]}
    ledger.finish(item["id"], "run", "pass", [{"name": "ok"}], "result", summary)
    assert read_case_by_result(path, "result")["summary"] == summary
    assert ledger.status(item["id"])["cases"][0] == {
        "bench": "bench", "corner": "0", "status": "pass", "run_id": "run",
        "result_id": "result", "checks": [{"name": "ok"}],
    }


@pytest.mark.parametrize("summary", [
    {"x": [0, 1]}, {"nested": {"samples": [1]}}, {"traces": [{"values": [1]}]},
    {"traces": [[1]]}, {"detail": "a" * MAX_SUMMARY_BYTES}, ["not a dict"],
])
def test_invalid_summaries_are_rejected(tmp_path, summary):
    ledger = CampaignLedger(tmp_path / "ledger.sqlite")
    item = manifest()
    ledger.add(item)
    ledger.claim(item["id"], "run")
    with pytest.raises(ValueError):
        ledger.finish(item["id"], "run", "pass", [], "result", summary)
    assert ledger.running(item["id"])[0] == "run"


def test_read_only_missing_database_and_tables(tmp_path):
    path = tmp_path / "missing.sqlite"
    assert read_case_by_result(path, "result") is None
    assert read_manifest_readonly(path, "campaign") is None
    assert not path.exists()
    with sqlite3.connect(path):
        pass
    assert read_case_by_result(path, "result") is None
    assert read_manifest_readonly(path, "campaign") is None
    assert read_case_by_result(path, "") is None


def test_missing_status_clears_summary(tmp_path):
    path = tmp_path / "ledger.sqlite"
    ledger = CampaignLedger(path)
    item = manifest()
    ledger.add(item)
    ledger.claim(item["id"], "run")
    with sqlite3.connect(path) as db:
        db.execute("UPDATE cases SET summary=? WHERE run_id='run'", ('{"old":true}',))
    ledger.finish(item["id"], "run", "missing", [], summary={"new": True})
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT summary FROM cases WHERE campaign=? AND ordinal=0", (item["id"],)).fetchone()[0] is None
