"""The package run of a general design: which cases it simulates, and what it tells the owner about them."""

import copy
import json
import shutil
from types import SimpleNamespace

import pytest
from coupling_fixtures import coupling

from tracecad import engineering, manufacturing
from tracecad.qualification import design_digest
from tracecad.sim import models, service
from tracecad.sim import qualification as gate
from tracecad.sim.devices import known_fault, versions

REVISION = "a" * 32
COMPILED = "c" * 64
WAVE = "a" * 64
VERSION = "ngspice-44"
LIMITS = {"vdd-gnd": [-0.3, 3.6], "sink": [-1e-6, 1e-3], "temperature_c": [20.0, 30.0]}
PACKAGED = "1 part model comes from a datasheet. Nobody compared it with the real part."


def base_spec():
    return {
        "version": 1,
        "ground": "GND",
        "bindings": {
            "R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
            "R2": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
        },
        "testbenches": [{
            "id": "dc",
            "analysis": "op",
            "sources": [{"id": "VS", "net": "VIN", "kind": "dc", "value": 3.3}],
            "probes": [{"id": "vout", "kind": "voltage", "net": "OUT"}],
            "assertions": [{
                "id": "out-level", "requirement": "REQ-1", "probe": "vout", "metric": "last",
                "minimum": 1.0, "maximum": 2.0,
            }],
        }],
        "requirements": {"REQ-1": "Output sits at mid-rail"},
    }


def base_design():
    design = {
        "name": "divider", "layers": 2, "width": 10, "height": 10,
        "components": [
            {"ref": "R1", "value": "1k", "footprint": "R_0402", "mpn": "", "pins": {"1": "VIN", "2": "OUT"},
             "x": 1, "y": 1, "rotation": 0},
            {"ref": "R2", "value": "1k", "footprint": "R_0402", "mpn": "", "pins": {"1": "OUT", "2": "GND"},
             "x": 2, "y": 1, "rotation": 0},
        ],
        "evidence": [],
        "simulation_spec": base_spec(),
    }
    lock_bindings(design)
    return design


def lock_bindings(design):
    """Each binding locks the digest of the manifest it resolves to."""
    for ref, binding in design["simulation_spec"]["bindings"].items():
        component = next(c for c in design["components"] if c["ref"] == ref)
        binding["digest"] = models.resolve(component, binding)["digest"]


def packaged_design(model="tps389001dser", **binding):
    """The divider with one packaged part beside it."""
    design, manifest = base_design(), models.inspect(model)
    nets = {terminal: "GND" if terminal in {"gnd", "n"} else "VIN" for terminal in manifest["terminals"]}
    pads = manifest["pin_map"] or {terminal: str(pad) for pad, terminal in enumerate(manifest["terminals"], 1)}
    design["components"].append({"ref": "U7", "value": "part", "mpn": manifest["mpn"], "footprint": manifest["footprint"], "x": 3, "y": 1,
                                 "rotation": 0, "pins": {pad: nets[terminal] for terminal, pad in pads.items()}})
    design["simulation_spec"]["bindings"]["U7"] = {"model": model, "pin_map": pads, **binding}
    lock_bindings(design)
    return design


def test_device_provenance_excludes_private_models(monkeypatch):
    model = models.inspect("tlv803ea29dckr")
    design = {"simulation_spec": {"bindings": {ref: {"pin_map": {}} for ref in ("public", "flagged", "private")}}}
    compiled = {"models": {
        "public": model,
        "flagged": {**model, "private": True},
        "private": {**model, "id": "private-" + "a" * 64},
    }}
    monkeypatch.setattr(service, "_inspect", lambda *args: {"coverage": {"unverified": []}, "diagnostics": []})
    monkeypatch.setattr(service, "current_limitations", lambda model: [])
    verdict = SimpleNamespace(wave={"limitations": []}, samples=0, waveform_sha256="hash", checks=[])
    monkeypatch.setattr(service, "_judged", lambda *args: ({"id": "dc"}, {"id": "nominal"}, compiled, verdict))
    report = service.run(design, {})
    assert set(report["device_provenance"]) == {"public"}
    assert set(report["models"]) == {"public", "flagged", "private"}


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_report_identifies_the_packaged_device_without_changing_model_digests():
    design = packaged_design("tlv803ea29dckr")
    manifest = models.inspect("tlv803ea29dckr")
    report = service.run(design, {})
    assert report["status"] == "simulated"
    assert report["models"]["U7"] == manifest["digest"]
    assert report["device_provenance"] == {
        "U7": {
            "model": "tlv803ea29dckr", "version": "1", "digest": manifest["digest"],
            "mpn": "TLV803EA29DCKR", "footprint": "Package_TO_SOT_SMD:SOT-323_SC-70",
            "pins": manifest["pin_map"], "source": manifest["source"],
            "verified": False, "limitations": manifest["limitations"],
        }
    }
    part = next(item for item in service.inspect_design(design)["models"] if item["ref"] == "U7")
    assert {key: part[key] for key in ("mpn", "footprint", "pins", "verified", "limitations")} == {
        key: report["device_provenance"]["U7"][key]
        for key in ("mpn", "footprint", "pins", "verified", "limitations")
    }


def with_corners(design, *corners):
    design["simulation_spec"]["testbenches"][0]["corners"] = list(corners)
    return design


def check(status="pass", **changes):
    return {"name": "out-level", "status": status, "value": 1.65, "margin": 0.35, **changes}


def solver_result(**changes):
    return {"status": "simulated", "engine": "ngspice", "version": VERSION, "waveform_sha256": WAVE,
            "compiled_sha256": COMPILED, "checks": [check()], "limitations": [], **changes}


@pytest.fixture
def solver(monkeypatch):
    """Answers for the solver by corner; a corner without one passes. `solver.ran` names the cases in order."""
    class Solver:
        def __init__(self):
            self.ran, self.answers = [], {}

        def __call__(self, _design, settings):
            self.ran.append(f"{settings['bench']}/{settings['corner']}")
            answer = self.answers.get(settings["corner"], solver_result())
            if isinstance(answer, Exception):
                raise answer
            return answer

    fake = Solver()
    monkeypatch.setattr(service, "run", fake)
    return fake


def entries(report):
    return [(entry["message"], entry["names"], entry["failed"]) for entry in report["open"]]


def gaps(design):
    """What a package run lists for a design whose cases all pass."""
    return [(message, names) for message, names, _ in entries(gate.qualify(design, REVISION))]


def test_a_complete_design_passes_with_nothing_open(solver):
    design = base_design()
    report = gate.qualify(design, REVISION)
    assert {key: report[key] for key in ("revision", "design_sha256", "profile", "passed", "blockers", "open", "inventory")} == {
        "revision": REVISION, "design_sha256": design_digest(design), "profile": "general", "passed": True, "blockers": [], "open": [],
        "inventory": [{"bench": "dc", "corner": "nominal"}]}
    assert report["runs"] == [{
        "settings": {"bench": "dc", "corner": "nominal"}, "purpose": "release", "compiled_sha256": COMPILED, "status": "simulated",
        "engine": "ngspice", "version": VERSION, "waveform_sha256": WAVE, "checks": [check()], "limitations": [], "passed": True}]
    assert gate.preflight(design) == {"open": []}


DIGEST = "e" * 64


def diagnostic_suite():
    """A companion bench whose corner changes a part value. The release gate never sees it."""
    bench = {
        "id": "wide", "analysis": "op",
        "sources": [{"id": "VS", "net": "VIN", "kind": "dc", "value": 3.3}],
        "probes": [{"id": "vout", "kind": "voltage", "net": "OUT"}],
        "assertions": [{"id": "wide-level", "requirement": "DIAG-1", "probe": "vout", "metric": "last", "minimum": 0.0, "maximum": 3.3}],
        "corners": [{"id": "bom", "parameters": {"R1": {"value": 2000.0}}}],
    }
    return {"testbenches": [bench], "requirements": {"DIAG-1": "Exploratory."}}


def test_inspect_tags_each_bench_and_keeps_the_release_gate_clean():
    design = base_design()
    report = service.inspect_design(design, diagnostic_spec=diagnostic_suite(), diagnostic_suite_digest=DIGEST)
    assert [(bench["id"], bench["purpose"]) for bench in report["benches"]] == [("dc", "release"), ("wide", "diagnostic")]
    assert report["defaults"] == {"bench": "dc", "corner": "nominal"}
    assert report["benches"][1]["corners"] == ["bom"]
    assert report["coverage"]["runs"] == 1
    assert report["diagnostic_suite"] == {
        "digest": DIGEST, "benches": [report["benches"][1]], "requirements": {"DIAG-1": "Exploratory."}}
    assert gate.preflight(design) == {"open": []}


def test_without_a_suite_inspection_lists_release_benches_only():
    report = service.inspect_design(base_design())
    assert [bench["purpose"] for bench in report["benches"]] == ["release"]
    assert "diagnostic_suite" not in report


def test_compile_runs_release_by_default_and_names_the_diagnostic_bench():
    design, suite = base_design(), diagnostic_suite()
    release = service.compile_report(design, {}, diagnostic_spec=suite, diagnostic_suite_digest=DIGEST)
    assert (release["status"], release["purpose"], release["diagnostic_suite_digest"], release["settings"]) == (
        "compiled", "release", None, {"bench": "dc", "corner": "nominal"})
    diagnostic = service.compile_report(design, {"bench": "wide", "corner": "bom"}, diagnostic_spec=suite, diagnostic_suite_digest=DIGEST)
    assert (diagnostic["status"], diagnostic["purpose"], diagnostic["diagnostic_suite_digest"]) == ("compiled", "diagnostic", DIGEST)
    unnamed = service.compile_report(design, {"bench": "wide"})
    assert (unnamed["status"], unnamed["diagnostics"][-1]["code"]) == ("unavailable", "UNKNOWN_BENCH")


def test_a_companion_suite_leaves_the_release_compilation_identical():
    design, suite = base_design(), diagnostic_suite()
    alone = service.compile_report(design, {})
    with_suite = service.compile_report(design, {}, diagnostic_spec=suite, diagnostic_suite_digest=DIGEST)
    assert with_suite["compiled_sha256"] == alone["compiled_sha256"]
    release = service.prepare(design, {}, diagnostic_spec=suite, diagnostic_suite_digest=DIGEST)
    assert release.design["simulation_spec"]["requirements"] == {"REQ-1": "Output sits at mid-rail"}
    diagnostic = service.prepare(design, {"bench": "wide", "corner": "bom"}, diagnostic_spec=suite, diagnostic_suite_digest=DIGEST)
    assert diagnostic.design["simulation_spec"]["requirements"] == {"DIAG-1": "Exploratory."}
    assert (diagnostic.purpose, diagnostic.diagnostic_suite_digest) == ("diagnostic", DIGEST)


@pytest.mark.parametrize("invalid", [{"testbenches": [{}]}, {"testbenches": [{"id": "dc", "analysis": "op"}]}])
def test_an_invalid_diagnostic_suite_is_an_unavailable_report_for_compile_and_run(invalid):
    design = base_design()
    compiled = service.compile_report(design, {}, diagnostic_spec=invalid, diagnostic_suite_digest=DIGEST)
    assert compiled["status"] == "unavailable"
    assert compiled["diagnostics"][-1]["code"] == "DIAGNOSTIC_SUITE"
    assert compiled["coverage"] == service.inspect_design(design)["coverage"]
    ran = service.run(design, {}, diagnostic_spec=invalid, diagnostic_suite_digest=DIGEST)
    assert ran["status"] == "unavailable"
    assert ran["diagnostics"][-1]["code"] == "DIAGNOSTIC_SUITE"


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_run_reports_the_case_it_ran():
    design, suite = base_design(), diagnostic_suite()
    release = service.run(design, {}, diagnostic_spec=suite, diagnostic_suite_digest=DIGEST)
    assert (release["status"], release["purpose"], release["diagnostic_suite_digest"]) == ("simulated", "release", None)
    diagnostic = service.run(design, {"bench": "wide", "corner": "bom"}, diagnostic_spec=suite, diagnostic_suite_digest=DIGEST)
    assert (diagnostic["status"], diagnostic["purpose"], diagnostic["diagnostic_suite_digest"]) == ("simulated", "diagnostic", DIGEST)
    assert diagnostic["settings"] == {"bench": "wide", "corner": "bom"}


def test_every_declared_case_runs_in_order(solver):
    design = with_corners(base_design(), {"id": "hot"}, {"id": "cold"})
    benches = design["simulation_spec"]["testbenches"]
    benches.append({**copy.deepcopy(benches[0]), "id": "again", "corners": []})
    report = gate.qualify(design, REVISION)
    assert solver.ran == ["dc/hot", "dc/cold", "again/nominal"]
    assert [run["settings"] for run in report["runs"]] == report["inventory"]
    assert report["passed"]


def test_failures_are_grouped_by_their_cause(solver):
    design = with_corners(base_design(), *({"id": name} for name in ("low", "high", "odd", "hot", "cold", "good")))
    solver.answers = {
        "low": solver_result(checks=[check("fail", value=0.5, margin=-0.5)]), "high": solver_result(checks=[check("fail")]),
        "odd": solver_result(checks=[check("unknown", value=None)]),
        "hot": solver_result(status="unavailable", checks=[], limitations=["The solver stopped.", "Another note."]),
        "cold": solver_result(status="unavailable", checks=[], limitations=["The solver stopped."]),
    }
    report = gate.qualify(design, REVISION)
    assert entries(report) == [
        ("Check out-level of bench dc fails in 2 cases.", ["low", "high"], True),
        ("Check out-level of bench dc gives no clear result in 1 case.", ["odd"], True),
        ("2 cases gave no result: The solver stopped.", ["dc/hot", "dc/cold"], True),
    ]
    assert report["blockers"][0] == "Check out-level of bench dc fails in 2 cases. Affected: low, high."
    assert not report["passed"]
    assert [run["settings"]["corner"] for run in report["runs"] if run["passed"]] == ["good"]


@pytest.mark.parametrize("answer", [
    solver_result(checks=[]), solver_result(checks=[check(name="other")]), solver_result(status="partial"), solver_result(checks=[{"status": "pass"}]),
    solver_result(checks=[check(None)]), {}, None,
])
def test_a_result_that_proves_nothing_never_passes(solver, answer):
    solver.answers = {"nominal": answer}
    report = gate.qualify(base_design(), REVISION)
    assert not report["passed"]
    [entry] = report["open"]
    assert entry["failed"]


def test_numbers_that_json_cannot_hold_are_left_out(solver):
    solver.answers = {"nominal": solver_result(checks=[check("unknown", value=float("nan"), margin=float("inf"))])}
    [run] = json.loads(json.dumps(gate.qualify(base_design(), REVISION), allow_nan=False))["runs"]
    assert run["checks"] == [check("unknown", value=None, margin=None)]


def test_an_exception_in_one_case_leaves_the_others_alone(solver):
    design = with_corners(base_design(), {"id": "first"}, {"id": "broken"}, {"id": "last"})
    solver.answers = {"broken": RuntimeError("solver crashed with a deck fragment")}
    report = gate.qualify(design, REVISION)
    assert [run["passed"] for run in report["runs"]] == [True, False, True]
    assert entries(report) == [("1 case gave no result: unexpected error RuntimeError.", ["dc/broken"], True)]
    assert "deck fragment" not in json.dumps(report)


def test_the_package_run_stops_simulating_when_its_time_is_up(solver, monkeypatch):
    now = [1000.0]

    def slow(design, settings):
        now[0] += gate.BUDGET_S / 2
        return solver(design, settings)

    monkeypatch.setattr(gate.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(service, "run", slow)
    report = gate.qualify(with_corners(base_design(), *({"id": name} for name in "abcd")), REVISION)
    assert solver.ran == ["dc/a", "dc/b"]
    assert entries(report) == [
        ("2 cases did not run, because the package run stops simulating after 5 minutes.", ["dc/c", "dc/d"], False)]
    assert len(report["inventory"]) == 4 and not report["passed"]


@pytest.mark.parametrize("spec", [None, [], {}, {"version": 2}, {**base_spec(), "studies": []}])
def test_a_missing_or_malformed_spec_fails_closed(solver, spec):
    design = {**base_design(), "simulation_spec": spec}
    report = gate.qualify(design, REVISION)
    assert not report["passed"] and solver.ran == [] and report["runs"] == []
    assert report["blockers"] == [entry["message"] for entry in report["open"]] == gate.preflight(design)["open"]
    assert len(report["blockers"]) == 1


def board_with_every_gap():
    """Everything at once that a run can only assume or leave out."""
    design = packaged_design()
    spec, parts = design["simulation_spec"], design["components"]
    old_fuse = next(entry["digest"] for version, entry in versions("fuse0466").items() if known_fault("fuse0466", version))
    fuse = models.inspect("fuse0466")
    parts += [
        {"ref": "R10", "value": "1k", "pins": {"1": "VIN", "2": "GND"}}, {"ref": "R3", "value": "1k", "pins": {"1": "VIN", "2": "GND"}},
        {"ref": "F1", "value": "fuse", "mpn": fuse["mpn"], "footprint": fuse["footprint"], "pins": {"1": "VIN", "2": "OUT"}},
        {"ref": "F2", "value": "fuse", "pins": {"1": "VIN", "2": "OUT"}}, {"ref": "U1", "value": "logic", "pins": {"1": "VIN", "2": "OUT"}},
        {"ref": "U2", "value": "port", "pins": {"1": "GND", "3": "VIN", "30": "OUT", "9": "OUT"}},
        {"ref": "Q1", "value": "odd", "pins": {"1": "VIN"}},
    ]
    spec["bindings"] |= {
        "R1": {**spec["bindings"]["R1"], "parameters": {"value": 1200.0}},
        "F1": {"model": "fuse0466", "pin_map": {"p": "1", "n": "2"}, "digest": old_fuse},
        "F2": {"model": "thermal_fuse", "pin_map": {"p": "1", "n": "2"}},
        "U1": {"model": "digital", "pin_map": {"a": "1", "out": "2"}},
        "U2": {"model": "port", "pin_map": {f"p{pad}": pad for pad in ("1", "3", "30", "9")}},
        "Q1": {"model": "npn", "pin_map": {"b": "1"}}, "X1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
    }
    spec["requirements"] |= {"REQ-2": "", "REQ-3": "Nobody checks this"}
    [bench] = spec["testbenches"]
    bench.update(analysis="tran", duration_s=1e-3, step_s=1e-5, loads=[{"id": "load", "net": "OUT", "resistance_ohm": 1000}])
    bench["corners"] = [{"id": "low", "parameters": {"R2": {"value": 900.0}}}, {"id": "same", "parameters": {"R2": {"value": 1000.0}}},
                        {"id": "tolerant", "variations": {"R2": {"tolerance_pct": 1}}}, {"id": "weak", "source_resistance_ohm": {"VS": 5.0}},
                        {"id": "lead", "source_inductance_h": {"VS": 1e-6}}, {"id": "heavy", "load_scale": {"load": 1.1}},
                        {"id": "stuck", "faults": {"U7": "open"}}]
    pad = {"id": "p", "net": "OUT", "supply_net": "VIN", "high_ohm": 1.0, "low_ohm": 1.0, "edge_s": 1e-9, "states": [{"time_s": 0.0, "level": "1"}]}
    unbounded = {key: value for key, value in bench["assertions"][0].items() if key not in ("minimum", "maximum")}
    timing = {"analysis": "tran", "duration_s": 1e-3, "step_s": 1e-5}
    spec["testbenches"] += [
        {"id": "open-ended", "analysis": "op", "probes": bench["probes"], "assertions": [unbounded]},
        {"id": "logic", "analysis": "digital", "duration_s": 1e-3},
        {"id": "cropped", **timing, "solver": {"record_from_s": 5e-4}}, {"id": "driven", **timing, "pads": [pad]},
    ]
    spec["firmware"] = {"target": "U2", "image_sha256": "0" * 64, "pins": {"GPIO1": "3"}, "voltage_v": 3.3, "events": []}
    spec["couplings"] = [coupling(bench="dc", ref="U2")]
    spec["studies"] = [{
        "id": "supply-range", "bench": "dc", "one_at_a_time": {},
        "parameters": [{"id": "supply", "unit": "V", "nominal": 3.3, "low": 1.5, "high": 3.5, "targets": [{"kind": "source", "id": "VS"}],
                        "provenance": "assumption", "source": "Test input range"}]}]
    return design


def test_every_gap_and_assumption_is_named_once_and_no_run_is_left_out(solver):
    design = board_with_every_gap()
    solver.answers = {"nominal": solver_result(checks=[check("unknown")])}  # Of the bench whose check has no bound.
    report = gate.qualify(design, REVISION)
    assert entries(report) == [(message, names, False) for message, names in [
        ("1 check has no minimum or maximum.", ["open-ended/out-level"]),
        ("3 benches check nothing.", ["logic", "cropped", "driven"]),
        ("2 requirements are not checked by any bench.", ["REQ-2", "REQ-3"]),
        ("1 requirement does not say where it comes from.", ["REQ-2"]),
        ("2 parts have no simulation model.", ["R3", "R10"]),
        ("1 part model has a known fault.", ["F1 fuse0466"]),
        ("1 part model stands for no particular product.", ["F2 thermal_fuse"]),
        ("1 part model can't be loaded.", ["Q1 npn"]),
        ("1 part model describes logic and timing only, no voltages or currents.", ["U1 digital"]),
        (PACKAGED, ["U7 tps389001dser"]),
        ("1 model belongs to a part that is not in the design.", ["X1 resistor"]),
        ("1 part uses another value than the parts list.", ["R1"]),
        ("2 cases use other part values than the parts list.", ["dc/low", "dc/tolerant"]),
        ("3 cases change the source or the load.", ["dc/weak", "dc/lead", "dc/heavy"]),
        ("1 case breaks a part on purpose.", ["dc/stuck"]),
        ("1 bench checks logic and timing only, no voltages or currents.", ["logic"]),
        ("1 bench does not record the whole run.", ["cropped"]),
        ("1 bench drives pins with a simplified pad model.", ["driven"]),
        ("The firmware is a recording of its outputs. It does not react to the circuit.", ["U2"]),
        ("1 closed loop of firmware and circuit is not part of the package run.", [design["simulation_spec"]["couplings"][0]["id"]]),
        ("1 study is not part of the package run.", ["supply-range"]),
    ]]
    assert len(solver.ran) == len(report["inventory"]) == 11
    assert len(report["blockers"]) == len(report["open"])


def test_preflight_lists_the_same_gaps_without_starting_a_solver(solver):
    design = board_with_every_gap()
    found = gate.preflight(design)
    assert solver.ran == []
    assert found["open"] == gate.qualify(design, REVISION)["blockers"]
    assert len(found["open"]) == 21


def test_a_design_without_a_bench_says_so(solver):
    design = base_design()
    design["simulation_spec"] |= {"testbenches": [], "requirements": {}}
    assert gaps(design) == [("No bench simulates this design.", [])]
    assert gate.preflight(design)["open"] == ["No bench simulates this design."]


def test_several_packaged_parts_are_one_entry(solver):
    design = packaged_design()
    design["components"].append({**design["components"][-1], "ref": "U10"})
    design["simulation_spec"]["bindings"]["U10"] = design["simulation_spec"]["bindings"]["U7"]
    assert gaps(design) == [("2 part models come from datasheets. Nobody compared them with the real parts.",
                             ["U7 tps389001dser", "U10 tps389001dser"])]


def test_a_private_model_is_named(solver, monkeypatch):
    resolve = models.resolve
    monkeypatch.setattr(models, "resolve", lambda component, binding: {**resolve(component, binding), "private": True})
    assert gaps(base_design()) == [("2 part models are private, so nobody else can check them.", ["R1 resistor", "R2 resistor"])]


def test_extracted_copper_is_named(solver):
    from tracecad.cli import ROOT

    design = json.loads((ROOT / "examples/interconnect/plane-feed/design.json").read_text())
    networks = [network["id"] for network in design["simulation_spec"]["interconnect"]]
    assert ("The resistance and inductance of the copper are calculated from the layout, not measured.", networks) in gaps(design)


@pytest.mark.parametrize("formality", [{"digest": None}, {"effect": "transient-only"}, {"operating_limits": None}])
def test_formalities_of_the_past_are_no_gaps(solver, formality):
    design = packaged_design(operating_limits=LIMITS)
    spec = design["simulation_spec"]
    if "effect" in formality:
        spec["testbenches"][0]["assertions"][0] |= formality
    else:
        spec["bindings"]["U7"] |= formality
    assert gaps(design) == [(PACKAGED, ["U7 tps389001dser"])]


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_a_case_outside_the_operating_limits_gives_no_result():
    design = packaged_design(operating_limits=LIMITS)
    report = gate.qualify(with_corners(design, {"id": "hot", "temperature_c": 85}), REVISION)
    message, names, failed = entries(report)[0]
    assert message.startswith("1 case gave no result: OPERATING_LIMITS: U7: 85 °C is outside") and names == ["dc/hot"] and failed


def test_a_declared_simulation_is_enough_to_check_a_design():
    design = base_design()
    assert engineering.validate(design) == []
    del design["simulation_spec"]
    assert engineering.validate(design) == [
        {"severity": "warning", "code": "no_validation_profile", "message": "No simulation checks this design."}]


def test_review_archive_keeps_legacy_design_json_and_excludes_private_files(tmp_path):
    import zipfile

    directory = tmp_path / "artifacts"
    directory.mkdir()
    for name in ("board.drl", "simulation.json", "board-F_Cu.gtl", "pcb-F_Cu.svg", "secret.txt", "design.json"):
        (directory / name).write_text("x")
    manufacturing.package_review(directory, [])
    with zipfile.ZipFile(directory / "pcbway-review.zip") as archive:
        names = set(archive.namelist())
    assert {"board.drl", "simulation.json", "board-F_Cu.gtl", "pcb-F_Cu.svg", "design.json", "manifest.json"} <= names
    assert "secret.txt" not in names
