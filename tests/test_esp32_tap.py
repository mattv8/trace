import pytest

from tracecad.esp32.tap import decode
from tracecad.pintrace import Circuit

METHOD = "emulated-peripheral"
BASE = "trace-tap 1\nP 0 25 Z N gpio c\nP 0 26 L D none c\n"


def run(text, **kwargs):
    return decode(text, pins=[25, 26], duration_ns=100, method=METHOD, **kwargs)


def test_scripted_trace():
    result = run(
        BASE + "P 1 30 H U sig1 p\nW 2 25 out_sel\nW 3 25 pin\n"
        "P 4 25 H U sig1 p\nP 5 25 X D input-only c\n"
        "R 6 a 3 1\nR 7 f 99 3\nU 8 rmt 10 ffffffff\n",
        injected=[(6, "test")],
    )
    assert result.trace.model_dump(by_alias=True) == {
        "schema": "trace.pin-trace/1", "time_base": "virtual_ns",
        "producer": {"backend": "qemu-esp32", "method": METHOD},
        "duration_ns": 100, "pins": [25, 26],
        "initial": {"25": {"drive": "hiz", "pull": "none"},
                    "26": {"drive": "low", "pull": "down"}},
        "events": [
            {"t_ns": 4, "gpio": 25, "drive": "high", "pull": "up",
             "source": "sig1", "timed_by": "peripheral"},
            {"t_ns": 5, "gpio": 25, "drive": "unknown", "pull": "down",
             "source": "input-only", "timed_by": "cpu"},
        ],
        "resets": [{"t_ns": 6, "cause": "SW", "injected_by": "test"},
                   {"t_ns": 7, "cause": "UNKNOWN_99", "injected_by": "firmware"}],
        "audits": {"25": {"register_writes": 2}, "26": {"register_writes": 0}},
        "interventions": [], "circuit": None, "limitations": [],
    }
    assert [item.model_dump() for item in result.unmodelled] == [
        {"t_ns": 8, "block": "rmt", "offset": 16, "value": 0xFFFFFFFF}
    ]
    assert not result.truncated


def test_truncated_tail_is_dropped():
    result = run(BASE + "P 1 25 H N gpio p\nP 2 25")
    assert result.truncated
    assert len(result.trace.events) == 1
    assert result.trace.limitations == ["tap truncated at end of run"]


def test_unmatched_injection_rejected():
    with pytest.raises(ValueError, match="injected"):
        run(BASE, injected=[(9, "test")])


@pytest.fixture
def circuit():
    return Circuit(design_sha256="a" * 64, settings={}, corner="nominal")


def test_circuit_injection_with_metadata(circuit):
    trace = run(BASE + "R 1 1 15 15\n", injected=[(1, "circuit")], circuit=circuit).trace
    assert trace.resets[0].injected_by == "circuit"
    assert trace.resets[0].cause == "BROWNOUT"
    assert trace.circuit == circuit


def test_circuit_injection_requires_metadata():
    with pytest.raises(ValueError, match="circuit"):
        run(BASE + "R 1 1 15 15\n", injected=[(1, "circuit")])


def test_circuit_metadata_without_injection(circuit):
    assert run(BASE, circuit=circuit).trace.circuit == circuit


@pytest.mark.parametrize(("line", "reason"), [
    ("Q 1", "record"),
    ("P 1 25 H N gpio", "field"),
    ("P abc 25 H N gpio c", "number"),
    ("P -1 25 H N gpio c", "number"),
    ("P 101 25 H N gpio c", "duration"),
    ("P 1 40 H N gpio c", "GPIO"),
    ("P 1 25 H N bad! c", "token"),
    ("P 1 25 Y N gpio c", "drive"),
    ("P 1 25 H Q gpio c", "pull"),
    ("P 1 25 H N gpio x", "tim"),
    ("W 1 25 other", "register"),
    ("R 1 0x1 1 1", "hex"),
    ("U 1 rmt 100000000 1", "range"),
])
def test_malformed_lines_report_line(line, reason):
    with pytest.raises(ValueError, match=rf"line 4.*{reason}"):
        run(BASE + line + "\n")


def test_timestamp_order():
    with pytest.raises(ValueError, match="line 5.*timestamp"):
        run(BASE + "W 2 25 out\nW 1 25 out\n")


def test_missing_initial():
    with pytest.raises(ValueError, match="initial"):
        run("trace-tap 1\nP 0 25 H N gpio c\n")


def test_bad_header():
    with pytest.raises(ValueError, match="line 1"):
        run("trace-tap 2\n")


def test_event_limit():
    with pytest.raises(ValueError, match="line 10004.*10000"):
        run(BASE + "P 1 25 H N gpio p\n" * 10001)


def test_ignored_records_still_validate():
    with pytest.raises(ValueError, match="line 4.*drive"):
        run(BASE + "P 1 30 bad N gpio c\n")


def test_no_terminating_header_is_invalid():
    with pytest.raises(ValueError, match="line 1"):
        run("trace-tap 1")


def test_duplicate_requested_initial_is_error():
    with pytest.raises(ValueError, match="line 4: duplicate initial state for GPIO 25"):
        run(BASE + "P 0 25 H N gpio c\n")


@pytest.mark.parametrize("record", ["R 0 1 3 3", "W 0 25 out"])
def test_zero_time_pin_after_initial_block_is_event(record):
    trace = run(BASE + record + "\nP 0 25 H N gpio c\n").trace
    assert trace.initial["25"].drive == "hiz"
    assert len(trace.events) == 1
    assert (trace.events[0].t_ns, trace.events[0].drive) == (0, "high")


def test_repeated_unrequested_pin_ends_initial_block():
    text = "trace-tap 1\nP 0 30 Z N gpio c\nP 0 30 H N gpio c\n" + BASE.split("\n", 1)[1]
    with pytest.raises(ValueError, match="missing initial"):
        run(text)


@pytest.mark.parametrize("tail", ["U 1 rmt 10 ff", "W 1 25 out"])
def test_unterminated_record_is_preserved_as_tail(tail):
    result = run(BASE + tail)
    assert result.truncated
    assert result.dropped_tail == tail
    assert result.unmodelled == []
    assert result.trace.audits["25"].register_writes == 0


def test_complete_tap_has_empty_dropped_tail():
    assert run(BASE).dropped_tail == ""
