"""The judge on the stored runs, through the host's own reader, tap decoder and suite loader, as the host runs it."""

import json
import tempfile
from pathlib import Path

import pytest

from tracecad.esp32 import observations, suite, tap

SUITE = Path(__file__).resolve().parents[1] / "network"
DATA = Path(__file__).resolve().parent / "data"
FRESHNESS = {"discovery-republished", "online-republished", "state-republished"}
SCENARIO_IDS = [item["id"] for item in json.loads((SUITE / "suite.json").read_text(encoding="utf-8"))["scenarios"]]


@pytest.fixture(scope="module")
def loaded():
    with tempfile.TemporaryDirectory() as private:
        yield suite.load(SUITE, Path(private))


def run_for(loaded_suite, scenario_id: str) -> suite.Run:
    manifest = loaded_suite.manifest
    scenario = loaded_suite.scenario(scenario_id)
    facts = json.loads((DATA / f"{scenario_id}-run.json").read_text(encoding="utf-8"))
    parsed = observations.parse((DATA / f"{scenario_id}-observations.jsonl").read_bytes(), scenario=scenario_id)
    decoded = tap.decode((DATA / f"{scenario_id}-tap.txt").read_text(encoding="utf-8"), pins=manifest.pins,
                         duration_ns=scenario.end_ns, method="emulated-system")
    actions = tuple((action["action"], action["exit"]) for action in facts["actions"])
    return suite.Run(scenario_id, parsed.rows, decoded, scenario.end_ns, scenario.ntp_silent, actions, "1.1.0")


@pytest.mark.parametrize("scenario_id", SCENARIO_IDS)
def test_the_stored_run_passes_every_check_but_the_freshness_checks(loaded, scenario_id):
    checks = loaded.judge(scenario_id, run_for(loaded, scenario_id))
    assert [check.name for check in checks] == list(loaded.scenario(scenario_id).checks)
    for check in checks:
        expected = "unknown" if check.name in FRESHNESS else "pass"
        assert check.status == expected, (scenario_id, check.name, check.detail)
