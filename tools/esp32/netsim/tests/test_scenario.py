import json

import pytest
from netsim.scenario import MAX_END_NS, ScenarioError, load

DIGEST = "ab" * 32


def _write(tmp_path, **changes):
    data = {"schema": "trace.network-scenario/1", "id": "hello", "end_ns": 5_000_000_000,
            "suite_sha256": DIGEST, "firmware_version": None, "manifest_target": None}
    data.update(changes)
    path = tmp_path / "scenario.json"
    path.write_text(json.dumps(data))
    return path


def test_loads_a_scenario_with_nulls(tmp_path):
    scenario = load(_write(tmp_path))
    assert (scenario.id, scenario.end_ns, scenario.suite_sha256) == ("hello", 5_000_000_000, DIGEST)
    assert scenario.firmware_version is None and scenario.manifest_target is None


def test_loads_the_optional_values(tmp_path):
    scenario = load(_write(tmp_path, firmware_version="1.2.3", manifest_target="acme-board.v2"))
    assert scenario.firmware_version == "1.2.3"
    assert scenario.manifest_target == "acme-board.v2"


@pytest.mark.parametrize("changes", [
    {"schema": "trace.network-scenario/2"},
    {"id": "Hello"},
    {"id": ""},
    {"end_ns": 0},
    {"end_ns": MAX_END_NS + 1},
    {"end_ns": True},
    {"suite_sha256": "AB" * 32},
    {"suite_sha256": "ab"},
    {"firmware_version": ""},
    {"firmware_version": "é"},
    {"manifest_target": "Has Space"},
    {"manifest_target": 3},
])
def test_refuses_bad_values(tmp_path, changes):
    with pytest.raises(ScenarioError):
        load(_write(tmp_path, **changes))


def test_refuses_an_extra_key(tmp_path):
    path = _write(tmp_path)
    data = json.loads(path.read_text())
    data["note"] = "x"
    path.write_text(json.dumps(data))
    with pytest.raises(ScenarioError):
        load(path)


def test_refuses_a_repeated_key(tmp_path):
    path = tmp_path / "scenario.json"
    path.write_text('{"schema":"trace.network-scenario/1","id":"hello","id":"hello",'
                    '"end_ns":1,"suite_sha256":"' + DIGEST
                    + '","firmware_version":null,"manifest_target":null}')
    with pytest.raises(ScenarioError, match="scenario file cannot be read or parsed"):
        load(path)


def test_refuses_a_missing_file(tmp_path):
    with pytest.raises(ScenarioError):
        load(tmp_path / "absent.json")
