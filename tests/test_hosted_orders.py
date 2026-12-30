import json
from types import SimpleNamespace

import pytest

from tracecad import lab
from tracecad.lab_runs import orders
from tracecad.lab_runs.run import Order
from tracecad.sim import campaigns, diagnostic_suite


def test_refuses_unidentified_callable():
    order = Order("project", "a" * 32, {}, {}, dict)
    with pytest.raises(ValueError):
        orders.encode(order)


def test_refuses_local_only_source():
    order = Order("project", "a" * 32, {}, {}, dict, source="cli", hosted={"type": "lab"})
    with pytest.raises(ValueError):
        orders.encode(order)


def test_rejects_malformed_descriptor():
    with pytest.raises(ValueError):
        orders.decode(None, "project", "b" * 32, json.dumps({"version": 99}))


def test_large_unicode_settings_fit_hosted_descriptor():
    settings = {"points": ["é" * 30] * 4096}
    order = Order("project", "a" * 32, settings, {}, dict, hosted={"type": "lab"})
    payload = orders.encode(order)
    assert len(payload.encode()) > 256 * 1024 - 20000
    assert "\\u00e9" not in payload
    assert json.loads(payload)["settings"] == settings


def test_generator_settings_round_trip_with_descriptor_overhead(monkeypatch):
    revision, run_id = "a" * 32, "b" * 32
    points = [[index * 0.000123456789012345, index * 0.000987654321098765] for index in range(4096)]
    settings = {"points": points, "label": "é" * 50000}
    design = {"simulation_spec": {"testbenches": []}}
    store = SimpleNamespace(inspect=lambda name, rev: {"revision": revision, "design": design})
    monkeypatch.setattr(lab, "_has_private_models", lambda design: False)
    monkeypatch.setattr(diagnostic_suite, "current", lambda *args: {"digest": None})
    order = lab.order(store, "project", lab.Run(revision=revision, settings=settings))
    payload = orders.encode(order)
    assert len(payload.encode()) > 256 * 1024
    assert orders.decode(store, "project", run_id, payload).settings == settings


def test_descriptor_size_remains_bounded():
    order = Order("project", "a" * 32, {"value": "x" * orders.MAX_BYTES}, {}, dict, hosted={"type": "lab"})
    with pytest.raises(ValueError):
        orders.encode(order)


def test_field_record_check_runs_only_when_work_executes(monkeypatch):
    revision = "a" * 32
    design = {"simulation_spec": {"testbenches": [{"id": "b", "analysis": "analog"}]}}
    store = SimpleNamespace(inspect=lambda name, rev: {"revision": revision, "design": design})
    calls = []
    monkeypatch.setattr(lab, "_has_private_models", lambda design: False)
    monkeypatch.setattr(lab, "_can_have_fields", lambda *args: calls.append(True) or True)
    monkeypatch.setattr(diagnostic_suite, "current", lambda *args: {"digest": None})
    monkeypatch.setattr(lab, "_analyze", lambda *args, **kwargs: {"record": args[4]})
    original = lab.order(store, "project", lab.Run(revision=revision, settings={}))
    assert calls == []
    assert original.work(None)["record"] is True
    assert calls == [True]


@pytest.mark.parametrize("digest", [None, "c" * 64])
def test_diagnostic_snapshot_is_pinned(monkeypatch, digest):
    revision, run_id = "a" * 32, "b" * 32
    design = {"simulation_spec": {"testbenches": [{"id": "b", "analysis": "analog"}]}}
    store = SimpleNamespace(inspect=lambda name, rev: {"revision": revision, "design": design})
    old = {"revision": revision, "digest": digest, "spec": {"testbenches": []}}
    monkeypatch.setattr(lab, "_has_private_models", lambda design: False)
    monkeypatch.setattr(lab, "_can_have_fields", lambda *args: True)
    monkeypatch.setattr(diagnostic_suite, "current", lambda *args: old)
    monkeypatch.setattr(diagnostic_suite, "pinned", lambda *args: old)
    monkeypatch.setattr(lab, "_analyze", lambda *args, **kwargs: {"record": args[4], **kwargs})
    original = lab.order(store, "project", lab.Run(revision=revision, settings={}))
    payload = orders.encode(original)
    expected = original.work(None)
    monkeypatch.setattr(diagnostic_suite, "current", lambda *args: {"digest": "d" * 64, "spec": {}})
    monkeypatch.setattr(lab, "_can_have_fields", lambda *args: False)
    restored = orders.decode(store, "project", run_id, payload)
    assert restored.id == run_id
    assert restored.work(None)["record"] is False
    assert {k: v for k, v in restored.work(None).items() if k != "record"} == {
        k: v for k, v in expected.items() if k != "record"
    }


def test_campaign_rehydrates_existing_claim_without_claiming(monkeypatch):
    revision, run_id, campaign_id = "a" * 32, "b" * 32, "c" * 64
    case = {"bench": "b", "corner": "nominal"}
    manifest = {"revision": revision, "cases": [case]}
    finished = []
    book = SimpleNamespace(status=lambda campaign: {"cases": [{"status": "running", "run_id": run_id}]},
                           finish=lambda *args: finished.append(args))
    selected = {"simulation_spec": {"testbenches": []}}
    monkeypatch.setattr(campaigns, "_prepare", lambda *args, **kwargs: (book, manifest, {}))
    monkeypatch.setattr(campaigns.campaign_manifest, "_case_design", lambda *args: selected)
    monkeypatch.setattr(campaigns, "_work", lambda design, settings, identity, allowance: identity)
    original = Order("project", revision, case, selected, dict, kind="simulation", id=run_id,
                     hosted={"type": "campaign", "campaign": campaign_id, "ordinal": 0})
    restored = orders.decode(None, "project", run_id, orders.encode(original))
    assert restored.work(None) == {"campaign": campaign_id, "ordinal": 0, "run": run_id, "case": case}
    restored.on_result({"status": "simulated", "checks": [{"status": "pass"}]}, "result")
    assert finished[0][:3] == (campaign_id, run_id, "pass")
