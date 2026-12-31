import json
import shutil
import sys
import warnings
from pathlib import Path

import pytest

from tracecad.esp32 import suite

SOURCE = Path(__file__).resolve().parent / "data" / "network_suite"


def test_load_snapshots_and_judges(tmp_path):
    source = tmp_path / "source"
    shutil.copytree(SOURCE, source)
    loaded = suite.load(source, tmp_path / "private")
    (source / "judge.py").write_text("raise RuntimeError()")
    run = suite.Run("hello", ({"kind": "uart", "class": "greeting"},), None, 1, False, (), None)
    assert loaded.judge("hello", run) == [suite.Check("greeted", "pass", "Greeting observed.")]
    assert loaded.directory.joinpath("judge.py").is_file()


def test_run_rows_are_deeply_read_only():
    source = {"fields": {"values": [1]}}
    run = suite.Run("hello", (source,), None, 1, False, (), None)
    source["fields"]["values"].append(2)
    assert run.rows[0]["fields"]["values"] == (1,)
    with pytest.raises(TypeError):
        run.rows[0]["fields"]["new"] = 1


def test_hardlinked_files_are_read(tmp_path):
    import os

    source = tmp_path / "source"
    shutil.copytree(SOURCE, source)
    os.link(source / "suite.json", source / "extra")
    assert suite.load(source, tmp_path / "private").manifest.id == "demo-sensor"


def test_manifest_schema_alias_has_no_shadow_warning():
    with warnings.catch_warnings(record=True) as found:
        manifest = suite.Manifest.model_validate_json((SOURCE / "suite.json").read_bytes())
    assert manifest.schema_ == "trace.network-suite/1"
    assert manifest.model_dump(by_alias=True)["schema"] == manifest.schema_
    assert not found


def test_judge_module_is_registered_for_dataclasses(tmp_path):
    source = tmp_path / "source"
    shutil.copytree(SOURCE, source)
    (source / "judge.py").write_text(
        'from __future__ import annotations\nfrom dataclasses import dataclass\n'
        '@dataclass\nclass Result:\n    value: str\n'
        'def judge(scenario, run):\n    return []\n'
    )
    loaded = suite.load(source, tmp_path / "private")
    assert f"_trace_suite_judge_{loaded.sha256[:16]}" in sys.modules


def test_failed_import_removes_module(tmp_path):
    source = tmp_path / "source"
    shutil.copytree(SOURCE, source)
    (source / "judge.py").write_text("raise RuntimeError('sensitive')\n")
    before = set(sys.modules)
    with pytest.raises(ValueError, match="judge.py") as error:
        suite.load(source, tmp_path / "private")
    assert "sensitive" not in str(error.value)
    assert error.value.__cause__ is None
    assert not (set(sys.modules) - before) & {name for name in sys.modules if name.startswith("_trace_suite_judge_")}


def test_judge_can_print_at_import(tmp_path, capsys):
    source = tmp_path / "source"
    shutil.copytree(SOURCE, source)
    (source / "judge.py").write_text("print('hello')\ndef judge(scenario, run):\n    return []\n")
    suite.load(source, tmp_path / "private")
    assert capsys.readouterr().out == "hello\n"


@pytest.mark.parametrize("entry", ["link", "fifo", "many", "large"])
def test_refuses_unsafe_entries(tmp_path, entry):
    source = tmp_path / "source"
    shutil.copytree(SOURCE, source)
    if entry == "link":
        (source / "extra").symlink_to("suite.json")
    elif entry == "fifo":
        import os
        os.mkfifo(source / "extra")
    elif entry == "large":
        (source / "extra").write_bytes(b"x" * 1_048_577)
    else:
        for i in range(65):
            (source / f"extra{i}").touch()
    with pytest.raises(ValueError):
        suite.load(source, tmp_path / "private")


@pytest.mark.parametrize("body", [
    "raise RuntimeError()",
    "from tracecad.esp32.suite import Check\nreturn [Check('wrong', 'pass', 'ok')]",
    "import sibling\nreturn []",
])
def test_bad_judge_is_unknown(tmp_path, body):
    source = tmp_path / "source"
    shutil.copytree(SOURCE, source)
    (source / "judge.py").write_text("def judge(scenario, run):\n    " + body.replace("\n", "\n    ") + "\n")
    loaded = suite.load(source, tmp_path / "private")
    run = suite.Run("hello", (), None, 1, False, (), None)
    assert loaded.judge("hello", run) == [
        suite.Check("greeted", "unknown", "The suite's judge did not return its declared checks.")
    ]


def manifest_data():
    return json.loads((SOURCE / "suite.json").read_text(encoding="utf-8"))


def manifest_with(scenarios, **changes):
    data = manifest_data()
    data["scenarios"] = scenarios
    data.update(changes)
    return data


def scenario_with(**changes):
    return {**manifest_data()["scenarios"][0], **changes}


def test_a_suite_has_at_most_sixteen_scenarios():
    scenarios = [scenario_with(id=f"s{number}") for number in range(17)]
    with pytest.raises(ValueError):
        suite.Manifest.model_validate(manifest_with(scenarios))
    assert len(suite.Manifest.model_validate(manifest_with(scenarios[:16])).scenarios) == 16


def test_a_scenario_has_at_most_eight_controls():
    actions = ["stop-broker", "start-broker"] * 4
    assert len(suite.Manifest.model_validate(manifest_with([scenario_with(controls=actions)])).scenarios) == 1
    with pytest.raises(ValueError):
        suite.Manifest.model_validate(manifest_with([scenario_with(controls=[*actions, "stop-broker"])]))


@pytest.mark.parametrize("name", ["runs", "complete", "tap", "controls", "resets", "driver-identity", "ap-handshake"])
def test_a_suite_check_may_not_repeat_a_common_check(name):
    with pytest.raises(ValueError):
        suite.Manifest.model_validate(manifest_with([scenario_with(checks=[name])]))


def test_titles_of_the_suite_and_its_scenarios_are_at_most_128_characters():
    with pytest.raises(ValueError):
        suite.Manifest.model_validate(manifest_with([scenario_with()], title="x" * 129))
    with pytest.raises(ValueError):
        suite.Manifest.model_validate(manifest_with([scenario_with(title="x" * 129)]))
    suite.Manifest.model_validate(manifest_with([scenario_with(title="x" * 128)], title="x" * 128))
