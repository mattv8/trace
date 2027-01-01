"""Real solver coverage for long, finely sampled qualification transients."""

import json
import re
import shutil
from pathlib import Path

import pytest
from test_fabrication import write_artifacts
from test_sim_allowance import Allowed

from tracecad import fabrication, lab_results, manufacturing
from tracecad.lab_reconciliation import reconcile_release_simulation
from tracecad.sim import children, metered, models, qualification, service
from tracecad.sim.backends import ngspice
from tracecad.sim.contracts import fewest_samples
from tracecad.store import Store

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
REVISION = "a" * 32
SETTINGS = {"bench": "slow-brownout", "corner": "nominal"}


def power_transition_design(late_dip=False):
    components = []
    bindings = {}
    for i in range(1, 11):
        component = {"ref": f"R{i}", "value": "1k", "footprint": "Resistor_SMD:R_0402_1005Metric", "mpn": "R1K",
                     "pins": {"1": f"N{i}", "2": "GND"}, "x": i, "y": 1, "rotation": 0}
        binding = {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}
        binding["digest"] = models.resolve(component, binding)["digest"]
        components.append(component)
        bindings[component["ref"]] = binding
        capacitor = {"ref": f"C{i}", "value": "1nF", "footprint": "Capacitor_SMD:C_0402_1005Metric",
                     "mpn": "C1N", "pins": {"1": f"N{i}", "2": "GND"},
                     "x": i, "y": 3, "rotation": 0}
        cap_binding = {"model": "capacitor", "pin_map": {"p": "1", "n": "2"}}
        cap_binding["digest"] = models.resolve(capacitor, cap_binding)["digest"]
        components.append(capacitor)
        bindings[capacitor["ref"]] = cap_binding
    points = [[0, 3.3], [0.19995, 3.3], [0.19996, 2.0], [0.20006, 2.0], [0.20007, 3.3]]
    if late_dip:
        points += [[0.96495, 3.3], [0.96496, 2.0], [0.96506, 2.0], [0.96507, 3.3]]
    points.append([0.98, 3.3])
    sources = [{"id": f"S{i}", "net": f"N{i}", "kind": "pwl", "value": 3.3, "points": points,
                "resistance_ohm": 10}
               for i in range(1, 11)]
    checks = [
        {"id": "dip", "probe": "v1", "metric": "min", "start": 0.19, "stop": 0.22, "minimum": 1.9, "maximum": 2.1},
        {"id": "recovery", "probe": "v2", "metric": "min", "start": 0.4, "stop": 0.5, "minimum": 3.2},
        {"id": "tail", "probe": "v3", "metric": "min", "start": 0.95, "stop": 0.98, "minimum": 3.2},
        {"id": "last", "probe": "v4", "metric": "last", "minimum": 3.2},
    ]
    for check in checks:
        check.update(requirement="rail", effect="tran")
    bench = {"id": "slow-brownout", "analysis": "tran", "duration_s": 0.98, "step_s": 0.0001,
             "solver": {"max_step_s": 0.0000125}, "sources": sources,
             "probes": [{"id": f"v{i}", "kind": "voltage", "net": f"N{i}"} for i in range(1, 11)],
             "assertions": checks}
    return {"name": "power-transition", "layers": 2, "width": 20, "height": 10, "components": components,
            "evidence": [{"id": "engineering-review", "category": "decision", "status": "resolved",
                          "source": "review memo", "text": "reviewed"}],
            "simulation_spec": {"version": 1, "ground": "GND", "bindings": bindings,
                                "requirements": {"rail": "Rail timing is within bounds."}, "testbenches": [bench]}}


@pytest.mark.parametrize("within", [False, True])
def test_convergence_report_maps_only_public_solver_nodes(tmp_path, monkeypatch, within):
    def fail(*args, **kwargs):
        raise ngspice.TimestepTooSmall({"time_s": 0.00394, "node": "1"})

    monkeypatch.setattr(service, "_judged_within" if within else "_judged", fail)
    allowance = Allowed(tmp_path) if within else None
    report = service.run(power_transition_design(), SETTINGS, allowance=allowance)
    diagnostic = report["diagnostics"][-1]
    assert report["status"] == "unavailable"
    assert diagnostic["time_s"] == pytest.approx(0.00394)
    assert diagnostic["net"] == "N1"
    assert "node" not in diagnostic


def test_convergence_report_omits_unmapped_private_node(monkeypatch):
    def fail(*args, **kwargs):
        raise ngspice._failure(b'Timestep too small; time = 0.00394, trouble with node "999999999"')

    monkeypatch.setattr(service, "_judged", fail)
    report = service.run(power_transition_design(), SETTINGS)
    assert "net" not in report["diagnostics"][-1]
    assert "999999999" not in json.dumps(report)


@pytest.mark.parametrize("within", [False, True])
def test_convergence_report_maps_compiled_split_pad_node(tmp_path, monkeypatch, within):
    import re

    from test_interconnect import PROBES, _circuit

    design = _circuit({"analysis": "tran", "duration_s": 1e-6, "step_s": 1e-8, "probes": PROBES,
                       "sources": [{"id": "s", "net": "OUT", "kind": "dc", "value": 1.0}]})
    compiled = service._compile(design, {})[2]
    assert service._hash(compiled) == service._hash(dict(compiled))
    assert "node_nets" not in json.dumps(compiled)

    def fail(_executable, deck, *args, **kwargs):
        node = re.search(r"(?m)^rx1 (\d+) 0 ", deck).group(1)
        assert node != "1"
        raise ngspice._failure(f'Timestep too small; time = 0.0000005, trouble with node "{node}"\n'.encode())

    if within:
        from tracecad.sim import metered

        monkeypatch.setattr(metered._Solver, "_solve", fail)
    else:
        monkeypatch.setattr(ngspice, "_execute", fail)
    report = service.run(design, {}, allowance=Allowed(tmp_path) if within else None)
    assert report["status"] == "unavailable"
    assert report["diagnostics"][-1]["net"] == "OUT"
    assert report["diagnostics"][-1]["time_s"] == pytest.approx(0.0000005)


def test_ten_probe_fine_step_transient_passes_lab_and_qualification_with_identical_verdicts(tmp_path, monkeypatch):
    design = power_transition_design()
    monkeypatch.setattr(ngspice, "TIMEOUT_SECONDS", ngspice.MAX_TIMEOUT_SECONDS)
    plain = service.run(design, SETTINGS)
    assert plain["status"] == "unavailable", plain
    assert "Simulation output exceeds the size limit" in plain["limitations"][0]
    (tmp_path / "lab").mkdir()
    lab = service.run(design, SETTINGS, allowance=Allowed(tmp_path / "lab"))
    assert lab["status"] == "simulated", lab
    assert "Display samples reduced; checks use full solver data." in lab["limitations"]
    report = qualification.qualify(design, REVISION)
    assert report["passed"] is True, report["blockers"]
    assert report["blockers"] == []
    [run] = report["runs"]
    assert run["status"] == "simulated"
    assert run["waveform_sha256"] == lab["waveform_sha256"]
    for actual, expected in zip(run["checks"], lab["checks"], strict=True):
        assert actual["status"] == expected["status"] == "pass"
        for key in ("value", "margin"):
            assert actual[key] == pytest.approx(expected[key], abs=0)
    assert qualification.reasons(report, design, REVISION) == []
    (tmp_path / "simulation.json").write_text(json.dumps(report))
    assert fabrication._simulation_reasons(tmp_path, design, REVISION, report) == []


def test_qualification_preserves_full_timing_windows_and_fails_closed_on_short_dip_or_late_tail(tmp_path):
    early = power_transition_design()
    early["simulation_spec"]["testbenches"][0]["assertions"][0]["minimum"] = 2.05
    for design, failed in ((early, "dip"), (power_transition_design(late_dip=True), "tail")):
        artifacts = tmp_path / failed
        write_artifacts(artifacts, design)
        gate = manufacturing.qualify(artifacts, design, REVISION, [])
        report = json.loads((artifacts / "simulation.json").read_text())
        assert report["passed"] is False
        assert any(failed in blocker for blocker in report["blockers"]), report
        [run] = report["runs"]
        assert any(check["name"] == failed and check["status"] == "fail" for check in run["checks"])
        assert gate["status"] == "blocked" and gate["submission_files"] == []
        assert failed in json.dumps(gate)


def test_passing_lab_results_never_substitute_for_qualification_and_caps_report_stage_size_and_limit(tmp_path, monkeypatch):
    design = power_transition_design()
    store = Store(tmp_path / "store")
    revision = store.save(design, None)["revision"]
    lab_dir = tmp_path / "lab"
    lab_dir.mkdir()
    lab = service.run(design, SETTINGS, allowance=Allowed(lab_dir))
    assert lab["status"] == "simulated", lab
    assert lab_results.remember(store, design["name"], revision, "page", json.dumps(lab))
    result = reconcile_release_simulation(store, design["name"], design, revision)
    assert result["lab_matched_pass"] == 1, result
    assert result["passing_assertions"] == len(design["simulation_spec"]["testbenches"][0]["assertions"])

    artifacts = tmp_path / "artifacts"
    write_artifacts(artifacts, design)
    original = qualification._QualificationAllowance
    monkeypatch.setattr(qualification, "_QualificationAllowance", lambda **kw: original(**{**kw, "max_declared_plot_bytes": 2 * 1024 * 1024}))
    gate = manufacturing.qualify(artifacts, design, revision, [])
    assert gate["status"] == "blocked"
    assert gate["submission_files"] == []
    result = reconcile_release_simulation(store, design["name"], design, revision, gate)
    assert result["lab_matched_pass"] == 1
    assert result["qualification_status"] == "failed", result
    text = json.dumps(gate)
    assert "slow-brownout/nominal" in text
    assert "solver plot precheck" in text or "solver binary plot stream" in text
    assert "2.0 MiB" in text and "2097152 bytes" in text
    actual = re.search(r"actual/estimated (\d+\.\d+) MiB \((\d+) bytes\)", text)
    assert actual is not None, text
    assert int(actual.group(2)) > 2097152

    bench = design["simulation_spec"]["testbenches"][0]
    bench["probes"].extend({"id": f"v{i}", "kind": "voltage", "net": f"N{i}"} for i in range(11, 31))
    for i in range(11, 31):
        component = {**design["components"][0], "ref": f"R{i}", "pins": {"1": f"N{i}", "2": "GND"}}
        design["components"].append(component)
        design["simulation_spec"]["bindings"][component["ref"]] = dict(design["simulation_spec"]["bindings"]["R1"])
    monkeypatch.setattr(ngspice, "_execute", lambda *a, **k: pytest.fail("solver must not start"))
    monkeypatch.setattr(children, "Child", lambda *a, **k: pytest.fail("solver must not start"))
    preflight = qualification.preflight(design)
    assert preflight["oversized_cases"]
    text = json.dumps(preflight)
    assert all(part in text for part in ("slow-brownout/nominal", "preflight binary output estimate", "MiB", "bytes", "16.0 MiB"))
    assert re.search(r"\d+\.\d+ MiB \(\d+ bytes\)", text)
    result = reconcile_release_simulation(store, design["name"], design, revision)
    [budget] = [row for row in result["prerequisites"] if row["id"] == "simulation-output-budget"]
    assert budget["cases"] == ["slow-brownout/nominal"]
    artifacts2 = tmp_path / "artifacts2"
    write_artifacts(artifacts2, design)
    gate = manufacturing.qualify(artifacts2, design, revision, [])
    assert gate["status"] == "blocked" and gate["submission_files"] == []
    [step] = [step for step in gate["steps"] if step["id"] == "simulation"]
    assert step["qualification_status"] == "not_run"
    assert "preflight binary output estimate" in json.dumps(gate)


def test_adaptive_transient_respects_hard_plot_disk_cap(monkeypatch):
    design = power_transition_design()
    bench = design["simulation_spec"]["testbenches"][0]
    bench.update(duration_s=0.01, step_s=0.0001)
    bench.pop("solver")
    bench["sources"] = [{"id": f"S{i}", "net": f"N{i}", "kind": "pulse", "value": 3.3, "low": 0,
                         "rise_s": 1e-8, "fall_s": 1e-8, "width_s": 2e-5, "period_s": 5e-5,
                         "resistance_ohm": 10} for i in range(1, 11)]
    bench["assertions"] = [{"id": "last", "probe": "v1", "metric": "last",
                            "minimum": -1, "requirement": "rail", "effect": "tran"}]
    assert fewest_samples(bench) == 100

    sizes = []
    original_temp = metered.tempfile.TemporaryDirectory

    class InspectTemp(original_temp):
        def __exit__(self, *args):
            plot = Path(self.name) / "plot"
            if plot.exists():
                sizes.append(plot.stat().st_size)
            return super().__exit__(*args)

    monkeypatch.setattr(metered.tempfile, "TemporaryDirectory", InspectTemp)
    original_allowance = qualification._QualificationAllowance
    monkeypatch.setattr(qualification, "_QualificationAllowance",
                        lambda **kw: original_allowance(**kw, max_total_plot_bytes=32768))
    report = qualification.qualify(design, REVISION)
    assert not report["passed"]
    assert "Simulation output exceeds the size limit" in report["blockers"][0]
    assert "solver total binary plot stream" in report["blockers"][0]
    assert sizes and max(sizes) <= 32768


def dc_sweep_design(points, start=-1.0, stop=1.0):
    design = power_transition_design()
    bench = design["simulation_spec"]["testbenches"][0]
    for i in range(11, 21):
        component = {**design["components"][0], "ref": f"R{i}", "pins": {"1": f"N{i}", "2": "GND"}}
        design["components"].append(component)
        design["simulation_spec"]["bindings"][component["ref"]] = dict(design["simulation_spec"]["bindings"]["R1"])
    bench.update(analysis="dc", sweep={"source": "S1", "start": start, "stop": stop, "points": points},
                 sources=[{"id": f"S{i}", "net": f"N{i}", "kind": "dc", "value": 0} for i in range(1, 21)],
                 probes=[{"id": f"v{i}", "kind": "voltage", "net": f"N{i}"} for i in range(1, 21)],
                 assertions=[{"id": "range", "probe": "v1", "metric": "last", "minimum": -2,
                              "maximum": 2, "requirement": "rail", "effect": "dc"}])
    for key in ("duration_s", "step_s", "solver"):
        bench.pop(key)
    return design


@pytest.mark.parametrize(("points", "passed"), [(99864, True), (99865, False)])
def test_dc_sweep_near_declared_output_boundary(points, passed):
    design = dc_sweep_design(points)
    report = qualification.qualify(design, REVISION)
    assert report["passed"] is passed, report
    if not passed:
        assert "Incomplete sweep" in json.dumps(report)
        assert "preflight binary output estimate" not in json.dumps(report)


@pytest.mark.parametrize(("start", "stop", "expected"), [
    (1.0, 1.00000000201, "Incomplete sweep"),
    (-1.0, 1.0, "Simulation output exceeds the size limit"),
])
def test_dc_streamed_rows_decide_output_limit(start, stop, expected):
    design = dc_sweep_design(100000, start, stop)
    assert qualification.preflight(design)["blockers"] == []
    report = qualification.qualify(design, REVISION)
    assert not report["passed"]
    text = json.dumps(report)
    assert expected in text
    if start == 1.0:
        assert "Simulation output exceeds the size limit" not in text
    else:
        assert "solver binary plot stream" in text


@pytest.mark.parametrize(("stop", "expected"), [
    (1.00000000201, "Incomplete sweep"),
    (1000.0, "Simulation output exceeds the size limit"),
])
def test_ac_streamed_rows_decide_output_limit(stop, expected):
    design = power_transition_design()
    bench = design["simulation_spec"]["testbenches"][0]
    bench.update(analysis="ac", sweep={"start": 1.0, "stop": stop, "points": 95326},
                 sources=[{"id": f"S{i}", "net": f"N{i}", "kind": "dc", "value": 0, "ac": 1}
                          for i in range(1, 11)],
                 assertions=[{"id": "range", "probe": "v1", "metric": "last", "minimum": 0,
                              "requirement": "rail", "effect": "ac"}])
    for key in ("duration_s", "step_s", "solver"):
        bench.pop(key)
    assert qualification.preflight(design)["blockers"] == []
    report = qualification.qualify(design, REVISION)
    assert not report["passed"]
    text = json.dumps(report)
    assert expected in text
    if stop < 2:
        assert "Simulation output exceeds the size limit" not in text
    else:
        assert "solver binary plot stream" in text
