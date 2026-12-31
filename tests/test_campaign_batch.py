import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from tracecad.sim import campaigns


def test_batch_records_only_nonempty_passing_checks(tmp_path, monkeypatch):
    store = SimpleNamespace(evidence_dir=lambda name: tmp_path / "evidence",
                            inspect=lambda name, revision: {"revision": revision, "design": {}})
    manifest = {"id": "campaign", "revision": "revision", "cases": [{"bench": "b", "corner": "c"}]}
    campaigns.ledger(store, "project").add(manifest)
    monkeypatch.setattr(campaigns.campaign_manifest, "verify", lambda *args: None)
    monkeypatch.setattr(campaigns.campaign_manifest, "_case_design", lambda *args: {"simulation_spec": {"testbenches": []}})
    monkeypatch.setattr(campaigns.service, "inspect_design", lambda design: {"coverage": {"missing": []}})
    monkeypatch.setattr(campaigns, "Order", lambda **kwargs: SimpleNamespace(**kwargs))

    async def start(store, order, until):
        wanted = order()
        wanted.on_result({"status": "simulated", "checks": []}, None)
        return SimpleNamespace(state="done", error=None), wanted.id

    monkeypatch.setattr(campaigns.answers, "start", start)
    result = asyncio.run(campaigns.run_batch(store, "project", "campaign"))
    assert result["cases"][0]["status"] == "unknown"


@pytest.mark.parametrize(("report", "status"), [
    ({"status": "simulated", "checks": [{"status": "pass"}]}, "pass"),
    ({"status": "simulated", "checks": [{"status": "fail"}]}, "fail"),
    ({"status": "unavailable", "checks": [{"status": "pass"}]}, "unknown"),
    ({"status": "simulated", "checks": [{"status": "pass"}, None]}, "unknown"),
])
def test_result_verdict_and_late_worker(tmp_path, report, status):
    book = campaigns.CampaignLedger(tmp_path / "campaigns.sqlite3")
    book.add({"id": "c", "revision": "r", "cases": [{"bench": "b", "corner": "c"}]})
    assert book.claim("c", "old") == 0
    book.finish("c", "old", "missing", [])
    assert book.claim("c", "new") == 0
    campaigns._finish(book, "c", "old", report, None)
    assert book.running("c")[0] == "new"
    campaigns._finish(book, "c", "new", report, "result")
    assert book.status("c")["cases"][0]["status"] == status


def test_missing_run_lease_and_active_run(tmp_path, monkeypatch):
    book = campaigns.CampaignLedger(tmp_path / "campaigns.sqlite3")
    book.add({"id": "c", "revision": "r", "cases": [{"bench": "b", "corner": "c"}]})
    book.claim("c", "run")

    def missing(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(campaigns.answers, "found", missing)
    assert asyncio.run(campaigns._active(None, "p", book, "c"))
    monkeypatch.setattr(campaigns.time, "time", lambda: time.monotonic() + 10**10)
    assert not asyncio.run(campaigns._active(None, "p", book, "c"))
    assert book.running("c") is None


@pytest.mark.parametrize("mismatch", [None, "revision", "ordinal", "case", "run", "private"])
def test_recover_only_matching_retained_report(tmp_path, monkeypatch, mismatch):
    book = campaigns.CampaignLedger(tmp_path / "campaigns.sqlite3")
    manifest = {"id": "c", "revision": "r", "cases": [{"bench": "b", "corner": "c"}]}
    book.add(manifest)
    book.claim("c", "run")
    identity = {"campaign": "c", "ordinal": 0, "run": "run", "case": manifest["cases"][0]}
    row = {"state": "done", "revision": "r", "result": "result", "private": False}
    if mismatch == "revision":
        row["revision"] = "other"
    elif mismatch == "private":
        row["private"] = True
    elif mismatch:
        identity[mismatch] = "wrong"
    report = {"campaign_case": identity, "status": "simulated", "checks": [{"status": "pass"}]}

    async def look(fn, *args, **kwargs):
        return fn(*args)

    store = SimpleNamespace(inspect=lambda name, revision: {"revision": revision, "design": {}})
    monkeypatch.setattr(campaigns.campaign_manifest, "_case_design", lambda *args: {"simulation_spec": {"testbenches": []}})
    monkeypatch.setattr(campaigns.answers, "look", look)
    monkeypatch.setattr(campaigns.answers, "found", lambda *args: row)
    monkeypatch.setattr(campaigns.answers, "report_of", lambda *args: report)
    asyncio.run(campaigns._active(store, "p", book, "c"))
    assert book.status("c")["cases"][0]["status"] == ("pass" if mismatch is None else "missing")


def test_denied_start_releases_claim(tmp_path, monkeypatch):
    store = SimpleNamespace(evidence_dir=lambda name: tmp_path / "evidence",
                            inspect=lambda name, revision: {"revision": revision, "design": {}})
    manifest = {"id": "campaign", "revision": "revision", "cases": [{"bench": "b", "corner": "c"}]}
    campaigns.ledger(store, "project").add(manifest)
    monkeypatch.setattr(campaigns.campaign_manifest, "verify", lambda *args: None)
    monkeypatch.setattr(campaigns.campaign_manifest, "_case_design", lambda *args: {"simulation_spec": {"testbenches": []}}, raising=False)
    monkeypatch.setattr(campaigns.service, "inspect_design", lambda design: {"coverage": {"missing": []}})
    monkeypatch.setattr(campaigns, "Order", lambda **kwargs: SimpleNamespace(**kwargs))

    async def denied(*args):
        raise PermissionError("denied")

    monkeypatch.setattr(campaigns.answers, "start", denied)
    with pytest.raises(PermissionError):
        asyncio.run(campaigns.run_batch(store, "project", "campaign"))
    assert campaigns.ledger(store, "project").running("campaign") is None


def test_recovery_does_not_discard_claim_when_access_is_denied(tmp_path, monkeypatch):
    book = campaigns.CampaignLedger(tmp_path / "campaigns.sqlite3")
    book.add({"id": "c", "revision": "r", "cases": [{"bench": "b", "corner": "c"}]})
    book.claim("c", "run")

    def denied(*args):
        raise PermissionError("denied")

    monkeypatch.setattr(campaigns.answers, "found", denied)
    with pytest.raises(PermissionError):
        asyncio.run(campaigns._active(None, "p", book, "c"))
    assert book.running("c")[0] == "run"


def test_worker_attaches_pinned_case_identity(monkeypatch):
    monkeypatch.setattr(campaigns.service, "run", lambda *args: {"status": "simulated", "campaign_case": "spoof"})
    identity = {"campaign": "c", "ordinal": 0, "run": "r", "case": {"bench": "b", "corner": "c"}}
    assert campaigns._work({}, {}, identity, None)["campaign_case"] == identity


WAVE_CASE = {"bench": "b", "corner": "c"}


def _evicted_case(tmp_path, monkeypatch, *, result):
    """A case whose worker staged its summary, then whose completion never reached the ledger."""
    path = tmp_path / "campaigns.sqlite3"
    book = campaigns.CampaignLedger(path)
    manifest = {"id": "c", "revision": "r", "cases": [WAVE_CASE]}
    book.add(manifest)
    book.claim("c", "run")
    identity = {"campaign": "c", "ordinal": 0, "run": "run", "case": WAVE_CASE}
    runs = []

    def run(design, case, allowance):
        runs.append(case)
        return {"status": "simulated", "checks": [{"name": "rail", "status": "pass"}], **WAVE}

    monkeypatch.setattr(campaigns.service, "run", run)
    design = {"simulation_spec": {"testbenches": []}}
    campaigns._run_case(book, "c", "run", "r", design, WAVE_CASE, identity, None)
    row = {"id": "run", "state": "done", "revision": "r", "result": result, "private": False}
    store = SimpleNamespace(inspect=lambda name, revision: {"revision": revision, "design": design})

    async def look(fn, *args, **kwargs):
        return fn(*args)

    def evicted(*args):
        raise FileNotFoundError("Result not found")

    monkeypatch.setattr(campaigns.answers, "look", look)
    monkeypatch.setattr(campaigns.answers, "found", lambda *args: row)
    monkeypatch.setattr(campaigns.answers, "report_of", evicted)
    monkeypatch.setattr(campaigns, "runs_of", lambda _store: SimpleNamespace(report=lambda name, row: None))
    monkeypatch.setattr(campaigns.campaign_manifest, "_case_design", lambda *args: design)
    asyncio.run(campaigns._active(store, "p", book, "c"))
    return path, book, runs


def test_interrupted_run_recovers_from_staged_summary_after_lab_result_eviction(tmp_path, monkeypatch):
    from tracecad.sim import campaign_ledger

    path, book, runs = _evicted_case(tmp_path, monkeypatch, result="evicted-result")

    assert len(runs) == 1
    case = book.status("c")["cases"][0]
    assert case["status"] == "pass" and case["result_id"] == "evicted-result"
    assert campaign_ledger.read_case_by_result(path, "evicted-result")["summary"]["probe_summaries"][0]["max"] == 3.0
    assert book.claim("c", "later") is None


def test_interrupted_unstored_run_recovers_from_staged_summary_without_rerun(tmp_path, monkeypatch):
    _, book, runs = _evicted_case(tmp_path, monkeypatch, result=None)

    assert len(runs) == 1
    case = book.status("c")["cases"][0]
    assert case["status"] == "pass"
    assert case["result_id"] is not None
    assert book.claim("c", "later") is None


def test_preparation_obeys_deadline_and_does_not_block_event_loop(monkeypatch):
    monkeypatch.setattr(campaigns.answers, "MAX_WAIT_SECONDS", 1)
    entered, release = threading.Event(), threading.Event()

    def slow(*args):
        entered.set()
        assert release.wait(10), "preparation was not released"

    monkeypatch.setattr(campaigns, "_prepare", slow)

    async def run():
        task = asyncio.create_task(campaigns.run_batch(None, "p", "c"))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            assert not task.done()
            with pytest.raises(campaigns.answers.Unavailable):
                await asyncio.wait_for(task, timeout=10)
        finally:
            release.set()

    asyncio.run(run())


def test_case_outlasting_request_returns_its_active_run_id(tmp_path, monkeypatch):
    book = campaigns.CampaignLedger(tmp_path / "campaigns.sqlite3")
    manifest = {"id": "c", "revision": "r", "cases": [{"bench": "b", "corner": "c"}]}
    book.add(manifest)
    monkeypatch.setattr(campaigns.answers, "MAX_WAIT_SECONDS", 0.3)
    monkeypatch.setattr(campaigns, "_prepare", lambda *_: (book, manifest, {}))
    monkeypatch.setattr(campaigns.campaign_manifest, "_case_design", lambda *_: {"simulation_spec": {"testbenches": []}})
    started = []

    async def slow_start(store, order, until):
        started.append(order().id)
        await asyncio.Event().wait()

    monkeypatch.setattr(campaigns.answers, "start", slow_start)
    status = asyncio.run(campaigns.run_batch(None, "project", "c"))
    assert status["status"] == "incomplete"
    case, = status["cases"]
    assert case["status"] == "running" and [case["run_id"]] == started


def test_completion_at_work_cutoff_still_returns_progress(tmp_path, monkeypatch):
    book = campaigns.CampaignLedger(tmp_path / "campaigns.sqlite3")
    manifest = {"id": "c", "revision": "r", "cases": [{"bench": "b", "corner": "c"}]}
    book.add(manifest)
    monkeypatch.setattr(campaigns, "_prepare", lambda *_: (book, manifest, {}))
    monkeypatch.setattr(campaigns.campaign_manifest, "_case_design", lambda *_: {"simulation_spec": {"testbenches": []}})
    clock = SimpleNamespace(monotonic=lambda: 0)
    monkeypatch.setattr(campaigns, "time", clock)
    monkeypatch.setattr(campaigns.answers, "deadline", lambda _seconds: 10)

    async def complete(store, order, until):
        current = order()
        current.on_result({"status": "simulated", "checks": [{"status": "pass"}]}, None)
        clock.monotonic = lambda: until
        return SimpleNamespace(state="done"), current.id

    monkeypatch.setattr(campaigns.answers, "start", complete)
    assert asyncio.run(campaigns.run_batch(None, "p", "c"))["status"] == "pass"


def test_large_report_keeps_failure_and_compact_named_check(tmp_path):
    book = campaigns.CampaignLedger(tmp_path / "campaigns.sqlite3")
    book.add({"id": "c", "revision": "r", "cases": [{"bench": "b", "corner": "c"}]})
    book.claim("c", "run")
    checks = [{"name": f"check-{i}", "status": "pass", "detail": "x" * 2000} for i in range(128)]
    checks[-1]["status"] = "fail"
    campaigns._finish(book, "c", "run", {"status": "simulated", "checks": checks}, None)
    result = book.status("c")["cases"][0]
    assert result["status"] == "fail"
    assert result["checks"][0]["name"] == "check-127"
    assert result["checks"][0]["status"] == "fail"


def test_large_all_passing_report_still_passes(tmp_path):
    book = campaigns.CampaignLedger(tmp_path / "campaigns.sqlite3")
    book.add({"id": "c", "revision": "r", "cases": [{"bench": "b", "corner": "c"}]})
    book.claim("c", "run")
    checks = [{"name": f"check-{i}", "status": "pass", "detail": "x" * 2000} for i in range(128)]
    campaigns._finish(book, "c", "run", {"status": "simulated", "checks": checks}, None)
    result = book.status("c")["cases"][0]
    assert result["status"] == "pass"
    assert result["checks"][0] == {"name": "check-0", "status": "pass"}


def test_invalid_case_does_not_block_later_cases(tmp_path, monkeypatch):
    book = campaigns.CampaignLedger(tmp_path / "campaigns.sqlite3")
    cases = [{"bench": "bad", "corner": "nominal"}, {"bench": "good", "corner": "nominal"}]
    manifest = {"id": "c", "revision": "r", "cases": cases, "extra_benches": [], "identity": {"bindings": {}}}
    design = {"components": [], "simulation_spec": {"version": 1, "ground": "GND", "bindings": {},
              "testbenches": [{"id": "bad", "analysis": "op"}, {"id": "good", "analysis": "op"}]}}
    book.add(manifest)
    monkeypatch.setattr(campaigns, "_prepare", lambda *_: (book, manifest, design))

    def prepare(_design, settings):
        if settings["bench"] == "bad":
            raise ValueError("invalid replay")

    def run(selected, settings, allowance):
        try:
            prepare(selected, settings)
        except ValueError:
            return {"status": "unavailable", "checks": []}
        return {"status": "simulated", "checks": [{"name": "ok", "status": "pass"}]}

    monkeypatch.setattr(campaigns.service, "prepare", prepare)
    monkeypatch.setattr(campaigns.service, "run", run)

    async def start(store, order, until):
        wanted = order()
        wanted.on_result(wanted.work(None), None)
        return SimpleNamespace(state="done"), wanted.id

    monkeypatch.setattr(campaigns.answers, "start", start)
    result = asyncio.run(campaigns.run_batch(None, "p", "c"))
    assert [case["status"] for case in result["cases"]] == ["unknown", "pass"]


WAVE = {"x": [0.0, 1.0], "traces": [{"name": "v(out)", "unit": "V", "values": [0.0, 3.0]}]}


def test_finish_persists_waveform_free_summary_with_probe_peak(tmp_path):
    from tracecad.sim import campaign_ledger

    path = tmp_path / "campaigns.sqlite3"
    book = campaigns.CampaignLedger(path)
    book.add({"id": "c", "revision": "r", "cases": [{"bench": "b", "corner": "c"}]})
    book.claim("c", "run")
    report = {"status": "simulated", "checks": [{"name": "rail", "status": "pass"}], **WAVE}
    campaigns._finish(book, "c", "run", report, None, revision="r",
                      settings={"bench": "b", "corner": "c"}, design={"simulation_spec": {"testbenches": []}})
    result_id = book.status("c")["cases"][0]["result_id"]
    summary = campaign_ledger.read_case_by_result(path, result_id)["summary"]
    assert summary["probe_summaries"][0]["max"] == 3.0
    assert summary["campaign_id"] == "c" and summary["revision"] == "r"
    assert "x" not in summary and "values" not in str(summary["probe_summaries"][0])


def test_recovery_persists_summary_when_lab_result_is_evicted_without_rerun(tmp_path, monkeypatch):
    from tracecad.sim import campaign_ledger

    path = tmp_path / "campaigns.sqlite3"
    book = campaigns.CampaignLedger(path)
    manifest = {"id": "c", "revision": "r", "cases": [{"bench": "b", "corner": "c"}]}
    book.add(manifest)
    book.claim("c", "run")
    identity = {"campaign": "c", "ordinal": 0, "run": "run", "case": manifest["cases"][0]}
    report = {"campaign_case": identity, "status": "simulated", "checks": [{"name": "rail", "status": "pass"}], **WAVE}
    row = {"state": "done", "revision": "r", "result": "evicted-result", "private": False}
    store = SimpleNamespace(inspect=lambda name, revision: {"revision": revision, "design": {}})

    async def look(fn, *args, **kwargs):
        return fn(*args)

    def evicted(*args):
        raise FileNotFoundError("Result not found")

    monkeypatch.setattr(campaigns.answers, "look", look)
    monkeypatch.setattr(campaigns.answers, "found", lambda *args: row)
    monkeypatch.setattr(campaigns.answers, "report_of", evicted)
    monkeypatch.setattr(campaigns, "runs_of", lambda _store: SimpleNamespace(report=lambda name, row: report))
    monkeypatch.setattr(campaigns.campaign_manifest, "_case_design", lambda *args: {"simulation_spec": {"testbenches": []}})
    asyncio.run(campaigns._active(store, "p", book, "c"))

    case = book.status("c")["cases"][0]
    assert case["status"] == "pass" and case["result_id"] == "evicted-result"
    assert campaign_ledger.read_case_by_result(path, "evicted-result")["summary"]["probe_summaries"][0]["max"] == 3.0
    assert book.claim("c", "later") is None
