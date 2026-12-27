"""A case matrix passes on complete evidence only; anything else fails for a named reason."""

import ctypes
import hashlib
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections import OrderedDict
from contextlib import suppress
from dataclasses import replace
from functools import partial
from operator import itemgetter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel, Field

from tracecad.circuits.garage import transfer as garage_transfer
from tracecad.sim import service, supervision
from tracecad.sim.matrix import (
    MAX_WORKERS,
    SCHEMA,
    Case,
    CaseResult,
    Gate,
    MatrixReport,
    MergeRefused,
    Shard,
    Unavailable,
    matrix_identity,
    merge_reports,
    product_cases,
    run_matrix,
    solve_case,
)

requires_ngspice = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
ROOT = Path(__file__).resolve().parents[1]
ARITHMETIC = {"solver": "arithmetic-1"}
GENEROUS_S = 60.0
OVERRUN_LIMIT_S = 8.0  # Leaves time to start the solver even if the machine stands still for 5 s.


def square(case):
    return {"y": float(case.axes["x"] ** 2), "pid": float(os.getpid())}, (), ARITHMETIC


def nap(case):
    time.sleep(case.axes["sleep_s"])
    if "note" in case.axes:
        Path(case.axes["note"]).write_text("true")
    return {"y": 1.0}, (), ARITHMETIC


def waits_for_the_others(case):
    """The first case cannot finish before the result of every other case has been noted."""
    noted, x = Path(case.axes["noted"]), case.axes["x"]
    deadline = time.monotonic() + GENEROUS_S / 2
    while x == 0 and len(list(noted.iterdir())) < case.axes["others"] and time.monotonic() < deadline:
        time.sleep(0.01)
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
        case "flag":
            return {"y": True}, (), ARITHMETIC
        case "number-text":
            return {"y": "1.0"}, (), ARITHMETIC
    return {"y": 1.0}, (), ARITHMETIC


def endless_solver(case):
    """Start a transient that would run for hours and record what must be gone afterwards."""
    scratch = Path(tempfile.mkdtemp())
    deck = scratch / "endless.cir"
    deck.write_text("endless\nV1 a 0 sin(0 1 1k)\nR1 a b 1k\nC1 b 0 1u\n.print tran v(b)\n.tran 1u 1000 999 1u\n.end\n")
    solver = subprocess.Popen([shutil.which("ngspice"), "-b", str(deck)], cwd=scratch,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    Path(case.axes["note"]).write_text(json.dumps({"solver": solver.pid, "worker": os.getpid(), "scratch": str(scratch)}))
    ctypes.PyDLL(None).sleep(case.axes.get("holds_lock_s", 0))
    solver.wait()
    return {"y": 1.0}, (), ARITHMETIC


def return_before_a_pause(case):
    """Finish at once, but let the supervisor stall as soon as it takes over, like a preempted process."""
    def stall(frame, event, _):
        if frame.f_code.co_filename == supervision.__file__:
            sys.settrace(None)
            time.sleep(0.5)

    sys.settrace(stall)
    return {"y": 1.0}, (), ARITHMETIC


def quick_or_endless(case):
    return endless_solver(case) if "note" in case.axes else ({"y": 1.0}, (), ARITHMETIC)


def hold_the_interpreter(case):
    """Block inside a C function that keeps the interpreter lock, so that no other thread can run."""
    ctypes.PyDLL(None).sleep(int(GENEROUS_S))
    return {"y": 1.0}, (), ARITHMETIC


def scaled(factor, case):
    return {"y": factor * case.axes["x"]}, (), ARITHMETIC


class Setting(BaseModel):
    volts: float
    note: str = Field(default="", exclude=True)


class Rating(Setting):
    """Reads like a setting."""


def scaled_by(factor):
    return lambda case: scaled(factor, case)


def other_solver_for_odd_cases(case):
    solver = {"solver": "arithmetic-2"} if case.axes["x"] % 2 else ARITHMETIC
    return {"y": 1.0}, (), solver


def read_when_written(note):
    deadline = time.monotonic() + GENEROUS_S / 2
    while time.monotonic() < deadline:
        if note.exists() and (text := note.read_text()):
            return json.loads(text)
        time.sleep(0.02)
    raise AssertionError(f"{note.name} was never written")


def ended(pid):
    """Wait for a process to end. One that does not is killed, because nothing else would."""
    deadline = time.monotonic() + GENEROUS_S / 2
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.02)
    with suppress(ProcessLookupError):
        os.kill(pid, signal.SIGKILL)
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
    cases = [Case(f"x={x}", {"x": x, "noted": str(tmp_path), "others": 4}) for x in range(5)]
    finished = []

    def note(result):
        finished.append(result.case.id)
        (tmp_path / result.case.id).touch()

    report = run_matrix(cases, waits_for_the_others, workers=2, timeout_s=GENEROUS_S, on_result=note)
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
    "flag": ("error", "number"),
    "number-text": ("error", "number"),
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
def test_the_time_limit_ends_the_solver_and_removes_its_files(tmp_path, monkeypatch):
    monkeypatch.setattr(supervision, "_GUARD_GRACE_S", GENEROUS_S / 2)
    note = tmp_path / "note.json"
    began = time.monotonic()
    report = run_matrix([Case("endless", {"note": str(note)})], endless_solver, workers=1, timeout_s=OVERRUN_LIMIT_S)
    assert time.monotonic() - began < GENEROUS_S / 2
    assert report.results[0].status == "timeout"
    started = json.loads(note.read_text())
    assert [ended(started["solver"]), ended(started["worker"])] == [True, True]
    assert not Path(started["scratch"]).exists()


@requires_ngspice
def test_an_abandoned_run_leaves_nothing_behind(tmp_path):
    note = tmp_path / "note.json"

    def give_up(result):
        read_when_written(note)
        raise RuntimeError(result.case.id)

    with pytest.raises(RuntimeError, match="quick"):
        run_matrix([Case("endless", {"note": str(note)}), Case("quick", {})], quick_or_endless,
                   workers=2, timeout_s=GENEROUS_S, on_result=give_up)
    started = json.loads(note.read_text())
    assert [ended(started["solver"]), ended(started["worker"])] == [True, True]
    assert not Path(started["scratch"]).exists()


@requires_ngspice
@pytest.mark.parametrize("holds_lock_s", [0, 2])
def test_the_solver_ends_with_a_killed_coordinator(tmp_path, holds_lock_s):
    """At once, or as soon as C code gives back the interpreter lock that the guard needs."""
    note, script = tmp_path / "note.json", tmp_path / "coordinator.py"
    script.write_text(f"""
from test_sim_matrix import Case, endless_solver, run_matrix
if __name__ == "__main__":
    run_matrix([Case("endless", {{"note": {str(note)!r}, "holds_lock_s": {holds_lock_s}}})], endless_solver, workers=1, timeout_s=600.0)
""")
    coordinator = subprocess.Popen([sys.executable, script], env={**os.environ, "PYTHONPATH": f"{ROOT}:{ROOT / 'tests'}"})
    try:
        started = read_when_written(note)
    finally:
        coordinator.kill()
        coordinator.wait()
    assert [ended(started["solver"]), ended(started["worker"])] == [True, True]
    assert not Path(started["scratch"]).exists()


@requires_ngspice
def test_a_blocked_listener_does_not_delay_the_time_limit(tmp_path):
    note, ended_while_blocked = tmp_path / "note.json", []

    def block(result):
        if result.case.id == "quick":
            ended_while_blocked.append(ended(read_when_written(note)["solver"]))

    cases = [Case("endless", {"note": str(note)}), Case("quick", {})]
    report = run_matrix(cases, quick_or_endless, workers=2, timeout_s=OVERRUN_LIMIT_S, on_result=block)
    assert ended_while_blocked == [True]
    assert report.results[0].status == "timeout"
    assert OVERRUN_LIMIT_S <= report.results[0].elapsed_s < GENEROUS_S / 2


def test_a_case_that_needs_longer_than_its_limit_never_passes():
    """This one ends before any guard looks at the clock again."""
    [late] = run_matrix([Case("late", {"sleep_s": 0.012})], nap, workers=1, timeout_s=0.01).results
    assert late.status == "timeout" and late.elapsed_s > 0.01


def test_a_pause_after_the_evaluation_does_not_count_as_its_time(monkeypatch):
    monkeypatch.setattr(supervision, "_GUARD_GRACE_S", GENEROUS_S / 2)
    [result] = run_matrix([Case("stalled", {})], return_before_a_pause, workers=1, timeout_s=0.1).results
    assert result.status == "pass" and result.elapsed_s < 0.1, result


def test_a_case_in_time_counts_however_late_its_result_is_read(tmp_path, monkeypatch):
    """The listener of the first case returns long after every deadline of the second, which has ended in time."""
    note, delay = tmp_path / "note.json", [0.0]
    monkeypatch.setattr(supervision, "time", SimpleNamespace(monotonic=lambda: time.monotonic() + delay[0]))

    def block(result):
        if result.case.id == "first":
            read_when_written(note)
            time.sleep(0.5)
            delay[0] = 1e6

    cases = [Case("first", {"sleep_s": 0.0}), Case("second", {"sleep_s": 0.5, "note": str(note)})]
    report = run_matrix(cases, nap, workers=2, timeout_s=GENEROUS_S, on_result=block)
    assert [result.status for result in report.results] == ["pass", "pass"], report.problems


@pytest.mark.parametrize(("evaluate", "start_limit_s"), [(hold_the_interpreter, GENEROUS_S), (square, 0.01)], ids=["stuck", "slow-start"])
def test_a_worker_that_does_not_answer_is_ended_without_a_verdict_on_time(monkeypatch, evaluate, start_limit_s):
    monkeypatch.setattr(supervision, "_START_LIMIT_S", start_limit_s)
    [result] = run_matrix(product_cases({"x": [1]}), evaluate, workers=1, timeout_s=0.5).results
    assert result.status == "error" and "no answer" in result.findings[0]
    assert result.elapsed_s < GENEROUS_S / 2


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
    ([passing(CASES[0]), passing(CASES[1], provenance={"solver": ""}), passing(CASES[2])], "x=2: solver was not recorded"),
    ([passing(CASES[0]), passing(CASES[1], provenance={"solver": "other"}), passing(CASES[2])], "solver differs"),
], ids=["missing", "duplicate", "unexpected", "changed", "unmeasured", "unrecorded", "empty", "mixed"])
def test_incomplete_or_inconsistent_results_never_pass(results, problem):
    report = report_of(*results)
    assert not report.passed
    assert any(text.startswith(problem) for text in report.problems), report.problems
    assert report_of(*map(passing, CASES)).passed


@pytest.mark.parametrize("changes", [
    {"status": "pass", "findings": ("y is too low",)}, {"status": "fail", "findings": ()},
    {"status": "pass", "metrics": {}}, {"status": "maybe"}, {"metrics": {"y": math.inf}}, {"metrics": {"y": True}},
    {"metrics": {"y": "1.0"}},
])
def test_contradictory_results_cannot_be_built(changes):
    with pytest.raises((TypeError, ValueError)):
        passing(CASES[0], **changes)


@pytest.mark.parametrize("declared", [(), (CASES[0], CASES[0])], ids=["empty", "repeated"])
def test_a_report_needs_distinct_declared_cases(declared):
    with pytest.raises(ValueError):
        report_of(declared=declared)


def test_required_provenance_must_be_recorded_and_belong_to_the_case():
    decks = {case.id: {"deck_sha256": (f"deck of {case.id}", f"retried deck of {case.id}")} for case in CASES}

    def with_decks(*names):
        results = [passing(case, provenance={**ARITHMETIC, "deck_sha256": name} if name else ARITHMETIC)
                   for case, name in zip(CASES, names, strict=True)]
        return report_of(*results, recorded=("deck_sha256",), expected=decks)

    assert with_decks("deck of x=1", "retried deck of x=2", "deck of x=3").passed
    assert with_decks("deck of x=1", "deck of x=3", "deck of x=3").problems == ("x=2: deck_sha256 belongs to other inputs",)
    assert with_decks("deck of x=1", None, "deck of x=3").problems[0] == "x=2: deck_sha256 was not recorded"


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


RULES = {"worst_is": {"y": "min"}}


def third(index, *cases, **changes):
    shard = Shard(index, 3)
    return report_of(*map(passing, cases or shard.select(CASES)), shard=shard, **changes)


def test_merging_names_the_cases_of_a_lost_shard():
    assert merge_reports(CASES, [third(1), third(2), third(3)], **RULES).passed
    lost = merge_reports(CASES, [third(1), third(2)], **RULES)
    assert lost.status == "fail" and lost.problems == ("x=3: not run",)


@pytest.mark.parametrize(("reports", "reason"), [
    ([third(1), third(2), third(3), third(1)], "1/3 was reported 2 times"),
    ([third(3, *CASES[:2]), third(3, CASES[2])], "3/3"),
    ([third(1, *CASES[:2]), third(2), third(3)], "x=2"),
    ([third(1), report_of(passing(CASES[1]), shard=Shard(2, 2))], "differently"),
    ([report_of(*map(passing, CASES)), third(1)], "whole"),
    ([], "nothing"),
], ids=["repeated", "mislabelled", "foreign", "unequal", "whole", "none"])
def test_merging_requires_one_report_per_shard_with_its_own_cases(reports, reason):
    with pytest.raises(MergeRefused, match=reason):
        merge_reports(CASES, reports, **RULES)


@pytest.mark.parametrize(("changes", "reason"), [
    ({"identity": {"design_sha256": "b"}}, "design_sha256"),
    ({"identity": {}}, "design_sha256"),
    ({"declared": CASES[:2]}, "declared"),
    ({"worst_is": {"y": "max"}}, "worst"),
    ({"uniform": ()}, "uniform"),
    ({"recorded": ("deck_sha256",)}, "recorded"),
    ({"expected": {"x=1": {"deck_sha256": ("a",)}}}, "expected"),
    ({"results": (passing(CASES[1], provenance={"solver": "arithmetic-2"}),)}, "solver"),
])
def test_merging_refuses_shards_of_different_runs(changes, reason):
    first = third(1, identity={"design_sha256": "a"})
    second = replace(third(2, identity={"design_sha256": "a"}), **changes)
    with pytest.raises(MergeRefused, match=reason):
        merge_reports(CASES, [first, second], **RULES)


def test_merging_follows_the_rules_of_the_merging_side_only():
    lax = [third(index, worst_is={}, uniform=()) for index in (1, 2, 3)]
    with pytest.raises(MergeRefused, match="worst"):
        merge_reports(CASES, lax, **RULES)
    with pytest.raises(MergeRefused, match="worst"):
        merge_reports(CASES, [third(1), third(2), third(3)])
    unmeasured = [replace(third(index), results=tuple(passing(case, metrics={"other": 1.0}, provenance={})
                                                      for case in Shard(index, 3).select(CASES))) for index in (1, 2, 3)]
    merged = merge_reports(CASES, unmeasured, **RULES)
    assert merged.status == "fail"
    assert {"x=2: y was not measured", "x=2: solver was not recorded"} <= set(merged.problems)


def test_merging_refuses_a_matrix_other_than_the_declared_one():
    with pytest.raises(MergeRefused, match="declared"):
        merge_reports(product_cases({"x": [1, 2, 3, 4]}), [report_of(*map(passing, CASES))], **RULES)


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
    report = run_matrix(CASES, square, workers=1, timeout_s=GENEROUS_S, identity={"design_sha256": "a"})
    with pytest.raises(ValueError, match="tracecad_sha256"):
        run_matrix(CASES, square, workers=1, timeout_s=GENEROUS_S, identity={"tracecad_sha256": "claimed"})
    assert report.identity["design_sha256"] == "a"
    assert len(report.identity["tracecad_sha256"]) == 64
    assert report.identity["evaluator"] == "test_sim_matrix.py:square"
    assert report.identity["evaluator_sha256"] == hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    assert report.identity["lock_sha256"] == hashlib.sha256((ROOT / "uv.lock").read_bytes()).hexdigest()
    for result in report.results:
        assert result.provenance["solver"] == "arithmetic-1"
        assert "Python" in result.provenance["environment"]


def test_evaluators_with_different_bound_values_do_not_make_one_run():
    parts = [run_matrix(CASES, partial(scaled, factor), workers=1, timeout_s=GENEROUS_S, shard=Shard(index, 2))
             for index, factor in enumerate((1.0, 2.0), 1)]
    with pytest.raises(MergeRefused, match="bound"):
        merge_reports(CASES, parts)


def test_the_identity_tells_every_bound_value_apart():
    bound = [partial(scaled, *args, **extra) for args, extra in (
        ((1,), {}), ((1.0,), {}), ((True,), {}), (("1",), {}), (([1],), {}), (({"volts": 1.0},), {}), ((Setting(volts=1.0),), {}),
        ((Setting(volts=2.0),), {}), ((Rating(volts=1.0),), {}), (("a", 1), {}), (("a",), {"a": 1}), ((), {"factor": 1}), ((), {"factor": 2}),
        (({"a": 1, "b": 2},), {}), (({"b": 2, "a": 1},), {}), (([{"a": 1, "b": 2}],), {}), (([{"b": 2, "a": 1}],), {}),
        ((Anything(value={"a": 1, "b": 2}),), {}), ((Anything(value={"b": 2, "a": 1}),), {}),
        ((), {"a": 1, "b": 2}), ((), {"b": 2, "a": 1}))]
    assert len({json.dumps(matrix_identity(evaluate)) for evaluate in (scaled, *bound)}) == len(bound) + 1
    assert matrix_identity(partial(scaled, {"a": 1, "b": 2})) == matrix_identity(partial(partial(scaled), {"a": 1, "b": 2}))
    assert matrix_identity(partial(scaled))["evaluator"] == "test_sim_matrix.py:scaled"


class Volts(float):
    """Equal to a float in every comparison and in JSON."""


class Anything(BaseModel):
    value: Any


@pytest.mark.parametrize("value", [
    object(), (1, 2), {1: 2}, {1, 2}, math.nan, [Setting(volts=1.0)], Setting(volts=1.0, note="a"),
    Volts(1.0), {"a": [Volts(1.0)]}, {"a": OrderedDict(b=1)}, [signal.SIGTERM], Anything(value=Volts(1.0))])
def test_a_bound_value_that_cannot_be_identified_needs_a_stated_fact(value):
    with pytest.raises(ValueError, match="bound"):
        matrix_identity(partial(scaled, value))
    assert matrix_identity(partial(scaled, value), {"bound": "a"}) != matrix_identity(partial(scaled, value), {"bound": "b"})


@pytest.mark.parametrize("evaluate", [print, itemgetter("x"), Setting(volts=1.0).model_dump, scaled_by(2.0)])
def test_only_functions_without_hidden_values_can_be_identified(evaluate):
    with pytest.raises(ValueError, match="function"):
        matrix_identity(evaluate)


def test_a_gate_with_an_outside_evaluator_must_name_its_inputs():
    with pytest.raises(ValueError, match="identity"):
        Gate(title="Squares", cases=CASES, evaluate=square, timeout_s=GENEROUS_S)
    inside = Gate(title="Inside", cases=garage_transfer.CASES, evaluate=garage_transfer.evaluate, timeout_s=GENEROUS_S)
    assert inside.identity() == {}


def test_different_solvers_in_one_run_fail_it():
    report = run_matrix(CASES, other_solver_for_odd_cases, workers=1, timeout_s=GENEROUS_S)
    assert all(result.status == "pass" for result in report.results)
    assert not report.passed and any("arithmetic-2" in problem for problem in report.problems)


def test_json_is_canonical_and_survives_a_round_trip():
    report = report_of(*map(passing, CASES), identity={"b": "2", "a": "1"}, shard=Shard(1, 1), recorded=("solver",),
                       expected={"x=1": {"solver": ("arithmetic-1", "arithmetic-2")}})
    text = report.to_json()
    assert MatrixReport.from_json(text) == report
    assert MatrixReport.from_json(text).to_json() == text
    data = json.loads(text)
    assert data["status"] == "incomplete" and data["worst"]["y"] == {"case": "x=1", "value": 1.0}
    slower = replace(report, results=tuple(passing(case, elapsed_s=9.0) for case in CASES), identity={"a": "1", "b": "2"})
    assert slower.to_json() != text and slower.content_sha256 == report.content_sha256
    changed = report_of(*(passing(case, metrics={"y": 0.0}) for case in CASES), shard=Shard(1, 1))
    assert changed.content_sha256 != report.content_sha256


def test_a_failing_report_survives_the_round_trip_too():
    """Its problems must not depend on the order in which metrics and provenance were declared."""
    bare = [passing(case, metrics={"other": 1.0}, provenance={}) for case in CASES]
    expected = {case.id: {"waveform": ("a",), "deck": ("b",)} for case in CASES}
    report = report_of(*bare, worst_is={"y": "min", "peak": "max", "at": "max"}, expected=expected)
    assert len(report.problems) == 6 * len(CASES)
    assert MatrixReport.from_json(report.to_json()) == report


def test_edited_or_truncated_json_is_refused():
    failed = report_of(passing(CASES[0]), passing(CASES[1], status="fail", findings=("y",)), passing(CASES[2]))
    text = failed.to_json()
    data = json.loads(text)
    data["status"], data["problems"] = "pass", []
    edited = json.dumps(data, indent=1, sort_keys=True) + "\n"
    data = json.loads(text)
    data["report"]["results"][1].update(status="pass", findings=[])
    relabelled = json.dumps(data, indent=1, sort_keys=True) + "\n"
    for broken in (edited, relabelled, text[:-20], "{}", "[]", text.replace(SCHEMA, "trace-case-matrix/1")):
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


def test_command_line_binds_every_part_to_the_stated_facts(tmp_path, capsys):
    parts = [tmp_path / f"{index}.json" for index in (1, 2)]
    for index, (part, commit) in enumerate(zip(parts, ("abc", "abc"), strict=True), 1):
        assert gate().main(["--shard", f"{index}/2", "--out", str(part), "--identity", f"commit={commit}", "--identity", "run=7"]) == 0
    assert MatrixReport.from_json(parts[0].read_text()).identity["commit"] == "abc"
    merge = ["--merge", *map(str, parts), "--identity", "run=7"]
    assert gate().main([*merge, "--identity", "commit=abc"]) == 0
    for facts in (["--identity", "commit=def"], [], ["--identity", "commit"], ["--identity", "tracecad_sha256=abc"]):
        with pytest.raises(SystemExit) as refused:
            gate().main([*merge, *facts])
        assert refused.value.code == 2
    capsys.readouterr()


def test_command_line_judges_parts_by_its_own_rules(tmp_path, capsys):
    strict = replace(gate(), recorded=("deck_sha256",), expected=lambda case: {"deck_sha256": [f"deck of {case.id}"]})
    assert strict.main(["--workers", "1"]) == 1
    assert "x=1: deck_sha256 was not recorded" in capsys.readouterr().out
    lax = tmp_path / "lax.json"
    assert gate().main(["--out", str(lax)]) == 0
    with pytest.raises(SystemExit) as refused:
        strict.main(["--merge", str(lax)])
    assert refused.value.code == 2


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
        version, build = result.provenance["solver"].split()
        assert version.startswith("ngspice-")
        assert build == hashlib.sha256(Path(shutil.which("ngspice")).read_bytes()).hexdigest()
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
