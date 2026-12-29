"""Hosted closed-loop request validation."""

import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path

import pytest
from test_coupling_esp32 import records

from tracecad.firmware import coupled
from tracecad.firmware.execution import RunFolder
from tracecad.sim.firmware.history import GuestRun, InputEvent, PadChange, Reset


def oscillator():
    path = Path(__file__).parents[1] / "examples/coupling/oscillator.json"
    return json.loads(path.read_text())


def test_prepare_pins_the_selected_coupling_and_corner():
    design = oscillator()
    chip = design["simulation_spec"]["couplings"][0]
    corner = design["simulation_spec"]["testbenches"][0]["corners"][0]["id"]
    scenario = coupled.prepare(design, chip["ref"], "a" * 64, chip["id"], corner)
    assert scenario["id"] == chip["id"]
    assert scenario["coupled"]["corner"] == corner
    assert scenario["end_ns"] > 0


def test_prepare_rejects_parallel_solvers():
    design = oscillator()
    chip = design["simulation_spec"]["couplings"][0]
    chip["budget"] = {"solvers": 2}
    corner = design["simulation_spec"]["testbenches"][0]["corners"][0]["id"]
    with pytest.raises(ValueError, match="solver"):
        coupled.prepare(design, chip["ref"], "a" * 64, chip["id"], corner)


@pytest.mark.parametrize("change", ["private", "fault", "mapping", "corner", "ref"])
def test_prepare_rejects_unsupported_requests(change):
    design = oscillator()
    chip = design["simulation_spec"]["couplings"][0]
    corner = design["simulation_spec"]["testbenches"][0]["corners"][0]["id"]
    ref = chip["ref"]
    if change == "private":
        design["simulation_spec"]["bindings"]["R1"] = {"model": "private-" + "a" * 64}
    elif change == "fault":
        chip["fault"] = "t=5:stall=pro"
    elif change == "mapping":
        chip["pins"][0]["pad"] = "999"
    elif change == "corner":
        corner = "missing"
    else:
        ref = "missing"
    with pytest.raises(ValueError):
        coupled.prepare(design, ref, "a" * 64, chip["id"], corner)


def test_execute_stages_each_guest_on_the_existing_marker(tmp_path, monkeypatch):
    design = oscillator()
    chip = design["simulation_spec"]["couplings"][0]
    corner = design["simulation_spec"]["testbenches"][0]["corners"][0]["id"]
    flash = bytes(4 * 1024 * 1024)
    image = hashlib.sha256(flash).hexdigest()
    scenario = coupled.prepare(design, chip["ref"], image, chip["id"], corner)
    run = {"scenario": scenario, "ref": chip["ref"], "target": chip["target"], "image": image}
    markers, ticks, starts = [], [], []

    class Backend:
        ready_calls = 0

        def ready(self):
            self.ready_calls += 1
            return self.ready_calls % 2 == 0

        @contextmanager
        def stage(self, run_id, marker):
            if starts:
                assert self.ready_calls == len(starts) * 2
            markers.append(marker)
            folder_path = tmp_path / run_id
            folder_path.mkdir()
            descriptor = os.open(folder_path, os.O_RDONLY)
            try:
                yield RunFolder(descriptor, folder_path)
            finally:
                os.close(descriptor)

        def execute(self, run_id, folder, end_ns, pump):
            pump()
            path = folder.path / "flash.bin"
            starts.append(path.read_bytes()[:1])
            if len(starts) == 1:
                with path.open("r+b") as stream:
                    stream.write(b"x")
            records(folder, serial=b"private serial")
            return "emulator:test"

    def fake_couple(_design, guest, **_options):
        first = guest.run(())
        assert first.serial == b""
        assert first.evidence["uart_sha256"] == hashlib.sha256(b"private serial").hexdigest()
        guest.run(())
        return {"qualifying": False, "status": "closed",
                "corners": [{"corner": corner, "status": "closed", "checks": [],
                             "history": "x" * 5000}]}

    marker = object()
    monkeypatch.setattr(coupled, "couple", fake_couple)
    engine, report = coupled.execute(design, run, flash, Backend(), marker, lambda: ticks.append(1))
    assert engine == "emulator:test"
    assert markers == [marker, marker, marker]
    assert starts == [b"\0", b"x", b"x"]
    assert report["guest"]["image_sha256"] != report["guest"]["flash_sha256"]
    assert len(ticks) >= 8
    assert report["qualifying"] is False
    assert "private serial" not in str(report)
    from tracecad.firmware import experiments

    monkeypatch.setattr(experiments, "MAX_JSON_BYTES", 2048)
    retained = experiments.closed_loop(report)["report"]
    assert retained["histories_omitted"] is True
    assert retained["solver_build"] == scenario["coupled"]["solver_build"]
    assert retained["bindings"] == scenario["coupled"]["bindings"]


def test_prepare_pins_solver_and_model_identity(monkeypatch):
    design = oscillator()
    chip = design["simulation_spec"]["couplings"][0]
    corner = design["simulation_spec"]["testbenches"][0]["corners"][0]["id"]
    monkeypatch.setattr("tracecad.sim.matrix.solver_build", lambda: "solver-one")
    scenario = coupled.prepare(design, chip["ref"], "a" * 64, chip["id"], corner)
    assert scenario["coupled"]["solver_build"] == "solver-one"
    assert scenario["coupled"]["bindings"]["R1"]
    monkeypatch.setattr("tracecad.sim.matrix.solver_build", lambda: "solver-two")
    run = {"scenario": scenario, "ref": chip["ref"], "target": chip["target"], "image": "a" * 64}
    with pytest.raises(ValueError, match="identity mismatch"):
        coupled.execute(design, run, b"", object(), None, lambda: None)
    monkeypatch.setattr("tracecad.sim.matrix.solver_build", lambda: "solver-one")
    from tracecad.sim import models

    resolve = models.resolve
    monkeypatch.setattr(models, "resolve", lambda component, binding: {
        **resolve(component, binding), "digest": "changed-model"})
    with pytest.raises(ValueError, match="identity mismatch"):
        coupled.execute(design, run, b"", object(), None, lambda: None)


@pytest.mark.parametrize("output_changed", [False, True])
def test_feedback_witness_requires_observed_result_divergence(monkeypatch, output_changed):
    design = oscillator()
    chip = design["simulation_spec"]["couplings"][0]
    chip.pop("prior_run_s", None)
    corner = design["simulation_spec"]["testbenches"][0]["corners"][0]["id"]
    flash = bytes(4 * 1024 * 1024)
    image = hashlib.sha256(flash).hexdigest()
    scenario = coupled.prepare(design, chip["ref"], image, chip["id"], corner)
    run = {"scenario": scenario, "ref": chip["ref"], "target": chip["target"], "image": image}

    def fake_run(self, inputs):
        self._firmware.engine = "emulator:test"
        level = "1" if inputs and output_changed else "0"
        return GuestRun((PadChange(20, 18, level, "N"),))

    def fake_couple(_design, guest, **_options):
        guest.run(())
        guest.run((InputEvent(10, "gpio34", 1),))
        return {}

    monkeypatch.setattr(coupled.Esp32Guest, "run", fake_run)
    monkeypatch.setattr(coupled, "couple", fake_couple)
    _, report = coupled.execute(design, run, flash, object(), None, lambda: None)
    witness = report["feedback"]
    if output_changed:
        assert witness["input"] == {"at_ns": 10, "channel": "gpio34", "value": 1, "observed": True}
        assert witness["output"]["gpio"] == 18
        assert witness["output"]["at_ns"] == 20
    else:
        assert witness is None


def test_feedback_witness_waits_for_later_output_after_nonresponse():
    class Guest:
        def run(self, inputs):
            output = "1" if len(inputs) == 2 else "0"
            return GuestRun((PadChange(30, 18, output, "N"), PadChange(31, 34, output, "N")))

    guest = coupled._ObservedGuest(Guest(), {18})
    guest.run(())
    guest.run((InputEvent(10, "gpio34", 1),))
    assert guest.feedback is None
    guest.run((InputEvent(10, "gpio34", 1), InputEvent(20, "gpio34", 0)))
    assert guest.feedback["input"] == {"at_ns": 20, "channel": "gpio34", "value": 0, "observed": True}
    assert guest.feedback["kind"] == "isolated"
    assert guest.feedback["output"]["gpio"] == 18
    assert guest.feedback["output"]["at_ns"] == 30


def test_feedback_can_find_later_response_to_unchanged_input():
    class Guest:
        def __init__(self):
            self.calls = 0

        def run(self, inputs):
            self.calls += 1
            return GuestRun((PadChange(20, 18, "1" if self.calls >= 3 else "0", "N"),))

    guest = coupled._ObservedGuest(Guest(), {18})
    guest.run(())
    changed = (InputEvent(10, "gpio34", 1),)
    guest.run(changed)
    assert guest.feedback is None
    guest.run(changed)
    assert guest.feedback["kind"] == "comparison"
    assert guest.feedback["input"] is None
    assert guest.feedback["output"]["at_ns"] == 20


def test_feedback_ignores_unmapped_or_earlier_output():
    class Guest:
        def run(self, inputs):
            level = "1" if inputs else "0"
            return GuestRun((PadChange(5, 18, level, "N"), PadChange(20, 34, level, "N")))

    guest = coupled._ObservedGuest(Guest(), {18})
    guest.run(())
    guest.run((InputEvent(10, "gpio34", 1),))
    assert guest.feedback is None


def test_feedback_can_record_reset_followed_by_output():
    class Guest:
        def __init__(self):
            self.calls = 0

        def run(self, inputs):
            self.calls += 1
            resets = (Reset(15, "chip", "reset", "system"),) if self.calls == 2 else ()
            pads = (PadChange(20, 18, "1" if resets else "0", "N"),)
            return GuestRun(pads, resets)

    guest = coupled._ObservedGuest(Guest(), {18})
    guest.run(())
    guest.run(())
    assert guest.feedback["reset"]["at_ns"] == 15
    assert guest.feedback["output"]["gpio"] == 18


def test_multiple_changed_inputs_are_comparison_evidence_not_a_single_trigger():
    class Guest:
        def run(self, inputs):
            return GuestRun((PadChange(30, 18, "1" if inputs else "0", "N"),))

    guest = coupled._ObservedGuest(Guest(), {18})
    guest.run(())
    guest.run((InputEvent(10, "gpio34", 1), InputEvent(20, "enable", 1)))
    assert guest.feedback["kind"] == "comparison"
    assert guest.feedback["input"] is None
    assert guest.feedback["reset"] is None
    assert guest.feedback["output"]["at_ns"] == 30


def test_input_and_reset_changes_are_not_attributed_to_one_trigger():
    class Guest:
        def run(self, inputs):
            return GuestRun((PadChange(30, 18, "1" if inputs else "0", "N"),),
                            (Reset(15, "chip", "reset", "system"),) if inputs else ())

    guest = coupled._ObservedGuest(Guest(), {18})
    guest.run(())
    guest.run((InputEvent(10, "gpio34", 1),))
    assert guest.feedback["kind"] == "comparison"
    assert guest.feedback["input"] is None
    assert guest.feedback["reset"] is None


@pytest.mark.parametrize("limit", ["events", "bytes"])
def test_hosted_history_limit_applies_across_runs(monkeypatch, limit):
    class Guest:
        def run(self, inputs):
            return GuestRun((PadChange(20, 18, "1", "N"),), evidence={"engine": "e" * 500})

    guest = coupled._ObservedGuest(Guest(), {18})
    if limit == "events":
        monkeypatch.setattr(coupled, "_MAX_HISTORY_EVENTS", 3)
    else:
        monkeypatch.setattr(coupled, "_MAX_HISTORY_BYTES", 4500)
    guest.run((InputEvent(1, "gpio34", 0),))
    with pytest.raises(RuntimeError, match="history"):
        guest.run((InputEvent(2, "gpio34", 1),))
