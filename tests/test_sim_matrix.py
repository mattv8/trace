"""A case matrix passes on complete evidence only; anything else fails for a named reason."""

import json
import math
import os
import shutil
import signal
import subprocess
import tempfile
import time
from dataclasses import replace
from pathlib import Path

import pytest

from tracecad.sim import service
from tracecad.sim.matrix import (
    MAX_WORKERS,
    Case,
    CaseResult,
    Gate,
    MatrixReport,
    MergeRefused,
    Shard,
    Unavailable,
    merge_reports,
    product_cases,
    run_matrix,
    solve_case,
)

requires_ngspice = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
ARITHMETIC = {"solver": "arithmetic-1"}
GENEROUS_S = 60.0


def square(case):
    return {"y": float(case.axes["x"] ** 2), "pid": float(os.getpid())}, (), ARITHMETIC


def waits_for_the_others(case):
    """The first case cannot finish before every other case has."""
    folder, x = Path(case.axes["folder"]), case.axes["x"]
    deadline = time.monotonic() + GENEROUS_S / 2
    while x == 0 and len(list(folder.iterdir())) < case.axes["others"] and time.monotonic() < deadline:
        time.sleep(0.01)
    (folder / str(x)).touch()
    return {"y": float(x)}, (), ARITHMETIC


def misbehave(case):
    match case.axes["mode"]:
        case "fail":
            return {"y": 1.0}, ("y is too low",), ARITHMETIC
        case "unavailable":
            raise Unavailable("no model for D2")
        case "gives-up":
            raise TimeoutError("the solver exceeded 12 s")
        case "hang":
            time.sleep(GENEROUS_S)
        case "raise":
            raise KeyError("rail")
        case "exit":
            os._exit(3)
        case "killed":
            os.kill(os.getpid(), signal.SIGKILL)
        case "nothing":
            return {}, (), ARITHMETIC
        case "nan":
            return {"y": math.nan}, (), ARITHMETIC
        case "text":
            return {"y": 1.0}, "a bare string", ARITHMETIC
    return {"y": 1.0}, (), ARITHMETIC


def endless_solver(case):
    """Start a transient that would run for hours and record what must be gone afterwards."""
    scratch = Path(tempfile.mkdtemp())
    deck = scratch / "endless.cir"
    deck.write_text("endless\nV1 a 0 sin(0 1 1k)\nR1 a b 1k\nC1 b 0 1u\n.print tran v(b)\n.tran 1u 1000 999 1u\n.end\n")
    solver = subprocess.Popen([shutil.which("ngspice"), "-b", str(deck)], cwd=scratch,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    Path(case.axes["note"]).write_text(json.dumps({"solver": solver.pid, "worker": os.getpid(), "scratch": str(scratch)}))
    solver.wait()
    return {"y": 1.0}, (), ARITHMETIC


def other_solver_for_odd_cases(case):
    solver = {"solver": "arithmetic-2"} if case.axes["x"] % 2 else ARITHMETIC
    return {"y": 1.0}, (), solver


def ended(pid):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.02)
    return False


# Declared cases

def test_product_cases_have_a_fixed_order_and_readable_ids():
    cases = product_cases({"load_ma": [100, 500], "drop_v": [0.5], "corner": ["low", "high"]})
    assert [case.id for case in cases] == [
        "load_ma=100,drop_v=0.5,corner=low", "load_ma=100,drop_v=0.5,corner=high",
        "load_ma=500,drop_v=0.5,corner=low", "load_ma=500,drop_v=0.5,corner=high",
    ]
    assert cases[2].axes == {"load_ma": 500, "drop_v": 0.5, "corner": "low"}


@pytest.mark.parametrize("axes", [
    {}, {"x": []}, {"x": [1, 1]}, {"x": [1, "1"]}, {"x": [math.nan]}, {"x": [True]}, {"x": ["a,b"]}, {"x=y": [1]},
])
def test_ambiguous_or_empty_axes_are_refused(axes):
    with pytest.raises(ValueError):
        product_cases(axes)


@pytest.mark.parametrize("cases", [(), (Case("a", {"x": 1}), Case("a", {"x": 2}))], ids=["empty", "repeated"])
def test_a_matrix_needs_distinct_cases(cases):
    with pytest.raises(ValueError):
        run_matrix(cases, square, workers=1, timeout_s=GENEROUS_S)


# Execution

def test_results_keep_the_declared_order_whatever_finishes_first(tmp_path):
    cases = [Case(f"x={x}", {"x": x, "folder": str(tmp_path), "others": 4}) for x in range(5)]
    finished = []
    report = run_matrix(cases, waits_for_the_others, workers=2, timeout_s=GENEROUS_S,
                        on_result=lambda result: finished.append(result.case.id))
    assert finished[-1] == "x=0"
    assert [result.case.id for result in report.results] == [case.id for case in cases]
    assert report.passed and report.status == "pass" and not report.problems


def test_worker_count_is_bounded():
    cases = product_cases({"x": list(range(8))})
    report = run_matrix(cases, square, workers=2, timeout_s=GENEROUS_S)
    assert report.passed
    assert 1 <= len({result.metrics["pid"] for result in report.results}) <= 2
    for workers in (0, -1, MAX_WORKERS + 1, True, 1.5):
        with pytest.raises(ValueError):
            run_matrix(cases, square, workers=workers, timeout_s=GENEROUS_S)
    for timeout_s in (0, -1.0, math.inf, math.nan):
        with pytest.raises(ValueError):
            run_matrix(cases, square, workers=1, timeout_s=timeout_s)


OUTCOMES = {
    "fail": ("fail", "y is too low"),
    "unavailable": ("unavailable", "no model for D2"),
    "gives-up": ("timeout", "exceeded 12 s"),
    "hang": ("timeout", "1 s"),
    "raise": ("error", "KeyError"),
    "exit": ("error", "exit code 3"),
    "killed": ("error", "SIGKILL"),
    "nothing": ("unavailable", "metric"),
    "nan": ("error", "finite"),
    "text": ("error", "findings"),
}


@pytest.fixture(scope="module")
def troubled():
    """Every way to go wrong, each followed by a good case that must still run."""
    modes = [mode for bad in OUTCOMES for mode in (bad, f"after-{bad}")]
    return run_matrix(product_cases({"mode": modes}), misbehave, workers=3, timeout_s=1.0)


@pytest.mark.parametrize("mode", OUTCOMES)
def test_a_case_without_complete_evidence_fails_the_matrix_by_name(troubled, mode):
    status, reason = OUTCOMES[mode]
    results = {result.case.axes["mode"]: result for result in troubled.results}
    assert results[mode].status == status
    assert reason in results[mode].findings[0]
    assert results[f"after-{mode}"].status == "pass"
    assert not troubled.passed and troubled.status == "fail"
    [problem] = [text for text in troubled.problems if text.startswith(f"mode={mode}:")]
    assert status in problem and reason in problem


@requires_ngspice
def test_the_time_limit_ends_the_solver_and_removes_its_files(tmp_path):
    note = tmp_path / "note.json"
    began = time.monotonic()
    report = run_matrix([Case("endless", {"note": str(note)})], endless_solver, workers=1, timeout_s=2.0)
    assert time.monotonic() - began < GENEROUS_S / 2
    assert report.results[0].status == "timeout"
    started = json.loads(note.read_text())
    assert ended(started["solver"]) and ended(started["worker"])
    assert not Path(started["scratch"]).exists()


@requires_ngspice
def test_an_abandoned_run_leaves_no_solver_behind(tmp_path):
    notes = [tmp_path / name for name in ("first.json", "second.json")]

    def give_up(result):
        raise RuntimeError(result.status)

    with pytest.raises(RuntimeError, match="timeout"):
        run_matrix([Case(note.name, {"note": str(note)}) for note in notes], endless_solver,
                   workers=2, timeout_s=2.0, on_result=give_up)
    started = [json.loads(note.read_text()) for note in notes if note.exists()]
    assert started and all(ended(item["solver"]) for item in started)


# Completeness

CASES = product_cases({"x": [1, 2, 3]})


def passing(case, **changes):
    return CaseResult(**{"case": case, "status": "pass", "metrics": {"y": float(case.axes["x"])}, "findings": (),
                         "elapsed_s": 0.1, "provenance": ARITHMETIC, **changes})


def report_of(*results, **changes):
    return MatrixReport(**{"declared": CASES, "results": results, "worst_is": {"y": "min"}, "identity": {},
                           "uniform": ("solver",), **changes})


@pytest.mark.parametrize(("results", "problem"), [
    ([passing(CASES[0]), passing(CASES[2])], "x=2: not run"),
    ([passing(CASES[0]), passing(CASES[1]), passing(CASES[1]), passing(CASES[2])], "x=2: ran 2 times"),
    ([*map(passing, CASES), passing(Case("x=9", {"x": 9}))], "x=9: not a declared case"),
    ([passing(CASES[0]), passing(Case("x=2", {"x": 5})), passing(CASES[2])], "x=2: ran with other axis values"),
    ([passing(CASES[0]), passing(CASES[1], metrics={"z": 1.0}), passing(CASES[2])], "x=2: y was not measured"),
    ([passing(CASES[0]), passing(CASES[1], provenance={}), passing(CASES[2])], "x=2: solver was not recorded"),
    ([passing(CASES[0]), passing(CASES[1], provenance={"solver": "other"}), passing(CASES[2])], "solver differs"),
], ids=["missing", "duplicate", "unexpected", "changed", "unmeasured", "unrecorded", "mixed"])
def test_incomplete_or_inconsistent_results_never_pass(results, problem):
    report = report_of(*results)
    assert not report.passed
    assert any(text.startswith(problem) for text in report.problems), report.problems
    assert report_of(*map(passing, CASES)).passed


@pytest.mark.parametrize("changes", [
    {"status": "pass", "findings": ("y is too low",)}, {"status": "fail", "findings": ()},
    {"status": "pass", "metrics": {}}, {"status": "maybe"}, {"metrics": {"y": math.inf}},
])
def test_contradictory_results_cannot_be_built(changes):
    with pytest.raises(ValueError):
        passing(CASES[0], **changes)


def test_worst_case_names_the_case_of_each_metric():
    low, middle, high = CASES
    report = report_of(
        passing(low, metrics={"y": 3.0, "peak": 1.0}), passing(middle, metrics={"y": 2.0, "peak": 7.0}),
        passing(high, status="fail", findings=("y",), metrics={"y": 2.0, "peak": 4.0}),
        worst_is={"y": "min", "peak": "max"})
    assert report.worst == {"y": ("x=2", 2.0), "peak": ("x=2", 7.0)}


# Shards

def test_shards_split_the_matrix_and_only_the_whole_can_pass():
    cases = product_cases({"x": list(range(7))})
    parts = [run_matrix(cases, square, workers=2, timeout_s=GENEROUS_S, shard=Shard(index, 3)) for index in (1, 2, 3)]
    assert sorted(result.case.axes["x"] for part in parts for result in part.results) == list(range(7))
    for part in parts:
        assert part.status == "incomplete" and not part.passed
    merged = merge_reports(cases, reversed(parts))
    assert merged.passed
    assert [result.case.id for result in merged.results] == [case.id for case in cases]


def test_merging_reports_what_a_lost_or_repeated_shard_leaves_behind():
    parts = [report_of(*(passing(case) for case in Shard(index, 3).select(CASES)), shard=Shard(index, 3))
             for index in (1, 2, 3)]
    assert merge_reports(CASES, parts).passed
    lost = merge_reports(CASES, parts[:2])
    assert not lost.passed and lost.problems == ("x=3: not run",)
    repeated = merge_reports(CASES, [*parts, parts[0]])
    assert not repeated.passed and repeated.problems == ("x=1: ran 2 times",)


@pytest.mark.parametrize(("changes", "reason"), [
    ({"identity": {"design_sha256": "b"}}, "design_sha256"),
    ({"identity": {}}, "design_sha256"),
    ({"declared": CASES[:2]}, "declared"),
    ({"worst_is": {"y": "max"}}, "worst"),
    ({"results": (passing(CASES[1], provenance={"solver": "arithmetic-2"}),)}, "solver"),
])
def test_merging_refuses_shards_of_different_runs(changes, reason):
    first = report_of(passing(CASES[0]), identity={"design_sha256": "a"}, shard=Shard(1, 3))
    second = replace(report_of(passing(CASES[1]), identity={"design_sha256": "a"}, shard=Shard(2, 3)), **changes)
    with pytest.raises(MergeRefused, match=reason):
        merge_reports(CASES, [first, second])


def test_merging_refuses_a_matrix_other_than_the_declared_one():
    with pytest.raises(MergeRefused, match="declared"):
        merge_reports(product_cases({"x": [1, 2, 3, 4]}), [report_of(*map(passing, CASES))])
    with pytest.raises(MergeRefused):
        merge_reports(CASES, [])


@pytest.mark.parametrize("text", ["0/4", "5/4", "1", "1/0", "a/b", "1/2/3", ""])
def test_impossible_shards_are_refused(text):
    with pytest.raises(ValueError):
        Shard.parse(text)
    assert Shard.parse("2/4") == Shard(2, 4)


def test_a_shard_without_cases_is_refused():
    with pytest.raises(ValueError, match="4/4"):
        run_matrix(CASES, square, workers=1, timeout_s=GENEROUS_S, shard=Shard(4, 4))


# Evidence identity

def test_code_and_solver_identity_are_recorded_without_asking():
    report = run_matrix(CASES, square, workers=1, timeout_s=GENEROUS_S,
                        identity={"design_sha256": "a", "tracecad_sha256": "claimed"})
    assert report.identity["design_sha256"] == "a"
    assert len(report.identity["tracecad_sha256"]) == 64
    for result in report.results:
        assert result.provenance["solver"] == "arithmetic-1"
        assert "Python" in result.provenance["environment"]


def test_different_solvers_in_one_run_fail_it():
    report = run_matrix(CASES, other_solver_for_odd_cases, workers=1, timeout_s=GENEROUS_S)
    assert all(result.status == "pass" for result in report.results)
    assert not report.passed and any("arithmetic-2" in problem for problem in report.problems)


def test_json_is_canonical_and_survives_a_round_trip():
    report = report_of(*map(passing, CASES), identity={"b": "2", "a": "1"}, shard=Shard(1, 1))
    text = report.to_json()
    assert MatrixReport.from_json(text) == report
    assert MatrixReport.from_json(text).to_json() == text
    data = json.loads(text)
    assert data["status"] == "incomplete" and data["worst"]["y"] == {"case": "x=1", "value": 1.0}
    slower = report_of(*(passing(case, elapsed_s=9.0) for case in CASES), identity={"a": "1", "b": "2"}, shard=Shard(1, 1))
    assert slower.to_json() != text and slower.content_sha256 == report.content_sha256
    changed = report_of(*(passing(case, metrics={"y": 0.0}) for case in CASES), shard=Shard(1, 1))
    assert changed.content_sha256 != report.content_sha256


def test_edited_or_truncated_json_is_refused():
    failed = report_of(passing(CASES[0]), passing(CASES[1], status="fail", findings=("y",)), passing(CASES[2]))
    text = failed.to_json()
    data = json.loads(text)
    data["status"], data["problems"] = "pass", []
    edited = json.dumps(data, indent=1, sort_keys=True) + "\n"
    data = json.loads(text)
    data["report"]["results"][1].update(status="pass", findings=[])
    relabelled = json.dumps(data, indent=1, sort_keys=True) + "\n"
    for broken in (edited, relabelled, text[:-20], "{}", "[]", text.replace("trace-case-matrix/1", "trace-case-matrix/9")):
        with pytest.raises(ValueError):
            MatrixReport.from_json(broken)


# Command line

def gate(evaluate=square, axes=None, **identity):
    return Gate(title="Squares", cases=product_cases(axes or {"x": [1, 2, 3, 4]}), evaluate=evaluate,
                timeout_s=GENEROUS_S, worst_is={"y": "min"}, identity=lambda: identity)


def test_command_line_runs_shards_and_merges_them(tmp_path, capsys):
    whole = tmp_path / "whole.json"
    assert gate().main(["--workers", "2", "--out", str(whole)]) == 0
    assert MatrixReport.from_json(whole.read_text()).passed
    assert "PASS" in capsys.readouterr().out
    parts = [tmp_path / f"{index}.json" for index in (1, 2)]
    for index, part in enumerate(parts, 1):
        assert gate().main(["--workers", "1", "--shard", f"{index}/2", "--out", str(part)]) == 0
        assert MatrixReport.from_json(part.read_text()).status == "incomplete"
    capsys.readouterr()
    merged = tmp_path / "merged.json"
    assert gate().main(["--merge", *map(str, parts), "--out", str(merged)]) == 0
    assert MatrixReport.from_json(merged.read_text()).passed
    assert gate().main(["--merge", str(parts[0])]) == 1
    assert "x=2: not run" in capsys.readouterr().out


def test_command_line_fails_on_a_failing_case_and_on_refused_merges(tmp_path, capsys):
    assert gate(misbehave, {"mode": ["fail", "ok"]}).main(["--workers", "1", "--shard", "1/2"]) == 1
    assert "y is too low" in capsys.readouterr().out
    parts = [tmp_path / f"{name}.json" for name in ("old", "new")]
    for index, part in enumerate(parts, 1):
        gate(revision=part.stem).main(["--workers", "1", "--shard", f"{index}/2", "--out", str(part)])
    with pytest.raises(SystemExit) as refused:
        gate().main(["--merge", *map(str, parts)])
    assert refused.value.code == 2
    assert "revision" in capsys.readouterr().err


# A real supply transfer without any garage part: two 24 V supplies, OR-ing diodes and a hold-up capacitor

MAIN_V, SOURCE_OHM, SATURATION_A = 24.0, 0.5, 1e-9
THERMAL_V = 8.617333262e-5 * 300.15  # 27 °C, the solver's default temperature.
LOSS_S, RUN_S, REQUIRED_BUS_V = 5e-3, 40e-3, 19.0
HOLD_UP = {"gap_ms": [5, 10], "hold_uf": [1000, 2200], "load_ohm": [100, 220]}


def hold_up_design(axes):
    """The main supply disappears, and the second one arrives gap_ms later."""
    returns = LOSS_S + axes["gap_ms"] * 1e-3
    parts = [("DA", "", "MAIN", "BUS"), ("DB", "", "SPARE", "BUS"),
             ("CH", f"{axes['hold_uf']}uF", "BUS", "RTN"), ("RL", str(axes["load_ohm"]), "BUS", "RTN")]
    diode = {"model": "diode", "pin_map": {"a": "1", "k": "2"}, "parameters": {"is": SATURATION_A, "n": 1.0}}
    passive = {"p": "1", "n": "2"}
    supply = {"kind": "pwl", "resistance_ohm": SOURCE_OHM}
    # A source that delivers current absorbs a negative one.
    delivering = {"minimum": -MAIN_V / axes["load_ohm"], "maximum": -0.9 * MAIN_V / axes["load_ohm"]}
    bench = {
        # The default tolerance starts the bus 32 mV low, and charging it adds to the measured current.
        "id": "gap", "analysis": "tran", "duration_s": RUN_S, "step_s": 2e-5, "solver": {"reltol": 1e-6},
        "sources": [{"id": "main", "net": "MAIN", "value": MAIN_V, **supply,
                     "points": [[0.0, MAIN_V], [LOSS_S, MAIN_V], [LOSS_S + 1e-6, 0.0], [RUN_S, 0.0]]},
                    {"id": "spare", "net": "SPARE", "value": 0.0, **supply,
                     "points": [[0.0, 0.0], [returns, 0.0], [returns + 1e-6, MAIN_V], [returns + 1.0, MAIN_V]]}],
        "probes": [{"id": "bus", "kind": "voltage", "net": "BUS"},
                   {"id": "main-a", "kind": "current", "source": "main"}, {"id": "spare-a", "kind": "current", "source": "spare"}],
        "assertions": [
            {"id": "bus-minimum", "requirement": "hold-up", "probe": "bus", "metric": "min", "minimum": REQUIRED_BUS_V},
            {"id": "main-before", "requirement": "transfer", "probe": "main-a", "metric": "mean", "stop": LOSS_S, **delivering},
            {"id": "spare-after", "requirement": "transfer", "probe": "spare-a", "metric": "mean", "start": RUN_S - 5e-3,
             **delivering},
            {"id": "main-after", "requirement": "transfer", "probe": "main-a", "metric": "peak_abs", "start": LOSS_S + 1e-4,
             "maximum": 1e-3},
        ],
    }
    return {
        "components": [{"ref": ref, "value": value, "pins": {"1": first, "2": second}} for ref, value, first, second in parts],
        "simulation_spec": {
            "version": 1, "ground": "RTN", "testbenches": [bench],
            "requirements": {"hold-up": "The bus stays above the converter's dropout while the supplies change over",
                             "transfer": "The main supply carries the load before its loss, the spare one afterwards"},
            "bindings": {"DA": diode, "DB": diode, "CH": {"model": "capacitor", "pin_map": passive},
                         "RL": {"model": "resistor", "pin_map": passive}},
        },
    }


def hold_up(case):
    design = hold_up_design(case.axes)
    [bench] = design["simulation_spec"]["testbenches"]
    if case.axes.get("spare_diode") == "unbound":
        del design["simulation_spec"]["bindings"]["DB"]
    if case.axes.get("assertions") == "unmeasurable":
        bench["assertions"].append({"id": "heating", "requirement": "hold-up", "probe": "bus", "metric": "max",
                                    "maximum": 100.0, "effect": "self_heating"})
    if case.axes.get("assertions") == "none":
        bench["assertions"] = []
    return solve_case(design, {"bench": "gap"})


def closed_form_minimum(axes):
    """Settle on the main supply, then discharge into the load alone until the spare arrives."""
    settled = MAIN_V
    for _ in range(60):
        current = settled / axes["load_ohm"]
        settled = MAIN_V - SOURCE_OHM * current - THERMAL_V * math.log(current / SATURATION_A + 1)
    return settled * math.exp(-axes["gap_ms"] * 1e-3 / (axes["load_ohm"] * axes["hold_uf"] * 1e-6))


@requires_ngspice
def test_hold_up_matrix_agrees_with_the_closed_form():
    report = run_matrix(product_cases(HOLD_UP), hold_up, workers=2, timeout_s=GENEROUS_S,
                        worst_is={"bus-minimum": "min", "bus-minimum.margin": "min", "main-after": "max"})
    assert report.passed, report.problems
    for result in report.results:
        assert result.metrics["bus-minimum"] == pytest.approx(closed_form_minimum(result.case.axes), abs=1e-3)
        assert result.provenance["solver"].startswith("ngspice-")
    worst = min(product_cases(HOLD_UP), key=lambda case: closed_form_minimum(case.axes))
    assert report.worst["bus-minimum"].case == report.worst["bus-minimum.margin"].case == worst.id
    direct = service.run(hold_up_design(report.results[0].case.axes), {"bench": "gap"})
    assert report.results[0].provenance["waveform_sha256"] == direct["waveform_sha256"]
    assert report.results[0].provenance["compiled_sha256"] == direct["compiled_sha256"]


@requires_ngspice
def test_a_bus_that_only_coasts_on_its_capacitor_is_not_a_transfer():
    beyond_the_run = 100
    absent = Case("no spare", {"gap_ms": beyond_the_run, "hold_uf": 2200, "load_ohm": 220})
    [result] = run_matrix([absent], hold_up, workers=1, timeout_s=GENEROUS_S).results
    assert result.metrics["bus-minimum"] > REQUIRED_BUS_V
    assert result.status == "fail"
    assert {finding.partition(":")[0] for finding in result.findings} == {"spare-after"}


@requires_ngspice
def test_a_bench_that_does_not_measure_everything_cannot_pass():
    axes = product_cases(HOLD_UP)[0].axes
    cases = [Case(kind, {**axes, "assertions": kind}) for kind in ("complete", "unmeasurable", "none")]
    results = run_matrix(cases, hold_up, workers=2, timeout_s=GENEROUS_S).results
    assert [result.status for result in results] == ["pass", "fail", "unavailable"]
    [finding] = results[1].findings
    assert finding.startswith("heating:")


@requires_ngspice
def test_hold_up_matrix_fails_on_too_little_storage_and_on_a_missing_model():
    weak = product_cases({**HOLD_UP, "hold_uf": [470]})
    unbound = Case("spare diode without a model", {**weak[0].axes, "spare_diode": "unbound"})
    report = run_matrix([*weak, unbound], hold_up, workers=2, timeout_s=GENEROUS_S)
    expected = ["pass" if closed_form_minimum(case.axes) >= REQUIRED_BUS_V else "fail" for case in weak]
    assert expected == ["pass", "pass", "fail", "pass"]
    assert [result.status for result in report.results] == [*expected, "unavailable"]
    assert "bus-minimum" in report.results[2].findings[0] and "19" in report.results[2].findings[0]
    assert "DB" in report.results[-1].findings[0]
    assert not report.passed and len(report.problems) == 2
