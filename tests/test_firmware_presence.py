import fcntl
import os
import select
import subprocess
import sys
import time

import pytest

from tracecad.firmware import presence


def test_no_directory_means_unavailable(tmp_path):
    assert presence.available(tmp_path, "hosted") is False


def test_held_lock_is_available_and_release_is_immediate(tmp_path):
    lease = presence.Lease(tmp_path, "hosted")
    lease.hold()
    assert lease.held
    assert presence.available(tmp_path, "hosted") is True
    assert presence.available(tmp_path, "local") is False
    lease.release()
    assert presence.available(tmp_path, "hosted") is False
    assert not list((tmp_path / "firmware-workers").iterdir())


def test_a_worker_says_how_many_emulators_it_serves_as_long_as_it_lives(tmp_path):
    lease = presence.Lease(tmp_path, "hosted", places=12)
    assert presence.places(tmp_path, "hosted") == 0
    lease.hold()
    assert presence.places(tmp_path, "hosted") == 12
    lease.release()
    assert presence.places(tmp_path, "hosted") == 0


@pytest.mark.parametrize("step", ["write", "rename"])
def test_a_full_disk_leaves_neither_a_file_nor_an_open_lock(tmp_path, monkeypatch, step):
    lease = presence.Lease(tmp_path, "hosted")
    before = len(os.listdir("/dev/fd"))
    with monkeypatch.context() as patch:
        patch.setattr(presence.os, step, lambda *_: (_ for _ in ()).throw(OSError(28, "full")))
        for _ in range(3):
            with pytest.raises(OSError, match="full"):
                lease.hold()
    assert not lease.held
    assert not list((tmp_path / "firmware-workers").iterdir())
    assert len(os.listdir("/dev/fd")) == before
    lease.hold()
    assert presence.available(tmp_path, "hosted")


def test_a_lock_is_free_even_if_its_file_cannot_be_removed(tmp_path, monkeypatch):
    lease = presence.Lease(tmp_path, "hosted")
    lease.hold()
    monkeypatch.setattr(presence.os, "unlink", lambda *_: (_ for _ in ()).throw(PermissionError("private")))
    with pytest.raises(PermissionError):
        lease.release()
    assert not lease.held and not presence.available(tmp_path, "hosted")


def test_lock_is_released_when_the_holder_process_dies(tmp_path):
    code = (
        "import sys, time\n"
        "from tracecad.firmware.presence import Lease\n"
        "lease = Lease(sys.argv[1], 'hosted'); lease.hold(); print('held', flush=True); time.sleep(60)\n"
    )
    process = subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], stdout=subprocess.PIPE, text=True,
                               env={**os.environ, "PYTHONPATH": os.getcwd()})
    try:
        deadline = time.monotonic() + 10
        output = bytearray()
        while b"\n" not in output:
            remaining = deadline - time.monotonic()
            assert remaining > 0 and select.select([process.stdout], [], [], remaining)[0], (
                f"worker did not announce readiness: output={bytes(output)!r}, exit={process.poll()}"
            )
            chunk = os.read(process.stdout.fileno(), 4096)
            assert chunk, f"worker exited before readiness: output={bytes(output)!r}, exit={process.poll()}"
            output.extend(chunk)
        assert bytes(output).strip() == b"held"
        assert presence.available(tmp_path, "hosted") is True
        process.kill()
        process.wait(timeout=10)
        process.stdout.close()
        assert presence.available(tmp_path, "hosted") is False
    finally:
        process.kill()
        process.wait(timeout=10)


def test_stale_locks_are_removed_by_the_next_worker_only(tmp_path):
    directory = tmp_path / "firmware-workers"
    directory.mkdir()
    stale = directory / ("hosted-2." + "a" * 32 + ".lock")
    stale.write_text("")
    live = presence.Lease(tmp_path, "hosted")
    live.hold()
    other = directory / ("hosted-2." + "b" * 32 + ".lock")
    other.write_text("")
    presence.Lease(tmp_path, "hosted").remove_stale()
    assert not stale.exists() and not other.exists()
    assert presence.available(tmp_path, "hosted") is True
    live.release()


@pytest.mark.parametrize("origin", ["", "HOSTED", "other", "../x"])
def test_origin_is_closed(tmp_path, origin):
    with pytest.raises(ValueError, match="origin"):
        presence.available(tmp_path, origin)
    with pytest.raises(ValueError, match="origin"):
        presence.Lease(tmp_path, origin)


def test_a_lock_is_never_visible_under_a_scanned_name_before_it_is_locked(tmp_path, monkeypatch):
    seen = []
    real_flock = presence.fcntl.flock

    def checking(descriptor, operation):
        seen.append(sorted(os.listdir(tmp_path / "firmware-workers")))
        return real_flock(descriptor, operation)

    monkeypatch.setattr(presence.fcntl, "flock", checking)
    presence.Lease(tmp_path, "hosted").hold()
    assert seen
    assert all(not any(name.startswith("hosted") for name in names) for names in seen)


def test_remove_stale_leaves_a_lock_that_is_being_taken_and_removes_it_later(tmp_path):
    directory = tmp_path / "firmware-workers"
    directory.mkdir()
    pending = directory / ("." + "c" * 32 + ".tmp")
    pending.write_text("")
    holder = os.open(pending, os.O_RDONLY)
    fcntl.flock(holder, fcntl.LOCK_EX)
    presence.Lease(tmp_path, "hosted").remove_stale()
    assert pending.exists()
    os.close(holder)
    presence.Lease(tmp_path, "hosted").remove_stale()
    assert not pending.exists()
