"""Bounded requests for kisi: the runner, the emulator service and the worker's client, with real processes and a stand-in
kisi. Firmware runs keep their behaviour beside them."""

import errno
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest
from firmware_fakes import (
    cleanup_folders,  # noqa: F401 - pytest discovers the autouse fixture
    folder,
)
from firmware_stub import STUB, alive
from kisi_stub import ROOT, Stub, start_service

from tracecad.firmware import emulator_service as protocol
from tracecad.firmware import execution, kisi

RUN = "b" * 32
INPUTS = {name: b"{}" for name in kisi.INPUTS} | {kisi.NAMES: b'["A"]'}


@pytest.fixture
def stub(tmp_path, monkeypatch):
    made = Stub(tmp_path)
    monkeypatch.setattr(kisi, "SHA256", made.digest)
    monkeypatch.setenv("TRACE_KISI", str(made.program))
    return made


@pytest.fixture
def qemu(tmp_path):
    path = tmp_path / "qemu"
    path.write_text(STUB.format(python=sys.executable, mode="complete", pidfile=str(tmp_path / "qemu-pid")))
    path.chmod(0o755)
    return path


@pytest.fixture
def volume():
    """A short directory: socket paths must fit the Unix socket length limit. Its store sits beside it."""
    path = Path(tempfile.mkdtemp(prefix="ks-"))
    path.chmod(0o700)
    yield path
    shutil.rmtree(path, ignore_errors=True)
    shutil.rmtree(path.with_name(path.name + "-store"), ignore_errors=True)


@pytest.fixture
def service(volume, stub, qemu, monkeypatch):
    """Starts the service; with `restarts` a thread starts it again after each run, as the container's policy does."""
    monkeypatch.setattr(protocol, "BINARY", str(qemu))
    processes, stopped, threads = [], threading.Event(), []

    def restart(mode, seconds):
        while not stopped.is_set():
            if processes[-1].poll() is not None:
                processes.append(start_service(volume, qemu, stub, mode, seconds))
            time.sleep(0.05)

    def launch(mode="complete", seconds=60, restarts=False):
        processes.append(start_service(volume, qemu, stub, mode, seconds))
        if restarts:
            threads.append(threading.Thread(target=restart, args=(mode, seconds)))
            threads[-1].start()
        return processes[-1]

    yield launch
    stopped.set()
    for thread in threads:
        thread.join(timeout=20)
    for process in processes:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)


def store_of(volume):
    return volume.with_name(volume.name + "-store")


def place_of(volume):
    return execution.places([volume])[0]


def client(volume):
    return execution.KisiClient(place_of(volume), store_of(volume))


def firmware(volume, qemu):
    return execution.ServiceBackend(place_of(volume), qemu, store_of(volume))


def firmware_run(backend, volume):
    with backend.stage(RUN, folder(volume)) as staged:
        for name in execution.INPUTS:
            staged.create(name, b"")
        return backend.execute(RUN, staged, 100, list)


def pids(stub):
    return [json.loads(line)[0] for line in stub.log.read_text().splitlines()]


def wait_until(condition, seconds=10):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "not in time"
        time.sleep(0.02)


# --- the runner ----------------------------------------------------------------------------------

@pytest.fixture
def staged(tmp_path):
    directory = tmp_path / "run"
    directory.mkdir()
    for name, data in INPUTS.items():
        (directory / name).write_bytes(data)
    (directory / kisi.CLASSES[0]).write_text('{"net_settings": {"netclass_assignments": {"x0": ["c0_50Z"]}}}')
    return directory


def run_here(staged, stub, monkeypatch, mode, **limits):
    monkeypatch.setattr(kisi, "NODE", stub.node(mode))
    ended = kisi.run_here(staged, kisi.QUICK, ("A",), kisi.Limits(**limits))
    return ended, kisi.read_results((staged / kisi.RESULTS).read_bytes())


def test_each_command_leaves_one_result(staged, stub, monkeypatch):
    ended, results = run_here(staged, stub, monkeypatch, "complete")
    assert ended == "complete"
    assert [(entry["name"], entry["net"], entry["exit"], entry["ended"]) for entry in results] == [
        ("pieces", None, 0, "complete"), ("net", "A", 0, "complete")]
    assert json.loads(results[1]["output"])["net"] == "A"


def test_kisi_may_read_its_file_and_the_folder_and_write_nothing(staged, stub, monkeypatch):
    run_here(staged, stub, monkeypatch, "complete")
    arguments = json.loads(stub.log.read_text().splitlines()[0])
    assert "--permission" in arguments
    assert [a for a in arguments if str(a).startswith("--allow-")] == [
        f"--allow-fs-read={stub.program.resolve()}", f"--allow-fs-read={staged.resolve()}", "--allow-worker"]


@pytest.mark.parametrize(("mode", "limits", "ended"), [
    ("hang", {"seconds": 0.5}, "timeout"),
    ("flood", {}, "output-limit"),
    ("greedy", {"memory_bytes": 200 * 2**20}, "memory-limit"),
    ("refuse", {}, "exited"),
])
def test_every_limit_has_a_name_and_ends_the_process(staged, stub, monkeypatch, mode, limits, ended):
    started = time.monotonic()
    assert run_here(staged, stub, monkeypatch, mode, **limits)[0] == ended
    assert time.monotonic() - started < 15
    assert len(pids(stub)) == 1
    assert not alive(pids(stub)[0])


def test_the_pieces_survive_a_net_that_runs_out_of_time(staged, stub, monkeypatch):
    ended, results = run_here(staged, stub, monkeypatch, "hang-net", seconds=2)
    assert ended == "timeout"
    assert [(entry["name"], entry["ended"]) for entry in results] == [("pieces", "complete"), ("net", "timeout")]


def test_a_missing_or_other_kisi_is_named(staged, stub, monkeypatch, tmp_path):
    monkeypatch.setattr(kisi, "SHA256", "0" * 64)
    with pytest.raises(kisi.Unavailable, match="not the released version 0.3.5"):
        kisi.run_here(staged, kisi.QUICK, ("A",))
    monkeypatch.setenv("TRACE_KISI", str(tmp_path / "absent"))
    with pytest.raises(kisi.Unavailable, match="not installed"):
        kisi.run_here(staged, kisi.QUICK, ("A",))


@pytest.mark.parametrize("data", [b"{}", b"[1]", b'["--stackup"]', b'[""]', b'["a\\u0000b"]', b"[", b"[" * 5000,
                                  json.dumps(["a"] * 401).encode(), json.dumps(["a" * 257]).encode()])
def test_net_names_that_kisi_could_misread_are_refused(data):
    with pytest.raises(ValueError, match="net names"):
        kisi.read_names(data)


def test_the_image_and_its_source_note_pin_the_same_kisi():
    """The build tries this repository's copy first and kisi's release second, and accepts only the released file."""
    dockerfile, note = ((ROOT / "docker" / name).read_text() for name in ("Dockerfile", "kisi-source.txt"))
    copy = "https://github.com/mattv8/trace/releases/download/kisi-source-1/"
    original = f"https://github.com/riehlies/kisi/releases/download/v{kisi.VERSION}/kisi.mjs"
    assert f"{kisi.SHA256}  {kisi.PROGRAM}" in dockerfile
    assert 0 < dockerfile.index(copy + "kisi.mjs") < dockerfile.index(original)
    assert f"SHA-256: {kisi.SHA256}" in note
    archive = f"kisi-{note.rpartition('Commit: ')[2].split()[0]}.tar.gz"
    assert note.index(copy + "kisi.mjs") < note.index(original) < note.index(copy + archive)


# --- the service ---------------------------------------------------------------------------------

def ask(volume, message):
    connection = execution.ServiceBackend(place_of(volume), volume, store_of(volume))._connect(5)
    with connection:
        connection.sendall(protocol.encode(message))
        return protocol.decode(protocol.read_line(connection, 10))


def request(stub, **changes):
    return {"schema": protocol.SCHEMA, "run": RUN, "kisi": stub.digest, "mode": "quick", **changes}


@pytest.mark.parametrize(("change", "reason"), [
    ({"mode": "full"}, "invalid"), ({"mode": 1}, "invalid"), ({"run": "../x"}, "invalid"), ({"schema": "x"}, "invalid"),
    ({}, "invalid"), ({"kisi": "0" * 64}, "version"),
])
def test_a_bad_request_is_refused_and_the_service_stays(service, volume, stub, change, reason):
    """The empty change has nothing staged."""
    process = service()
    assert ask(volume, request(stub, **change)) == {"refused": reason}
    assert process.poll() is None


def test_the_service_names_a_missing_kisi(service, volume, stub):
    service()
    stub.program.unlink()
    assert ask(volume, request(stub)) == {"refused": "unavailable"}


def test_a_request_is_answered_and_ends_the_service(service, volume, stub):
    process = service()
    ended, data = client(volume).run(kisi.QUICK, INPUTS | {kisi.CLASSES[0]: b'{"net_settings": {"netclass_assignments": {}}}'}, 5)
    assert ended == "complete"
    assert [entry["name"] for entry in kisi.read_results(data)] == ["pieces", "net"]
    assert process.wait(timeout=10) == 0
    assert sorted(os.listdir(volume)) == [protocol.SOCKET]


def test_ping_says_that_kisi_is_busy_and_health_stays_good(service, volume, stub, qemu):
    service("hang", seconds=3)
    thread = threading.Thread(target=lambda: client(volume).run(kisi.QUICK, INPUTS, 5))
    thread.start()
    wait_until(stub.log.exists)
    assert ask(volume, {"schema": protocol.SCHEMA, "ping": True})["busy"] == "kisi"
    assert protocol.check(volume) == 0
    assert ask(volume, request(stub)) == {"refused": "busy"}
    assert firmware(volume, qemu).idle() is False
    thread.join(timeout=10)


def test_a_worker_that_leaves_ends_kisi(service, volume, stub):
    process = service("hang")
    backend = execution.ServiceBackend(place_of(volume), volume, store_of(volume))
    with backend._staged(RUN) as staged:
        for name, data in INPUTS.items():
            staged.create(name, data)
        staged.publish()
        connection = backend._connect(5)
        connection.sendall(protocol.encode(request(stub)))
        assert protocol.decode(protocol.read_line(connection, 5))["accepted"] is True
        wait_until(stub.log.exists)
        connection.close()
        assert process.wait(timeout=10) == 0
    assert not alive(pids(stub)[0])


# --- a service that stops ------------------------------------------------------------------------

def stop_line(code, *arguments):
    """The exit code and the lines on stderr of a service that ends by itself."""
    ended = subprocess.run([sys.executable, "-c", "import sys; from tracecad.firmware import emulator_service as service; " + code,
                            *map(str, arguments)], capture_output=True, text=True, timeout=30, check=False,
                           env={**os.environ, "PYTHONPATH": str(ROOT), "TRACE_EMULATOR_DIR": str(arguments[0])})
    return ended.returncode, ended.stderr.splitlines()


@pytest.mark.parametrize(("code", "words"), [
    ("service.stop_container_processes = lambda child=None: False; service._end_everything()", "still has other processes"),
    ("service.stop_container_processes = lambda child=None: 1 / 0; service._end_everything()", "ZeroDivisionError"),
    ("service._harden = lambda: False; sys.exit(service.main([]))", "could not be protected"),
    ("service.BINARY = '/absent'; sys.exit(service.main([]))", "FileNotFoundError in digest_file"),
    ("service.BINARY = sys.executable; service.Service.serve = lambda self: None; service.stop_container_processes = "
     + "lambda child=None: False; sys.exit(service.main([]))", "still has other processes"),
])
def test_every_end_with_code_one_says_why_in_one_line(volume, code, words):
    returncode, lines = stop_line(code, volume)
    assert returncode == 1
    assert len(lines) == 1
    assert words in lines[0]


def test_processes_that_do_not_end_are_named(tmp_path):
    for pid, status, command in ((1, "S", b"python"), (40, "D", b"cat\0/sys/fs/cgroup/memory.peak\0"), (41, "Z", b"")):
        (tmp_path / str(pid)).mkdir()
        (tmp_path / str(pid) / "cmdline").write_bytes(command)
        (tmp_path / str(pid) / "stat").write_text(f"{pid} (a ) name\n) {status} 0 1")
    (tmp_path / "42").mkdir()
    (tmp_path / "meminfo").write_text("x")
    uid = os.getuid()
    assert protocol._left_processes(tmp_path, own=1) == (
        f"pid 40 uid {uid} state D 'cat /sys/fs/cgroup/memory.peak'; pid 41 uid {uid} state Z 'a ) name\\n'; "
        f"pid 42 uid {uid} state ? ''")
    assert protocol._left_processes(tmp_path / "absent", own=1) == "unknown"


@pytest.fixture
def leaving(volume, stub, qemu, monkeypatch):
    """A service double that accepts kisi's request and leaves in the middle, `stops` times. It counts the requests."""
    monkeypatch.setattr(protocol, "BINARY", str(qemu))
    monkeypatch.setattr(execution, "_EOF_GRACE_SECONDS", 0)
    monkeypatch.setattr(execution, "_BUSY_RETRY_SECONDS", 0.05)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(volume / protocol.SOCKET))
    listener.listen(4)
    requests = []

    def serve(stops, on_stop, one_piece, extra):
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            with connection:
                message = protocol.decode(protocol.read_line(connection, 5))
                if "ping" in message:
                    connection.sendall(protocol.encode({"ready": True, "supports": [
                        {"emulator": protocol.EMULATOR, "chip": protocol.CHIP, "sha256": protocol.digest_file(qemu)}]}))
                    continue
                requests.append(message["run"])
                accepted = protocol.encode({"accepted": True, "sha256": stub.digest})
                if not one_piece:
                    connection.sendall(accepted)
                if len(requests) <= stops:
                    on_stop()
                    continue
                (volume / message["run"] / kisi.RESULTS).write_bytes(b"results")
                ended = protocol.encode({"exit": 0, "ended": "complete"}) + extra
                connection.sendall(accepted + ended if one_piece else ended)

    def launch(stops, on_stop=lambda: None, one_piece=False, extra=b""):
        threading.Thread(target=serve, args=(stops, on_stop, one_piece, extra), daemon=True).start()
        return requests

    yield launch
    listener.close()


def test_kisi_is_asked_once_more_after_a_stop(leaving, volume):
    requests = leaving(stops=1)
    assert client(volume).run(kisi.QUICK, INPUTS, 5) == ("complete", b"results")
    assert len(set(requests)) == 2


def test_both_answer_lines_may_arrive_in_one_piece(leaving, volume):
    """A client that got no processor time while kisi worked finds both lines waiting."""
    requests = leaving(stops=0, one_piece=True)
    assert client(volume).run(kisi.QUICK, INPUTS, 5) == ("complete", b"results")
    assert len(requests) == 1


def test_nothing_may_follow_the_last_answer_line(leaving, volume):
    leaving(stops=0, one_piece=True, extra=b"x")
    with pytest.raises(ValueError, match="stopped during kisi's calculation"):
        client(volume).run(kisi.QUICK, INPUTS, 5)


def test_a_second_stop_is_the_answer(leaving, volume):
    requests = leaving(stops=9)
    with pytest.raises(ValueError, match="stopped during kisi's calculation"):
        client(volume).run(kisi.QUICK, INPUTS, 5)
    assert len(requests) == 2


# --- beside firmware runs ------------------------------------------------------------------------

@pytest.mark.parametrize(("mode", "ended"), [
    ("hang", "timeout"), ("flood", "output-limit"), ("greedy", "memory-limit"), ("refuse", "exited"), ("cut", "complete")])
def test_the_next_firmware_run_works_after_every_end(service, volume, stub, qemu, mode, ended):
    service(mode, seconds=2, restarts=True)
    assert client(volume).run(kisi.QUICK, INPUTS, 5)[0] == ended
    backend = firmware(volume, qemu)
    wait_until(backend.ready)
    assert firmware_run(backend, volume).startswith("emulator:")


def test_a_firmware_run_waits_only_for_the_calculation_in_progress(service, volume, stub, qemu):
    """The worker stays ready and takes the run; it starts as soon as kisi is done. The next request for kisi lets it begin."""
    service("slow", restarts=True)
    asked = client(volume)
    order = []

    def ask_twice():
        for number in (1, 2):
            asked.run(kisi.QUICK, INPUTS | {kisi.NAMES: b"[]"}, 60)
            order.append(f"kisi {number}")

    thread = threading.Thread(target=ask_twice)
    thread.start()
    wait_until(stub.log.exists)
    backend = firmware(volume, qemu)
    assert backend.ready() is True
    started = time.monotonic()
    firmware_run(backend, volume)
    waited = time.monotonic() - started
    order.append("firmware")
    thread.join(timeout=30)
    assert order == ["kisi 1", "firmware", "kisi 2"]
    assert waited < 1.5 + 6


def test_a_firmware_run_waits_for_the_restart_when_kisi_ends_just_before_it_is_staged(service, volume, stub, qemu):
    """The worker counts as ready while kisi works. Kisi's end takes the service away, and it comes back a second later."""
    ended = service("slow")
    asking = threading.Thread(target=lambda: client(volume).run(kisi.QUICK, INPUTS, 5))
    asking.start()
    wait_until(stub.log.exists)
    backend = firmware(volume, qemu)
    assert backend.ready() is True
    asking.join(timeout=20)
    assert ended.wait(timeout=10) == 0
    restart = threading.Timer(1, service)
    restart.start()
    try:
        assert firmware_run(backend, volume).startswith("emulator:")
    finally:
        restart.join()


def test_waiting_for_a_silent_service_leaves_firmware_runs_queued(volume, qemu, stub, monkeypatch):
    """A frozen service takes connections and never answers. The worker must not count as ready because kisi waits too."""
    monkeypatch.setattr(protocol, "BINARY", str(qemu))
    monkeypatch.setattr(execution, "_PING_SECONDS", 0.2)
    monkeypatch.setattr(execution, "_BUSY_RETRY_SECONDS", 0.05)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(volume / protocol.SOCKET))
    listener.listen(4)
    held = []

    def hold():
        while True:
            try:
                held.append(listener.accept()[0])
            except OSError:
                return

    threading.Thread(target=hold, daemon=True).start()
    refusals = []

    def ask_kisi():
        try:
            client(volume).run(kisi.QUICK, INPUTS, 3)
        except execution.Busy as error:
            refusals.append(error)

    asking = threading.Thread(target=ask_kisi)
    asking.start()
    backend = firmware(volume, qemu)
    answers = []
    while asking.is_alive():
        answers.append(backend.ready())
    listener.close()
    for connection in held:
        connection.close()
    assert len(refusals) == 1
    assert len(answers) >= 5
    assert not any(answers)


def test_kisi_does_not_touch_the_volume_during_a_firmware_run(service, volume, stub, qemu):
    service()
    backend = firmware(volume, qemu)
    with backend.stage(RUN, folder(volume)) as staged:
        staged.create("flash.bin", b"data")
        with pytest.raises(execution.Busy):
            client(volume).run(kisi.QUICK, INPUTS, 0.5)
        assert staged.stat("flash.bin") is not None


def test_a_firmware_run_gives_up_when_the_service_never_comes_back(volume, stub, qemu, monkeypatch):
    monkeypatch.setattr(execution, "_LENT_SECONDS", 0.5)
    backend = firmware(volume, qemu)
    turn = backend.try_turn()
    with pytest.raises(ValueError, match="stayed busy"), backend.stage(RUN, folder(volume)):
        pass
    os.close(turn)


# --- beside qualification runs ---------------------------------------------------------------------

def test_kisi_waits_until_a_qualification_ends(service, volume, stub):
    service()
    interlock = execution.Interlock(store_of(volume), exclusive=True)
    works = interlock.enter("qualification")
    with pytest.raises(execution.Busy, match="firmware runs go first"):
        client(volume).run(kisi.QUICK, INPUTS, 0.5)
    assert not stub.log.exists()
    os.close(works)
    assert client(volume).run(kisi.QUICK, INPUTS, 5)[0] in ("complete", "exited")
    assert not interlock.works("impedance")


def test_a_full_disk_for_a_moment_gives_kisis_place_back(service, volume, stub, monkeypatch):
    service()
    asked = client(volume)
    enter, failed = asked._interlock.enter, []

    def fails_once(kind):
        if not failed:
            failed.append(kind)
            raise OSError(errno.ENOSPC, "No space left on device")
        return enter(kind)

    monkeypatch.setattr(asked._interlock, "enter", fails_once)
    with pytest.raises(ValueError, match="could not take"):
        asked.run(kisi.QUICK, INPUTS, 5)
    turn = asked._service.try_turn()
    assert turn is not None
    os.close(turn)
    assert asked.run(kisi.QUICK, INPUTS, 5)[0] in ("complete", "exited")


def test_a_qualification_finds_kisi_at_work(service, volume, stub):
    service("slow")
    interlock = execution.Interlock(store_of(volume), exclusive=True)
    thread = threading.Thread(target=lambda: client(volume).run(kisi.QUICK, INPUTS, 5))
    thread.start()
    wait_until(stub.log.exists)
    assert interlock.works("impedance")
    assert interlock.enter("qualification") is None
    thread.join(timeout=20)
    works = interlock.enter("qualification")
    assert works is not None
    os.close(works)


def test_kisi_works_in_its_own_place_beside_a_run(service, volume, stub, qemu, monkeypatch):
    """Seven folders: a run stays staged in the first while kisi is asked in the last."""
    service()
    folders = [Path(tempfile.mkdtemp(prefix="ks-")) for _ in range(6)]
    monkeypatch.setenv("TRACE_EMULATOR_DIR", ":".join(map(str, [*folders, volume])))
    try:
        backend = execution.ServiceBackend(execution.service_places()[0], qemu, store_of(volume))
        with backend.stage(RUN, folder(volume)) as staged:
            staged.create("flash.bin", b"data")
            ended, _ = execution.KisiClient.from_environment(store_of(volume)).run(kisi.QUICK, INPUTS, 5)
            assert ended in ("complete", "exited")
            assert staged.stat("flash.bin") is not None
    finally:
        for path in folders:
            shutil.rmtree(path, ignore_errors=True)
