import sqlite3

import pytest

from tracecad.firmware import live

RUN = "a" * 32
UNKNOWN = "b" * 32


@pytest.fixture
def store(tmp_path):
    result = live.LiveStore(tmp_path)
    result.create(RUN)
    return result


def test_create_idempotent_and_evicts_oldest(tmp_path, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(live.time, "time", lambda: now[0])
    store = live.LiveStore(tmp_path)
    store.create(RUN)
    store.append(RUN, b"old")
    original = store.session(RUN)
    now[0] = 200.0
    store.create(RUN)
    assert store.session(RUN) == original
    for number in range(20):
        now[0] += 1
        store.create(f"{number:032x}")
    assert store.session(RUN) == original
    store.prune()
    assert store.session(RUN) is None
    assert store.read(RUN, 0) == {"data": b"", "next": 0, "bytes": 0, "truncated": False}
    assert store.session(f"{19:032x}") is not None


def test_existing_creates_nothing(tmp_path):
    root = tmp_path / "missing"
    assert live.LiveStore.existing(root) is None
    assert not root.exists()
    live.LiveStore(root).create(RUN)
    assert live.LiveStore.existing(root).session(RUN) is not None


def test_seen_and_begin_once(tmp_path, monkeypatch):
    now = [10.0]
    monkeypatch.setattr(live.time, "time", lambda: now[0])
    store = live.LiveStore(tmp_path)
    store.create(RUN)
    assert store.session(RUN) == {
        "created": 10.0, "last_poll": 10.0, "began": None, "stop": False, "ended": None,
        "reason": None, "bytes": 0, "truncated": False,
    }
    now[0] = 20.0
    store.seen(RUN)
    store.begin(RUN)
    now[0] = 30.0
    store.begin(RUN)
    assert store.session(RUN)["last_poll"] == 20.0
    assert store.session(RUN)["began"] == 20.0
    store.seen(UNKNOWN)
    store.begin(UNKNOWN)
    assert store.session(UNKNOWN) is None


def test_serial_bytes_and_truncation(store, monkeypatch):
    monkeypatch.setattr(live, "MAX_SERIAL_BYTES", 10)
    store.append(RUN, b"\xffabc")
    page = store.read(RUN, 0)
    assert page == {"data": b"\xffabc", "next": 4, "bytes": 4, "truncated": False}
    assert store.read(RUN, page["next"])["data"] == b""
    store.append(RUN, b"defghi")
    assert not store.session(RUN)["truncated"]
    store.append(RUN, b"jkl")
    assert store.read(RUN, 4) == {"data": b"defghi", "next": 10, "bytes": 10, "truncated": True}
    store.append(RUN, b"")
    store.append(UNKNOWN, b"ignored")
    with pytest.raises(TypeError):
        store.append(RUN, "not bytes")


def test_stop_and_end(store, monkeypatch):
    monkeypatch.setattr(live.time, "time", lambda: 10.0)
    assert not store.stop_requested(RUN)
    assert not store.stop_requested(UNKNOWN)
    assert not store.request_stop(UNKNOWN)
    assert store.request_stop(RUN)
    assert store.request_stop(RUN)
    assert store.stop_requested(RUN)
    store.end(RUN, "stopped")
    monkeypatch.setattr(live.time, "time", lambda: 20.0)
    store.end(RUN, "limit")
    assert store.session(RUN)["ended"] == 10.0
    assert store.session(RUN)["reason"] == "stopped"
    store.end(UNKNOWN, "limit")
    with pytest.raises(ValueError, match="^invalid reason$"):
        store.end(RUN, "bad")


def test_invalid_run_and_offsets(store):
    for invalid in ("A" * 32, "a" * 31, "g" * 32, None):
        for method, args in (
            (store.create, ()), (store.session, ()), (store.seen, ()), (store.begin, ()),
            (store.append, (b"x",)), (store.request_stop, ()), (store.stop_requested, ()),
            (store.end, ("stopped",)), (store.read, (0,)),
        ):
            with pytest.raises(ValueError, match="^invalid run$"):
                method(invalid, *args)
    for offset in (-1, 1, True, 0.0, "0"):
        with pytest.raises(ValueError, match="^invalid offset$"):
            store.read(UNKNOWN, offset)
    assert store.read(UNKNOWN, 0) == {"data": b"", "next": 0, "bytes": 0, "truncated": False}


def test_shared_stores_and_reads_during_writer(tmp_path):
    first = live.LiveStore(tmp_path)
    second = live.LiveStore(tmp_path)
    first.create(RUN)
    second.append(RUN, b"serial")
    assert first.read(RUN, 0)["data"] == b"serial"
    first.request_stop(RUN)
    assert second.stop_requested(RUN)
    with sqlite3.connect(tmp_path / "live.sqlite3") as db:
        db.execute("BEGIN IMMEDIATE")
        assert second.session(RUN)["bytes"] == 6
        assert second.read(RUN, 0)["data"] == b"serial"
        assert second.stop_requested(RUN)
        db.rollback()


def test_existing_does_not_recreate_deleted_file(tmp_path):
    root = tmp_path / "park#ed 100%"
    live.LiveStore(root).create(RUN)
    store = live.LiveStore.existing(root)
    assert store.session(RUN) is not None
    store.path.unlink()
    assert store.session(RUN) is None
    assert not store.stop_requested(RUN)
    assert store.read(RUN, 0) == {"data": b"", "next": 0, "bytes": 0, "truncated": False}
    store.create(RUN)
    store.seen(RUN)
    store.begin(RUN)
    store.append(RUN, b"data")
    assert not store.request_stop(RUN)
    store.end(RUN, "stopped")
    assert not store.path.exists()


def test_discard_removes_only_the_requested_session(store):
    store.create(UNKNOWN)
    store.append(RUN, b"serial")
    store.discard(RUN)
    assert store.session(RUN) is None
    assert store.read(RUN, 0)["data"] == b""
    assert store.session(UNKNOWN) is not None
    store.discard(RUN)
    with pytest.raises(ValueError, match="^invalid run$"):
        store.discard("invalid")
