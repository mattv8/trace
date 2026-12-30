import base64
import copy
import hashlib

import pytest

from tests.test_firmware_service import Store
from tracecad.fabrication import _firmware_reasons
from tracecad.firmware.inventory import inventory, non_programmable
from tracecad.firmware.qualification import digest, evaluate, release_firmware_summary
from tracecad.firmware.service import Lab, ledger_for


@pytest.mark.parametrize("value", [
    "NINA-W106-00B", "ESP32-MINI-1-N4", "ESP32-S3-WROOM-1",
])
def test_conflicting_recognised_value_cannot_be_declared_non_programmable(value):
    design = {"components": [{
        "ref": "U1", "mpn": "UNREVIEWED", "value": value, "pins": {},
        "non_programmable": {
            "mpn": "UNREVIEWED", "reason": "Fixed function", "source": "https://example.com/part",
        },
    }]}
    assert inventory(design)[0]["issues"]
    assert non_programmable(design) == []
    result = evaluate(design, "revision", {})
    assert result["status"] == "blocked"
    assert result["blockers"]


def test_nina_registration_and_qualification_bindings(tmp_path):
    store = Store(tmp_path)
    store.design = {"name": "test", "components": [
        {"ref": "U1", "mpn": "NINA-W106-00B", "pins": {"7": "signal"}},
    ]}
    lab = Lab(store, "local")
    revision = store.revision
    image = b"x" * (4 * 1024 * 1024)
    encoded = base64.b64encode(image).decode()
    assignment = lab.register("test", revision, "U1", encoded)
    assert assignment["target"] == "nina-w106-00b"
    assert assignment["image"] == hashlib.sha256(image).hexdigest()
    with pytest.raises(ValueError, match="exactly 4 MiB"):
        lab.register("test", revision, "U1", base64.b64encode(image[:-1]).decode())

    lab.scenario("test", revision, "U1", {
        "id": "functional", "end_ns": 100, "checks": [{"kind": "level", "gpio": 32}],
    })
    ledger = ledger_for(store, "test")
    run = ledger.enqueue(revision, digest(store.design), "U1", "functional", "qualification", "local")
    ledger.claim("local")
    ledger.finish(run["id"], "pass", [{"status": "pass"}], "engine")
    snapshot = ledger.snapshot(revision)
    evaluation = evaluate(store.design, revision, snapshot)
    assert evaluation["status"] == "pass"
    assert evaluation["rows"][0]["scenario"] == "functional"
    assert evaluation["rows"][0]["status"] == "pass"
    binding = {"revision": revision, "design_sha256": digest(store.design), "evaluation": evaluation}
    assert _firmware_reasons(store.design, revision, binding) == []
    assert _firmware_reasons(store.design, "b" * 32, binding)
    assert _firmware_reasons({**store.design, "name": "changed"}, revision, binding)

    wrong_target = copy.deepcopy(snapshot)
    for item in wrong_target["history"]:
        item["target"] = "nina-w106-10b"
    wrong_evaluation = evaluate(store.design, revision, wrong_target)
    assert wrong_evaluation["status"] == "blocked"
    assert release_firmware_summary(wrong_evaluation)["status"] == "skipped"
    assert _firmware_reasons(store.design, revision, {**binding, "evaluation": wrong_evaluation}) == []

    run = ledger.enqueue(revision, digest(store.design), "U1", "functional", "qualification", "local")
    ledger.claim("local")
    ledger.finish(run["id"], "fail", [{"status": "fail"}], "engine")
    failed_evaluation = evaluate(store.design, revision, ledger.snapshot(revision))
    assert _firmware_reasons(store.design, revision, {**binding, "evaluation": failed_evaluation}) == [
        "firmware: U1: functional: Unresolved failed test"]
