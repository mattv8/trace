import fcntl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from tracecad.sim import batch_runner
from tracecad.sim.batch_ledger import BatchLedger


def wait_for(predicate):
    deadline = time.monotonic() + 5
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def source():
    return {"campaign_id": None, "changes": [], "spec_digest": "x",
            "manifest": {"id": "m", "revision": "r", "cases": [{"bench": "b", "corner": "nominal"}]},
            "ordinals": [0]}


def gate_coordinator_wait(monkeypatch):
    waiting, release = threading.Event(), threading.Event()

    class WaitGate:
        def wait(self, timeout):
            assert timeout > 0
            waiting.set()
            return release.wait(10)

    monkeypatch.setattr(batch_runner, "threading", SimpleNamespace(Thread=threading.Thread, Event=WaitGate))
    return waiting, release


def test_reconcile_dead_owner_keeps_published_work(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    batch, _ = book.create("request", {}, [source()], "dead")
    book.claim(batch, "dead", "run")
    monkeypatch.setattr(batch_runner.batch_ledger, "ledger", lambda *_: book)
    monkeypatch.setattr(batch_runner.rows, "is_alive", lambda *_: False)
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: SimpleNamespace(find=lambda *_: {"state": "running"}))
    batch_runner.reconcile(SimpleNamespace(root=tmp_path), "project")
    assert book.summary(batch)["state"] == "interrupted"
    assert book.active(batch)[0]["run_id"] == "run"


def test_stop_during_publication_cancels_published_run(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    store = SimpleNamespace(root=tmp_path)
    entered, publish = threading.Event(), threading.Event()
    states = {}
    stopped = []

    def start_run(case):
        entered.set()
        assert publish.wait(5)
        states[case["run_id"]] = "waiting"

    def stop_run(_name, run_id):
        stopped.append(run_id)
        if run_id in states:
            states[run_id] = "stopped"

    runs = SimpleNamespace(places=1, start=start_run, stop=stop_run,
                           find=lambda _name, run_id: {"state": states[run_id]} if run_id in states else None)
    monkeypatch.setattr(batch_runner.batch_ledger, "ledger", lambda *_: book)
    monkeypatch.setattr(batch_runner.batch_spec, "prepare", lambda *_: [source()])
    monkeypatch.setattr(batch_runner.batch_spec, "verify", lambda *_: {})
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: runs)
    monkeypatch.setattr(batch_runner.batch_orders, "make", lambda _book, _name, _batch, case, *_: case)
    batch = batch_runner.start(store, "project", "key", {})
    if not entered.wait(10):
        publish.set()
        batch_runner.stop(store, "project", batch)
        raise AssertionError("publication did not begin")
    stopping = threading.Event()
    stop = book.stop
    flock = fcntl.flock
    stop_thread = threading.local()

    def observed_flock(fd, operation):
        if getattr(stop_thread, "active", False) and operation == fcntl.LOCK_EX:
            try:
                flock(fd, operation | fcntl.LOCK_NB)
            except BlockingIOError:
                stopping.set()
                return flock(fd, operation)
            raise AssertionError("stop admission lock was not contended")
        return flock(fd, operation)

    def request_stop(*args, **kwargs):
        stop_thread.active = True
        try:
            return stop(*args, **kwargs)
        finally:
            stop_thread.active = False

    monkeypatch.setattr(book, "stop", request_stop)
    monkeypatch.setattr(fcntl, "flock", observed_flock)
    with ThreadPoolExecutor(1) as pool:
        acknowledged = pool.submit(batch_runner.stop, store, "project", batch)
        try:
            assert stopping.wait(5)
            # The queue has not accepted the case yet. Stop must not report success ahead of publication.
            assert not acknowledged.done()
        finally:
            publish.set()
        acknowledged.result(timeout=5)
    wait_for(lambda: book.summary(batch)["state"] == "stopped")
    assert stopped
    assert book.summary(batch)["remaining"] == 1


def test_drift_closes_batch_as_stale_without_starting(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    store = SimpleNamespace(root=tmp_path)
    starts = []
    runs = SimpleNamespace(places=1, start=starts.append, find=lambda *_: None, stop=lambda *_: None)
    monkeypatch.setattr(batch_runner.batch_ledger, "ledger", lambda *_: book)
    monkeypatch.setattr(batch_runner.batch_spec, "prepare", lambda *_: [source()])
    def drift(*_args):
        raise ValueError("source changed")

    monkeypatch.setattr(batch_runner.batch_spec, "verify", drift)
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: runs)
    batch = batch_runner.start(store, "project", "key", {})
    wait_for(lambda: book.summary(batch)["state"] == "stale")
    assert not starts
    assert book.summary(batch)["remaining"] == 1


def test_revoked_access_interrupts_before_claim(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    store = SimpleNamespace(root=tmp_path)
    checks = []
    runs = SimpleNamespace(places=1, find=lambda *_: None, stop=lambda *_: None)
    monkeypatch.setattr(batch_runner.batch_ledger, "ledger", lambda *_: book)
    monkeypatch.setattr(batch_runner.batch_spec, "prepare", lambda *_: [source()])
    monkeypatch.setattr(batch_runner.batch_spec, "verify", lambda *_: {})
    monkeypatch.setattr(batch_runner.batch_orders, "make", lambda *_: object())
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: runs)

    def access(*_args):
        checks.append(True)
        if len(checks) > 1:
            raise PermissionError("revoked")

    monkeypatch.setattr(batch_runner.batch_access, "check", access)
    batch = batch_runner.start(store, "project", "key", {})
    wait_for(lambda: book.summary(batch)["state"] == "interrupted")
    assert book.summary(batch)["remaining"] == 1
    assert not book.active(batch)


def test_reconcile_cannot_release_claim_of_new_owner(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    batch, _ = book.create("request", {}, [source()], "old")

    def change_owner(*_args):
        book.close(batch, "old", "interrupted")
        book.resume(batch, "new")
        book.claim(batch, "new", "new-run")
        return False

    monkeypatch.setattr(batch_runner.batch_ledger, "ledger", lambda *_: book)
    monkeypatch.setattr(batch_runner.rows, "is_alive", change_owner)
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: SimpleNamespace(find=lambda *_: None))
    batch_runner.reconcile(SimpleNamespace(root=tmp_path), "project")
    assert book.case(batch, 0)["run_id"] == "new-run"


def test_reconcile_interrupted_worker_releases_case_for_resume(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    batch, _ = book.create("request", {}, [source()], "old")
    book.claim(batch, "old", "run")
    book.close(batch, "old", "interrupted")
    monkeypatch.setattr(batch_runner.batch_ledger, "ledger", lambda *_: book)
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: SimpleNamespace(find=lambda *_: {"state": "interrupted"}))
    batch_runner.reconcile(SimpleNamespace(root=tmp_path), "project")
    assert book.case(batch, 0)["status"] == "pending"


def test_queue_full_does_not_accumulate_used_run_ids(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    store = SimpleNamespace(root=tmp_path)
    attempts = []

    def saturated(order):
        attempts.append(order)
        raise batch_runner.rows.TooManyWaiting()

    runs = SimpleNamespace(places=1, start=saturated, find=lambda *_: None, stop=lambda *_: None)
    monkeypatch.setattr(batch_runner.batch_ledger, "ledger", lambda *_: book)
    monkeypatch.setattr(batch_runner.batch_spec, "prepare", lambda *_: [source()])
    monkeypatch.setattr(batch_runner.batch_spec, "verify", lambda *_: {})
    monkeypatch.setattr(batch_runner.batch_orders, "make", lambda *_: object())
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: runs)
    batch = batch_runner.start(store, "project", "key", {})
    wait_for(lambda: len(attempts) >= 2)
    batch_runner.stop(store, "project", batch)
    wait_for(lambda: book.summary(batch)["state"] == "stopped")
    assert len(attempts) <= 4
    with book._db() as db:
        assert db.execute("SELECT count(*) FROM batch_used_runs").fetchone()[0] == 0


def test_permission_lost_during_verify_interrupts(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    store = SimpleNamespace(root=tmp_path)
    checks = []
    runs = SimpleNamespace(places=1, find=lambda *_: None, stop=lambda *_: None)
    monkeypatch.setattr(batch_runner.batch_ledger, "ledger", lambda *_: book)
    monkeypatch.setattr(batch_runner.batch_spec, "prepare", lambda *_: [source()])
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: runs)

    def access(*_args):
        checks.append(True)
        if len(checks) > 1:
            raise FileNotFoundError("private details")

    def verify(*_args):
        raise FileNotFoundError("private details")

    monkeypatch.setattr(batch_runner.batch_access, "check", access)
    monkeypatch.setattr(batch_runner.batch_spec, "verify", verify)
    batch = batch_runner.start(store, "project", "key", {})
    wait_for(lambda: book.summary(batch)["state"] in ("stale", "interrupted"))
    assert book.summary(batch)["state"] == "interrupted"
    assert "private" not in book.summary(batch)["reason"]


def test_worker_unavailable_interrupts_with_pending_case(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    store = SimpleNamespace(root=tmp_path)

    def unavailable(_order):
        raise batch_runner.answers.WorkerUnavailable()

    runs = SimpleNamespace(places=1, start=unavailable, find=lambda *_: None, stop=lambda *_: None)
    monkeypatch.setattr(batch_runner.batch_ledger, "ledger", lambda *_: book)
    monkeypatch.setattr(batch_runner.batch_spec, "prepare", lambda *_: [source()])
    monkeypatch.setattr(batch_runner.batch_spec, "verify", lambda *_: {})
    monkeypatch.setattr(batch_runner.batch_orders, "make", lambda *_: object())
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: runs)
    batch = batch_runner.start(store, "project", "key", {})
    wait_for(lambda: book.summary(batch)["state"] == "interrupted")
    assert book.case(batch, 0)["status"] == "pending"
    assert book.summary(batch)["reason"] == "Simulation worker unavailable"


def test_reconcile_snapshot_cannot_release_adopted_claim(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    batch, _ = book.create("request", {}, [source()], "old")
    book.claim(batch, "old", "run")
    book.close(batch, "old", "interrupted")

    def find(*_args):
        book.resume(batch, "new")

    monkeypatch.setattr(batch_runner.batch_ledger, "ledger", lambda *_: book)
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: SimpleNamespace(find=find))
    batch_runner.reconcile(SimpleNamespace(root=tmp_path, evidence_dir=lambda _: tmp_path / "evidence"), "project")
    assert book.case(batch, 0)["run_id"] == "run"


def test_stop_does_not_stop_a_replacement_coordinator(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    batch, _ = book.create("request", {}, [source()], "old")
    summary = book.summary

    def replace_owner(batch_id):
        result = summary(batch_id)
        book.close(batch, "old", "interrupted")
        book.resume(batch, "new")
        return result

    monkeypatch.setattr(batch_runner.batch_ledger, "ledger", lambda *_: book)
    monkeypatch.setattr(batch_runner, "reconcile", lambda *_: None)
    monkeypatch.setattr(book, "summary", replace_owner)
    batch_runner.stop(SimpleNamespace(root=tmp_path), "project", batch)
    assert summary(batch)["state"] == "running"


def test_individually_stopped_run_is_not_automatically_retried(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    batch, _ = book.create("request", {}, [source()], "owner")
    book.claim(batch, "owner", "run")
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: SimpleNamespace(find=lambda *_: {"state": "stopped"}))
    batch_runner._settle(SimpleNamespace(root=tmp_path), "project", book, batch, "owner")
    assert book.case(batch, 0)["status"] == "error"
    assert book.case(batch, 0)["reason"] == "Run was stopped"


def test_recovered_unknown_report_keeps_diagnostic_reason(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    batch, _ = book.create("request", {}, [source()], "owner")
    case = book.claim(batch, "owner", "run")
    report = {"campaign_case": batch_runner.batch_orders.identity(batch, case),
              "status": "blocked", "diagnostics": [{"code": "MISSING_BINDING"}]}
    row = {"state": "done", "revision": "r", "result": "result"}
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: SimpleNamespace(find=lambda *_: row))
    monkeypatch.setattr(batch_runner.answers, "report_of", lambda *_: report)
    batch_runner._settle(SimpleNamespace(root=tmp_path), "project", book, batch, "owner")
    assert book.case(batch, 0)["status"] == "unknown"
    assert "MISSING_BINDING" in book.case(batch, 0)["reason"]


def test_active_last_case_does_not_spin_or_oversubscribe(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    store = SimpleNamespace(root=tmp_path)
    starts, looks = [], []
    states = {}

    def start(case):
        starts.append(case["run_id"])
        states[case["run_id"]] = "running"

    def find(_name, run_id):
        looks.append(run_id)
        return {"state": states[run_id]}

    def stop(_name, run_id):
        states[run_id] = "stopped"

    runs = SimpleNamespace(places=4, start=start, find=find, stop=stop)
    monkeypatch.setattr(batch_runner.batch_ledger, "ledger", lambda *_: book)
    monkeypatch.setattr(batch_runner.batch_spec, "prepare", lambda *_: [source()])
    monkeypatch.setattr(batch_runner.batch_spec, "verify", lambda *_: {})
    monkeypatch.setattr(batch_runner.batch_orders, "make", lambda _book, _name, _batch, case, *_: case)
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: runs)
    waiting, release = gate_coordinator_wait(monkeypatch)
    batch = batch_runner.start(store, "project", "key", {})
    try:
        assert waiting.wait(10)
        assert len(starts) == 1
        assert len(looks) <= 8
    finally:
        release.set()
        batch_runner.stop(store, "project", batch)
        wait_for(lambda: book.summary(batch)["state"] == "stopped")


def test_interrupted_worker_requires_explicit_resume(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    store = SimpleNamespace(root=tmp_path)
    starts = []
    states = {}

    def start(case):
        starts.append(case["run_id"])
        states[case["run_id"]] = "interrupted"

    runs = SimpleNamespace(places=4, start=start,
                           find=lambda _name, run_id: {"state": states[run_id]}, stop=lambda *_: None)
    monkeypatch.setattr(batch_runner.batch_ledger, "ledger", lambda *_: book)
    monkeypatch.setattr(batch_runner.batch_spec, "prepare", lambda *_: [source()])
    monkeypatch.setattr(batch_runner.batch_spec, "verify", lambda *_: {})
    monkeypatch.setattr(batch_runner.batch_orders, "make", lambda _book, _name, _batch, case, *_: case)
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: runs)
    batch = batch_runner.start(store, "project", "key", {})
    wait_for(lambda: book.summary(batch)["state"] == "interrupted")
    assert len(starts) == 1
    assert book.case(batch, 0)["status"] == "pending"


def test_admissions_never_exceed_scheduler_places(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    store = SimpleNamespace(root=tmp_path)
    selected = source()
    selected["manifest"]["cases"] = [{"bench": str(i), "corner": "nominal"} for i in range(5)]
    selected["ordinals"] = list(range(5))
    states = {}

    def start(case):
        states[case["run_id"]] = "running"

    def stop(_name, run_id):
        states[run_id] = "stopped"

    runs = SimpleNamespace(places=2, start=start,
                           find=lambda _name, run_id: {"state": states[run_id]}, stop=stop)
    monkeypatch.setattr(batch_runner.batch_ledger, "ledger", lambda *_: book)
    monkeypatch.setattr(batch_runner.batch_spec, "prepare", lambda *_: [selected])
    monkeypatch.setattr(batch_runner.batch_spec, "verify", lambda *_: {})
    monkeypatch.setattr(batch_runner.batch_orders, "make", lambda _book, _name, _batch, case, *_: case)
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: runs)
    waiting, release = gate_coordinator_wait(monkeypatch)
    batch = batch_runner.start(store, "project", "key", {})
    try:
        assert waiting.wait(10)
        assert len(states) == 2
        assert book.summary(batch)["remaining"] == 3
    finally:
        release.set()
        batch_runner.stop(store, "project", batch)
        wait_for(lambda: book.summary(batch)["state"] == "stopped")


def test_dead_stopping_coordinator_cancels_and_drains_before_close(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    batch, _ = book.create("request", {}, [source()], "dead")
    book.claim(batch, "dead", "run")
    book.stop(batch)
    state = {"value": "running"}
    stopped = []
    runs = SimpleNamespace(find=lambda *_: {"state": state["value"]},
                           stop=lambda _name, run: stopped.append(run))
    monkeypatch.setattr(batch_runner.batch_ledger, "ledger", lambda *_: book)
    monkeypatch.setattr(batch_runner.rows, "is_alive", lambda *_: False)
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: runs)
    store = SimpleNamespace(root=tmp_path)
    batch_runner.reconcile(store, "project")
    assert stopped == ["run"]
    assert book.summary(batch)["state"] == "stopping"
    state["value"] = "stopped"
    batch_runner.reconcile(store, "project")
    assert book.summary(batch)["state"] == "stopped"
    assert book.case(batch, 0)["status"] == "pending"


def test_worker_unavailable_preserves_already_published_case(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    store = SimpleNamespace(root=tmp_path)
    selected = source()
    selected["manifest"]["cases"].append({"bench": "c", "corner": "nominal"})
    selected["ordinals"] = [0, 1]
    starts, stops = [], []

    def start(case):
        starts.append(case["run_id"])
        if len(starts) == 2:
            raise batch_runner.answers.WorkerUnavailable()

    runs = SimpleNamespace(places=2, start=start, find=lambda *_: {"state": "running"},
                           stop=lambda _name, run: stops.append(run))
    monkeypatch.setattr(batch_runner.batch_ledger, "ledger", lambda *_: book)
    monkeypatch.setattr(batch_runner.batch_spec, "prepare", lambda *_: [selected])
    monkeypatch.setattr(batch_runner.batch_spec, "verify", lambda *_: {})
    monkeypatch.setattr(batch_runner.batch_orders, "make", lambda _book, _name, _batch, case, *_: case)
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: runs)
    batch = batch_runner.start(store, "project", "key", {})
    wait_for(lambda: book.summary(batch)["state"] == "interrupted")
    assert len(starts) == 2 and stops == []
    assert book.active(batch)[0]["run_id"] == starts[0]
    assert book.summary(batch)["remaining"] == 1


def test_interrupted_run_preserves_other_waiting_run(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    store = SimpleNamespace(root=tmp_path)
    selected = source()
    selected["manifest"]["cases"].append({"bench": "c", "corner": "nominal"})
    selected["ordinals"] = [0, 1]
    states, stopped = {}, []

    def start(case):
        states[case["run_id"]] = "waiting"
        if len(states) == 2:
            states[next(iter(states))] = "interrupted"

    runs = SimpleNamespace(places=2, start=start,
                           find=lambda _name, run: {"state": states[run]},
                           stop=lambda _name, run: stopped.append(run))
    monkeypatch.setattr(batch_runner.batch_ledger, "ledger", lambda *_: book)
    monkeypatch.setattr(batch_runner.batch_spec, "prepare", lambda *_: [selected])
    monkeypatch.setattr(batch_runner.batch_spec, "verify", lambda *_: {})
    monkeypatch.setattr(batch_runner.batch_orders, "make", lambda _book, _name, _batch, case, *_: case)
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: runs)
    batch = batch_runner.start(store, "project", "key", {})
    wait_for(lambda: book.summary(batch)["state"] == "interrupted")
    assert not stopped
    assert len(book.active(batch)) == 1


def test_reconcile_does_not_overwrite_stop_after_snapshot(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    batch, _ = book.create("key", {}, [source()], "dead")
    original = book.owned_active

    def stop_after_snapshot(batch_id, owner):
        book.stop(batch_id)
        return original(batch_id, owner)

    monkeypatch.setattr(batch_runner.batch_ledger, "ledger", lambda *_: book)
    monkeypatch.setattr(batch_runner.rows, "is_alive", lambda *_: False)
    monkeypatch.setattr(book, "owned_active", stop_after_snapshot)
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: SimpleNamespace())
    batch_runner.reconcile(SimpleNamespace(root=tmp_path), "project")
    assert book.summary(batch)["state"] == "stopping"


def test_stop_racing_done_close_is_drained_to_stopped(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    store = SimpleNamespace(root=tmp_path)
    original_close = book.close
    raced = []

    def close(batch, owner, state, *args, **kwargs):
        if state == "done":
            book.stop(batch)
            raced.append(True)
        return original_close(batch, owner, state, *args, **kwargs)

    def start(case):
        book.finish(batch_id[0], case["run_id"], "pass")

    batch_id = []
    runs = SimpleNamespace(places=1, start=start, find=lambda *_: None, stop=lambda *_: None)
    original_create = book.create

    def create(*args):
        result = original_create(*args)
        batch_id.append(result[0])
        return result

    monkeypatch.setattr(book, "create", create)
    monkeypatch.setattr(book, "close", close)
    monkeypatch.setattr(batch_runner.batch_ledger, "ledger", lambda *_: book)
    monkeypatch.setattr(batch_runner.batch_spec, "prepare", lambda *_: [source()])
    monkeypatch.setattr(batch_runner.batch_spec, "verify", lambda *_: {})
    monkeypatch.setattr(batch_runner.batch_orders, "make", lambda _book, _name, _batch, case, *_: case)
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: runs)
    batch = batch_runner.start(store, "project", "key", {})
    wait_for(lambda: book.summary(batch)["state"] == "stopped")
    assert raced


def test_stop_racing_reconcile_close_cancels_surviving_run(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    batch, _ = book.create("key", {}, [source()], "dead")
    book.claim(batch, "dead", "run")
    state = {"run": "running"}
    original_close = book.close

    def close(batch_id, owner, outcome, *args, **kwargs):
        if outcome == "interrupted":
            book.stop(batch_id)
        return original_close(batch_id, owner, outcome, *args, **kwargs)

    def stop_run(_name, run):
        state[run] = "stopped"

    monkeypatch.setattr(book, "close", close)
    monkeypatch.setattr(batch_runner.batch_ledger, "ledger", lambda *_: book)
    monkeypatch.setattr(batch_runner.rows, "is_alive", lambda *_: False)
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: SimpleNamespace(
        find=lambda _name, run: {"state": state[run]}, stop=stop_run))
    store = SimpleNamespace(root=tmp_path)
    batch_runner.reconcile(store, "project")
    assert book.summary(batch)["state"] == "stopping"
    batch_runner.reconcile(store, "project")
    assert book.summary(batch)["state"] == "stopped"
    assert book.case(batch, 0)["status"] == "pending"


def test_stop_racing_crash_cleanup_remains_stopping(tmp_path, monkeypatch):
    book = BatchLedger(tmp_path / "campaigns.sqlite3")
    store = SimpleNamespace(root=tmp_path)
    owner = batch_runner.rows.Owner(store)
    batch, _ = book.create("key", {}, [source()], owner.id)

    def broken_sources(_batch):
        raise RuntimeError("failure")

    monkeypatch.setattr(book, "sources", broken_sources)
    monkeypatch.setattr(batch_runner, "runs_of", lambda _: SimpleNamespace())
    monkeypatch.setattr(batch_runner, "_cancel", lambda _store, _name, book, batch, _owner: book.stop(batch))
    batch_runner._coordinate(store, "project", book, batch, owner, None)
    assert book.summary(batch)["state"] == "stopping"
