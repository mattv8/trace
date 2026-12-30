import json
from types import SimpleNamespace

import pytest

from tracecad.sim import contracts


def transient(count):
    return {
        "analysis": "tran", "duration_s": 0.98, "step_s": 12.5e-6,
        "probes": [{"kind": "voltage", "net": f"n{i}"} for i in range(count)],
    }


def test_transient_with_ten_probes_fits():
    bench = transient(10)
    assert contracts.fewest_samples(bench) == 78_400
    assert contracts.unique_declared_columns(bench) == (11, 8)
    assert contracts.qualification_budget_issue(bench) is None
    assert contracts.excess(bench) is None


def test_transient_output_estimate_and_message():
    issue = contracts.qualification_budget_issue(transient(30))
    assert issue["metric"] == "output_bytes"
    assert issue["stage"] == "preflight binary output estimate"
    assert issue["estimated"] == 78_401 * 31 * 8
    assert issue["cap"] == 16 * 1024 * 1024
    message = contracts.format_qualification_budget_issue(["bench/corner"], issue)
    for text in ("bench/corner", issue["stage"], "MiB", str(issue["estimated"]), str(issue["cap"])):
        assert text in message
    assert len(message) < 450
    json.dumps(issue, allow_nan=False)


def test_aliases_are_deduplicated():
    bench = transient(0)
    bench["probes"] = [
        {"kind": "voltage", "net": ("N1" if i % 2 else "n2"), "return_net": ("GND" if i % 3 else "gnd")}
        for i in range(30)
    ]
    assert contracts.unique_declared_columns(bench) == (3, 8)
    assert contracts.qualification_budget_issue(bench) is None


def test_aliased_net_probes_ignore_return_and_pin():
    bench = transient(0)
    bench["probes"] = [
        {"kind": "voltage", "net": "OUT"},
        {"kind": "voltage", "net": "out", "return_net": "GND"},
        {"kind": "voltage", "net": "out", "at": {"ref": "R1", "pad": "2"}},
    ]
    assert contracts.unique_declared_columns(bench) == (2, 8)


def test_ac_shares_voltage_and_phase_complex_vector():
    bench = {"analysis": "ac", "sweep": {"points": 600_000}, "probes": [
        {"kind": "voltage", "net": "Out"}, {"kind": "phase", "net": "out"},
    ]}
    assert contracts.unique_declared_columns(bench) == (2, 16)
    assert contracts.fewest_samples(bench) == 1
    assert contracts.qualification_budget_issue(bench) is None


def test_op_has_no_axis_and_normalizes_pin_and_source_keys():
    bench = {"analysis": "op", "probes": [
        {"kind": "voltage", "at": {"ref": "R1", "pad": "A"}},
        {"kind": "logic", "at": SimpleNamespace(ref="r1", pad="a")},
        {"kind": "current", "source": "V1"}, {"kind": "power", "source": "v1"},
        {"kind": "device_state", "ref": "Q1", "observable": "X"},
        {"kind": "device_current", "ref": "q1", "observable": "x"},
    ]}
    assert contracts.unique_declared_columns(bench) == (4, 8)
    assert contracts.fewest_samples(bench) == 1


def test_digital_has_no_output_budget():
    bench = {"analysis": "digital"}
    assert contracts.unique_declared_columns(bench) == (0, 0)
    assert contracts.fewest_samples(bench) == 0
    assert contracts.qualification_budget_issue(bench) is None


@pytest.mark.parametrize(("duration", "step", "metric", "reason"), [
    (100_001, 1, "samples", "transient sample budget exceeded"),
    (5_000_001, 1, "solver_steps", "solver step budget exceeded"),
])
def test_legacy_budgets_remain_unchanged(duration, step, metric, reason):
    bench = {"analysis": "tran", "duration_s": duration, "step_s": step}
    assert contracts.excess(bench) == reason
    issue = contracts.qualification_budget_issue(bench)
    assert issue["metric"] == metric
    assert issue["legacy_reason"] == reason
    json.dumps(issue, allow_nan=False)


def test_record_from_and_max_step_affect_sample_budget(monkeypatch):
    bench = {"analysis": "tran", "duration_s": 10, "step_s": 0.01,
             "solver": {"max_step_s": 0.1, "record_from_s": 5}}
    assert contracts.fewest_samples(bench) == 50
    monkeypatch.setattr(contracts, "QUALIFICATION_DECLARED_PLOT_BYTES", 407)
    assert contracts.qualification_budget_issue(bench)["estimated"] == 408


def test_message_with_long_cases_is_bounded():
    issue = contracts.qualification_budget_issue(transient(30))
    message = contracts.format_qualification_budget_issue([f"{i}-" + "a" * 300 for i in range(32)], issue)
    assert len(message) < 450
    assert "more" in message
    assert issue["stage"] in message


def test_message_with_extreme_detail_is_bounded():
    issue = {"metric": "samples", "estimated": 1, "unit": "samples", "cap": 1, "stage": "x" * 440}
    assert len(contracts.format_qualification_budget_issue(["case"], issue)) < 450


def test_dc_output_estimate():
    bench = {"analysis": "dc", "sweep": {"points": 100_000},
             "probes": [{"kind": "voltage", "net": f"n{i}"} for i in range(25)]}
    assert contracts.fewest_samples(bench) == 1
    assert contracts.qualification_budget_issue(bench) is None
    bench.update(analysis="ac", probes=bench["probes"][:12])
    assert contracts.qualification_budget_issue(bench) is None


def test_dc_rounding_does_not_overestimate_output():
    bench = {"analysis": "dc", "sweep": {"start": -1.0, "stop": 1.0, "points": 99_865},
             "probes": [{"kind": "voltage", "net": f"n{i}"} for i in range(20)]}
    assert contracts.fewest_samples(bench) == 1
    assert contracts.qualification_budget_issue(bench) is None
    bench["sweep"]["points"] = 99_866
    assert contracts.qualification_budget_issue(bench) is None


@pytest.mark.parametrize("record_from", [0, 99_999.999999])
def test_extreme_transient_ratio_has_json_safe_estimates(record_from):
    bench = {"analysis": "tran", "duration_s": 1e5, "step_s": 1e-308,
             "solver": {"record_from_s": record_from},
             "probes": [{"kind": "voltage", "net": "out"}]}
    assert contracts.fewest_samples(bench) == 2**53 - 1
    assert contracts.excess(bench) == "solver step budget exceeded"
    issue = contracts.qualification_budget_issue(bench)
    assert issue["metric"] == "solver_steps"
    assert issue["legacy_reason"] == "solver step budget exceeded"
    assert issue["estimated"] == 2**53 - 1
    assert issue["estimated_points"] == 2**53 - 1
    assert issue["estimated_bytes"] == 2**53 - 1
    assert all(value <= 2**53 - 1 for value in issue.values() if isinstance(value, int))
    assert len(contracts.format_qualification_budget_issue(["bench/corner"], issue)) < 450
    json.dumps(issue, allow_nan=False)
