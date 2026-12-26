import fcntl
import os
import subprocess
import sys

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


def test_lock_is_released_when_the_holder_process_dies(tmp_path):
    code = (
        "import sys, time\n"
        "from tracecad.firmware.presence import Lease\n"
        "lease = Lease(sys.argv[1], 'hosted'); lease.hold(); print('held', flush=True); time.sleep(60)\n"
    )
    process = subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], stdout=subprocess.PIPE, text=True,
                               env={**os.environ, "PYTHONPATH": os.getcwd()})
    try:
        assert process.stdout.readline().strip() == "held"
        assert presence.available(tmp_path, "hosted") is True
        process.kill()
        process.wait(timeout=10)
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
