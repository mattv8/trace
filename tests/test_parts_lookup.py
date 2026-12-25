import json
import socket
import threading
import time

import pytest

from tracecad.parts import lookup
from tracecad.parts.kicad import KiCad
from tracecad.parts.lookup import Lookup
from tracecad.parts.models import (
    Part,
    Processor,
    SourceError,
    clean_link,
    clean_text,
    compare_number,
    is_zero_count,
    processor_hint,
)


class Limiter:
    def __init__(self, allowed=True):
        self.allowed = allowed
        self.calls = []

    def acquire(self, user):
        self.calls.append(user)
        return self.allowed


class FakeSource:
    online = True
    label = "Fake"

    def __init__(self, name, parts=(), error=None, configured=True):
        self.id, self.parts, self.error, self.enabled = name, parts, error, configured

    def configured(self):
        return self.enabled

    def search(self, part, limit):
        if self.error:
            raise self.error
        return list(self.parts)[:limit]


def test_kicad_class_remains_importable_from_parts():
    from tracecad.parts import KiCad as exported

    assert exported is KiCad


def part(source, name="ABCDE", **kwargs):
    return Part(source, name, "exact", Processor("unknown", "unknown"), **kwargs)


def write_library(path, names):
    path.write_text('(kicad_symbol_lib\n' + ''.join(
        f'\t(symbol "{name}"\n\t\t(property "Description" "Invented device")\n'
        '\t\t(property "Datasheet" "http://example.com/data")\n'
        '\t\t(property "ki_keywords" "fantasy chip")\n'
        '\t\t(property "Footprint" "Package:Test")\n'
        '\t\t(symbol "unit" (pin input line (name "VCC")))\n\t)\n' for name in names
    ) + ')\n')


def test_kicad_ranking_and_offline(tmp_path, monkeypatch):
    write_library(tmp_path / "MCU_Test.kicad_sym", ["ABCDE", "ABCDEx", "ABCDEFG", "ABCDEF", "ABCDEzzzz"])
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(tmp_path))
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: pytest.fail("network used"))
    source = KiCad()
    matches = source.search("ABCDEF", 10)
    assert [(p.name, p.match) for p in matches] == [
        ("ABCDEF", "exact"), ("ABCDEx", "pattern"), ("ABCDEFG", "prefix")]
    assert matches[0].datasheet == "http://example.com/data"
    assert matches[0].citable == []
    assert matches[0].processor.indication == "likely"
    assert source.search("fantasy chip", 1)[0].match == "text"


def test_kicad_failure_recovery_and_stamp(tmp_path, monkeypatch):
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(tmp_path))
    source = KiCad()
    with pytest.raises(SourceError):
        source.search("ABCDE", 5)
    folder = tmp_path / "Test.kicad_symdir"
    folder.mkdir()
    write_library(folder / "ABCDE.kicad_sym", ["ABCDE"])
    (tmp_path / "trace-library.json").write_text(json.dumps({"version": "10.0.9", "date": "2026-12-11"}))
    match = source.search("ABCDE", 5)[0]
    assert match.version == "10.0.9" and match.as_of == "2026-12-11"
    assert match.source_url.endswith("/10.0.9/Test.kicad_symdir/ABCDE.kicad_sym")


@pytest.mark.parametrize("value", ["a", "x" * 97, "ab\ncd", ""])
def test_invalid_queries(value):
    with pytest.raises(ValueError):
        Lookup([], Limiter()).find(value)


@pytest.mark.parametrize("limit", [0, 11])
def test_invalid_limit(limit):
    with pytest.raises(ValueError):
        Lookup([], Limiter()).find("ABCDE", limit)


def test_lookup_conflicts_and_failures(caplog):
    sources = [
        FakeSource("a", [part("a", manufacturer="Maker One", package="48-LQFP")]),
        FakeSource("b", [part("b", manufacturer="Maker Two", package="LQFP-48")]),
        FakeSource("c", error=RuntimeError("secret")),
        FakeSource("d", configured=False),
    ]
    result = Lookup(sources, Limiter()).find("ABCDE", 10)
    assert result["status"] == "found"
    assert [s["status"] for s in result["sources"]] == ["ok", "ok", "unavailable", "not_configured"]
    assert [c["field"] for c in result["conflicts"]] == ["manufacturer"]
    assert result["conflicts"][0]["part"] == "ABCDE"
    assert "secret" not in caplog.text
    json.dumps(result)


def test_rate_limit_and_incomplete():
    limiter = Limiter(False)
    result = Lookup([FakeSource("a")], limiter).find("ABCDE", user="joe")
    assert result["status"] == "incomplete"
    assert result["sources"][0]["status"] == "rate_limited"
    assert limiter.calls == ["joe"]
    assert Lookup([FakeSource("a", configured=False)], Limiter()).find("ABCDE")["status"] == "not_found"


def test_helpers():
    assert compare_number("ABCDEZZ", "ABCDE") == "base"
    assert clean_text(" hello\n\u202eworld\x00 ") == "hello world"
    assert clean_link("javascript:alert(1)") is None
    assert clean_link("https://bad%20host/path") is None
    assert processor_hint("resistors", "Test").indication == "unknown"


def test_match_order_wildcard_and_limits(tmp_path, monkeypatch):
    write_library(tmp_path / "Devices.kicad_sym", [
        "ABCDE", "ABCDEF", "ABCDEx", "ABCDEG", "ABCDxx", "ABCDEFG",
    ])
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(tmp_path))
    source = KiCad()
    assert [(p.name, p.match) for p in source.search("ABCDEFZZ", 10)] == [
        ("ABCDEx", "pattern"), ("ABCDEF", "base"), ("ABCDE", "base")]
    assert [(p.name, p.match) for p in source.search("ABCDE", 10)] == [
        ("ABCDE", "exact"), ("ABCDEF", "prefix"), ("ABCDEG", "prefix"),
        ("ABCDEx", "prefix"), ("ABCDEFG", "prefix")]
    assert len(source.search("ABCDE", 1)) == 1
    assert source.search("ABCDxx", 10)[0].match == "exact"


def test_bad_library_and_recovery(tmp_path, monkeypatch):
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(tmp_path))
    source = KiCad()
    path = tmp_path / "Bad.kicad_sym"
    path.write_bytes(b"\xff")
    with pytest.raises(SourceError, match="unavailable"):
        source.search("ABCDE", 5)
    write_library(path, ["ABCDE"])
    assert source.search("ABCDE", 5)[0].name == "ABCDE"
    monkeypatch.delenv("KICAD10_SYMBOL_DIR")
    with pytest.raises(SourceError):
        KiCad().search("ABCDE", 5)


@pytest.mark.parametrize("stamp", [None, "not json", '{"version":"bad","date":"2026-12-11"}',
                                  '{"version":"12345.2.3","date":"2026-12-11"}',
                                  '{"version":"1.2.3","date":"2026-02-30"}'])
def test_missing_or_invalid_stamp(tmp_path, monkeypatch, stamp):
    write_library(tmp_path / "Device.kicad_sym", ["ABCDE"])
    if stamp is not None:
        (tmp_path / "trace-library.json").write_text(stamp)
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(tmp_path))
    match = KiCad().search("ABCDE", 5)[0]
    assert (match.version, match.as_of, match.source_url) == (None, None, None)


def test_hostile_properties_and_unsafe_symbol_link(tmp_path, monkeypatch):
    (tmp_path / "Device.kicad_sym").write_text(
        '(kicad_symbol_lib\n\t(symbol "ABC<DE"\n'
        '\t\t(property "Description" "one\n\u202etwo\x00 ' + 'a' * 3000 + '")\n'
        '\t\t(property "Datasheet" "javascript:bad")\n\t)\n)')
    (tmp_path / "trace-library.json").write_text('{"version":"1.2.3","date":"2026-12-11"}')
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(tmp_path))
    match = KiCad().search("ABC<DE", 5)[0]
    assert match.source_url is None and match.datasheet is None
    assert match.description.startswith("one two ")
    assert len(match.description) <= 512 and "\u202e" not in match.description


def test_overlapping_value_sets_do_not_conflict():
    sources = [
        FakeSource("a", [part("a", manufacturer="One"), part("a", manufacturer="Two")]),
        FakeSource("b", [part("b", manufacturer="Two")]),
    ]
    assert Lookup(sources, Limiter()).find("ABCDE")["conflicts"] == []


def test_no_matches_success_and_expected_error():
    assert Lookup([FakeSource("a")], Limiter()).find("ABCDE")["status"] == "not_found"
    result = Lookup([FakeSource("a", error=SourceError("rejected", "Rejected."))], Limiter()).find("ABCDE")
    assert result["status"] == "incomplete"
    assert result["sources"][0]["status"] == "rejected"


def test_offline_still_works_when_rate_limited():
    offline = FakeSource("offline", [part("offline")])
    offline.online = False
    result = Lookup([FakeSource("online"), offline], Limiter(False)).find("ABCDE")
    assert result["status"] == "found"
    assert [source["status"] for source in result["sources"]] == ["rate_limited", "ok"]


def test_configuration_crash_is_isolated(caplog):
    class Broken(FakeSource):
        def configured(self):
            raise RuntimeError("private key")

    result = Lookup([Broken("broken"), FakeSource("good")], Limiter()).find("ABCDE")
    assert [source["status"] for source in result["sources"]] == ["unavailable", "ok"]
    assert "private key" not in caplog.text


def test_timeout_returns_other_sources_without_waiting(monkeypatch):
    release = threading.Event()
    started = threading.Event()

    class Blocked(FakeSource):
        def search(self, query, limit):
            started.set()
            release.wait(2)
            return []

    monkeypatch.setattr(lookup, "SOURCE_TIMEOUT_SECONDS", 0.03)
    try:
        before = time.monotonic()
        result = Lookup([Blocked("slow"), FakeSource("fast", [part("fast")])], Limiter()).find("ABCDE")
        assert time.monotonic() - before < 1
        assert started.is_set()
        assert result["status"] == "found"
        assert [item["status"] for item in result["sources"]] == ["unavailable", "ok"]
        assert result["sources"][0]["message"].endswith("did not answer in time")
    finally:
        release.set()


def test_kicad_error_suppresses_underlying_exception(tmp_path, monkeypatch):
    (tmp_path / "Bad.kicad_sym").write_bytes(b"\xff")
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(tmp_path))
    with pytest.raises(SourceError) as caught:
        KiCad().search("ABCDE", 5)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


def test_repeated_timeouts_bound_per_source_workers(monkeypatch):
    release = threading.Event()
    started = threading.Semaphore(0)

    class Blocked(FakeSource):
        def search(self, query, limit):
            started.release()
            release.wait()
            return [part(self.id)]

    collect = lookup._collect_futures

    def collect_after_dispatch(results, deadline):
        # Exercise the real timeout without asking the OS to start both workers in 5 ms.
        results[1].future.result(timeout=1)
        if not release.is_set():
            if attempt < lookup.SOURCE_WORKERS:
                assert started.acquire(timeout=1)
            deadline = min(deadline, time.monotonic() + 0.005)
        collect(results, deadline)

    monkeypatch.setattr(lookup, "_collect_futures", collect_after_dispatch)
    service = Lookup([Blocked("bounded"), FakeSource("fast", [part("fast")])], Limiter())
    try:
        for attempt in range(30):
            result = service.find("ABCDE")
            assert [item["status"] for item in result["sources"]] == ["unavailable", "ok"]
            assert result["sources"][0]["message"] == (lookup._TIMED_OUT if attempt < lookup.SOURCE_JOB_LIMIT else lookup._BUSY)
            assert result["matches"][0]["source"] == "fast"
            assert len(service._executors[0]._threads) <= lookup.SOURCE_WORKERS
            assert service._slots[0]._value >= 0
        assert service._slots[0]._value == 0
        release.set()
        for executor in service._executors:
            executor.submit(lambda: None).result(timeout=1)
        assert service.find("ABCDE")["sources"][0]["status"] == "ok"
    finally:
        release.set()
        for executor in service._executors:
            executor.shutdown(wait=True, cancel_futures=True)
    assert service._slots[0]._value == lookup.SOURCE_JOB_LIMIT


def test_busy_source_does_not_affect_other_sources():
    service = Lookup([FakeSource("busy"), FakeSource("fast", [part("fast")])], Limiter())
    for _ in range(lookup.SOURCE_JOB_LIMIT):
        assert service._slots[0].acquire(blocking=False)
    try:
        result = service.find("ABCDE")
        assert result["sources"][0]["message"] == "The source is busy; try again later."
        assert result["sources"][1]["status"] == "ok"
    finally:
        for _ in range(lookup.SOURCE_JOB_LIMIT):
            service._slots[0].release()
        for executor in service._executors:
            executor.shutdown(wait=True, cancel_futures=True)


def test_waiting_jobs_hold_their_slot_until_a_worker_removes_them(monkeypatch):
    monkeypatch.setattr(lookup, "SOURCE_TIMEOUT_SECONDS", 0.01)
    release = threading.Event()
    calls = []

    class Stalled(FakeSource):
        def search(self, query, limit):
            calls.append(query)
            release.wait(5)
            return []

    service = Lookup([Stalled("stalled")], Limiter())
    executor = service._executors[0]
    try:
        messages = [service.find("query")["sources"][0]["message"] for _ in range(lookup.SOURCE_JOB_LIMIT + 5)]
        assert messages[-5:] == ["The source is busy; try again later."] * 5
        assert executor._work_queue.qsize() == lookup.SOURCE_JOB_LIMIT - lookup.SOURCE_WORKERS
    finally:
        release.set()
        executor.shutdown(wait=True)
    assert len(calls) == lookup.SOURCE_WORKERS
    assert service._slots[0]._value == lookup.SOURCE_JOB_LIMIT


@pytest.mark.parametrize(("host", "kept"), [("a" * 63 + ".test", True), ("a" * 64 + ".test", False),
                                            (".".join(["a" * 60] * 5), False)])
def test_links_need_a_host_name_within_dns_limits(host, kept):
    assert (clean_link(f"https://{host}/x") is not None) is kept


@pytest.mark.parametrize(("count", "zero"), [(0, True), (False, False), (None, False), (1, False), (0.0, False)])
def test_only_an_integer_zero_is_an_empty_count(count, zero):
    assert is_zero_count(count) is zero
