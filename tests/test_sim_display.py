import json
from array import array
from itertools import pairwise

import pytest

from tracecad.sim import evaluation, service
from tracecad.sim.backends import ngspice


def test_display_keeps_spikes_even_samples_and_metadata():
    count = 100_000
    values = [0.0] * count
    values[12_345] = 9.0
    other = array("d", [0.0]) * count
    other[54_321] = -7.0
    wave = {
        "x": list(range(count)),
        "axis": "time",
        "traces": [
            {"name": "spike", "values": values, "unit": "V"},
            {"name": "dip", "values": other, "unit": "A"},
        ],
    }

    shown = evaluation.display(wave)
    x = shown["x"]
    assert x[0] == 0 and x[-1] == count - 1
    assert all(left < right for left, right in pairwise(x))
    assert {index * (count - 1) // 1999 for index in range(2000)} <= set(x)
    assert shown["traces"][0]["values"][x.index(12_345)] == 9.0
    assert shown["traces"][1]["values"][x.index(54_321)] == -7.0
    assert shown["axis"] == "time"
    assert [trace["unit"] for trace in shown["traces"]] == ["V", "A"]


@pytest.mark.parametrize("count", [0, 1, 1999, 2000])
def test_short_records_are_unchanged(count):
    wave = {"x": list(range(count)), "traces": [{"name": "a", "values": list(range(count))}]}
    assert evaluation.display(wave) == wave


@pytest.mark.parametrize("trace_count", [1, 8, 32, 128])
def test_display_number_budget(trace_count):
    count = 10_000
    values = list(range(count))
    wave = {"x": values, "traces": [{"values": values} for _ in range(trace_count)]}
    shown = evaluation.display(wave)
    assert len(shown["x"]) * (trace_count + 1) <= 200_000 or trace_count == 128
    if trace_count == 128:
        assert shown["x"] == [index * (count - 1) // 1999 for index in range(2000)]


def test_few_stretches_keep_only_even_samples():
    count = 10_000
    values = [0] * count
    values[123] = 1
    wave = {"x": values, "traces": [{"values": values} for _ in range(90)]}
    assert evaluation._shown(wave["traces"], count) == evaluation._even(count)


def test_descending_empty_and_digital_waves():
    count = 3000
    x = list(reversed(range(count)))
    values = [index % 4 for index in range(count)]
    for traces in ([], [{"name": "logic", "unit": "", "values": values}]):
        wave = {"x": x, "traces": traces}
        shown = evaluation.display(wave)
        assert all(a > b for a, b in pairwise(shown["x"]))
        if traces:
            assert shown["traces"][0]["values"] == [values[count - 1 - at] for at in shown["x"]]
            assert set(shown["traces"][0]["values"]) == {0, 1, 2, 3}


def _report(monkeypatch, wave):
    bench = {"id": "bench", "analysis": "tran", "duration_s": wave["x"][-1], "step_s": 1,
             "sources": [{"id": "source", "net": "IN", "kind": "dc", "value": 2}],
             "probes": [{"id": "v", "kind": "voltage", "net": "OUT"}],
             "assertions": [{"id": "spike", "requirement": "r", "probe": "v", "metric": "max", "minimum": 4}]}
    design = {"components": [
        {"ref": "R1", "value": "1k", "pins": {"1": "IN", "2": "OUT"}},
        {"ref": "R2", "value": "1k", "pins": {"1": "OUT", "2": "GND"}}],
        "simulation_spec": {"version": 1, "ground": "GND", "requirements": {"r": "Observe the spike"},
                            "bindings": {ref: {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}
                                         for ref in ("R1", "R2")},
                            "testbenches": [bench]}}
    monkeypatch.setattr(ngspice, "run_sensed", lambda *args, **kwargs: (wave, {}))
    report = service.run(design, {})
    assert report["status"] == "simulated", report
    return report


def _wave(count):
    values = [0.0] * count
    values[123] = 5.0
    return {"x": list(range(count)), "axis": "s", "engine": "ngspice", "limitations": [],
            "traces": [{"name": "v", "unit": "V", "values": values}]}


@pytest.mark.parametrize("count,reduced", [(2001, False), (10_000, True)])
def test_report_reduction_note_and_full_wave_results(monkeypatch, count, reduced):
    wave = _wave(count)
    report = _report(monkeypatch, wave)
    assert ("Display samples reduced; checks use full solver data." in report["limitations"]) == reduced
    assert report["checks"][0]["status"] == "pass"
    assert report["checks"][0]["value"] == 5.0
    assert report["probe_summaries"] == evaluation.summarize_probes({"id": "bench", "analysis": "tran"}, wave)
    assert report["waveform_sha256"] == evaluation.waveform_digest(wave)


def test_report_size_falls_back_to_old_samples(monkeypatch):
    from tracecad import lab_results

    wave = _wave(10_000)
    report = _report(monkeypatch, wave)
    assert len(report["x"]) > 2000
    assert 123 in report["x"]
    non_numbers = {**report, "x": [], "traces": [{**trace, "values": []} for trace in report["traces"]]}
    estimate = len(json.dumps(non_numbers).encode()) + 26 * len(report["x"]) * (len(report["traces"]) + 1)
    monkeypatch.setattr(lab_results, "MAX_REPORT", estimate + 65536)
    kept = _report(monkeypatch, wave)
    assert 123 in kept["x"]
    monkeypatch.setattr(lab_results, "MAX_REPORT", estimate + 65535)
    fallback = _report(monkeypatch, wave)
    indices = [index * (len(wave["x"]) - 1) // 1999 for index in range(2000)]
    assert fallback["x"] == [wave["x"][index] for index in indices]
    assert fallback["traces"][0]["values"] == [wave["traces"][0]["values"][index] for index in indices]
    assert "Display samples reduced; checks use full solver data." in fallback["limitations"]
    assert report["checks"] == fallback["checks"]


def test_report_size_fallback_adds_note_for_previously_whole_display(monkeypatch):
    from tracecad import lab_results

    wave = _wave(2001)
    monkeypatch.setattr(lab_results, "MAX_REPORT", 1)
    report = _report(monkeypatch, wave)
    assert len(report["x"]) == 2000
    assert "Display samples reduced; checks use full solver data." in report["limitations"]
