import hashlib
import json

import pytest

from tracecad.sim import models, qualification


def test_inspect_historical_model():
    digest = "2bbcb5b69cff540779bbf223ab410e67180cb5d5ad874ae20709c0d7879aa464"
    manifest = models.inspect_pinned("lmr36510a", digest=digest)
    assert manifest["version"] == "3"
    assert manifest["digest"] == digest
    assert manifest["newer_version"] == {
        "version": "5", "digest": "2eb915e5b6aee0fc01d4129b489ff0270d6c58f02e42cf6c47d58f1fcb7ef33f",
    }
    assert len(manifest["limitations_sha256"]) == 64
    assert manifest["limitations_sha256"] == hashlib.sha256(
        json.dumps(manifest["corrected_limitations"]).encode()).hexdigest()
    assert manifest["release_notices"]


def test_inspect_unpinned_and_reject_unknown_digest():
    assert models.inspect_pinned("port") == models.inspect("port")
    with pytest.raises(ValueError, match="unavailable"):
        models.inspect_pinned("ss110", digest="0" * 64)


@pytest.mark.parametrize("digest", ["A" * 64, "a" * 63, 123, "g" * 64])
def test_rejects_invalid_digest(digest):
    with pytest.raises(ValueError, match="invalid model digest"):
        models.inspect_pinned("port", digest=digest)


def test_pinned_head_and_private_model(tmp_path, monkeypatch):
    head = models.inspect("ss110")
    assert models.inspect_pinned("ss110", digest=head["digest"])["newer_version"] is None
    monkeypatch.setenv("TRACE_MODEL_DIR", str(tmp_path))
    private = models.import_model({
        "mpn": "X", "manufacturer": "Fixture", "footprint": "Test:D",
        "source": "fixture", "license": "local-use", "version": "1", "spice": ".model sample D (is=1e-14)",
    })
    assert models.inspect_pinned(private["id"], digest=private["digest"]) == models.inspect(private["id"])
    with pytest.raises(ValueError, match="unavailable"):
        models.inspect_pinned(private["id"], digest="0" * 64)


def test_historical_corrections_do_not_mutate_released_limitations():
    digest = "8a0bd1769ad660a9f8527e2db7d99febde39f466d5dabcc4fa61474e90b7a382"
    pinned = models.inspect_pinned("smaj33a", digest=digest)
    assert pinned["limitations"] == models._released("smaj33a", digest)["limitations"]
    assert pinned["release_notices"][0]["code"] == "KNOWN_FAULT"
    assert pinned["release_notices"][0]["cured_by"] == "2"


def test_preflight_and_pinned_inspection_share_limitations_digest():
    digest = "2bbcb5b69cff540779bbf223ab410e67180cb5d5ad874ae20709c0d7879aa464"
    manifest = models.inspect_pinned("lmr36510a", digest=digest)
    pins = {pad: f"net{pad}" for pad in manifest["pin_map"].values()}
    design = {
        "components": [{"ref": "U1", "mpn": manifest["mpn"], "footprint": manifest["footprint"], "pins": pins}],
        "simulation_spec": {"version": 1, "ground": "GND", "bindings": {
            "U1": {"model": "lmr36510a", "digest": digest, "pin_map": manifest["pin_map"]},
        }},
    }
    assert qualification.preflight(design)["packaged"][0]["limitations_sha256"] == manifest["limitations_sha256"]
