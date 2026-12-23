import json
from pathlib import Path

import producer
from driver.entities import ENTITIES

STORED = Path(__file__).resolve().parents[1] / "data"
SCENARIOS = ("provisioning", "broker-restart", "silent-time-server", "update-refusals")


def test_the_stored_files_are_what_the_producer_writes(tmp_path):
    for scenario in SCENARIOS:
        producer.produce(tmp_path, scenario)
    names = sorted(path.name for path in tmp_path.iterdir())
    assert names == sorted(f"{scenario}-{kind}" for scenario in SCENARIOS
                           for kind in ("observations.jsonl", "tap.txt", "run.json"))
    for name in names:
        assert (tmp_path / name).read_bytes() == (STORED / name).read_bytes(), name


def test_every_stored_file_is_complete_and_has_no_secret():
    secrets = ("planted-passphrase-value", "planted-board-password-0001", "cd" * 32)
    for scenario in SCENARIOS:
        text = (STORED / f"{scenario}-observations.jsonl").read_text()
        rows = [json.loads(line) for line in text.splitlines()]
        assert rows[0]["kind"] == "start" and rows[0]["scenario"] == scenario
        assert rows[-1]["kind"] == "end" and rows[-1]["status"] == "complete"
        assert not any(secret in text for secret in secrets)


def test_the_discovery_rows_name_only_known_entities():
    for scenario in SCENARIOS:
        for line in (STORED / f"{scenario}-observations.jsonl").read_text().splitlines():
            if '"kind":"discovery"' in line:
                assert all(topic in ENTITIES for topic in json.loads(line)["topics"])
