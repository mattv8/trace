import pytest

from tracecad.sim import models, operating_limits


def test_device_current_vector_uses_compiler_index():
    assert operating_limits.device_current_vector("fuse", 3) == "i(vfusez3)"


def _fuse_plan(analysis="op"):
    from tracecad.sim.device_loading import plan_loading

    return plan_loading({"models": {"F1": models.inspect("fuse0466")}}, {"analysis": analysis}, {})


def test_plan_preserves_indices_and_pinned_current_observables():
    from tracecad.sim.device_loading import plan_loading, sensed_vectors

    fuse = models.inspect("fuse0466")
    old = models._released("lmr36510a", "31bc72b13b643a90c9771b97f254275ba59e14afdddee34af8adf55b47b8f841")
    compiled = {"models": {"R1": {"kind": "resistor"}, "F1": fuse, "U1": old, "F2": fuse}}
    plan = plan_loading(compiled, {"analysis": "tran"}, {"faults": {"F2": "open"}})
    assert [(p["ref"], p["index"], p["observable"]) for p in plan] == [
        ("F1", 1, "fuse"), ("U1", 2, "input")]
    assert sensed_vectors(plan + plan) == ["i(vfusez1)"]
    assert plan[0]["rating_fact"]["max"] == 0.75
    assert plan[1]["rating_fact"] is None


@pytest.mark.parametrize("compiled,analysis", [({}, "ac"), ({}, "digital")])
def test_plan_skips_unsupported_runs(compiled, analysis):
    from tracecad.sim.device_loading import plan_loading

    compiled["models"] = {"F1": models.inspect("fuse0466")}
    assert plan_loading(compiled, {"analysis": analysis}, {}) == []


def test_private_circuit_still_plans_packaged_fuse():
    from tracecad.sim.device_loading import plan_loading, sensed_vectors

    plan = plan_loading({"private": True, "models": {"X1": {"kind": "subckt"}, "F1": models.inspect("fuse0466")}},
                        {"analysis": "op"}, {})
    assert sensed_vectors(plan) == ["i(vfusez1)"]


def test_brief_tail_dip_does_not_hide_sustained_overload():
    from tracecad.sim.device_loading import evaluate_loading

    x = [0, 7.5, 8, 8.001, 8.002, 8.003, 10]
    current = [0.816, 0.816, 0.816, 0.70, 0.70, 0.816, 0.816]
    [entry] = evaluate_loading(_fuse_plan("tran"), x, {"i(vfusez0)": current}, {"analysis": "tran"}, {})
    assert entry["regime"] == "above_continuous"


@pytest.mark.parametrize(("times", "current", "regime"), [
    ([0, 7.5, 7.501, 9.299, 9.3, 10], [0.2, 0.2, 1.2, 1.2, 0.2, 0.2], "transient_only"),
    ([0, 9.0, 9.001, 10], [0.2, 0.2, 1.2, 1.2], "insufficient_data"),
])
def test_late_excursion_requires_terminal_settling(times, current, regime):
    from tracecad.sim.device_loading import evaluate_loading

    [entry] = evaluate_loading(_fuse_plan("tran"), times, {"i(vfusez0)": current}, {"analysis": "tran"}, {})
    assert entry["regime"] == regime


def test_large_loading_evaluation_does_not_copy_samples():
    import tracemalloc
    from collections.abc import Sequence

    from tracecad.sim.device_loading import evaluate_loading

    class ConstantCurrent(Sequence):
        def __len__(self):
            return 100_000

        def __getitem__(self, index):
            if not -len(self) <= index < len(self):
                raise IndexError
            return 0.816

    tracemalloc.start()
    try:
        [entry] = evaluate_loading(_fuse_plan("tran"), range(100_000), {"i(vfusez0)": ConstantCurrent()},
                                   {"analysis": "tran"}, {})
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert entry["regime"] == "above_continuous"
    assert peak < 1_000_000


@pytest.mark.parametrize(("analysis", "values", "expected", "steady"), [
    ("op", [0.816], "above_continuous", 0.816),
    ("op", [-0.34], "within_continuous", 0.34),
    ("dc", [0.2, -0.816, 0.3], "above_continuous", 0.816),
])
def test_steady_current_rating_and_diagnostics(analysis, values, expected, steady):
    from tracecad.sim.device_loading import evaluate_loading, loading_diagnostics

    plan = _fuse_plan(analysis)
    [entry] = evaluate_loading(plan, list(range(len(values))), {"I(VFUSEZ0)": values}, {"analysis": analysis}, {})
    assert entry["regime"] == expected
    assert entry["steady_value"] == pytest.approx(steady)
    assert entry["rating"]["max"] == 0.75
    assert "Littelfuse" in entry["source"]
    assert "25" in entry["conditions"]
    assert bool(loading_diagnostics([entry])) == (expected == "above_continuous")


def test_transient_tail_uses_time_weighting_and_interpolated_crossings():
    from tracecad.sim.device_loading import evaluate_loading

    x = [0, 0.0001, 0.0002, 0.001, 0.007, 0.009, 0.01]
    values = [0.2, 2.0, 0.2, 0.2, 0.2, 0.4, 0.2]
    [entry] = evaluate_loading(_fuse_plan("tran"), x, {"i(vfusez0)": values}, {"analysis": "tran"}, {})
    assert entry["regime"] == "transient_only"
    assert entry["peak_value"] == 2.0
    assert entry["steady_value"] == pytest.approx(0.315)
    assert entry["transient_duration_s"] == pytest.approx(0.0001388888888888889, abs=0)


@pytest.mark.parametrize(("analysis", "temperature", "values", "expected"), [
    ("op", 85, [0.65], "insufficient_data"),
    ("op", 85, [0.9], "above_continuous"),
    ("tran", 85, [0.65, 0.65], "insufficient_data"),
    ("tran", 25, [0.9, 0.9], "above_continuous"),
    ("tran", 25, [0.2, 0.2], "within_continuous"),
])
def test_temperature_rerating_and_sustained_transient(analysis, temperature, values, expected):
    from tracecad.sim.device_loading import evaluate_loading

    [entry] = evaluate_loading(_fuse_plan(analysis), list(range(len(values))), {"i(vfusez0)": values},
                               {"analysis": analysis}, {"temperature_c": temperature})
    assert entry["regime"] == expected
    if expected == "insufficient_data":
        assert "40" in entry["message"]


def test_unrated_device_and_missing_or_misaligned_samples():
    from tracecad.sim.device_loading import evaluate_loading, plan_loading

    plan = plan_loading({"models": {"U1": models.inspect("tlv803ea29")}}, {"analysis": "op"}, {})
    assert plan[0]["vector"] is None
    plan[0]["vector"] = "i(vsinkz0)"
    [entry] = evaluate_loading(plan, [0], {plan[0]["vector"]: [0.02]}, {"analysis": "op"}, {})
    assert entry["regime"] == "insufficient_data"
    assert entry["steady_value"] == 0.02
    assert entry["rating"] is None
    for x, sensed in [([], {}), ([0], {}), ([0, 1], {plan[0]["vector"]: [0.2]})]:
        [entry] = evaluate_loading(plan, x, sensed, {"analysis": "op"}, {})
        assert entry["regime"] == "insufficient_data"
        assert entry["steady_value"] is None
        assert entry["peak_value"] is None


def test_only_sourced_continuous_facts_match_the_correct_current():
    from tracecad.sim.device_loading import plan_loading

    manifest = models.inspect("ap2112")
    fact = {"min": None, "typ": None, "max": 0.6, "unit": "A", "source": "datasheet"}
    manifest["characterization"] = {"facts": {"max_output_current": fact, "peak_switch_current": fact}}
    [target] = plan_loading({"models": {"U1": manifest}}, {"analysis": "op"}, {})
    assert target["rating_fact"]["max"] == 0.6
    manifest["characterization"]["facts"] = {"peak_switch_current": fact}
    [target] = plan_loading({"models": {"U1": manifest}}, {"analysis": "op"}, {})
    assert target["rating_fact"] is None
    manifest["characterization"]["facts"] = {"continuous_current": {**fact, "source": ""}}
    [target] = plan_loading({"models": {"U1": manifest}}, {"analysis": "op"}, {})
    assert target["rating_fact"] is None


def test_unobservable_device_is_reported_without_a_sense_vector():
    from tracecad.sim.device_loading import (
        evaluate_loading,
        plan_loading,
        sensed_vectors,
    )

    manifest = {**models.inspect("tlv803ea29"), "currents": []}
    plan = plan_loading({"models": {"U1": manifest}}, {"analysis": "op"}, {})
    assert sensed_vectors(plan) == []
    [entry] = evaluate_loading(plan, [0], {}, {"analysis": "op"}, {})
    assert entry["observable"] is None
    assert entry["regime"] == "insufficient_data"


def test_transient_with_no_rating_retains_weighted_samples():
    from tracecad.sim.device_loading import evaluate_loading, plan_loading

    plan = plan_loading({"models": {"U1": models.inspect("tlv803ea29")}}, {"analysis": "tran"}, {})
    plan[0]["vector"] = "i(vsinkz0)"
    [entry] = evaluate_loading(plan, [0, 3, 4], {plan[0]["vector"]: [0.0, 0.1, 0.3]},
                               {"analysis": "tran"}, {})
    assert entry["regime"] == "insufficient_data"
    assert entry["steady_value"] == pytest.approx(0.2)
    assert entry["peak_value"] == 0.3


def fuse_design(voltage=30):
    return {
        "name": "fuse loading",
        "components": [
            {"ref": "F1", "value": "fuse", "pins": {"1": "IN", "2": "OUT"},
             "mpn": "0466.750NR", "footprint": "Fuse:Fuse_1206_3216Metric"},
            {"ref": "R1", "value": "34.91", "pins": {"1": "OUT", "2": "GND"}},
        ],
        "simulation_spec": {
            "version": 1, "ground": "GND", "requirements": {"r": "The rail is powered."},
            "bindings": {"F1": {"model": "fuse0466", "pin_map": {"p": "1", "n": "2"}},
                         "R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}},
            "testbenches": [{"id": "b", "analysis": "op",
                             "sources": [{"id": "supply", "kind": "dc", "net": "IN", "value": voltage}],
                             "probes": [{"id": "rail", "kind": "voltage", "net": "OUT"}],
                             "assertions": [{"id": "powered", "requirement": "r", "probe": "rail",
                                             "metric": "last", "minimum": 4.2, "maximum": 65}]}],
        },
    }


@pytest.mark.parametrize(("voltage", "regime"), [(30, "above_continuous"), (12, "within_continuous")])
def test_service_reports_fuse_loading_without_changing_wave(voltage, regime, tmp_path):
    from test_sim_allowance import Allowed

    from tracecad.sim import evaluation, service

    design = fuse_design(voltage)
    solution = service.solve(design, {})
    report = service.run(design, {})
    assert report["status"] == "simulated"
    assert report["checks"][0]["status"] == "pass"
    [entry] = report["device_loading"]
    assert entry["regime"] == regime
    assert entry["rating"]["max"] == 0.75
    assert entry["steady_value"] == pytest.approx(voltage / 35.0, rel=0.03)
    assert report["compiled_sha256"] == service._hash(solution.compiled)
    assert report["waveform_sha256"] == evaluation.waveform_digest(solution.wave)
    assert any(d["code"] == "DEVICE_LOADING" for d in report["diagnostics"]) == (voltage == 30)
    assert service.run(design, {}, allowance=Allowed(tmp_path)) == report


def test_service_distinguishes_inrush_and_preserves_allowance_parity(tmp_path, monkeypatch):
    from test_sim_allowance import Allowed

    from tracecad.sim import metered, service

    design = fuse_design(12)
    design["components"][1]["value"] = "60"
    design["components"].append({"ref": "C1", "value": "20uF", "pins": {"1": "OUT", "2": "GND"}})
    design["simulation_spec"]["bindings"]["C1"] = {"model": "capacitor", "pin_map": {"p": "1", "n": "2"}}
    bench = design["simulation_spec"]["testbenches"][0]
    bench.update(analysis="tran", duration_s=0.005, step_s=1e-5,
                 sources=[{"id": "supply", "kind": "pwl", "net": "IN", "value": 0,
                           "points": [[0, 0], [0.0001, 12], [0.005, 12]]}])
    report = service.run(design, {})
    assert report["status"] == "simulated"
    assert report["checks"][0]["status"] == "pass"
    [entry] = report["device_loading"]
    assert entry["regime"] == "transient_only"
    assert entry["steady_value"] == pytest.approx(0.2, rel=0.03)
    assert entry["peak_value"] > 1.5
    assert 0 < entry["transient_duration_s"] < 0.001
    assert not any(d["code"] == "DEVICE_LOADING" for d in report["diagnostics"])
    assert service.run(design, {}, allowance=Allowed(tmp_path)) == report
    monkeypatch.setattr(metered, "APART_NUMBERS", 0)
    assert service.run(design, {}, allowance=Allowed(tmp_path)) == report


def test_large_wave_with_sensed_fuse_keeps_allowance_parity(tmp_path):
    from test_sim_allowance import Allowed

    from tracecad.sim import service

    design = fuse_design(12)
    bench = design["simulation_spec"]["testbenches"][0]
    for index in range(7):
        ref, net = f"R{index + 2}", f"N{index}"
        design["components"].append({"ref": ref, "value": "1k", "pins": {"1": "OUT", "2": net}})
        design["simulation_spec"]["bindings"][ref] = {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}
        bench["probes"].append({"id": f"probe{index}", "kind": "voltage", "net": net})
    bench.update(analysis="tran", duration_s=0.07, step_s=1e-6)
    baseline = service.solve(design, {})
    assert len(baseline.wave["x"]) > 70_000
    report = service.run(design, {})
    assert report["status"] == "simulated"
    assert service.run(design, {}, allowance=Allowed(tmp_path)) == report


def test_sensed_columns_cannot_relax_original_raw_budget():
    from tracecad.sim import service

    design = fuse_design(12)
    bench = design["simulation_spec"]["testbenches"][0]
    for index in range(8):
        ref, net = f"R{index + 2}", f"N{index}"
        design["components"].append({"ref": ref, "value": "1k", "pins": {"1": "OUT", "2": net}})
        design["simulation_spec"]["bindings"][ref] = {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}
        bench["probes"].append({"id": f"probe{index}", "kind": "voltage", "net": net})
    bench.update(analysis="tran", duration_s=0.07, step_s=1e-6)
    report = service.run(design, {})
    assert report["status"] == "unavailable"
    assert "size limit" in report["limitations"][0]


def test_single_sensed_column_has_a_separate_byte_bound(monkeypatch):
    from tracecad.sim.backends import ngspice

    monkeypatch.setattr(ngspice, "MAX_POINTS", 1)
    raw = (b"Variables:\n\t0\tv(out)\tvoltage\n\t1\ti(vfusez0)\tcurrent\nValues:\n"
           b"0\t1.0\n\t0.0000000000000000000000000000000000000000000001\n")
    with pytest.raises(ValueError, match="size limit"):
        ngspice._check_sensed_budget(raw, ["i(vfusez0)"])


def test_private_and_packaged_parts_share_isolated_loading_report(tmp_path, monkeypatch):
    import struct

    from test_sim_allowance import Allowed

    from tracecad.sim import service
    from tracecad.sim.backends import isolated, ngspice
    from tracecad.sim.backends.plot import Plot

    monkeypatch.setenv("TRACE_MODEL_DIR", str(tmp_path))
    monkeypatch.setenv("TRACE_NGSPICE_IMAGE", "sha256:" + "0" * 64)
    manifest = models.import_model({
        "mpn": "sample", "manufacturer": "Fixture", "footprint": "Test:X",
        "source": "test", "license": "local-use", "version": "1",
        "spice": ".subckt sample a k\nR1 a k 1k\n.ends sample",
    })
    design = fuse_design(30)
    design["components"].append({"ref": "X1", "mpn": "sample", "footprint": "Test:X",
                                 "pins": {"1": "OUT", "2": "GND"}})
    design["simulation_spec"]["bindings"]["X1"] = {
        "model": manifest["id"], "digest": manifest["digest"], "pin_map": {"a": "1", "k": "2"}}
    requested = []

    def values(names):
        return [0.816 if name.startswith("i(vfusez") else 29.9 for name in names]

    def private_run(deck, vectors, timeout_s=None, *, raw_limit=None):
        del vectors, timeout_s, raw_limit
        names = next(line.split()[1:] for line in deck.splitlines() if line.startswith(".save "))
        requested.append(names)
        variables = "".join(f"\t{i}\t{name}\tvoltage\n" for i, name in enumerate(names))
        numbers = values(names)
        lines = f"0\t{numbers[0]:.15e}\n" + "".join(f"\t{v:.15e}\n" for v in numbers[1:])
        raw = (f"Title: Trace electrical analysis\nFlags: real\nNo. Variables: {len(names)}\nNo. Points: 1\n"
               f"Variables:\n{variables}Values:\n{lines}").encode()
        return raw, "47"

    def isolated_run(deck, columns, folder, course, take):
        del deck, course, take
        requested.append(columns)
        path = folder / "plot"
        path.write_bytes(struct.pack(f"<{len(columns)}d", *values(columns)))
        return Plot(str(path), [name.lower() for name in columns], False, 1), "47"

    monkeypatch.setattr(ngspice, "_execute_private", private_run)
    monkeypatch.setattr(isolated, "solve", isolated_run)
    plain = service.run(design, {})
    assert plain["status"] == "simulated"
    assert plain["device_loading"][0]["regime"] == "above_continuous"
    assert service.run(design, {}, allowance=Allowed(tmp_path))["device_loading"] == plain["device_loading"]
    assert len(requested) == 2
    assert all(any(name.lower().startswith("i(vfusez") for name in names) for names in requested)
