import json
from pathlib import Path

from netsim import run as runner
from netsim.suite import read_tree, tree_digest

FIXTURE = Path(__file__).resolve().parent / "suite"


def _scenario(tmp_path, **changes):
    data = {"schema": "trace.network-scenario/1", "id": "hello", "end_ns": 5_000_000_000,
            "suite_sha256": tree_digest(read_tree(FIXTURE)), "firmware_version": None, "manifest_target": None}
    data.update(changes)
    (tmp_path / "scenario.json").write_text(json.dumps(data))
    return tmp_path


def test_refuses_a_suite_that_differs_from_the_recorded_digest(tmp_path, capsys):
    work = _scenario(tmp_path, suite_sha256="0" * 64)
    assert runner.run(work=work, root=tmp_path, suite=FIXTURE) == 2
    assert "refused" in capsys.readouterr().err
    assert not (work / "observations.jsonl").exists()


def test_refuses_a_scenario_id_the_suite_does_not_script(tmp_path, capsys):
    work = _scenario(tmp_path, id="absent")
    assert runner.run(work=work, root=tmp_path, suite=FIXTURE) == 2
    assert "no script" in capsys.readouterr().err
    assert not (work / "observations.jsonl").exists()


def test_refuses_a_scenario_file_that_is_not_valid(tmp_path, capsys):
    (tmp_path / "scenario.json").write_text("{}")
    assert runner.run(work=tmp_path, root=tmp_path, suite=FIXTURE) == 2
    assert "refused" in capsys.readouterr().err


def test_refuses_a_suite_that_is_not_a_directory_of_regular_files(tmp_path, capsys):
    work = _scenario(tmp_path)
    assert runner.run(work=work, root=tmp_path, suite=tmp_path / "absent") == 2
    assert "refused" in capsys.readouterr().err
