"""The contract marker and the launch identities in the stored record (tierb-v2), independent of the fixtures."""

import hashlib
import json
import uuid

import pytest

from tracecad import evidence
from tracecad.esp32 import record as records

LAUNCHES = [uuid.uuid4().hex for _ in range(3)]
DIGESTS = ["a" * 64, "b" * 64, "c" * 64]


def subject():
    outputs = {name: hashlib.sha256(name.encode()).hexdigest() for name in records.BUILD_OUTPUTS}
    build = records.BuildRecord("a" * 64, None, False, None, False, "production-image", outputs=outputs)
    return records.subject(
        "production-image", "tinypico", build_record=build, source_commit="c" * 40,
        source_commit_verified=False, toolchain={"platform": "espressif32"},
    )


def scenario(**changes):
    fields = {"id": "B1", "passed": True, "checks": [], "runs": 3, "reproducibility": "outcome",
              "observations_sha256": DIGESTS, "launch_ids": LAUNCHES}
    fields.update(changes)
    return evidence.Scenario(**fields)


def assembled(contract, scenarios):
    return records.assemble(
        method="emulated-system", subject=subject(),
        emulator=evidence.Emulator(base_commit="b" * 40, patch_series_sha256="a" * 64, binary_sha256="d" * 64,
                                   options=["-machine", "esp32"], seed=1),
        models=[], scenarios=scenarios, interventions=[], limitations=[], created_at="2026-12-22T00:00:00+00:00",
        tierb_contract=contract,
    )


def test_the_marker_is_written_when_the_contract_is_given():
    data = json.loads(assembled("tierb-v2", [scenario()]).model_dump_json(by_alias=True))
    assert data["tierb_contract"] == "tierb-v2"
    assert data["scenarios"][0]["launch_ids"] == LAUNCHES


def test_the_marker_is_omitted_for_a_record_without_the_contract():
    data = json.loads(assembled(None, [scenario(launch_ids=None)]).model_dump_json(by_alias=True))
    assert "tierb_contract" not in data
    assert "launch_ids" not in data["scenarios"][0]


def test_a_marker_record_whose_launch_ids_do_not_follow_the_digests_is_refused():
    with pytest.raises(ValueError):
        assembled("tierb-v2", [scenario(launch_ids=LAUNCHES[:2])])
