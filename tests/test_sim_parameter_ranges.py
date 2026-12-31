from copy import deepcopy

import pytest

from tracecad.sim import devices
from tracecad.sim.parameter_ranges import check_case_overrides, inspect_design_overrides


def supervisor(version="2", **parameters):
    manifest = devices.describe("tlv803ea29", version)
    manifest["parameters"].update(parameters)
    design = {"simulation_spec": {"bindings": {"U1": {"parameters": parameters}}}}
    return design, {"U1": manifest}


def test_published_excursions_keep_precision_and_sources():
    design, models = supervisor(release_delay=0.280, threshold=2.87)
    results = check_case_overrides(design, {"id": "startup"}, {"id": "slow"}, models)
    assert [item["basis"] for item in results] == ["outside_published"] * 2
    delay, threshold = results
    assert (delay["min"], delay["max"], delay["unit"]) == (0.130, 0.270, "s")
    assert "section 7.6" in delay["source"]
    assert "2.87 V" in threshold["message"]
    assert "2.871" in threshold["message"] and "2.989" in threshold["message"]
    assert "section 7.5" in threshold["source"]


@pytest.mark.parametrize(("value", "expected"), [(0.270, "at_published_bound"), (0.200, None)])
def test_published_boundary_and_in_range(value, expected):
    design, models = supervisor(release_delay=value)
    results = check_case_overrides(design, {"id": "b"}, {}, models)
    assert [item["basis"] for item in results] == ([expected] if expected else [])


def test_typical_assumption_and_missing_fact():
    design, models = supervisor(glitch_immunity=11e-6, valid_voltage=0.8)
    manifest = models["U1"]
    manifest["parameters"]["overdrive_exponent"] = 0.61
    design["simulation_spec"]["bindings"]["U1"]["parameters"]["overdrive_exponent"] = 0.61
    results = check_case_overrides(design, {"id": "b"}, {}, models)
    assert {r["parameter"]: r["basis"] for r in results} == {
        "glitch_immunity": "typical_only", "overdrive_exponent": "assumption",
        "valid_voltage": "no_comparable_fact"}


def test_pinned_manifest_facts_are_not_replaced_by_catalog():
    design, models = supervisor(threshold=2.87)
    models = deepcopy(models)
    models["U1"]["characterization"]["facts"]["threshold"]["min"] = 2.8
    assert check_case_overrides(design, {"id": "b"}, {}, models) == []
    historical_design, historical = supervisor("1", threshold=2.87)
    results = check_case_overrides(historical_design, {"id": "b"}, {}, historical)
    assert results[0]["version"] == "1"


def test_corner_precedence_and_release_aggregation():
    design, models = supervisor(release_delay=0.28)
    bench = {"id": "b", "corners": [{"id": "high", "parameters": {"U1": {"release_delay": 0.29}}}]}
    diagnostic = {"id": "diag", "corners": [{"id": "low", "parameters": {"U1": {"release_delay": 0.12}}}]}
    records, diagnostics = inspect_design_overrides(design, models, [(bench, "release"), (diagnostic, "diagnostic")])
    assert [item["purpose"] for item in records] == ["release", "diagnostic"]
    assert [item["requested"] for item in records] == [0.29, 0.12]
    assert len(diagnostics) == 1
    assert diagnostics[0]["basis"] == "outside_published"
    assert (diagnostics[0]["bench"], diagnostics[0]["corner"], diagnostics[0]["requested"]) == ("b", "high", 0.29)


def test_effective_nondefault_without_explicit_override_is_ignored():
    design, models = supervisor()
    models["U1"]["parameters"]["threshold"] = 2.87
    results = check_case_overrides(design, {"id": "b"}, {}, models)
    assert results == []


@pytest.mark.parametrize("value", [0.002, 0.0005])
def test_third_party_bounded_fact_is_not_attributed_to_device_maker(value):
    from tracecad.sim import models

    manifest = models.inspect("smaj33a")
    design = {"simulation_spec": {"bindings": {"D1": {"parameters": {"breakdown_tempco": value}}}}}
    [result] = check_case_overrides(design, {"id": "b"}, {"id": "nominal"}, {"D1": manifest})
    assert result["basis"] == "independent_characterization"


def test_missing_source_does_not_break_explicit_override():
    design, resolved = supervisor(threshold=2.87)
    resolved["U1"]["characterization"]["facts"]["threshold"]["source"] = None
    [result] = check_case_overrides(design, {"id": "b"}, {}, resolved)
    assert result["basis"] == "outside_published"


def test_out_of_range_corner_does_not_leak_into_nominal_reports():
    from test_device_supervisor import _supervised

    from tracecad.sim import service

    design = _supervised("tlv803ea29", [(0, 3.3)], duration_s=0.01, step_s=0.001,
                         corners=[{"id": "nominal"}, {"id": "stress", "parameters": {"U1": {"threshold": 2.87}}}])
    info = service.inspect_design(design)
    assert any(d.get("corner") == "stress" for d in info["diagnostics"] if d["code"] == "PARAMETER_RANGE")
    for report in (service.compile_report(design, {"corner": "nominal"}), service.run(design, {"corner": "nominal"})):
        assert report["status"] in {"compiled", "simulated"}
        assert not any(d["code"] == "PARAMETER_RANGE" for d in report["diagnostics"])


def test_blocked_nominal_does_not_inherit_stress_diagnostics():
    from test_device_supervisor import _supervised

    from tracecad.sim import service

    design = _supervised("tlv803ea29", [(0, 3.3)], duration_s=0.01, step_s=0.001,
                         corners=[{"id": "nominal"}, {"id": "stress", "parameters": {"U1": {"threshold": 2.87}}}])
    design["simulation_spec"]["ground"] = "ABSENT"
    assert any(d["code"] == "PARAMETER_RANGE" for d in service.inspect_design(design)["diagnostics"])
    for report in (service.compile_report(design, {"corner": "nominal"}), service.run(design, {"corner": "nominal"})):
        assert report["status"] == "unavailable"
        assert not any(d["code"] == "PARAMETER_RANGE" for d in report["diagnostics"])


def test_message_preserves_large_integer_precision_and_temperature_conditions():
    design, models = supervisor(threshold=1234567.0)
    models["U1"]["characterization"]["facts"]["threshold"]["source"] = "Measured at 25 °C"
    result = check_case_overrides(design, {"id": "b"}, {"temperature_c": 85}, models)[0]
    assert "1234567" in result["message"]
    assert "25 °C" in result["conditions"] and "85 °C" in result["conditions"]


def test_service_exposes_override_without_duplicate_diagnostic():
    from test_device_supervisor import _supervised

    from tracecad.sim import service

    design = _supervised("tlv803ea29", [(0, 3.3)], parameters={"threshold": 2.87},
                         duration_s=0.01, step_s=0.001)
    info = service.inspect_design(design)
    assert any(row["parameter"] == "threshold" for row in info["coverage"]["parameter_overrides"])
    compiled, simulated = service.compile_report(design, {}), service.run(design, {})
    assert compiled["status"] == "compiled"
    assert simulated["status"] == "simulated"
    for report in (info, compiled, simulated):
        diagnostics = [d for d in report["diagnostics"] if d["code"] == "PARAMETER_RANGE" and d["parameter"] == "threshold"]
        assert len(diagnostics) == 1
        assert diagnostics[0]["basis"] == "outside_published"
