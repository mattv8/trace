import subprocess
import sys
from copy import deepcopy

import pytest

from tracecad.sim import batch_spec, campaign_manifest, campaigns


def test_case_import_does_not_load_simulation_service():
    result = subprocess.run(
        [sys.executable, "-c", ("from tracecad.sim.batch_spec import Case; import sys; "
                                "assert 'tracecad.sim.service' not in sys.modules")],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.fixture
def context(tmp_path, monkeypatch):
    monkeypatch.setattr(campaign_manifest.matrix, "matrix_identity", lambda *args: {"build": "one"})
    design = {
        "components": [{"ref": "R1", "value": "1k", "pins": {"1": "OUT", "2": "GND"}}],
        "simulation_spec": {
            "version": 1, "ground": "GND",
            "bindings": {"R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}},
            "testbenches": [{"id": "saved", "analysis": "op"}],
        },
    }

    class Store:
        def inspect(self, name, revision):
            return {"revision": revision, "design": design}

        def evidence_dir(self, name):
            return tmp_path / "evidence"

    return Store(), design


def test_selection_and_pinned_verification(context):
    store, design = context
    selection = batch_spec.selection("a" * 32, [batch_spec.Case(bench="saved")], None)
    source = batch_spec.prepare(store, "p", selection)[0]
    assert source["ordinals"] == [0]
    assert batch_spec.verify(store, "p", source) == design
    design["components"][0]["value"] = "2k"
    with pytest.raises(ValueError):
        batch_spec.verify(store, "p", source)


def test_campaign_rerun_discloses_matrix_change_and_rejects_tampering(context, monkeypatch):
    store, design = context
    original = campaign_manifest.create(design, "a" * 32, [])
    campaigns.ledger(store, "p").add(original)
    monkeypatch.setattr(campaign_manifest.matrix, "matrix_identity", lambda *args: {"build": "two"})
    source = batch_spec.prepare(store, "p", batch_spec.selection(None, None, [original["id"]]))[0]
    assert source["campaign_id"] == original["id"]
    assert source["changes"]
    assert batch_spec.verify(store, "p", source) == design
    bad = deepcopy(source)
    bad["ordinals"] = [0, 0]
    with pytest.raises(ValueError):
        batch_spec.verify(store, "p", bad)


def test_rerun_rejects_altered_original_manifest(context):
    store, design = context
    original = campaign_manifest.create(design, "a" * 32, [])
    campaigns.ledger(store, "p").add(original)
    original["cases"][0]["corner"] = "changed"
    with pytest.raises(ValueError):
        batch_spec._rerun(original, design, original["id"])


def test_missing_bindings_are_rejected(context):
    store, design = context
    design["simulation_spec"]["bindings"] = {}
    with pytest.raises(ValueError):
        batch_spec.prepare(store, "p", batch_spec.selection("a" * 32, None, None))


def test_case_selection_is_order_independent():
    one = batch_spec.Case(bench="one")
    two = batch_spec.Case(bench="two")
    assert batch_spec.selection("a" * 32, [one, two], None) == batch_spec.selection("a" * 32, [two, one], None)


@pytest.mark.parametrize("field,value", [("bench", "bad id"), ("corner", "bad/id"), ("bench", "x" * 129)])
def test_case_identifiers_follow_simulation_contract(field, value):
    with pytest.raises(ValueError):
        batch_spec.Case(**{"bench": "saved", field: value})


def test_campaign_verification_builds_matrix_once(context, monkeypatch):
    store, design = context
    original = campaign_manifest.create(design, "a" * 32, [])
    campaigns.ledger(store, "p").add(original)
    source = batch_spec.prepare(store, "p", batch_spec.selection(None, None, [original["id"]]))[0]
    calls = []

    def identity(*args):
        calls.append(args)
        return {"build": "one"}

    monkeypatch.setattr(campaign_manifest.matrix, "matrix_identity", identity)
    assert batch_spec.verify(store, "p", source) == design
    assert len(calls) == 1
    source["manifest"]["id"] = "0" * 64
    with pytest.raises(ValueError):
        batch_spec.verify(store, "p", source)


@pytest.mark.parametrize("campaign", [False, True])
def test_admission_rejects_boolean_version_with_original_digest(context, campaign):
    store, design = context
    if campaign:
        original = campaign_manifest.create(design, "a" * 32, [])
        campaigns.ledger(store, "p").add(original)
        request = batch_spec.selection(None, None, [original["id"]])
    else:
        request = batch_spec.selection("a" * 32, None, None)
    source = batch_spec.prepare(store, "p", request)[0]
    source["manifest"]["version"] = True
    with pytest.raises(ValueError):
        batch_spec.verify(store, "p", source)


@pytest.mark.parametrize("campaign", [False, True])
def test_admission_rejects_matrix_drift(context, monkeypatch, campaign):
    store, design = context
    if campaign:
        original = campaign_manifest.create(design, "a" * 32, [])
        campaigns.ledger(store, "p").add(original)
        request = batch_spec.selection(None, None, [original["id"]])
    else:
        request = batch_spec.selection("a" * 32, None, None)
    source = batch_spec.prepare(store, "p", request)[0]
    monkeypatch.setattr(campaign_manifest.matrix, "matrix_identity", lambda *args: {"build": "changed"})
    with pytest.raises(ValueError):
        batch_spec.verify(store, "p", source)


def test_pinned_reads_prefer_readonly(context):
    store, design = context
    calls = []

    def readonly(name, revision):
        calls.append((name, revision))
        return {"revision": revision, "design": design}

    def inspect(*args):
        raise AssertionError("must use readonly inspection")

    store.inspect_readonly = readonly
    store.inspect = inspect
    source = batch_spec.prepare(store, "p", batch_spec.selection("a" * 32, None, None))[0]
    assert batch_spec.verify(store, "p", source) == design
    assert calls == [("p", "a" * 32)] * 2


@pytest.mark.parametrize("revision,cases,ids", [
    (None, None, None), ("a" * 32, [], None), ("a" * 32, None, ["x"]),
    (None, None, ["x", "x"]), (None, None, []),
    ("a" * 32, [batch_spec.Case(bench="saved"), batch_spec.Case(bench="saved")], None),
])
def test_invalid_selection(revision, cases, ids):
    with pytest.raises(ValueError):
        batch_spec.selection(revision, cases, ids)
