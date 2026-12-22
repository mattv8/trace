import math
import subprocess

import pytest

from tracecad.sim.connectivity import Element
from tracecad.sim.devices import supervisor


def test_supervisor_rejects_invalid_parameters():
    for value in (0, -1, math.inf, math.nan, 1000):
        with pytest.raises(ValueError):
            supervisor.validate({"threshold": value})


def test_supervisor_delays_release_and_reasserts(tmp_path):
    part = Element("U1", "tlv803ea29", ("0", "reset", "supply"), {}, {})
    deck = [
        "Supervisor transient",
        *supervisor.emit(part, 0, None),
        "Vdd supply 0 PWL(0 0 1u 3.3 0.3 3.3 0.300001 2.8 0.31 2.8)",
        "Rpull supply reset 10k",
        ".control",
        "tran 0.0001 0.31",
        "wrdata result.txt v(reset)",
        "quit",
        ".endc",
        ".end",
    ]
    (tmp_path / "test.cir").write_text("\n".join(deck))
    result = subprocess.run(
        ["ngspice", "-b", "test.cir"], cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    samples = [tuple(map(float, line.split())) for line in (tmp_path / "result.txt").read_text().splitlines()]

    def voltage_at(time):
        return min(samples, key=lambda sample: abs(sample[0] - time))[1]

    assert voltage_at(0.1) < 0.1
    assert next(time for time, voltage in samples if time > 0.1 and voltage > 1.5) == pytest.approx(0.2, abs=0.005)
    assert voltage_at(0.25) > 3.0
    assert voltage_at(0.305) < 0.1


def test_hysteresis_delay_and_sink_with_offset_ground(tmp_path):
    part = Element("U1", "tlv803ea29", ("base", "reset", "supply"), {}, {})
    deck = [
        "Supervisor hysteresis",
        *supervisor.emit(part, 4, None),
        "Vbase base 0 2",
        ("Vdd supply base PWL(0 0 1u 2.95 0.24 2.95 0.240001 3.0 "
         "0.50 3.0 0.500001 2.95 0.52 2.95 0.520001 2.90 0.54 2.90)"),
        "Rpull supply reset 10k",
        ".control",
        "tran 0.0001 0.54",
        "wrdata result.txt v(reset,base) i(vsinkz4)",
        "quit",
        ".endc",
        ".end",
    ]
    (tmp_path / "test.cir").write_text("\n".join(deck))
    result = subprocess.run(
        ["ngspice", "-b", "test.cir"], cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    samples = [tuple(map(float, line.split())) for line in (tmp_path / "result.txt").read_text().splitlines()]
    def at(time):
        return min(samples, key=lambda sample: abs(sample[0] - time))
    assert at(0.22)[1] < 0.1
    assert at(0.35)[1] < 0.1
    assert at(0.49)[1] > 2.8
    assert at(0.51)[1] > 2.8
    assert at(0.53)[1] < 0.1
    assert at(0.53)[3] > 0
