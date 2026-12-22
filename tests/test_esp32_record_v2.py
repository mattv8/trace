"""Network suite and launch identities in stored records."""

import hashlib
import json
import uuid

import pytest

from tracecad import evidence
from tracecad.esp32 import record as records

LAUNCHES = [uuid.uuid4().hex for _ in range(3)]
DIGESTS = ["a" * 64, "b" * 64, "c" * 64]
SUITE = evidence.NetworkSuite.model_validate({
    "id": "demo-suite", "title": "Demo suite", "sha256": "a" * 64, "driver_sha256": "b" * 64,
    "scenarios": [{"id": "hello", "title": "Hello", "checks": ["observed"]}],
})


def subject():
    outputs = {name: hashlib.sha256(name.encode()).hexdigest() for name in records.BUILD_OUTPUTS}
    build = records.BuildRecord("a" * 64, None, False, None, False, "production-image", outputs=outputs)
    return records.subject(
        "production-image", "tinypico", build_record=build, source_commit="c" * 40,
        source_commit_verified=False, toolchain={"platform": "espressif32"},
    )


def scenario(**changes):
    fields = {"id": "hello", "passed": True, "checks": [], "runs": 3, "reproducibility": "outcome",
              "observations_sha256": DIGESTS, "launch_ids": LAUNCHES}
    fields.update(changes)
    return evidence.Scenario(**fields)


def assembled(suite, scenarios):
    return records.assemble(
        method="emulated-system", subject=subject(),
        emulator=evidence.Emulator(base_commit="b" * 40, patch_series_sha256="a" * 64, binary_sha256="d" * 64,
                                   options=["-machine", "esp32"], seed=1),
        models=[], scenarios=scenarios, interventions=[], limitations=[], created_at="2026-12-22T00:00:00+00:00",
        network_suite=suite,
    )


def test_the_suite_is_written_when_given():
    data = json.loads(assembled(SUITE, [scenario()]).model_dump_json(by_alias=True))
    assert data["network_suite"] == SUITE.model_dump()
    assert data["scenarios"][0]["launch_ids"] == LAUNCHES


def test_network_record_without_suite_is_refused():
    with pytest.raises(ValueError):
        assembled(None, [scenario()])


def test_a_network_record_whose_launch_ids_do_not_follow_the_digests_is_refused():
    with pytest.raises(ValueError):
        assembled(SUITE, [scenario(launch_ids=LAUNCHES[:2])])
