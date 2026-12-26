"""The worker with several emulators, played with emulators that work in real time but a hundred times faster."""

import hashlib
import sqlite3
import threading
import time
from contextlib import closing, contextmanager

import pytest
from firmware_fakes import FakeEmulator, FakeRecorder
from test_firmware_runner import RunnerStore

from tracecad import lab_runs
from tracecad.firmware import allowance, checking, owners, presence, runner, worker
from tracecad.firmware.execution import places
from tracecad.firmware.ledger import Ledger, Reader
from tracecad.firmware.live import LiveStore
from tracecad.firmware.models import LONGEST_NS, Scenario
from tracecad.firmware.qualification import digest

SECOND = 1_000_000_000
FLASH = b"x" * (4 * 1024 * 1024)
IMAGE = hashlib.sha256(FLASH).hexdigest()
PATIENCE = 20  # Seconds until a test gives up, on the slowest machine.


class Projects(RunnerStore):
    def evidence_dir(self, name):
        return self.root / "projects" / name / "firmware-evidence"

    def add(self, name) -> Ledger:
        project = self.root / "projects" / name
        (project / "firmware-lab" / "images").mkdir(parents=True)
        (project / "head.json").write_text("{}")
        (project / "firmware-lab" / "images" / IMAGE).write_bytes(FLASH)
        ledger = Ledger(project / "firmware-lab")
        ledger.assign(self.revision, "U1", "esp32-mini-1-n4", IMAGE)
        return ledger


def request(store, ledger, kind, *, member="A", seconds=1.0, limit=600.0, origin="hosted", **work) -> str:
    asked = {"member": member, "source": "page", "max_seconds": limit, **work}
    end_ns = LONGEST_NS if kind == "live" else int(seconds * SECOND)
    scenario = Scenario(id=f"{kind}-{end_ns}", end_ns=end_ns).model_dump(mode="json", exclude_none=True)
    if kind in ("start", "live"):
        run = ledger.enqueue_session(store.revision, digest(store.design), "U1", scenario, kind, origin, work=asked)
        if kind == "live":
            LiveStore(ledger.root).create(run["id"])
        return run["id"]
    ledger.save_scenario(store.revision, "U1", scenario)
    if kind == "qualification":
        asked["max_seconds"] = None
    return ledger.enqueue(store.revision, digest(store.design), "U1", scenario["id"], kind, origin, work=asked)["id"]


class Machine:
    def __init__(self, store, count, cores, *, origin="hosted", at_work=None, **emulator):
        self.store = store
        self.at_work = set() if at_work is None else at_work
        self.most = {}
        self.emulators = {place: FakeEmulator(self.at_work, **emulator) for place in places([store.root / str(n) for n in range(count)])}
        self.lease = presence.Lease(store.root, origin, count)
        self.serving = worker.Serving(store, origin, self.emulators, self.lease, cores)
        self._thread = threading.Thread(target=self._work, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_error):
        self.close()

    def close(self):
        self.serving.closing.set()
        self._thread.join(PATIENCE)
        self.serving.close()

    def _work(self):
        while not self.serving.closing.is_set():
            self.serving.step()
            self._watch()
            time.sleep(worker.STEP_SECONDS)

    def _watch(self):
        kinds = [kind for _, kind in set(self.at_work)]
        if "qualification" in kinds:
            self.most["beside"] = max(self.most.get("beside", 0), len(kinds) - 1)
        self.most["at_work"] = max(self.most.get("at_work", 0), len(kinds))

    @contextmanager
    def nobody_ends(self):
        """However slow the machine is, all runs that began still work."""
        for emulator in self.emulators.values():
            emulator.may_end.clear()
        yield
        for emulator in self.emulators.values():
            emulator.may_end.set()

    def works(self, run_id) -> bool:
        return any(run_id == known for known, _ in set(self.at_work))


def wait_for(condition, what="it"):
    until = time.monotonic() + PATIENCE
    while time.monotonic() < until:
        if result := condition():
            return result
        time.sleep(0.01)
    raise AssertionError(f"waited too long for {what}")


def ended(ledger, run_id):
    wait_for(lambda: ledger.get(run_id)["status"] not in ("queued", "running"), "the end of a run")
    return followed(ledger, run_id)


def lose_first_claims(monkeypatch, *run_ids) -> list[str]:
    """The ledger is locked when these runs are claimed for the first time. Returns those that this has happened to."""
    claim, refused = Ledger.claim, []

    def claim_late(self, origin, run_id=None, **options):
        if run_id in run_ids and run_id not in refused:
            refused.append(run_id)
            raise sqlite3.OperationalError("database is locked")
        return claim(self, origin, run_id, **options)

    monkeypatch.setattr(Ledger, "claim", claim_late)
    return refused


def followed(ledger, run_id):
    return Reader(ledger.root).followed(run_id)


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(runner, "Recorder", FakeRecorder)
    monkeypatch.setattr(checking, "check", lambda *_args: {"status": "unknown", "checks": []})
    monkeypatch.setattr(runner, "Stream", EvidenceStream)
    monkeypatch.setattr(runner, "PUMP_SECONDS", 0.02)
    monkeypatch.setattr(allowance, "EXCHANGE_SECONDS", 0.05)
    monkeypatch.setattr(allowance, "STORAGE_SECONDS", 0.05)
    for name, value in (("STEP_SECONDS", 0.02), ("LOOK_SECONDS", 0.05), ("SEARCH_SECONDS", 0.02), ("CONFIRM_SECONDS", 0.05)):
        monkeypatch.setattr(worker, name, value)


class EvidenceStream(FakeRecorder):
    serial = b""

    def __init__(self, *args):
        super().__init__(*args)
        self._all = []

    def poll(self):
        events, _ = super().poll()
        self._all += events
        return events

    def finish(self):
        self.poll()
        return list(self._all)


@pytest.fixture
def store(tmp_path):
    projects = Projects(tmp_path)
    owners.write_no_accounts(tmp_path)
    return projects


def test_six_kinds_of_runs_work_side_by_side(store):
    ledger, other = store.add("one"), store.add("two")
    runs = [request(store, ledger, "start", seconds=40), request(store, ledger, "experiment", seconds=30, source="agent"),
            request(store, ledger, "start", seconds=9), request(store, ledger, "live"), request(store, other, "live", member="B")]
    with Machine(store, 7, 16) as machine:
        with machine.nobody_ends():
            wait_for(lambda: all(machine.works(run) for run in runs), "all runs")
            qualification = request(store, other, "qualification", member="B", seconds=5)
            wait_for(lambda: all(machine.works(run) for run in [*runs[2:], qualification]), "all but the long runs")
            assert not any(machine.works(run) for run in runs[:2])
        assert machine.lease.held and presence.places(store.root, "hosted") == 7
        assert ended(other, qualification)["work"]["ending"] == "DONE"
        for live, home in ((runs[3], ledger), (runs[4], other)):
            home.ask_to_stop(live, "A")
            assert ended(home, live)["work"]["ending"] == "STOPPED"
        assert [ended(ledger, run)["work"]["ending"] for run in runs[:3]] == ["DONE"] * 3
    assert {str(options) for emulator in machine.emulators.values() for options in emulator.options if not options["allowance"]} == {
        "{'allowance': False, 'realtime': False}"}


@pytest.mark.parametrize("loses_claims", (False, True))
@pytest.mark.parametrize("cores", (5, 6, 7))
def test_never_more_works_beside_a_qualification_than_the_machine_has_room_for(store, monkeypatch, cores, loses_claims):
    ledger, other = store.add("one"), store.add("two")
    runs = [request(store, ledger, "start", seconds=30), request(store, ledger, "start", seconds=30, member="B"),
            request(store, ledger, "start", seconds=10, member="C")]
    if loses_claims:
        lose_first_claims(monkeypatch, *runs)
    with Machine(store, 7, cores) as machine:
        with machine.nobody_ends():
            wait_for(lambda: all(ledger.get(run)["status"] == "running" for run in runs), "all runs")
            qualification = request(store, other, "qualification", seconds=20)
            if loses_claims:
                lose_first_claims(monkeypatch, qualification)
            wait_for(lambda: machine.works(qualification), "the qualification")
            assert not any(machine.works(run) for run in runs[:2])
            wait_for(lambda: machine.most.get("beside") == min(1, cores - 5), "those that have room beside it")
            if cores == 5:
                waiting = wait_for(lambda: (work := followed(ledger, runs[2])["work"])["state"] == "waiting" and work)
                assert waiting["waits_for"] == "qualification"
        assert ended(other, qualification)["work"]["ending"] == "DONE"
        assert [ended(ledger, run)["work"]["ending"] for run in runs] == ["DONE"] * 3
    assert machine.most["beside"] == min(1, cores - 5)


def test_a_qualification_waits_until_the_emulator_says_that_it_paused(store):
    ledger, other = store.add("one"), store.add("two")
    run = request(store, ledger, "start", seconds=40)
    with Machine(store, 7, 5) as machine:
        for emulator in machine.emulators.values():
            emulator.confirms_pauses.clear()
        wait_for(lambda: machine.works(run))
        qualification = request(store, other, "qualification", seconds=5)
        wait_for(lambda: followed(ledger, run)["work"]["state"] == "waiting")
        time.sleep(0.5)
        assert other.get(qualification)["status"] == "queued"
        for emulator in machine.emulators.values():
            emulator.confirms_pauses.set()
        assert ended(other, qualification)["work"]["ending"] == "DONE"


def test_a_locked_project_holds_up_neither_the_others_nor_the_sign_of_life(store):
    locked, free = store.add("locked"), store.add("open")
    blocked = request(store, locked, "start", seconds=5)
    with closing(sqlite3.connect(locked.path, isolation_level=None)) as db:
        db.execute("BEGIN EXCLUSIVE")
        with Machine(store, 3, 8) as machine:
            for _ in range(3):  # Somebody who waits for the lock waits longer than PATIENCE.
                assert ended(free, request(store, free, "start", seconds=5))["work"]["ending"] == "DONE"
            assert machine.lease.held
            db.execute("ROLLBACK")
            assert ended(locked, blocked)["work"]["ending"] == "DONE"


def test_a_run_whose_project_gets_locked_leaves_the_only_emulator_to_others(store):
    locked, free = store.add("locked"), store.add("open")
    with Machine(store, 1, 8) as machine:
        with machine.nobody_ends():
            works = request(store, free, "start", seconds=9)
            wait_for(lambda: machine.works(works))
            blocked = request(store, locked, "start", seconds=5)
            wait_for(lambda: (entry := machine.serving._entries.get(("locked", blocked))) and entry.written)
            db = sqlite3.connect(locked.path, isolation_level=None)
            db.execute("BEGIN IMMEDIATE")  # Others may still read.
        with closing(db):
            later = request(store, free, "start", seconds=5)
            assert ended(free, later)["work"]["ending"] == "DONE"
            db.execute("ROLLBACK")
        assert ended(locked, blocked)["work"]["ending"] == "DONE"


@contextmanager
def locked_ledger(ledger, _entry):
    with closing(sqlite3.connect(ledger.path, isolation_level=None)) as db:
        db.execute("BEGIN IMMEDIATE")
        yield


def locked_staging(ledger, _entry):
    return runner.staging_guard(ledger.root)


def unfinished_look(_ledger, entry):
    return entry.writing


@pytest.mark.parametrize("held", (locked_ledger, locked_staging, unfinished_look))
def test_a_project_that_gets_locked_when_its_run_may_begin_gives_the_processors_back(store, held):
    """The qualification has its place, its turn and its processors already, and everybody else waits for it."""
    locked, free = store.add("locked"), store.add("open")
    machine = Machine(store, 3, 5)
    begin, begun, may_go_on = machine.serving._begin, threading.Event(), threading.Event()

    def hold(entry):
        with held(locked, entry):
            begun.set()
            may_go_on.wait(3 * PATIENCE)

    def begin_locked(entry):
        if entry.name == "locked" and not begun.is_set():
            threading.Thread(target=hold, args=(entry,), daemon=True).start()
            assert begun.wait(PATIENCE)
        begin(entry)

    machine.serving._begin = begin_locked
    blocked = request(store, locked, "qualification", seconds=5)
    with machine:
        assert begun.wait(PATIENCE)
        assert ended(free, request(store, free, "start", seconds=5))["work"]["ending"] == "DONE"
        assert locked.get(blocked)["status"] == "queued"
        may_go_on.set()
        assert ended(locked, blocked)["work"]["ending"] == "DONE"


@pytest.mark.parametrize(("count", "kind"), [(7, "qualification"), (1, "start")])
@pytest.mark.parametrize("held", (locked_ledger, locked_staging))
def test_a_locked_project_leaves_the_place_that_both_need_to_the_other(store, monkeypatch, held, count, kind):
    monkeypatch.setattr(worker, "CONFIRM_SECONDS", 1000)  # Who gives an emulator back must not leave that to its next check.
    locked, free = store.add("locked"), store.add("open")
    first = request(store, locked, kind, seconds=5)
    second = request(store, free, kind, seconds=5, member="B")
    machine = Machine(store, count, 16)
    machine.serving._look(time.monotonic())
    wait_for(lambda: len(machine.serving._entries) == 2)
    with held(locked, None), machine:
        assert ended(free, second)["work"]["ending"] == "DONE"
        assert locked.get(first)["status"] == "queued"
    with Machine(store, count, 16):
        assert ended(locked, first)["work"]["ending"] == "DONE"


@pytest.mark.parametrize("held", (locked_ledger, locked_staging))
def test_a_run_does_not_take_a_place_again_and_again_only_to_find_its_project_locked(store, monkeypatch, held):
    monkeypatch.setattr(worker, "LOOK_SECONDS", 0.2)  # The next look comes while the run is being claimed.
    ledger = store.add("one")
    request(store, ledger, "start")
    machine = Machine(store, 1, 8)
    machine.serving._look(time.monotonic())
    wait_for(lambda: machine.serving._entries)
    begin, begun = machine.serving._begin, []
    machine.serving._begin = lambda entry: (begun.append(entry.id), begin(entry))
    with held(ledger, None), machine:
        wait_for(lambda: begun)
        time.sleep(4 * runner.CLAIM_SECONDS)
        assert len(begun) == 1


def test_a_run_that_could_not_be_claimed_at_once_is_not_overtaken_by_its_own_project(store, monkeypatch):
    monkeypatch.setattr(worker, "LOOK_SECONDS", 0.5)
    ledger = store.add("one")
    runs = [request(store, ledger, "start", seconds=60) for _ in range(3)]
    refused = lose_first_claims(monkeypatch, runs[0])
    with Machine(store, 7, 16) as machine, machine.nobody_ends():
        wait_for(lambda: machine.works(runs[0]) and machine.works(runs[1]))
        assert refused == [runs[0]] and ledger.get(runs[2])["status"] == "queued"


def test_a_worker_with_one_emulator_shows_itself_while_a_run_uses_it(store):
    ledger = store.add("one")
    run = request(store, ledger, "start", seconds=8)
    with Machine(store, 1, 8) as machine:
        machine.serving._readiness.grace_seconds = 0.2
        wait_for(lambda: machine.works(run))
        while ledger.get(run)["status"] == "running":
            assert machine.lease.held
            time.sleep(0.02)


def test_a_dead_emulator_gets_no_run_and_the_others_go_on(store, monkeypatch):
    monkeypatch.setattr(worker, "CONFIRM_SECONDS", 1000)  # It dies after its last answer.
    ledger = store.add("one")
    with Machine(store, 7, 16) as machine:
        wait_for(lambda: all(emulator.is_ready for emulator in machine.serving.emulators.values()))
        dead = next(emulator for place, emulator in machine.emulators.items() if place.serves == {"short"})
        dead.is_dead.set()
        assert ended(ledger, request(store, ledger, "start", seconds=5))["work"]["ending"] == "DONE"
        assert not dead.runs


def test_a_second_worker_stands_by_whatever_its_emulators_answer(store):
    ledger = store.add("one")
    run, running = request(store, ledger, "start"), request(store, ledger, "experiment")
    ledger.claim("hosted", running)
    machine = Machine(store, 7, 16)
    first, *others = machine.emulators.values()
    first.is_first = False
    asked = []
    for emulator in (first, *others):
        emulator.ready = lambda: asked.append(1) or True
    with machine:
        time.sleep(0.5)
        assert not asked and not machine.lease.held
        assert [ledger.get(known)["status"] for known in (run, running)] == ["queued", "running"]
        first.is_first = True  # The other worker has ended.
        assert ended(ledger, run)["work"]["ending"] == "DONE"
        assert ended(ledger, running)["work"]["ending"] == "INTERRUPTED"


@pytest.mark.parametrize("origin", ("local", "hosted"))
def test_two_workers_never_serve_one_store_together(store, origin):
    """Each emulator of both would take the lock of its own place: only the store tells that there are two."""
    ledger, other = store.add("one"), store.add("two")
    long = request(store, ledger, "start", seconds=40, origin=origin)
    first = Machine(store, 7, 5, origin=origin)
    second = Machine(store, 7, 5, origin=origin, at_work=first.at_work)
    with second, first, first.nobody_ends(), second.nobody_ends():
        wait_for(lambda: first.works(long))
        time.sleep(0.2)
        assert first.lease.held != second.lease.held
        serving, waiting = (first, second) if first.lease.held else (second, first)
        qualification = request(store, other, "qualification", seconds=20, origin=origin)
        wait_for(lambda: first.works(qualification))
        assert not first.works(long)
        serving.close()
        serving.lease.release()
        assert ledger.get(long)["status"] == "error"
        later = request(store, ledger, "start", origin=origin)
        wait_for(lambda: first.works(later))
        assert waiting.lease.held


def test_a_local_and_a_hosted_worker_serve_one_store_beside_each_other(store):
    ledger = store.add("one")
    runs = {origin: request(store, ledger, "start", origin=origin) for origin in ("local", "hosted")}
    with Machine(store, 3, 8, origin="local"), Machine(store, 3, 8):
        assert [ended(ledger, run)["work"]["ending"] for run in runs.values()] == ["DONE"] * 2


def test_an_emulator_that_dies_ends_its_run_and_no_other(store):
    ledger = store.add("one")
    long, live = request(store, ledger, "start", seconds=50), request(store, ledger, "live", member="B")
    with Machine(store, 7, 16) as machine, machine.nobody_ends():
        wait_for(lambda: machine.works(long) and machine.works(live))
        next(emulator for emulator in machine.emulators.values() if long in emulator.runs).is_dead.set()
        row = ended(ledger, long)
        assert (row["status"], row["work"]["ending"]) == ("error", "CRASHED")
        assert row["checks"] == [{"status": "error", "detail": "worker execution failed"}]
        assert row["events"] > 0
        assert machine.works(live)


@pytest.mark.parametrize("kind", ("start", "live", "qualification"))
def test_stop_ends_a_run_that_works(store, kind):
    ledger = store.add("one")
    run = request(store, ledger, kind, seconds=50)
    with Machine(store, 7, 16) as machine, machine.nobody_ends():
        wait_for(lambda: machine.works(run))
        assert ledger.ask_to_stop(run, "B")
        row = ended(ledger, run)
    assert row["work"]["ending"] == "STOPPED" and row["work"]["stop_by"] == "B"
    if kind == "qualification":
        assert (row["status"], row["checks"]) == ("error", [{"status": "error", "detail": "stopped before the run ended"}])
    else:
        check, = row["checks"]
        assert (row["status"], check["kind"], check["detail"]) == ("unknown", "session", "stopped")
        assert row["events"] > 0 and 0 < row["work"]["reached_ns"] < 50 * SECOND


def test_stop_and_a_higher_limit_reach_a_paused_run_whose_time_stands_still(store):
    ledger, other = store.add("one"), store.add("two")
    run = request(store, ledger, "start", seconds=60)
    with Machine(store, 7, 5) as machine, machine.nobody_ends():
        wait_for(lambda: machine.works(run))
        qualification = request(store, other, "qualification", seconds=20)
        wait_for(lambda: machine.works(qualification))
        paused = wait_for(lambda: (row := followed(ledger, run))["work"]["state"] == "waiting" and row)["work"]
        assert paused["waits_for"] == "turn"
        ledger.raise_open(900.0)
        time.sleep(0.3)
        later = followed(ledger, run)["work"]
        assert later["seconds"] == pytest.approx(paused["seconds"], abs=0.05)
        assert later["max_seconds"] == 900.0
        ledger.ask_to_stop(run, "A")
        assert ended(ledger, run)["work"]["ending"] == "STOPPED"
        assert machine.works(qualification)


def test_a_run_ends_at_its_limit_and_goes_on_when_it_gets_more_time(store, monkeypatch):
    monkeypatch.setattr(lab_runs, "limit", lambda *_: 0.1)
    ledger = store.add("one")
    short, raised = request(store, ledger, "start", seconds=30, limit=0.6), request(store, ledger, "start", seconds=30, limit=3.0, member="B")
    with Machine(store, 7, 16) as machine:
        with machine.nobody_ends():
            wait_for(lambda: machine.works(raised))
            ledger.raise_open(600.0, raised)
            row = ended(ledger, short)
            assert row["work"]["ending"] == "LIMIT" and row["checks"][0]["detail"] == "limit"
            assert row["work"]["seconds"] >= 0.6
            wait_for(lambda: followed(ledger, raised)["work"]["seconds"] > 3.2)
        assert ended(ledger, raised)["work"]["ending"] == "DONE"
        assert followed(ledger, raised)["work"]["reached_ns"] == 30 * SECOND


def test_a_live_view_that_nobody_watches_is_switched_off(store, monkeypatch):
    ledger = store.add("one")
    run = request(store, ledger, "live")
    with Machine(store, 7, 16) as machine:
        wait_for(lambda: machine.works(run))
        monkeypatch.setattr(allowance, "UNATTENDED_SECONDS", -1)
        assert ended(ledger, run)["work"]["ending"] == "UNATTENDED"
    session = LiveStore(ledger.root).session(run)
    assert session["reason"] == "unattended" and session["began"] is not None


def test_a_queued_run_of_an_older_version_waits_for_the_lists_and_then_has_a_budget(tmp_path, monkeypatch):
    store = Projects(tmp_path)
    ledger = store.add("one")
    scenario = Scenario(id="power-on", end_ns=60 * SECOND).model_dump(mode="json", exclude_none=True)
    old = ledger.enqueue_session(store.revision, digest(store.design), "U1", scenario, "start", "hosted")["id"]
    evidence = request(store, ledger, "qualification", seconds=1)
    with Machine(store, 7, 16) as machine:
        assert ended(ledger, evidence)["work"]["ending"] == "DONE"
        time.sleep(0.3)
        assert ledger.get(old)["status"] == "queued"
        for emulator in machine.emulators.values():
            emulator.may_end.clear()
        owners.write(tmp_path, "owner", ["one"])
        owners.write_ready(tmp_path)
        wait_for(lambda: machine.works(old))
        assert followed(ledger, old)["work"]["max_seconds"] == lab_runs.DEFAULT_SECONDS
        monkeypatch.setattr(allowance, "FIRMWARE_BUDGET_BYTES", ledger.retained_bytes())
        assert ended(ledger, old)["work"]["ending"] == "STORAGE"


def test_the_storage_of_an_owner_counts_all_his_projects_as_they_are_now(tmp_path, monkeypatch):
    store = Projects(tmp_path)
    ledger, other, foreign = store.add("one"), store.add("two"), store.add("foreign")
    owners.write(tmp_path, "owner", ["one", "two"])
    owners.write(tmp_path, "stranger", ["foreign"])
    owners.write_ready(tmp_path)
    upload = other.root / "images" / ("b" * 64)
    upload.write_bytes(b"y" * 1024 * 1024)
    budget = ledger.retained_bytes() + other.retained_bytes() + 512 * 1024
    monkeypatch.setattr(allowance, "FIRMWARE_BUDGET_BYTES", budget)
    (foreign.root / "images" / ("c" * 64)).write_bytes(b"y" * 1024 * 1024)
    first, second = request(store, ledger, "start", seconds=5), request(store, other, "live", member="B")
    with Machine(store, 7, 16) as machine:
        assert ended(ledger, first)["work"]["ending"] == "DONE"
        upload.unlink()  # Room that the owner makes counts at once.
        another = ledger.root / "images" / ("d" * 64)
        another.write_bytes(b"y" * 1024 * 1024)
        time.sleep(0.3)
        assert machine.works(second)
        owners.write(tmp_path, "owner", ["one", "two", "foreign"])  # The other project changes its owner.
        owners.write(tmp_path, "stranger", [])
        row = ended(other, second)
    assert row["work"]["ending"] == "STORAGE" and row["checks"][0]["detail"] == "storage"


def test_the_last_list_counts_while_no_list_names_the_project(tmp_path, monkeypatch):
    """The old owner has lost the project, and the new one does not have it yet."""
    store = Projects(tmp_path)
    ledger = store.add("one")
    owners.write(tmp_path, "owner", ["one"])
    owners.write_ready(tmp_path)
    run = request(store, ledger, "live")
    with Machine(store, 7, 16) as machine, machine.nobody_ends():
        wait_for(lambda: machine.works(run))
        time.sleep(0.3)
        owners.write(tmp_path, "owner", [])
        time.sleep(0.3)
        assert machine.works(run)
        monkeypatch.setattr(allowance, "FIRMWARE_BUDGET_BYTES", 1)
        assert ended(ledger, run)["work"]["ending"] == "STORAGE"


def test_a_full_disk_ends_a_large_record_before_it_is_written(store, monkeypatch):
    ledger = store.add("one")
    small, large = request(store, ledger, "start", seconds=20), request(store, ledger, "live", member="B")
    monkeypatch.setattr(allowance, "DISK_RESERVE_BYTES", 1 << 62)
    with Machine(store, 7, 16) as machine:
        assert ended(ledger, small)["work"]["ending"] == "DONE"
        assert machine.works(large)
        monkeypatch.setattr(allowance, "SMALL_RECORD_BYTES", 1)
        assert ended(ledger, large)["work"]["ending"] == "DISK"


def test_runs_of_a_worker_that_ends_are_interrupted_and_keep_their_record(store):
    ledger = store.add("one")
    runs = []
    with Machine(store, 7, 16) as machine, machine.nobody_ends():
        for who, kind in zip("ABC", ("start", "live", "qualification"), strict=True):
            run = request(store, ledger, kind, seconds=50, member=who)
            wait_for(lambda run=run: followed(ledger, run)["events"])
            runs.append(run)
        machine.close()
        rows = [followed(ledger, run) for run in runs]
    for row in rows:
        assert (row["status"], row["work"]["ending"], row["work"]["state"]) == ("error", "INTERRUPTED", "interrupted")
        assert row["checks"] == [{"status": "error", "detail": "worker stopped before the run ended"}]
        assert row["events"] > 0
    assert not list(ledger.root.glob("trace-firmware-*"))


@pytest.mark.parametrize("lost", [(), (0,), (1,), (0, 1)])
def test_waiting_runs_say_why_and_that_a_worker_has_seen_them(store, monkeypatch, lost):
    ledger = store.add("one")
    runs = [request(store, ledger, "start", seconds=60) for _ in range(3)]
    lose_first_claims(monkeypatch, *(runs[index] for index in lost))
    before = time.time()
    with Machine(store, 7, 16) as machine, machine.nobody_ends():
        wait_for(lambda: machine.works(runs[1]))
        row = wait_for(lambda: (row := followed(ledger, runs[2]))["work"]["waits_for"] == "member" and row)
        assert row["status"] == "queued" and row["work"]["state"] == "waiting" and row["work"]["seen"] >= before
        assert not ledger.ask_to_stop(runs[2], "A")
        wait_for(lambda: len(machine.serving._entries) == 2)


def test_nobody_writes_that_a_run_waits_once_it_works(store, monkeypatch):
    exchange, late = Ledger.exchange, []

    def slow(self, run_id, **progress):
        if progress.get("state") == "waiting" and "seconds" not in progress:
            time.sleep(0.2)
            late.append(self.get(run_id)["status"])
        return exchange(self, run_id, **progress)

    monkeypatch.setattr(Ledger, "exchange", slow)
    ledger = store.add("one")
    runs = [request(store, ledger, "start", seconds=2) for _ in range(6)]
    with Machine(store, 1, 8):
        assert [ended(ledger, run)["work"]["ending"] for run in runs] == ["DONE"] * 6
    assert set(late) == {"queued"}


def test_every_waiting_run_is_seen_again_and_again(store, monkeypatch):
    monkeypatch.setattr(worker, "SEEN_SECONDS", 0.1)
    ledger = store.add("one")
    runs = [request(store, ledger, "start", seconds=600) for _ in range(4)]
    with Machine(store, 7, 16):
        for run in runs[2:]:
            seen = wait_for(lambda run=run: (work := followed(ledger, run)["work"])["waits_for"] and work["seen"])
            wait_for(lambda run=run, seen=seen: followed(ledger, run)["work"]["seen"] > seen + 0.3)


def test_a_worker_without_any_emulator_shows_no_sign_of_life_and_touches_no_run(store):
    ledger = store.add("one")
    run = request(store, ledger, "start")
    with Machine(store, 3, 8) as machine:
        for emulator in machine.emulators.values():
            emulator.is_dead.set()
        machine.serving._readiness.grace_seconds = 0
        wait_for(lambda: not machine.lease.held)
        seen = followed(ledger, run)["work"]
        time.sleep(0.3)
        waiting = followed(ledger, run)
        assert waiting["work"] == seen and waiting["status"] == "queued"
    with Machine(store, 3, 8):
        assert ended(ledger, run)["work"]["ending"] == "DONE"
