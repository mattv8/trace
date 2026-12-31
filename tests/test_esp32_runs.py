"""Run directories: where every launch's private directories are created, shared by both commands."""

from pathlib import Path

from tracecad.esp32 import runs


def test_the_default_root_is_under_the_home_directory_the_engine_shares(monkeypatch):
    # root() would create the directory, so compare the default constant instead of calling it.
    monkeypatch.delenv(runs.RUNS_ENVIRONMENT, raising=False)
    assert runs.RUNS_ROOT == Path.home() / ".cache" / "trace-esp32"


def test_the_environment_variable_moves_the_root(monkeypatch, tmp_path):
    monkeypatch.setenv(runs.RUNS_ENVIRONMENT, str(tmp_path / "elsewhere"))
    assert runs.root() == tmp_path / "elsewhere" and (tmp_path / "elsewhere").is_dir()


def test_a_run_directory_is_created_under_the_root_and_removed_afterwards(monkeypatch, tmp_path):
    monkeypatch.delenv(runs.RUNS_ENVIRONMENT, raising=False)
    monkeypatch.setattr(runs, "RUNS_ROOT", tmp_path / "root")
    with runs.run_directory("trace-esp32-probe-") as path:
        assert path.is_dir() and path.parent == (tmp_path / "root").resolve()
        assert path.name.startswith("trace-esp32-probe-")
        kept = path
    assert not kept.exists()


def test_the_refusal_for_an_engine_that_cannot_see_the_directory_names_the_setting(tmp_path):
    message = runs.engine_cannot_see_message(tmp_path / "run")
    assert "TRACE_ESP32_RUNS" in message and "cannot see" in message and str(tmp_path / "run") in message
    assert runs.ENGINE_CANNOT_SEE == "bind source path does not exist"
