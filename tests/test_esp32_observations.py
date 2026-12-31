import json

import pytest

from tracecad.esp32 import observations


def line(**row):
    return json.dumps(row, separators=(",", ":")).encode() + b"\n"


def start():
    return line(t_ns=0, kind="start", schema="trace.network-observations/1", scenario="hello",
                suite_sha256="a" * 64, driver_sha256="b" * 64)


def test_incomplete_and_deeply_read_only():
    parsed = observations.parse(start() + line(t_ns=1, kind="uart", fields={"value": [1]}), scenario="hello")
    assert not parsed.complete
    with pytest.raises(TypeError):
        parsed.rows[1]["fields"]["value"][0] = 2
    assert parsed.canonical.endswith(b"\n")


@pytest.mark.parametrize("data", [
    start().rstrip(b"\n"),
    start() + b"\n",
    start() + b'{"t_ns":1,\r"kind":"uart"}\n',
    start() + line(t_ns=1, kind="step", name="BAD_name"),
])
def test_line_and_step_boundaries_are_strict(data):
    with pytest.raises(ValueError, match="line"):
        observations.parse(data, scenario="hello")


@pytest.mark.parametrize("tail", [
    b'{"t_ns":1,"kind":"uart","v":{"a":{"b":{"c":{"d":1}}}}}\n',
    b'{"t_ns":1,"kind":"uart","v":9223372036854775808}\n',
    b'{"t_ns":1,"kind":"uart","v":NaN}\n',
    b'{"t_ns":1,"kind":"uart","v":"\\u0001"}\n',
    b'{"t_ns":1,"kind":"uart","v":1,"v":2}\n',
    line(t_ns=True, kind="uart"),
    line(t_ns=False, kind="uart"),
    line(t_ns=1.0, kind="uart"),
    line(t_ns="1", kind="uart"),
    line(t_ns=2, kind="uart") + line(t_ns=1, kind="uart"),
    line(t_ns=1, kind="end", status="complete") + line(t_ns=2, kind="uart"),
])
def test_refuses_bad_rows(tail):
    with pytest.raises(ValueError, match="line"):
        observations.parse(start() + tail, scenario="hello")
