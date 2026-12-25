"""Traces that fit are stored as they are. Of the others, the file says why there are none."""

import tracemalloc
from types import SimpleNamespace

import numpy as np
import pytest

from tracecad import field_traces

POINTS = 50_000


def noisy_run(pads):
    x = np.cumsum(np.random.default_rng(1).random(POINTS))
    record = SimpleNamespace(analysis="tran", x=x, trace=lambda entry: np.random.default_rng(int(entry["pad"])).normal(size=POINTS))
    return record, [{"id": f"i:U1.{pad}", "ref": "U1", "pad": str(pad), "net": "V5", "unit": "A"} for pad in range(pads)]


def test_traces_of_the_largest_size_are_kept_and_one_byte_more_leaves_a_reason(tmp_path, monkeypatch):
    record, entries = noisy_run(5)
    path, moments = tmp_path / "traces", [{"check": "c", "trace": "i:U1.0"}]
    field_traces.write(path, "key", record, entries, moments)
    size = path.stat().st_size
    monkeypatch.setattr(field_traces, "MAX_BYTES", size)
    field_traces.write(path, "key", record, entries, moments)
    kept = field_traces.listing(path, "key")
    assert [entry["id"] for entry in kept["traces"]] == [entry["id"] for entry in entries]
    assert "reason" not in kept
    monkeypatch.setattr(field_traces, "MAX_BYTES", size - 1)
    field_traces.write(path, "key", record, entries, moments)
    left_out = field_traces.listing(path, "key")
    assert (left_out["traces"], left_out["moments"]) == ([], [])
    assert "Record a shorter part" in left_out["reason"]
    assert path.stat().st_size < 1000
    with pytest.raises(FileNotFoundError):
        field_traces.read(path, "key", "i:U1.0")


def test_traces_that_do_not_fit_are_not_collected_first(tmp_path, monkeypatch):
    record, entries = noisy_run(100)
    monkeypatch.setattr(field_traces, "MAX_BYTES", 1 << 20)
    tracemalloc.start()
    field_traces.write(tmp_path / "traces", "key", record, entries, [])
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert peak < 4 << 20


def test_the_limit_is_64_mib():
    assert field_traces.MAX_BYTES == 64 * 1024 * 1024
