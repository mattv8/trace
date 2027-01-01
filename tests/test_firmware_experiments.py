import base64
import json
from pathlib import Path

import anyio
import pytest
from esp32_fixtures import initial_pads
from firmware_fakes import FakeBackend, run_one
from mcp.server.fastmcp.exceptions import ToolError
from test_firmware_uploads import assembled, esp_build

from tracecad.firmware import coupled, experiments, presence
from tracecad.firmware.service import ledger_for
from tracecad.mcp_server import create_server
from tracecad.store import Store

ROOT = Path(__file__).resolve().parents[1]
C6_TARGET = "esp32-c6-mini-1-n4"


def call(server, tool, **args):
    result = anyio.run(server.call_tool, tool, args)
    return result[1] if isinstance(result, tuple) else json.loads(result[0].text)


def test_uart_only_growth_does_not_reparse_traces(tmp_path, monkeypatch):
    from tracecad.firmware.models import Scenario
    from tracecad.firmware.stream import Stream

    class Folder:
        def open(self, name):
            return (tmp_path / name).open("rb")

    (tmp_path / "tap.txt").write_text("trace-tap 1\n" + initial_pads() + "R 0 f 1 1\n")
    (tmp_path / "lab.events").write_text("trace-lab 1\n")
    (tmp_path / "uart.log").write_bytes(b"")
    stream = Stream(Folder(), Scenario(id="s", end_ns=1000), {4})
    stream.poll()
    monkeypatch.setattr(stream, "_tap", lambda *_: pytest.fail("tap reparsed"))
    monkeypatch.setattr(stream, "_lab", lambda *_: pytest.fail("lab reparsed"))
    (tmp_path / "uart.log").write_bytes(b"abc")
    assert stream.poll() == [{"at_ns": 0, "kind": "uart", "detail": "3 bytes (untimed)"}]


@pytest.fixture
def guest(tmp_path, monkeypatch):
    store = Store(tmp_path)
    design = json.loads((ROOT / "examples/coupling/oscillator.json").read_text())
    head = store.save(design, None)
    server = create_server(store, hosted=True)
    args = {"name": design["name"], "expected": head["revision"], "ref": "U1"}
    image = call(server, "firmware_register", **args, flash_b64=base64.b64encode(bytes(4 * 1024**2)).decode())
    monkeypatch.setattr(presence, "available", lambda *_: True)
    return store, server, args, image["image"]


@pytest.mark.parametrize(("tool", "options", "feature"), [
    ("firmware_couple", {"coupling": "oscillator"}, "coupling"),
    ("firmware_network", {"hostname": "device.test", "path": "/client", "message": "on",
                          "gpio": 3, "level": 1, "end_ns": 1_000_000}, "Network"),
])
def test_classic_experiments_cannot_be_queued_for_c6(tmp_path, monkeypatch, tool, options, feature):
    store = Store(tmp_path)
    design = {"name": "c6", "width": 45, "height": 35, "layers": 2, "components": [{
        "ref": "U1", "mpn": "ESP32-C6-MINI-1-N4", "value": "ESP32-C6-MINI-1-N4",
        "footprint": "RF_Module:ESP32-C6-MINI-1", "x": 18, "y": 14, "pins": {"6": "OUT"},
    }]}
    revision = store.save(design, None)["revision"]
    monkeypatch.setattr(presence, "available", lambda *_: True)
    monkeypatch.setattr(experiments.shutil, "which", lambda _: "/usr/bin/ngspice")
    server = create_server(store, hosted=True)
    target = {"name": "c6", "expected": revision, "ref": "U1"}
    flash = assembled(esp_build(13), bootloader_offset=0)
    call(server, "firmware_register", **target, flash_b64=base64.b64encode(flash).decode())

    with pytest.raises(ToolError, match=rf"{feature}.*classic ESP32.*{C6_TARGET}"):
        call(server, tool, **target, **options)
    assert ledger_for(store, "c6").queued("hosted") == []


def test_c6_network_worker_refuses_before_opening_a_peer():
    class Backend:
        def execute(self, *_args, **_options):
            pytest.fail("C6 reached the classic network emulator")

    run = {"id": "c6-test", "target": C6_TARGET, "scenario": {
        "id": "websocket-v1", "end_ns": 1_000_000,
        "network": {"hostname": "device.test", "path": "/client", "message": "on", "gpio": 3, "level": 1},
    }}
    with pytest.raises(ValueError, match=rf"Network.*{C6_TARGET}"):
        experiments.network(run, Backend(), None, {3}, lambda: None)


def test_c6_coupling_worker_refuses_before_preparing_a_classic_scenario(monkeypatch):
    design = json.loads((ROOT / "examples/coupling/oscillator.json").read_text())

    def solver_build():
        pytest.fail("C6 reached the classic coupling solver")

    monkeypatch.setattr(coupled.matrix, "solver_build", solver_build)
    run = {"target": C6_TARGET, "ref": "U1", "image": "a" * 64,
           "scenario": {"coupled": {"coupling": "oscillator", "corner": "nominal"}}}
    with pytest.raises(ValueError, match=rf"coupling.*{C6_TARGET}"):
        coupled.execute(design, run, bytes(4 * 1024**2), FakeBackend(), None, lambda: None)


def test_coupling_preserves_inconclusive_verdict_and_image(guest, monkeypatch):
    store, server, args, image = guest
    capabilities = call(server, "simulation_capabilities")
    assert "firmware_couple" in capabilities["firmware"]
    monkeypatch.setattr(coupled.matrix, "solver_build", lambda: "solver")
    request = {**args, "coupling": "oscillator", "corner": "nominal"}
    run = call(server, "firmware_couple", **request)
    assert run["kind"] == "experiment" and run["image"] == image
    assert run["scenario"]["coupled"]["solver_build"] == "solver"

    def execute(design, claimed, flash, backend, marker, look):
        look()
        assert claimed["image"] == image and len(flash) == 4 * 1024**2
        return "test", {"mode": "closed-loop", "status": "inconclusive", "qualifying": False,
                        "corners": [{"corner": "nominal", "checks": [{"status": "pass"}]}]}

    monkeypatch.setattr(coupled, "execute", execute)
    assert run_one(store, args["name"], "hosted", FakeBackend())
    outcome = call(server, "lab_run_status", name=args["name"], run_id="fw-" + run["id"], wait_s=0)
    assert outcome["answer"]["status"] == "unknown"
    assert outcome["answer"]["checks"][0]["report"]["status"] == "inconclusive"
    with pytest.raises(ToolError, match="corner"):
        call(server, "firmware_couple", **{**request, "corner": "nonexistent"})


def test_experiment_discovery_agrees_between_firmware_and_simulation(guest, monkeypatch):
    _, server, args, _ = guest
    for supported in (False, True):
        monkeypatch.setattr(presence, "available", lambda *_args, enabled=supported: enabled)
        firmware = call(server, "firmware_capabilities", name=args["name"])
        assert firmware["experiments"] == call(server, "simulation_capabilities")["experiments"]
        assert firmware["experiments"]["firmware_network"] is supported
        assert firmware["uart_input"]["port"] == 0 and firmware["uart_input"]["baud"] == 115200
        assert firmware["uart_input"]["qualifying"] is False


@pytest.mark.parametrize("timing,verdict", [("after", "unknown"), ("before", "fail"), ("during", "unknown"),
                                            ("unchanged", "fail")])
def test_network_observations_follow_the_message(guest, timing, verdict):
    store, server, args, _ = guest
    run = call(server, "firmware_network", **args, hostname="device.test", path="/client",
               message="on", gpio=18, level=1, end_ns=1000000)

    class Backend(FakeBackend):
        def execute(self, run_id, stage, end_ns, pump, *, peer):
            assert peer == {"hostname": "device.test", "path": "/client", "message": "on"}
            initial = "H D" if timing == "unchanged" else "L N"
            prefix = "trace-tap 1\n" + initial_pads(g18=initial) + "R 0 f 1 1\n"
            tap = prefix + "P 1000 18 H N gpio p\n"
            (stage.path / "tap.txt").write_text(tap)
            (stage.path / "lab.events").write_text("trace-lab 1\n")
            (stage.path / "uart.log").write_bytes(b"")
            peer["observations"] = {"observed_host": "device.test", "dns_answer_count": 1, "upgrade_count": 2,
                                    "reconnect_count": 1, "message_tap_bytes": len(tap if timing == "before" else prefix),
                                    "handoff_end_bytes": len(prefix if timing in {"after", "unchanged"} else tap)}
            return "emulator:test"

    assert run_one(store, args["name"], "hosted", Backend())
    result = call(server, "firmware_results", name=args["name"], run_id=run["id"])
    assert result["status"] == verdict, result["checks"]
    assert result["checks"][0]["report"]["reconnect_count"] == 1
    assert result["checks"][0]["report"]["observed_sequence"] == (timing == "after")
    assert result["checks"][0]["report"]["ordering_ambiguous"] == (timing == "during")


def test_stopping_a_coupling_interrupts_the_active_solver(tmp_path):
    from tracecad.sim.allowance import Ended, interruptible
    from tracecad.sim.backends import ngspice

    executable = tmp_path / "solver"
    executable.write_text("#!/bin/sh\nexec sleep 5\n")
    executable.chmod(0o700)

    def stop():
        raise Ended("STOPPED")

    with interruptible(stop), pytest.raises(Ended, match="STOPPED"):
        ngspice._execute(str(executable), "case\n.end\n", timeout_s=2)
