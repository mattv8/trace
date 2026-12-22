import copy
import json

import pytest
from pydantic import ValidationError

from tracecad import pintrace
from tracecad.pintrace import PinTrace, digest, intervals, state_at, untouched


def trace_data():
    return {
        "schema": "trace.pin-trace/1", "time_base": "virtual_ns",
        "producer": {"backend": "qemu-esp32", "method": "emulated-peripheral"},
        "duration_ns": 100, "pins": [25, 26],
        "initial": {"25": {"drive": "low", "pull": "none"}, "26": {"drive": "hiz", "pull": "none"}},
        "events": [{"t_ns": 20, "gpio": 25, "drive": "high", "pull": "up", "source": "rmt",
                    "timed_by": "peripheral"}],
        "resets": [{"t_ns": 50, "cause": "reset", "scope": "digital", "injected_by": "test"}],
        "audits": {"26": {"register_writes": 0}}, "interventions": [], "circuit": None, "limitations": [],
    }


def test_parse_rejects_too_many_resets():
    data = trace_data()
    data["resets"] *= 1025
    with pytest.raises(ValueError):
        pintrace.parse(json.dumps(data))


@pytest.mark.parametrize(("field", "item"), [
    ("interventions", {"id": "test", "kind": "environment", "description": "test"}),
    ("limitations", "test"),
])
def test_parse_rejects_excess_metadata(field, item):
    data = trace_data()
    data[field] = [item] * 65
    with pytest.raises(ValueError):
        pintrace.parse(json.dumps(data))


def test_state_and_open_pulse_ignore_reset_without_explicit_event():
    trace = PinTrace.model_validate(trace_data())
    assert state_at(trace, 25, 19).drive == "low"
    assert state_at(trace, 25, 20).drive == "high"
    assert state_at(trace, 25, 70).drive == "high"
    assert intervals(trace, 25) == [(20, 100)]
    assert untouched(trace, 26)
    assert not untouched(trace, 25)
    assert digest(trace) == digest(PinTrace.model_validate(copy.deepcopy(trace_data())))


def test_audit_prevents_untouched():
    data = trace_data()
    data["audits"]["26"]["register_writes"] = 1
    assert not untouched(PinTrace.model_validate(data), 26)


@pytest.mark.parametrize("change", [
    lambda d: d["events"].append({**d["events"][0], "t_ns": 10}),
    lambda d: d["events"][0].update(gpio=27),
    lambda d: d["initial"].pop("26"),
    lambda d: d.update(duration_ns=900_000_000_001),
    lambda d: d["events"][0].update(t_ns=101),
    lambda d: d["pins"].append(40),
    lambda d: d["resets"][0].update(injected_by="circuit"),
    lambda d: d["resets"][0].update(scope="other"),
    lambda d: d["resets"][0].update(scope="mask-G"),
    lambda d: d["resets"][0].pop("scope"),
    lambda d: d.update(events=d["events"] * 10001),
])
def test_invalid_trace_rejected(change):
    data = trace_data()
    change(data)
    with pytest.raises(ValidationError):
        PinTrace.model_validate(data)


def test_same_tick_transition_is_one_interval():
    data = trace_data()
    data["events"] += [{**data["events"][0], "t_ns": 50, "drive": "low"},
                       {**data["events"][0], "t_ns": 50, "drive": "high"}]
    assert intervals(PinTrace.model_validate(data), 25) == [(20, 100)]


def test_returned_initial_state_is_detached():
    trace = PinTrace.model_validate(trace_data())
    state_at(trace, 25, 0).drive = "high"
    assert trace.initial["25"].drive == "low"


def test_duplicate_json_keys_and_circuit_settings_rejected():
    text = json.dumps(trace_data()).replace('"26": {"register_writes": 0}', '"26": {"register_writes": 1}, "26": {"register_writes": 0}')
    with pytest.raises(ValueError):
        pintrace.parse(text)
    for setting in (float("nan"), {1: "x"}, object()):
        data = trace_data()
        data["circuit"] = {"design_sha256": "a" * 64, "settings": {"value": setting}, "corner": "nominal"}
        with pytest.raises(ValueError):
            PinTrace.model_validate(data)


def test_circuit_digest_must_be_valid_sha256():
    data = trace_data()
    data["circuit"] = {"design_sha256": " ", "settings": {}, "corner": "nominal"}
    with pytest.raises(ValueError):
        PinTrace.model_validate(data)


def test_shape_digest_cpu_jitter_and_peripheral_delay():
    data = trace_data()
    data["events"] = [
        {**data["events"][0], "t_ns": 10, "timed_by": "cpu"},
        {**data["events"][0], "t_ns": 30, "drive": "low"},
        {**data["events"][0], "t_ns": 60, "gpio": 26, "timed_by": "cpu"},
    ]
    base = pintrace.shape_digest(PinTrace.model_validate(data))
    changed = copy.deepcopy(data)
    changed["events"][2]["t_ns"] = 70
    assert pintrace.shape_digest(PinTrace.model_validate(changed)) == base
    for mutate in (
        lambda d: d["events"][1].update(t_ns=31),
        lambda d: d["events"][1].update(source="other"),
        lambda d: d["audits"]["26"].update(register_writes=1),
        lambda d: d["resets"][0].update(cause="other"),
        lambda d: d["resets"][0].update(scope="app-cpu"),
        lambda d: d["events"].reverse(),
    ):
        changed = copy.deepcopy(data)
        mutate(changed)
        if changed["events"][0]["t_ns"] > changed["events"][-1]["t_ns"]:
            for event in changed["events"]:
                event["t_ns"] = 30
        assert pintrace.shape_digest(PinTrace.model_validate(changed)) != base


@pytest.mark.parametrize("scope", ["power-on", "digital", "pro-cpu", "app-cpu", "cpus", "mask-a0"])
def test_reset_scope_accepts_named_and_mask_forms(scope):
    data = trace_data()
    data["resets"][0]["scope"] = scope
    assert PinTrace.model_validate(data).resets[0].scope == scope


def test_boundary_reset_transition_unknown_and_end_pulse():
    data = trace_data()
    data["events"] = [
        {**data["events"][0], "t_ns": 0, "drive": "unknown"},
        {**data["events"][0], "t_ns": 50, "drive": "low"},
        {**data["events"][0], "t_ns": 100, "drive": "high"},
    ]
    trace = PinTrace.model_validate(data)
    assert intervals(trace, 25, "unknown") == [(0, 50)]
    assert intervals(trace, 25, "high") == []
    assert state_at(trace, 25, 50).drive == "low"
    assert pintrace.parse(json.dumps(data)).duration_ns == 100


def test_shape_digest_detects_width_change_across_cpu_event():
    data = trace_data()
    event = data["events"][0]
    data["events"] = [{**event, "t_ns": 20}, {**event, "t_ns": 30, "timed_by": "cpu"},
                      {**event, "t_ns": 40, "drive": "low"}]
    first = pintrace.shape_digest(PinTrace.model_validate(data))
    data["events"][1]["t_ns"] = 31
    data["events"][2]["t_ns"] = 41
    assert pintrace.shape_digest(PinTrace.model_validate(data)) != first


def test_shape_digest_detects_order_and_initial_state():
    data = trace_data()
    event = data["events"][0]
    data["events"] = [{**event, "gpio": 25}, {**event, "gpio": 26}]
    initial = pintrace.shape_digest(PinTrace.model_validate(data))
    data["events"].reverse()
    assert pintrace.shape_digest(PinTrace.model_validate(data)) != initial
    data["events"].reverse()
    data["initial"]["25"]["drive"] = "high"
    assert pintrace.shape_digest(PinTrace.model_validate(data)) != initial


def test_peripheral_delay_is_from_previous_event_after_cpu_event():
    data = trace_data()
    event = data["events"][0]
    data["events"] = [{**event, "t_ns": 10, "timed_by": "cpu", "drive": "low"},
                      {**event, "t_ns": 30, "drive": "low"}]
    first = pintrace.shape_digest(PinTrace.model_validate(data))
    data["events"][0]["t_ns"] = 11
    assert pintrace.shape_digest(PinTrace.model_validate(data)) != first


def test_cpu_event_and_its_peripheral_follower_moving_together_keep_digest():
    data = trace_data()
    event = data["events"][0]
    data["events"] = [{**event, "t_ns": 10, "timed_by": "cpu", "drive": "low"},
                      {**event, "t_ns": 30, "drive": "low"}]
    first = pintrace.shape_digest(PinTrace.model_validate(data))
    data["events"][0]["t_ns"] = 11
    data["events"][1]["t_ns"] = 31
    assert pintrace.shape_digest(PinTrace.model_validate(data)) == first


def test_first_peripheral_event_delay_is_from_zero():
    data = trace_data()
    event = data["events"][0]
    data["events"] = [{**event, "t_ns": 30, "drive": "low"}]
    first = pintrace.shape_digest(PinTrace.model_validate(data))
    data["events"][0]["t_ns"] = 31
    assert pintrace.shape_digest(PinTrace.model_validate(data)) != first


def test_unknown_pull_round_trips_and_is_not_none():
    data = trace_data()
    data["initial"]["25"]["pull"] = "unknown"
    data["events"][0]["pull"] = "unknown"
    text = json.dumps(data)
    trace = pintrace.parse(text)
    assert trace.initial["25"].pull == "unknown" and trace.events[0].pull == "unknown"
    assert PinTrace.model_validate(trace.model_dump(mode="json", by_alias=True)) == trace
    assert digest(trace) == digest(pintrace.parse(text))
    as_none = copy.deepcopy(data)
    as_none["events"][0]["pull"] = "none"
    assert digest(PinTrace.model_validate(as_none)) != digest(trace)
