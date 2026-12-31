import socket
import threading
import time

import pytest
from netsim import uart
from netsim.uart import UartLink, classify_line


def _classifier(raw):
    return "reply", {"ok": True}


def test_the_core_recognises_both_rom_markers_before_the_classifier():
    def refuse(raw):
        raise AssertionError("the classifier must not see a boot line")

    assert classify_line(b"rst:0x1 (POWERON_RESET)", refuse) == ("boot", None, {"marker": "reset-banner"})
    assert classify_line(b"ets Jun  8 2016", refuse) == ("boot", None, {"marker": "boot-banner"})
    assert classify_line(b"boot:0x12 (SPI)", refuse) == ("boot", None, {"marker": "boot-banner"})


def test_other_lines_go_to_the_classifier():
    assert classify_line(b"OK\n", _classifier) == ("reply", None, {"ok": True})


def test_a_virtual_time_is_taken_out_of_the_fields():
    def timed(raw):
        return "tick", {"virtual_ms": 502, "tag": "x"}

    assert classify_line(b"T 502", timed) == ("tick", 502, {"tag": "x"})


@pytest.mark.parametrize("returned", [
    {"virtual_ms": True}, {"virtual_ms": "502"}, {"virtual_ms": 1.5},
])
def test_an_invalid_virtual_time_is_dropped(returned):
    assert classify_line(b"x", lambda raw: ("tick", returned))[1] is None


def test_a_classifier_that_raises_gives_other():
    def broken(raw):
        raise ValueError("the firmware's output is untrusted")

    assert classify_line(b"junk", broken) == ("other", None, {})


@pytest.mark.parametrize("returned", [None, ("reply",), 7, ("reply", None)])
def test_a_classifier_that_returns_no_pair_gives_other(returned):
    assert classify_line(b"junk", lambda raw: returned)[0] == "other"


def test_a_classifier_that_returns_a_non_text_class_gives_other():
    assert classify_line(b"junk", lambda raw: (3, {}))[0] == "other"


def _wait_for(predicate, seconds=5.0):
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("the reader did not catch up")
        time.sleep(0.01)


def _collect(link, count):
    lines = []

    def gathered():
        lines.extend(link.drain())
        return len(lines) >= count

    _wait_for(gathered)
    return lines


class BrokenSocket:
    """A socket whose reads fail, as a serial socket does when it breaks."""

    def recv(self, size):
        raise ConnectionResetError("broken")

    def shutdown(self, how):
        pass

    def close(self):
        pass


def test_end_of_file_is_not_a_failure():
    near, far = socket.socketpair()
    link = UartLink(near, _classifier)
    try:
        far.sendall(b"OK\n")
        far.close()
        _wait_for(lambda: link.ended)
        assert link.failed is False
        assert link.ended_at is not None
        assert [line.cls for line in link.drain()] == ["reply"]
    finally:
        link.close()


def test_the_reader_keeps_classified_lines_in_order():
    near, far = socket.socketpair()
    link = UartLink(near, _classifier)
    try:
        far.sendall(b"OK\nrst:0x1 (POWER)\n")
        lines = _collect(link, 2)
        assert [line.cls for line in lines] == ["reply", "boot"]
        assert lines[1].fields == {"marker": "reset-banner"}
        assert all(line.length > 0 for line in lines)
    finally:
        far.close()
        link.close()


def test_dense_short_lines_keep_classification_order():
    near, far = socket.socketpair()
    link = UartLink(near, lambda raw: ("reply", {"value": raw.decode()}))
    raw_lines = [b"x", b"rst:0x1", b"y", b"ets boot"] * 1000
    try:
        far.sendall(b"\n".join(raw_lines) + b"\n")
        lines = _collect(link, len(raw_lines))
        assert [(line.cls, line.virtual_ms, line.fields) for line in lines] == [
            classify_line(raw, lambda value: ("reply", {"value": value.decode()})) for raw in raw_lines
        ]
    finally:
        far.close()
        link.close()


def test_a_line_longer_than_the_limit_is_dropped_whole():
    near, far = socket.socketpair()
    link = UartLink(near, _classifier)
    try:
        far.sendall(b"x" * (uart.MAX_PENDING + 10) + b"\nOK\n")
        assert [line.cls for line in _collect(link, 1)] == ["reply"]
    finally:
        far.close()
        link.close()


def test_a_socket_failure_is_a_failed_end():
    link = UartLink(BrokenSocket(), _classifier)
    _wait_for(lambda: link.ended)
    assert link.failed is True
    assert link.ended_at is not None
    link.close()


def test_a_line_is_stamped_under_the_lock_it_is_appended_under():
    near, far = socket.socketpair()
    lock = threading.RLock()
    classified = threading.Event()
    attempting_lock = threading.Event()

    class ObservedLock:
        def __enter__(self):
            if threading.current_thread() is not threading.main_thread():
                attempting_lock.set()
            lock.acquire()

        def __exit__(self, *args):
            lock.release()

    def classify(raw):
        classified.set()
        return "reply", {}

    link = UartLink(near, classify, arrival_lock=ObservedLock())
    try:
        with lock:
            far.sendall(b"OK\n")
            assert classified.wait(5)
            assert attempting_lock.wait(5)
            cutoff = time.monotonic()
            assert link.drain() == []
        lines = _collect(link, 1)
        assert lines[0].received_at >= cutoff
    finally:
        far.close()
        link.close()
