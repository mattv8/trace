"""Protocol boundary tests with a deterministic stand-in for the QEMU process."""

import pytest

from tracecad.sim.firmware import esp32


def inputs(level=0, *, power=True, reset=False):
    return {"pins": {"25": "Z", "27": level}, "power": power, "reset": reset}


def gpio(ns, level, pin=25):
    return {"kind": "gpio", "gpio": pin, "at_ns": ns, "level": level}


def run(scenario):
    events = [gpio(0, "Z"), gpio(0, "Z", 27), gpio(5, 0)]
    for item in scenario.inputs:
        events.append({"kind": "input", **item.model_dump()})
        if item.level and item.at_ns + 5 < scenario.end_ns:
            events.append(gpio(item.at_ns + 5, 1))
    return sorted(events, key=lambda item: item["at_ns"])


def firmware(execute=run):
    return esp32.Esp32Adapter("tinypico", "b" * 64, inputs={27}, outputs={25}, execute=execute)


def test_qemu_boot_unknown_is_reported_until_configured_and_never_assumed_low():
    def boot(scenario):
        return [gpio(0, "X"), gpio(0, "X", 27), {"kind": "input", **scenario.inputs[0].model_dump()},
                {"kind": "reset", "at_ns": 100, "detail": "SW_CPU"}, gpio(600, "Z", 27),
                gpio(650, "X"), gpio(700, 0)]

    guest = firmware(boot)
    guest.step_until(0, inputs())
    assert guest.step_until(1e-6, inputs()) == [
        {"pin": "25", "time_s": 1e-9, "level": "X"},
        {"pin": "25", "time_s": 7.01e-7, "level": 0},
    ]
    assert guest.boot_resets == [101]
    assert guest.step_until(2e-6, inputs()) == []
    assert guest.boot_resets == [101]


def test_unknown_after_configuration_stops_replay():
    guest = firmware(lambda scenario: [*run(scenario), gpio(80, "X")])
    guest.step_until(0, inputs())
    with pytest.raises(ValueError, match="drive"):
        guest.step_until(1e-6, inputs())


@pytest.mark.parametrize("shift,extra", [(256, 0), (256, 8), (5104, 0)])
def test_only_uniform_cpu_boot_skew_is_reportable(shift, extra):
    def boot(scenario):
        delta = shift if scenario.end_ns > 10000 else 0
        return [gpio(0, "X"), gpio(0, "X", 27), {"kind": "input", **scenario.inputs[0].model_dump()},
                {"kind": "reset", "at_ns": 100 + delta, "detail": "SW_CPU"},
                gpio(600 + delta, "Z", 27), gpio(700 + delta + (extra if delta else 0), 0)]

    guest = firmware(boot)
    guest.step_until(0, inputs())
    guest.step_until(1e-5, inputs())
    if extra or shift > 5000:
        with pytest.raises(ValueError, match="replay"):
            guest.step_until(2e-5, inputs())
    else:
        assert guest.step_until(2e-5, inputs()) == []
        assert guest.max_boot_skew_ns == 256


def test_replays_only_new_drives_and_resets_epoch():
    guest = firmware()
    assert guest.step_until(0, inputs()) == [{"pin": "25", "time_s": 0, "level": "Z"}]
    assert guest.step_until(1e-6, inputs()) == [{"pin": "25", "time_s": 6e-9, "level": 0}]
    assert guest.step_until(2e-6, inputs(1)) == [{"pin": "25", "time_s": 1.006e-6, "level": 1}]
    assert guest.step_until(3e-6, inputs(1)) == []
    assert guest.step_until(4e-6, inputs(reset=True)) == [{"pin": "25", "time_s": 3.001e-6, "level": "Z"}]
    assert guest.step_until(5e-6, inputs(power=False)) == []
    assert guest.step_until(6e-6, inputs()) == [{"pin": "25", "time_s": 5.006e-6, "level": 0}]


@pytest.mark.parametrize("fault", ["prefix", "input", "direction", "unknown", "reset", "timing", "missing"])
def test_inconsistent_or_incomplete_runs_are_refused(fault):
    def broken(scenario):
        events = run(scenario)
        if scenario.end_ns > 1500:
            if fault == "prefix":
                events[-3]["level"] = 1
            elif fault == "input":
                events.pop(-2)
            elif fault == "timing":
                events[-2]["at_ns"] += 8
            elif fault == "direction":
                events.append(gpio(1800, 0, 27))
            elif fault == "missing":
                events.pop(0)
            else:
                events.append({"kind": fault, "at_ns": 1800})
        return events

    guest = firmware(broken)
    guest.step_until(0, inputs())
    guest.step_until(1e-6, inputs())
    with pytest.raises(ValueError):
        guest.step_until(2e-6, inputs(1))


def test_budget_invalid_feedback_and_subnanosecond_steps_fail_closed(monkeypatch):
    monkeypatch.setattr(esp32, "MAX_RUNS", 1)
    guest = firmware()
    guest.step_until(0, inputs())
    with pytest.raises(ValueError):
        guest.step_until(1.2e-9, inputs())
    with pytest.raises(ValueError):
        guest.step_until(1e-6, inputs("X"))
    guest.step_until(1e-6, inputs())
    with pytest.raises(ValueError, match="budget"):
        guest.step_until(2e-6, inputs())
