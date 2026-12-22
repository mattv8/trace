import hashlib

import pytest
from esp32_fixtures import initial_pads

from tracecad.firmware import runner
from tracecad.firmware.adapter import lab_events, lab_script
from tracecad.firmware.models import Scenario
from tracecad.firmware.qualification import digest
from tracecad.firmware.service import ledger_for


def test_lab_script_orders_records_and_rejects_end_boundary():
    mcu = {"pins": {"4": "a", "5": "b", "18": "c"}}
    scenario = Scenario.model_validate({
        "id": "test", "end_ns": 100, "pulls": {"5": 1},
        "feedback": [{"output": 18, "input": 5, "delay_ns": 2, "inverted": False}],
        "inputs": [{"at_ns": 8, "gpio": 4, "level": 1}],
    })
    assert lab_script(scenario, mcu) == "P 5 1\nF 18 5 2 0\nI 8 4 1\n"
    scenario.inputs[0].at_ns = 100
    with pytest.raises(ValueError):
        lab_script(scenario, mcu)


def test_lab_events_preserve_unknown_levels_and_order():
    assert lab_events("trace-lab 1\nI 0 4 Z\nF 7 18 5 1\n", 100) == [
        {"at_ns": 0, "kind": "input", "gpio": 4, "level": "Z"},
        {"at_ns": 7, "kind": "feedback", "gpio": 5, "level": 1},
    ]


@pytest.mark.parametrize("text", [
    "trace-lab 1\nI 0 4 1",
    "trace-lab 1\nI 100 4 1\n",
    "trace-lab 1\nI 2 4 1\nI 1 4 0\n",
    "trace-lab 1\nI 00 4 1\n",
    "trace-lab 1\nF 0 40 4 1\n",
])
def test_lab_events_reject_incomplete_or_invalid_stream(text):
    with pytest.raises(ValueError):
        lab_events(text, 100)


class RunnerStore:
    revision = "a" * 32

    def __init__(self, root):
        self.root = root
        self.design = {"name": "test", "components": [{
            "ref": "U1", "mpn": "ESP32-MINI-1-N4",
            "pins": {"11": "pull", "13": "script", "15": "output"},
            "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "11", "25": "13", "27": "15"},
                    "source": "https://example.com/mcu"},
        }]}

    def inspect(self, name, revision=None):
        return {"revision": revision or self.revision, "design": self.design}

    def evidence_dir(self, name):
        return self.root / "evidence"


def prepared_runner(tmp_path, kind):
    store = RunnerStore(tmp_path)
    ledger = ledger_for(store, "test")
    flash = b"x" * (4 * 1024 * 1024)
    image = hashlib.sha256(flash).hexdigest()
    (ledger.root / "images").mkdir()
    (ledger.root / "images" / image).write_bytes(flash)
    scenario = Scenario.model_validate({
        "id": "functional", "end_ns": 100, "pulls": {"32": 1},
        "inputs": [{"at_ns": 10, "gpio": 25, "level": 1}],
        "checks": [{"kind": "level", "gpio": 27, "level": 1}],
    }).model_dump(mode="json", exclude_none=True)
    ledger.assign(store.revision, "U1", "esp32-mini-1-n4", image)
    ledger.save_scenario(store.revision, "U1", scenario)
    run = ledger.enqueue(store.revision, digest(store.design), "U1", "functional", kind, "local")
    return store, ledger, run


def write_trace(root):
    (root / "tap.txt").write_text(
        "trace-tap 1\n" + initial_pads(g27="H N") + "R 0 f 1 1\n"
    )
    (root / "lab.events").write_text("trace-lab 1\nI 0 32 1\nI 10 25 1\n")
    (root / "uart.log").write_bytes(b"")


def test_runner_acknowledges_only_observed_live_commands(tmp_path, monkeypatch):
    store, ledger, item = prepared_runner(tmp_path, "experiment")

    def execute(root, image, end_ns, pump):
        write_trace(root)
        assert pump() == []
        ledger.inject(item["id"], 32, 1)
        assert pump() == [b"I 32 1\n"]
        with (root / "lab.events").open("a") as output:
            output.write("I 20 32 1\n")
        pump()
        return "engine"

    monkeypatch.setattr(runner.execution, "execute", execute)
    runner.run_one(store, "test", "local", "qemu")
    assert ledger.get(item["id"])["status"] == "pass"


def test_pull_and_script_do_not_acknowledge_unobserved_live_command(tmp_path, monkeypatch):
    store, ledger, item = prepared_runner(tmp_path, "experiment")

    def execute(root, image, end_ns, pump):
        ledger.inject(item["id"], 32, 1)
        write_trace(root)
        assert pump() == [b"I 32 1\n"]
        return "engine"

    monkeypatch.setattr(runner.execution, "execute", execute)
    runner.run_one(store, "test", "local", "qemu")
    assert ledger.get(item["id"])["status"] == "error"


def test_uncommanded_qualification_input_is_rejected(tmp_path, monkeypatch):
    store, ledger, item = prepared_runner(tmp_path, "qualification")

    def execute(root, image, end_ns, pump):
        write_trace(root)
        with (root / "lab.events").open("a") as output:
            output.write("I 20 32 1\n")
        pump()
        return "engine"

    monkeypatch.setattr(runner.execution, "execute", execute)
    runner.run_one(store, "test", "local", "qemu")
    assert ledger.get(item["id"])["status"] == "error"


def test_uncommanded_experiment_input_is_rejected(tmp_path, monkeypatch):
    store, ledger, item = prepared_runner(tmp_path, "experiment")

    def execute(root, image, end_ns, pump):
        write_trace(root)
        with (root / "lab.events").open("a") as output:
            output.write("I 20 32 1\n")
        pump()
        return "engine"

    monkeypatch.setattr(runner.execution, "execute", execute)
    runner.run_one(store, "test", "local", "qemu")
    assert ledger.get(item["id"])["status"] == "error"


def test_staging_uses_private_ledger_directory_and_is_cleaned(tmp_path, monkeypatch):
    store, ledger, item = prepared_runner(tmp_path, "qualification")
    paths = []

    def execute(root, image, end_ns, pump):
        paths.append(root)
        assert root.parent == ledger.root
        assert root.stat().st_mode & 0o077 == 0
        write_trace(root)
        pump()
        return "engine"

    monkeypatch.setattr(runner.execution, "execute", execute)
    runner.run_one(store, "test", "local", "qemu")
    assert ledger.get(item["id"])["status"] == "pass"
    assert len(paths) == 1 and not paths[0].exists()


def test_staging_is_cleaned_after_execution_error(tmp_path, monkeypatch):
    store, ledger, item = prepared_runner(tmp_path, "qualification")
    paths = []

    def execute(root, image, end_ns, pump):
        paths.append(root)
        raise ValueError("execution failed")

    monkeypatch.setattr(runner.execution, "execute", execute)
    runner.run_one(store, "test", "local", "qemu")
    assert ledger.get(item["id"])["status"] == "error"
    assert len(paths) == 1 and not paths[0].exists()
