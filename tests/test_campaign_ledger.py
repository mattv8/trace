from concurrent.futures import ThreadPoolExecutor

import pytest

from tracecad.sim.campaign_ledger import CampaignLedger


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
