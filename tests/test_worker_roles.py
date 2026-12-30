import sys
import types

import pytest

from tracecad import cli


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
