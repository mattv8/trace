import shutil
import sys
from types import ModuleType

import pytest
from test_cosim import fault_declaration, pulse, trace
from test_evidence import record
from test_lab_stimulus import PROJECT, refuse_cli, run_cli, store_trace, write_record

from tracecad import evidence, lab_results
from tracecad.cli import example
from tracecad.store import Store


@pytest.fixture
def fault_store(tmp_path):
    store = Store(tmp_path)
    head = store.save(example(PROJECT), None)
    value = trace(pulse())
    declared, scenario = fault_declaration(value)
    sha = store_trace(store, value)
    data = record("emulated-peripheral", "fixture", [scenario.id], "shape")
    data["scenarios"] = [scenario.model_dump()]
    data["interventions"] = [item.model_dump() for item in declared.interventions]
    write_record(store, evidence.FirmwareEvidence.model_validate(data).model_dump_json(by_alias=True))
    return store, head, sha


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_fault_cli_runs_recorded_pads_through_solver(fault_store, monkeypatch, capsys):
    store, _, sha = fault_store
    report = run_cli(monkeypatch, capsys, store, "--pin-trace", sha, "--fault-case", "A6-pro",
                     "--settings", "{}")
    assert report["status"] == "simulated", report["limitations"]
    assert report["fault"]["action_ns"] == 625_000_000
    assert report["qualifying"] is False
    assert report["stimulus"]["sha256"] == sha
    assert report["engine"] == "ngspice"
    summary = lab_results.list_results(store, PROJECT)[0]
    assert summary["source"] == "cli"
    assert summary["fault_case"] == "A6-pro"
    assert summary["stimulus_sha256"] == sha


def test_fault_cli_dispatches_and_stores_result(fault_store, monkeypatch, capsys):
    store, head, sha = fault_store
    calls = []

    def solve(design, settings, timeline):
        calls.append((design, settings, timeline))
        return {"status": "simulated", "engine": "controlled", "axis": "ms", "x": [], "traces": [],
                "events": [], "checks": [], "limitations": []}

    module = ModuleType("tracecad.circuits.garage.fault_replay")
    module.run_fault = solve
    monkeypatch.setitem(sys.modules, module.__name__, module)
    report = run_cli(monkeypatch, capsys, store, "--pin-trace", sha, "--fault-case", "A6-pro",
                     "--settings", "{}")
    assert report["revision"] == head["revision"]
    assert calls[0][1]["scenario"] == "door"
    assert calls[0][1]["fault"] == "none"
    assert calls[0][2].action_ns == 625_000_000
    assert report["stimulus"]["sha256"] == sha
    assert report["fault_case"] == "A6-pro"
    assert "capture" not in report
    assert any("qualif" in item.lower() for item in report["limitations"])
    assert lab_results.list_results(store, PROJECT)[0]["source"] == "cli"


@pytest.mark.parametrize("args", [
    ("--fault-case", "A6-pro"),
    ("--fault-case", "A6-pro", "--pin-trace", "f" * 64),
])
def test_fault_cli_requires_trace_and_settings(fault_store, monkeypatch, capsys, args):
    store, _, _ = fault_store
    assert "requires --pin-trace and --settings" in refuse_cli(monkeypatch, capsys, store, *args)


@pytest.mark.parametrize("settings", ['{"scenario":"light"}', '{"fault":"open_led"}'])
def test_fault_cli_refuses_mixed_settings(fault_store, monkeypatch, capsys, settings):
    store, _, sha = fault_store
    report = run_cli(monkeypatch, capsys, store, "--pin-trace", sha, "--fault-case", "A6-pro",
                     "--settings", settings)
    assert report["status"] == "unavailable"
    assert "capture" not in report


def test_fault_cli_rejects_wrong_case(fault_store, monkeypatch, capsys):
    store, _, sha = fault_store
    assert "missing" in refuse_cli(monkeypatch, capsys, store, "--pin-trace", sha,
                                   "--fault-case", "A8", "--settings", "{}")


def test_fault_cli_rejects_duplicate_settings(fault_store, monkeypatch, capsys):
    store, _, sha = fault_store
    assert "duplicate" in refuse_cli(monkeypatch, capsys, store, "--pin-trace", sha,
                                     "--fault-case", "A6-pro",
                                     "--settings", '{"scenario":"light","scenario":"door"}')


@pytest.mark.parametrize("raises", [True, False])
def test_fault_backend_failure_does_not_fall_back(fault_store, monkeypatch, capsys, raises):
    store, _, sha = fault_store
    module = ModuleType("tracecad.circuits.garage.fault_replay")

    def fail(*args):
        if raises:
            raise ValueError("solver unavailable")
        return {"status": "unavailable", "limitations": ["solver unavailable"], "traces": [], "x": []}

    module.run_fault = fail
    monkeypatch.setitem(sys.modules, module.__name__, module)
    report = run_cli(monkeypatch, capsys, store, "--pin-trace", sha, "--fault-case", "A6-pro",
                     "--settings", "{}")
    assert report["status"] == "unavailable"
    assert report["stimulus"] == {"kind": "pin-trace", "sha256": sha}
    assert lab_results.list_results(store, PROJECT)[0]["fault_case"] == "A6-pro"
    assert "capture" not in report
