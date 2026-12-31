import signal
import subprocess
import sys
import threading
import types

import pytest

from tracecad import cli
from tracecad.firmware import health, worker
from tracecad.store import Store


def test_cad_worker_only_starts_field_lane(tmp_path, monkeypatch):
    def stop_after_check(self):
        names = {thread.name for thread in threading.enumerate()}
        assert "FieldLane" in names
        assert "ImpedanceLane" not in names
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.Jobs, "run_once", stop_after_check)
    with pytest.raises(KeyboardInterrupt):
        cli.run_cad_worker(Store(tmp_path))
    assert "FieldLane" not in {thread.name for thread in threading.enumerate()}


def test_firmware_worker_requires_emulator_directory(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("TRACE_EMULATOR_DIR", raising=False)
    monkeypatch.setenv("TRACE_HOME", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["tracecad", "firmware-worker"])
    with pytest.raises(SystemExit):
        cli.main()
    assert "requires TRACE_EMULATOR_DIR" in capsys.readouterr().err


def test_firmware_worker_zero_places_does_not_construct_scheduler(tmp_path, monkeypatch):
    monkeypatch.setattr(worker.execution, "service_places", lambda: ())
    monkeypatch.setattr(worker, "Serving", lambda *args: pytest.fail("scheduler started"))
    monkeypatch.setattr(worker.time, "sleep", lambda _: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        worker.work(Store(tmp_path), origin="hosted", backend="service")


def test_zero_place_worker_registers_sigterm_before_waiting(tmp_path, monkeypatch):
    handlers = {}
    monkeypatch.setattr(worker.execution, "service_places", lambda: ())
    monkeypatch.setattr(worker.signal, "signal", lambda sig, handler: handlers.update({sig: handler}))

    def terminate(_seconds):
        assert signal.SIGTERM in handlers
        handlers[signal.SIGTERM](signal.SIGTERM, None)

    monkeypatch.setattr(worker.time, "sleep", terminate)
    with pytest.raises(SystemExit) as result:
        worker.work(Store(tmp_path), origin="hosted", backend="service")
    assert result.value.code == 0


def test_health_tracks_worker_lock(tmp_path, monkeypatch):
    marker = tmp_path / "health"
    monkeypatch.setattr(health, "MARKER", marker)
    with pytest.raises(SystemExit):
        health.main()
    with health.running():
        result = subprocess.run(
            [sys.executable, "-c",
             ("from pathlib import Path; from tracecad.firmware import health; "
              f"health.MARKER = Path({str(marker)!r}); health.main()")],
            check=False,
        )
        assert result.returncode == 0
    with pytest.raises(SystemExit):
        health.main()


def test_sim_worker_calls_queue_worker(tmp_path, monkeypatch):
    called = []
    module = types.ModuleType("tracecad.lab_runs.worker")
    module.work = lambda store: called.append(store.root)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setenv("TRACE_HOME", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["tracecad", "sim-worker"])
    cli.main()
    assert called == [tmp_path]


@pytest.mark.parametrize("flag", [False, True])
def test_serve_passes_sim_worker_only_when_requested(tmp_path, monkeypatch, flag):
    import uvicorn

    import tracecad.api

    calls = []
    monkeypatch.setattr(tracecad.api, "create_app", lambda *args, **kwargs: calls.append(kwargs) or object())
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: None)
    monkeypatch.setenv("TRACE_HOME", str(tmp_path))
    monkeypatch.delenv("TRACE_IDENTITY_DB", raising=False)
    monkeypatch.delenv("TRACE_IDENTITY_DB_FILE", raising=False)
    monkeypatch.setattr(sys, "argv", ["tracecad", "serve", *(["--sim-worker"] if flag else [])])
    cli.main()
    assert calls == [{"sim_worker": True} if flag else {}]
