import pytest

from tracecad.sim.compiler.stimuli import emit


def test_sources_loads_corner_and_analysis():
    bench = {"analysis": "dc", "sources": [{"id": "s", "net": "OUT", "kind": "dc", "value": 1}],
             "loads": [{"net": "OUT", "resistance_ohm": 100, "capacitance_f": 1e-6}],
             "sweep": {"source": "s", "start": 0, "stop": 3, "points": 4}}
    lines, names, directive = emit(bench, {"sources": {"s": 2}}, {"OUT": "1"})
    assert names == {"s": "v1"}
    assert lines == ["v1 1 0 DC 2", "rload1 1 0 100", "cload1 1 0 1e-06"]
    assert directive == ".dc v1 0 3 1"


def test_waveforms_and_ac_transient_directives():
    sources = [
        {"id": "p", "net": "A", "kind": "pulse", "value": 3, "low": 0,
         "delay_s": 0, "rise_s": 0.1, "fall_s": 0.1, "width_s": 1, "period_s": 2, "ac": 1},
        {"id": "w", "net": "B", "kind": "pwl", "value": 0, "points": [[0, 0], [1, 2]]},
        {"id": "i", "net": "C", "kind": "current", "value": 0.2},
        {"id": "sin", "net": "D", "kind": "sine", "value": 1, "amplitude": 2, "frequency_hz": 50},
    ]
    bench = {"analysis": "tran", "duration_s": 10, "step_s": 0.1, "sources": sources}
    lines, names, directive = emit(bench, {}, {"A": "1", "B": "2", "C": "3", "D": "4"})
    assert names == {"p": "v1", "w": "v2", "i": "i1", "sin": "v3"}
    assert "PULSE(0 3 0 0.1 0.1 1 2)" in lines[0]
    assert "AC 1" in lines[0]
    assert "PWL(0 0 1 2)" in lines[1]
    assert "SIN(1 2 50)" in lines[3]
    assert directive == ".tran 0.1 10 0 0.1"
    bench.update(analysis="ac", sweep={"start": 1, "stop": 100, "points": 20})
    assert emit(bench, {}, {"A": "1", "B": "2", "C": "3", "D": "4"})[2] == ".ac lin 20 1 100"


def test_series_resistor_and_ideal_loop_rejection():
    bench = {"analysis": "op", "sources": [
        {"id": "a", "net": "A", "kind": "dc", "value": 1, "resistance_ohm": 10},
        {"id": "b", "net": "A", "kind": "dc", "value": 2}]}
    lines, _, _ = emit(bench, {}, {"A": "1"})
    assert lines[:2] == ["v1 src1 0 DC 1", "rsrc1 src1 1 10"]
    del bench["sources"][0]["resistance_ohm"]
    with pytest.raises(ValueError):
        emit(bench, {}, {"A": "1"})


def test_indirect_voltage_loop_is_rejected():
    bench = {"analysis": "op", "sources": [
        {"id": "a", "net": "A", "return_net": "B", "kind": "dc", "value": 1},
        {"id": "b", "net": "B", "return_net": "C", "kind": "dc", "value": 1},
        {"id": "c", "net": "C", "return_net": "A", "kind": "dc", "value": 1},
    ]}
    with pytest.raises(ValueError):
        emit(bench, {}, {"A": "1", "B": "2", "C": "3"})


def test_source_numbers_keep_float_precision():
    value = 1.0000000000000002
    lines, _, _ = emit({"analysis": "op", "sources": [{"id": "s", "net": "A", "kind": "dc", "value": value}]},
                       {}, {"A": "1"})
    assert float(lines[0].split()[-1]) == value


@pytest.mark.parametrize("netmap,source", [
    ({"A": "1\n.control"}, {"id": "x", "net": "A", "kind": "dc", "value": 1}),
    ({}, {"id": "x", "net": "A", "kind": "dc", "value": 1}),
    ({"A": "1"}, {"id": "x", "net": "A", "kind": "dc", "value": float("nan")}),
    ({"A": "1"}, {"id": "x", "net": "A", "kind": "dc", "value": 1, "frequency_hz": 50}),
])
def test_rejects_injection_unknown_net_nonfinite_and_unsupported(netmap, source):
    with pytest.raises(ValueError):
        emit({"analysis": "op", "sources": [source]}, {}, netmap)
