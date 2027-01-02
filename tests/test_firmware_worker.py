import base64
import logging
import multiprocessing
import os
import signal
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from esp32_fixtures import initial_pads
from firmware_fakes import FakeBackend, run_one
from test_firmware_uploads import C6_MPN, assembled, esp_build, esp_design

from tracecad.firmware import emulator_service, presence, runner, worker
from tracecad.firmware.ledger import Ledger
from tracecad.firmware.service import FirmwareUnavailable, Lab
from tracecad.store import Store as RealStore


@pytest.fixture(autouse=True)
def project_names_for_test_stores(monkeypatch):
    original = worker._project_names

    def project_names(store):
        if isinstance(store, RealStore):
            return original(store)
        return (project["name"] for project in store.list())

    monkeypatch.setattr(worker, "_project_names", project_names)


class Store:
    revision = "a" * 32

    def __init__(self, root):
        self.root = root
        self.design = {"name": "test", "components": [
            {"ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"11": "signal"},
             "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "11"}, "source": "https://example.com/mcu"}}
        ]}

    def inspect(self, name, revision=None):
        return {"revision": revision or self.revision, "design": self.design}

    def evidence_dir(self, name):
        return self.root / "firmware-evidence"

    @contextmanager
    def firmware_write(self, name, expected, capability):
        yield self.design


def write_outputs(root, tap="", lab="", serial=b""):
    (root.path / "tap.txt").write_text("trace-tap 1\n" + initial_pads(g32="L N") + "R 0 f 1 1\n" + tap)
    (root.path / "lab.events").write_text("trace-lab 1\n" + lab)
    (root.path / "uart.log").write_bytes(serial)


def test_run_publishes_validated_stream_and_evaluates(tmp_path):
    store = Store(tmp_path)
    lab = Lab(store, "local")
    lab.register("test", store.revision, "U1", base64.b64encode(b"x" * (4 * 1024 * 1024)).decode())
    lab.scenario("test", store.revision, "U1", {
        "id": "functional", "end_ns": 100, "checks": [{"kind": "level", "gpio": 32}],
    })
    run = lab.run("test", store.revision, "U1", "functional")
    first = {"at_ns": 0, "kind": "gpio", "gpio": 32, "level": 0}
    last = {"at_ns": 99, "kind": "gpio", "gpio": 32, "level": 1}

    def execute(root, image, end_ns, pump, *_identity):
        assert (root.path / "flash.bin").stat().st_size == 4 * 1024 * 1024
        assert (root.path / "efuse.bin").is_file()
        assert (root.path / "lab.script").is_file()
        write_outputs(root, "P 99 32 H N gpio p\n")
        assert pump() == []
        return "sha256:" + "b" * 64
    backend = FakeBackend(execute)
    assert run_one(store, "test", "local", backend) is True
    assert lab.status("test", run["id"])["status"] == "pass"
    assert lab.trace("test", run["id"])["events"] == [first, last]


def c6_project(tmp_path, origin):
    store = Store(tmp_path)
    store.design = esp_design("test", C6_MPN)
    lab = Lab(store, origin)
    raw = assembled(esp_build(13), bootloader_offset=0)
    lab.register("test", store.revision, "U1", base64.b64encode(raw).decode())
    lab.scenario("test", store.revision, "U1", {
        "id": "functional", "end_ns": 100, "checks": [{"kind": "serial", "contains": "A"}],
    })
    return store, lab


def test_c6_registration_without_a_compatible_worker(tmp_path):
    lease = presence.Lease(tmp_path, "hosted")
    lease.hold()
    try:
        store, lab = c6_project(tmp_path, "hosted")
        caps = lab.capabilities("test")
        assert caps["assignments"]["U1"]["target"] == "esp32-c6-mini-1-n4"
        assert caps["profiles"]["esp32-mini-1-n4"]["available"]
        assert not caps["profiles"]["esp32-c6-mini-1-n4"]["available"]
        with pytest.raises(FirmwareUnavailable):
            lab.run("test", store.revision, "U1", "functional")
        with pytest.raises(FirmwareUnavailable):
            lab.start("test", store.revision, "U1")
        assert lab.capabilities("test")["runs"] == []
    finally:
        lease.release()


@pytest.mark.parametrize("classic", [True, False])
def test_c6_worker_advertises_its_own_profile(tmp_path, classic):
    store, lab = c6_project(tmp_path, "hosted")
    store.list = list
    lease = presence.Lease(tmp_path, "hosted")
    place, = worker.execution.places([tmp_path])

    class Backend(FakeBackend):
        def ready(self, *, profile="qemu-esp32"):
            return profile == "qemu-esp32c6" or classic

    serving = worker.Serving(store, "hosted", {place: Backend()}, lease, 4)
    try:
        serving.emulators[place].answers()
        serving.step()
        profiles = lab.capabilities("test")["profiles"]
        assert profiles["esp32-c6-mini-1-n4"]["available"]
        assert profiles["esp32-mini-1-n4"]["available"] is classic
        assert lab.run("test", store.revision, "U1", "functional")["status"] == "queued"
    finally:
        serving.close()
        lease.release()
    assert not lab.capabilities("test")["profiles"]["esp32-c6-mini-1-n4"]["available"]


def test_c6_places_sharing_one_image_do_not_launch_duplicate_probes(tmp_path):
    store = Store(tmp_path)
    probes = []

    class Backend(FakeBackend):
        def ready(self, *, profile="qemu-esp32"):
            probes.append(profile)
            return True

    places = worker.execution.places([tmp_path] * 6)
    serving = worker.Serving(store, "local", dict.fromkeys(places, Backend()), presence.Lease(tmp_path, "local"), 4)
    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            assert all(pool.map(lambda emulator: emulator.answers(), serving.emulators.values()))
        assert probes.count("qemu-esp32c6") == 1
        assert all(emulator.c6_ready for emulator in serving.emulators.values())
    finally:
        serving.close()


CLASSIC_TARGET = "esp32-mini-1-n4"
C6_TARGET = "esp32-c6-mini-1-n4"


def test_stm32_only_worker_advertises_and_releases_lease(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.list = list
    place, = worker.execution.places([tmp_path])

    class Backend(FakeBackend):
        def ready(self, *, profile="qemu-esp32"):
            return profile == "renode-stm32f4"

    lease = presence.Lease(tmp_path, "hosted")
    serving = worker.Serving(store, "hosted", {place: Backend()}, lease, 4)
    monkeypatch.setattr(serving, "_reconcile", lambda now: None)
    try:
        serving.emulators[place].answers()
        serving.step()
        readiness = serving._profile_readiness["renode-stm32f4"]
        assert readiness.lease.held
        assert presence.available(tmp_path / "firmware-workers" / "renode-stm32f4", "hosted")
        assert not lease.held and not serving._c6.lease.held
        row = {"id": "stm", "target": "stm32f411ceu6", "kind": "qualification",
               "scenario": {"end_ns": 100}, "submitted": 0, "work": {}}
        serving._enter("test", [row])
        entry = serving._entries["test", "stm"]
        serving._ready_places()
        assert entry.job.eligible == (place,)
        serving._leave(entry)
    finally:
        serving.close()
        lease.release()
    assert not readiness.lease.held


@pytest.fixture
def placement(tmp_path, monkeypatch):
    """Use the worker queue and real scheduler, stopping before launching a guest thread."""
    store = Store(tmp_path)
    store.list = list
    lease = presence.Lease(tmp_path, "local")
    seats = worker.execution.places([tmp_path] * 6)
    serving = worker.Serving(store, "local", dict.fromkeys(seats, FakeBackend()), lease, 8)
    monkeypatch.setattr(serving, "_has_store", lambda: True)
    monkeypatch.setattr(serving, "_reconcile", lambda now: None)
    started = {}
    monkeypatch.setattr(serving, "_begin", lambda entry: started.update({entry.id: entry.job.place}))

    def queue(name, target, kind="start", end_ns=100):
        row = {"id": name, "target": target, "kind": kind, "scenario": {"end_ns": end_ns},
               "submitted": len(serving._entries), "work": {"member": name}}
        serving._enter("test", [row])
        return serving._entries["test", name].job

    try:
        yield serving, seats, queue, started
    finally:
        for entry in list(serving._entries.values()):
            serving._leave(entry)
        serving.close()
        lease.release()


@pytest.mark.parametrize("classic_index", [0, 1])
@pytest.mark.parametrize("first", [CLASSIC_TARGET, C6_TARGET])
def test_mixed_profile_seats_start_both_jobs_without_retry(placement, classic_index, first):
    serving, seats, queue, started = placement
    classic, c6 = seats[classic_index], seats[1 - classic_index]
    serving.emulators[classic].is_ready = True
    serving.emulators[c6].c6_ready = True
    queue(first, first)
    second = C6_TARGET if first == CLASSIC_TARGET else CLASSIC_TARGET
    queue(second, second)
    serving.step()
    assert started == {CLASSIC_TARGET: classic, C6_TARGET: c6}


@pytest.mark.parametrize("offline", [C6_TARGET, "unknown"])
def test_offline_local_profile_does_not_consume_a_classic_seat(placement, offline):
    serving, seats, queue, started = placement
    serving.emulators[seats[0]].is_ready = True
    pending = queue("offline", offline)
    queue("classic", CLASSIC_TARGET)
    serving.step()
    assert started == {"classic": seats[0]}
    assert pending.place is None and pending.waits_for == worker.WaitsFor.EMULATOR
    serving.emulators[seats[1]].c6_ready = True
    serving.step()
    assert ("offline" in started) == (offline == C6_TARGET)


def test_unavailable_qualification_cannot_pause_a_compatible_long_run(placement):
    serving, seats, queue, started = placement
    serving.emulators[seats[0]].is_ready = True
    serving.emulators[seats[4]].is_ready = True
    long = queue("long", CLASSIC_TARGET, end_ns=worker.SHORT_NS + 1)
    serving.step()
    assert started == {"long": seats[0]}
    check = queue("check", C6_TARGET, kind="qualification")
    serving.step()
    assert check.place is None and check.interlock is None
    assert serving.scheduler.may_work(long, 1)
    serving.emulators[seats[4]].c6_ready = True
    serving.step()
    assert check.place == seats[4] and not check.has_begun
    assert not serving.scheduler.may_work(long, 2)
    serving.emulators[seats[4]].c6_ready = False
    serving.step()
    assert serving.scheduler.may_work(long, 3)
    assert "check" not in started


def test_offline_long_run_does_not_block_short_borrowing(placement):
    serving, seats, queue, started = placement
    serving.emulators[seats[0]].is_ready = True
    queue("long", C6_TARGET, end_ns=worker.SHORT_NS + 1)
    queue("short", CLASSIC_TARGET)
    serving.step()
    assert started == {"short": seats[0]}


def test_preserve_a_dual_profile_seat_for_the_only_job_that_needs_it(placement):
    serving, seats, queue, started = placement
    serving.emulators[seats[0]].is_ready = serving.emulators[seats[0]].c6_ready = True
    serving.emulators[seats[1]].is_ready = True
    queue("classic", CLASSIC_TARGET)
    queue("c6", C6_TARGET)
    serving.step()
    assert started == {"classic": seats[1], "c6": seats[0]}


def test_offline_job_is_not_counted_ahead_of_compatible_waiters(placement):
    serving, seats, queue, started = placement
    serving.emulators[seats[0]].is_ready = True
    queue("offline", C6_TARGET)
    queue("first", CLASSIC_TARGET)
    second = queue("second", CLASSIC_TARGET)
    third = queue("third", CLASSIC_TARGET)
    serving.step()
    assert started == {"first": seats[0]}
    assert (second.ahead, third.ahead) == (0, 1)


def test_c6_does_not_accept_live_mode(tmp_path):
    store, lab = c6_project(tmp_path, "local")
    with pytest.raises(ValueError, match="live"):
        lab.live("test", store.revision, "U1")


@pytest.mark.parametrize("kind", ["qualification", "experiment"])
@pytest.mark.parametrize("ready", [True, False])
def test_c6_emulator_and_terminal_evidence(tmp_path, kind, ready):
    store, lab = c6_project(tmp_path, "local")
    run = lab.run("test", store.revision, "U1", "functional", kind)
    calls = []

    class Backend(FakeBackend):
        def ready(self, *, profile):
            calls.append(profile)
            return ready

        def stage(self, run_id, marker):
            calls.append("stage")
            return super().stage(run_id, marker)

    def execute(root, *_args):
        assert (root.path / "efuse.bin").read_bytes() == b""
        tap = "trace-tap 1\n" + "".join(f"P 0 {gpio} Z N gpio c\n" for gpio in range(31)) + "R 0 f 1 1\n"
        (root.path / "tap.txt").write_text(tap)
        (root.path / "lab.events").write_text(f"trace-lab 1\nB 10\nT 20 65\nE 100 {len(tap)} 1\n")
        (root.path / "lab.clock").write_bytes((100).to_bytes(8, "little"))
        (root.path / "uart.log").write_bytes(b"A")
        return "sha256:" + "b" * 64

    backend = Backend(execute)
    assert run_one(store, "test", "local", backend)
    result = lab.status("test", run["id"])
    if not ready:
        assert calls == ["qemu-esp32c6"]
        assert result["status"] == "error"
        return
    assert calls == ["qemu-esp32c6", "stage"]
    assert backend.options[0]["profile"] == "qemu-esp32c6"
    assert result["status"] == "pass"
    assert result["checks"][0]["c6_evidence"] == {"app_ns": 10, "terminal_ns": 100}
    assert "USB" in result["checks"][0]["limitations"]


def test_execution_error_does_not_leak_diagnostics(tmp_path):
    store = Store(tmp_path)
    lab = Lab(store, "local")
    lab.register("test", store.revision, "U1", base64.b64encode(b"x" * (4 * 1024 * 1024)).decode())
    lab.scenario("test", store.revision, "U1", {"id": "functional", "end_ns": 100})
    run = lab.run("test", store.revision, "U1", "functional")
    def execute(*args):
        raise ValueError("secret diagnostics")
    backend = FakeBackend(execute)
    run_one(store, "test", "local", backend)
    result = lab.status("test", run["id"])
    assert result["status"] == "error"
    assert "secret" not in str(result)
    assert result["checks"] == [{"status": "error", "detail": "worker execution failed"}]


def test_interleaved_streams_are_published_in_the_order_of_time(tmp_path):
    store = Store(tmp_path)
    store.design["components"][0]["pins"]["15"] = "stimulus"
    store.design["components"][0]["mcu"]["pads"]["27"] = "15"
    lab = Lab(store, "local")
    lab.register("test", store.revision, "U1", base64.b64encode(b"x" * (4 * 1024 * 1024)).decode())
    lab.scenario("test", store.revision, "U1", {
        "id": "functional", "end_ns": 100,
        "inputs": [{"at_ns": 10, "gpio": 27, "level": 1}],
        "checks": [{"kind": "level", "gpio": 32, "level": 1}],
    })

    def execute(root, image, end_ns, pump, *_identity):
        write_outputs(root, "P 20 32 L N gpio p\n", "I 10 27 1\n", b"ok")
        pump()
        return "engine"

    run = lab.run("test", store.revision, "U1", "functional")
    run_one(store, "test", "local", FakeBackend(execute))
    assert lab.status("test", run["id"])["status"] == "fail"
    events = [event for event in lab.trace("test", run["id"])["events"] if event["kind"] != "uart"]
    assert [(event["at_ns"], event["kind"]) for event in events] == [(0, "gpio"), (0, "gpio"), (10, "input"), (20, "gpio")]


@pytest.mark.parametrize("changed", [False, True])
def test_run_publishes_analog_events_and_checks_them(tmp_path, changed):
    store = Store(tmp_path)
    lab = Lab(store, "local")
    lab.register("test", store.revision, "U1", base64.b64encode(b"x" * (4 * 1024 * 1024)).decode())
    lab.scenario("test", store.revision, "U1", {
        "id": "functional", "end_ns": 100, "analog": [{"at_ns": 10, "gpio": 32, "mv": 1200}],
        "checks": [{"kind": "serial", "contains": "ready"}],
    })
    run = lab.run("test", store.revision, "U1", "functional")

    def execute(root, *_args):
        write_outputs(root, lab=f"A 10 32 {1201 if changed else 1200}\n", serial=b"ready")
        return "engine"

    assert run_one(store, "test", "local", FakeBackend(execute))
    assert lab.status("test", run["id"])["status"] == ("error" if changed else "pass")
    analog = [event for event in lab.trace("test", run["id"])["events"] if event["kind"] == "analog"]
    assert analog == ([] if changed else [{"at_ns": 10, "kind": "analog", "pin": 32, "mv": 1200}])


def test_analog_net_rejects_experiment_injection_in_service_and_runner(tmp_path):
    from tracecad.firmware.service import ledger_for

    store = Store(tmp_path)
    store.design["components"][0]["pins"]["12"] = "signal"
    store.design["components"][0]["mcu"]["pads"]["33"] = "12"
    lab = Lab(store, "local")
    lab.register("test", store.revision, "U1", base64.b64encode(b"x" * (4 * 1024 * 1024)).decode())
    lab.scenario("test", store.revision, "U1", {
        "id": "functional", "end_ns": 100, "analog": [{"at_ns": 10, "gpio": 32, "mv": 1200}],
    })
    source = lab.run("test", store.revision, "U1", "functional")
    ledger = ledger_for(store, "test")
    ledger.claim("local")
    ledger.finish(source["id"], "pass", [], "engine")
    run = lab.run("test", store.revision, "U1", "functional", "experiment", source["id"])
    assert 33 not in run["injectable"]
    with pytest.raises(ValueError, match="GPIO"):
        lab.inject("test", store.revision, run["id"], 33, 1)
    def execute(_root, _image, _end_ns, pump, *_identity):
        ledger.inject(run["id"], 33, 1)
        pump()
        return "engine"
    assert run_one(store, "test", "local", FakeBackend(execute))
    assert lab.status("test", run["id"])["status"] == "error"


def test_real_stream_analog_event_is_retained(tmp_path):
    store = Store(tmp_path)
    lab = Lab(store, "local")
    lab.register("test", store.revision, "U1", base64.b64encode(b"x" * (4 * 1024 * 1024)).decode())
    lab.scenario("test", store.revision, "U1", {
        "id": "functional", "end_ns": 100, "analog": [{"at_ns": 10, "gpio": 32, "mv": 1200}],
        "checks": [{"kind": "serial", "contains": "ready"}],
    })
    run = lab.run("test", store.revision, "U1", "functional")
    def execute(root, _image, _end_ns, pump, *_identity):
        (root.path / "tap.txt").write_text("trace-tap 1\n" + initial_pads() + "R 0 f 1 1\n")
        (root.path / "lab.events").write_text("trace-lab 1\nA 10 32 1200\n")
        (root.path / "uart.log").write_bytes(b"ready")
        pump()
        return "engine"
    assert run_one(store, "test", "local", FakeBackend(execute))
    assert lab.status("test", run["id"])["status"] == "pass"
    assert {"at_ns": 10, "kind": "analog", "pin": 32, "mv": 1200} in lab.trace("test", run["id"])["events"]


def test_drain_large_completed_stream(tmp_path, monkeypatch):
    store = Store(tmp_path)
    lab = Lab(store, "local")
    lab.register("test", store.revision, "U1", base64.b64encode(b"x" * (4 * 1024 * 1024)).decode())
    lab.scenario("test", store.revision, "U1", {
        "id": "functional", "end_ns": 100000,
        "checks": [{"kind": "level", "gpio": 32, "level": 1}],
    })
    run = lab.run("test", store.revision, "U1", "functional")

    def execute(root, image, end_ns, pump, *_identity):
        records = "".join(f"P {i} 32 H N gpio p\n" for i in range(1, 5001))
        assert len(records) > 65536
        (root.path / "tap.txt").write_text("trace-tap 1\n" + initial_pads(g32="L N") + "R 0 f 1 1\n" + records)
        (root.path / "lab.events").write_text("trace-lab 1\n")
        (root.path / "uart.log").write_bytes(b"")
        return "engine"

    backend = FakeBackend(execute)
    run_one(store, "test", "local", backend)
    assert lab.status("test", run["id"])["status"] == "pass"
    cursor, count = 0, 0
    while True:
        page = lab.trace("test", run["id"], after=cursor)
        count += len(page["events"])
        if not page["more"]:
            break
        cursor = page["next"]
    assert count == 5001



def _stage_until_killed(root, run_id, ready):
    with runner.staging(root, run_id) as path:
        (path.path / "uart.log").write_text("private UART")
        ready.set()
        while True:
            time.sleep(1)


def test_reconcile_killed_owner_preserves_live_staging(tmp_path, monkeypatch):
    class Projects:
        root = tmp_path

        def list(self):
            return [{"name": "a"}, {"name": "b"}]

        def evidence_dir(self, name):
            return tmp_path / name / "firmware-evidence"

    ledgers = [Ledger(tmp_path / name / "firmware-lab") for name in ("a", "b")]
    for ledger in ledgers:
        ledger.assign("a" * 32, "U1", "target", "c" * 64)
        ledger.save_scenario("a" * 32, "U1", {"id": "s"})
    runs = [ledgers[0].enqueue("a" * 32, "b" * 64, "U1", "s", "experiment", "local")
            for _ in range(2)]
    runs.append(ledgers[1].enqueue("a" * 32, "b" * 64, "U1", "s", "experiment", "local"))
    for ledger in (ledgers[0], ledgers[0], ledgers[1]):
        ledger.claim("local")
    children = []
    for ledger, run in zip((ledgers[0], ledgers[0], ledgers[1]), runs, strict=True):
        ready = multiprocessing.Event()
        child = multiprocessing.Process(target=_stage_until_killed, args=(ledger.root, run["id"], ready))
        child.start()
        assert ready.wait(5)
        children.append(child)
    names = ["trace-firmware-" + run["id"] for run in runs]
    backend = FakeBackend()
    try:
        os.kill(children[0].pid, signal.SIGKILL)
        children[0].join(5)
        worker.reconcile(Projects(), [backend])
        assert backend.reaped == [runs[0]["id"]]
        assert not (ledgers[0].root / names[0]).exists()
        assert ledgers[0].get(runs[0]["id"])["status"] == "error"
        assert all((ledger.root / name / "uart.log").exists()
                   for ledger, name in zip(ledgers, names[1:], strict=True))
    finally:
        for child in children[1:]:
            child.terminate()
            child.join(5)



def test_unreadable_project_head_does_not_stop_reconciling_other_projects(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="tracecad.firmware.worker")
    store = RealStore(tmp_path)
    projects = tmp_path / "projects"
    for name in ("a", "b"):
        directory = projects / name
        directory.mkdir(parents=True)
        (directory / "head.json").write_text("{invalid" if name == "a" else '{"revision":"x"}')
        Ledger(directory / "firmware-lab")
    directory = projects / "b" / "firmware-lab" / ("trace-firmware-" + "a" * 32)
    directory.mkdir()
    worker.reconcile(store, [FakeBackend()])
    assert not directory.exists()
    assert "a: JSONDecodeError" in caplog.messages


def test_reconcile_expires_only_unlocked_stale_runs_without_docker(tmp_path, monkeypatch):
    store = RealStore(tmp_path)
    project = tmp_path / "projects" / "test"
    project.mkdir(parents=True)
    (project / "head.json").write_text('{"revision":"x"}')
    ledger = Ledger(project / "firmware-lab")
    ledger.assign("a" * 32, "U1", "target", "c" * 64)
    ledger.save_scenario("a" * 32, "U1", {"id": "s"})
    monkeypatch.setattr("tracecad.firmware.ledger.time.time", lambda: 1000)
    live = ledger.enqueue("a" * 32, "b" * 64, "U1", "s", "experiment", "local")
    dead = ledger.enqueue("a" * 32, "b" * 64, "U1", "s", "experiment", "local")
    ledger.claim("local")
    ledger.claim("local")
    monkeypatch.setattr("tracecad.firmware.ledger.time.time", lambda: 2000)
    assert ledger.claim("hosted") is None
    assert ledger.get(live["id"])["status"] == "running"
    with runner.staging(ledger.root, live["id"]):
        worker.reconcile(store, [FakeBackend(reap=False)])
        assert ledger.get(live["id"])["status"] == "running"
        assert ledger.get(dead["id"])["status"] == "error"
        assert ledger.get(dead["id"])["checks"] == [{"status": "error", "detail": "worker stopped before the run ended"}]


def test_reconcile_skips_a_project_that_cannot_be_inspected(tmp_path, monkeypatch, caplog):
    class Projects:
        root = tmp_path

        def list(self):
            return [{"name": "broken"}]

        def evidence_dir(self, name):
            raise OSError("private")

    backend = FakeBackend()
    worker.reconcile(Projects(), [backend])
    assert backend.reaped == []
    assert caplog.messages == ["broken: OSError"]


def test_reconcile_keeps_marker_until_the_back_end_confirms_removal(tmp_path, monkeypatch):
    class Projects:
        root = tmp_path

        def list(self):
            return [{"name": "a"}]

        def evidence_dir(self, name):
            return tmp_path / name / "firmware-evidence"

    ledger = Ledger(tmp_path / "a" / "firmware-lab")
    run_id = "a" * 32
    path = ledger.root / ("trace-firmware-" + run_id)
    path.mkdir()
    (path / "uart.log").write_text("private")
    state = {"reaped": False}
    backend = FakeBackend(reap=lambda: state["reaped"])
    worker.reconcile(Projects(), [backend])
    assert (path / "uart.log").exists()
    state["reaped"] = True
    worker.reconcile(Projects(), [backend])
    assert not path.exists()


def test_reconcile_keeps_staging_when_abandon_fails(tmp_path, monkeypatch):
    class Projects:
        root = tmp_path

        def list(self):
            return [{"name": "a"}]

        def evidence_dir(self, name):
            return tmp_path / name / "firmware-evidence"

    ledger = Ledger(tmp_path / "a" / "firmware-lab")
    ledger.assign("a" * 32, "U1", "target", "c" * 64)
    ledger.save_scenario("a" * 32, "U1", {"id": "s"})
    run = ledger.enqueue("a" * 32, "b" * 64, "U1", "s", "experiment", "local")
    ledger.claim("local")
    path = ledger.root / ("trace-firmware-" + run["id"])
    path.mkdir()
    (path / "uart.log").write_text("private")
    original_abandon = Ledger.abandon

    def fail_abandon(self, run_id):
        raise OSError("private")

    monkeypatch.setattr(Ledger, "abandon", fail_abandon)
    worker.reconcile(Projects(), [FakeBackend()])
    assert (path / "uart.log").exists()
    assert ledger.get(run["id"])["status"] == "running"
    monkeypatch.setattr(Ledger, "abandon", original_abandon)
    worker.reconcile(Projects(), [FakeBackend()])
    assert not path.exists()
    assert ledger.get(run["id"])["status"] == "error"


@pytest.mark.parametrize("failure", ["guard", "directory"])
def test_reconcile_isolates_unopenable_project_staging(tmp_path, monkeypatch, caplog, failure):
    caplog.set_level(logging.WARNING, logger="tracecad.firmware.worker")

    class Projects:
        root = tmp_path

        def list(self):
            return [{"name": "a"}, {"name": "b"}]

        def evidence_dir(self, name):
            return tmp_path / name / "firmware-evidence"

    ledgers = [Ledger(tmp_path / name / "firmware-lab") for name in ("a", "b")]
    paths = []
    runs = []
    for ledger in ledgers:
        ledger.assign("a" * 32, "U1", "target", "c" * 64)
        ledger.save_scenario("a" * 32, "U1", {"id": "s"})
        run = ledger.enqueue("a" * 32, "b" * 64, "U1", "s", "experiment", "local")
        ledger.claim("local")
        path = ledger.root / ("trace-firmware-" + run["id"])
        path.mkdir()
        paths.append(path)
        runs.append(run)
    if failure == "guard":
        (ledgers[0].root / ".staging.lock").mkdir()
    else:
        original_open = os.open

        def deny_directory(path, *args, **kwargs):
            if path == paths[0].name:
                raise PermissionError("private")
            return original_open(path, *args, **kwargs)

        monkeypatch.setattr(worker.execution.os, "open", deny_directory)
    worker.reconcile(Projects(), [FakeBackend()])
    assert paths[0].exists()
    assert not paths[1].exists()
    assert ledgers[1].get(runs[1]["id"])["status"] == "error"
    assert caplog.messages == [(
        "a: IsADirectoryError" if failure == "guard" else "a: PermissionError"
    )]


def test_reconcile_waits_for_the_staging_guard(tmp_path, monkeypatch):
    class Projects:
        root = tmp_path

        def list(self):
            return [{"name": "a"}]

        def evidence_dir(self, name):
            return tmp_path / name / "firmware-evidence"

    ledger = Ledger(tmp_path / "a" / "firmware-lab")
    run_id = "a" * 32
    path = ledger.root / ("trace-firmware-" + run_id)
    backend = FakeBackend()
    with ThreadPoolExecutor(max_workers=1) as pool, runner.staging_guard(ledger.root):
        path.mkdir()
        reconciliation = pool.submit(worker.reconcile, Projects(), [backend])
        time.sleep(0.2)
        assert not reconciliation.done()
        assert backend.reaped == []
    reconciliation.result(timeout=5)
    assert backend.reaped == [run_id]
    assert not path.exists()


def test_sigterm_worker_main_cleans_and_records_run(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "configure_logging", lambda: None)

    class Projects(Store):
        def list(self):
            return [{"name": "test"}]

    store = Projects(tmp_path)
    lab = Lab(store, "local")
    lab.register("test", store.revision, "U1", base64.b64encode(b"x" * (4 * 1024 * 1024)).decode())
    lab.scenario("test", store.revision, "U1", {"id": "s", "end_ns": 100})
    run = lab.run("test", store.revision, "U1", "s")
    started, removed = tmp_path / "started", tmp_path / "removed"
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        f'  image) echo "sha256:{"a" * 64}" ;;\n'
        "  ps) ;;\n"
        '  run) while [ "$#" -gt 0 ]; do if [ "$1" = --cidfile ]; then cidfile=$2; fi; shift; done\n'
        f'    [ -n "$cidfile" ] || exit 1; echo {"c" * 64} > "$cidfile"\n'
        f'    touch "{started}"; exec sleep 60 ;;\n'
        f'  rm) touch "{removed}" ;;\n'
        "esac\n"
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr(worker, "Store", lambda root: store)
    monkeypatch.setattr(sys, "argv", ["worker", "--origin", "local", "--image", "trusted:qemu"])
    pid = os.fork()
    if pid == 0:
        try:
            worker.main()
        finally:
            os._exit(0)
    try:
        deadline = time.monotonic() + 10
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert started.exists()
        os.kill(pid, signal.SIGTERM)
        _, status = os.waitpid(pid, 0)
        pid = None
        assert os.WIFEXITED(status)
        assert removed.exists()
        assert lab.status("test", run["id"])["status"] == "error"
        assert not (tmp_path / "firmware-lab" / ("trace-firmware-" + run["id"])).exists()
    finally:
        if pid is not None:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)


def test_worker_stays_available_while_the_emulator_restarts_after_a_run(tmp_path, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(worker.time, "monotonic", lambda: clock[0])
    lease = presence.Lease(tmp_path, "hosted")
    readiness = worker._Readiness(lease)
    readiness.check(True)
    assert lease.held
    readiness.check(False)
    assert lease.held
    clock[0] += readiness.grace_seconds - 1
    readiness.check(False)
    assert lease.held
    clock[0] += 1
    readiness.check(False)
    assert not lease.held


def test_worker_is_never_available_before_the_emulator_answered(tmp_path):
    lease = presence.Lease(tmp_path, "hosted")
    worker._Readiness(lease).check(False)
    assert not lease.held


def make_projects(tmp_path, names):
    class Projects:
        root = tmp_path

        def list(self):
            return [{"name": name} for name in names]

        def evidence_dir(self, name):
            return tmp_path / name / "firmware-evidence"

    for name in names:
        Ledger(tmp_path / name / "firmware-lab")
    return Projects()



def test_grace_counts_from_the_first_failed_check_after_a_long_run(tmp_path, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(worker.time, "monotonic", lambda: clock[0])
    lease = presence.Lease(tmp_path, "hosted")
    readiness = worker._Readiness(lease)
    readiness.check(True)
    assert lease.held
    clock[0] += 60
    readiness.check(False)
    assert lease.held
    clock[0] += readiness.grace_seconds - 1
    readiness.check(False)
    assert lease.held
    clock[0] += 1
    readiness.check(False)
    assert not lease.held
    readiness.check(True)
    assert lease.held
    clock[0] += readiness.grace_seconds - 1
    readiness.check(False)
    assert lease.held


def test_reconcile_reaps_orphans_with_the_runs_of_the_markers_it_kept(tmp_path):
    store = make_projects(tmp_path, ["a"])
    live = "a" * 32
    (tmp_path / "a" / "firmware-lab" / ("trace-firmware-" + live)).mkdir()
    backend = FakeBackend(reap=False)
    worker.reconcile(store, [backend])
    assert backend.orphan_calls == [frozenset({live})]


def test_reconcile_reaps_no_orphans_when_a_project_cannot_be_inspected(tmp_path):
    store = make_projects(tmp_path, ["a", "b"])

    def evidence_dir(name):
        if name == "b":
            raise OSError("private")
        return tmp_path / name / "firmware-evidence"

    store.evidence_dir = evidence_dir
    backend = FakeBackend()
    worker.reconcile(store, [backend])
    assert backend.orphan_calls == []


def test_a_marker_removed_by_someone_else_while_being_reaped_counts_as_done(tmp_path, monkeypatch, caplog):
    store = make_projects(tmp_path, ["a"])
    ledger = Ledger(tmp_path / "a" / "firmware-lab")
    ledger.assign("a" * 32, "U1", "target", "c" * 64)
    ledger.save_scenario("a" * 32, "U1", {"id": "s"})
    run = ledger.enqueue("a" * 32, "b" * 64, "U1", "s", "experiment", "local")
    ledger.claim("local")
    (ledger.root / ("trace-firmware-" + run["id"])).mkdir()
    real_rmdir = os.rmdir

    def vanish_after_removal(name, *args, **kwargs):
        real_rmdir(name, *args, **kwargs)
        raise FileNotFoundError(name)

    monkeypatch.setattr(emulator_service.os, "rmdir", vanish_after_removal)
    worker.reconcile(store, [FakeBackend()])
    assert ledger.get(run["id"])["status"] == "error"
    assert [record for record in caplog.records if record.levelno >= 30] == []


def test_reconcile_lists_containers_before_it_reads_any_marker(tmp_path, monkeypatch):
    order = []

    class Projects:
        root = tmp_path

        def list(self):
            order.append("markers")
            return []

    backend = FakeBackend()
    monkeypatch.setattr(backend, "containers", lambda: order.append("containers") or {"1" * 12: "a" * 32})
    monkeypatch.setattr(backend, "reap_orphans", lambda containers, marked: order.append(containers))
    worker.reconcile(Projects(), [backend])
    assert order == ["containers", "markers", {"1" * 12: "a" * 32}]
