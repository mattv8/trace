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


def test_batch_rehydrates_claim_and_rejects_tampering(tmp_path, monkeypatch):
    from tracecad.sim import batch_ledger, batch_orders, batch_spec

    revision, run_id = "a" * 32, "b" * 32
    settings = {"bench": "b", "corner": "nominal"}
    source = {"campaign_id": None, "manifest": {"id": "c" * 64, "revision": revision, "cases": [settings]},
              "ordinals": [0], "changes": [], "spec_digest": "d"}
    store = SimpleNamespace(evidence_dir=lambda name: tmp_path / "evidence")
    book = batch_ledger.ledger(store, "project")
    batch_id, _ = book.create("request", {}, [source], "owner")
    case = book.claim(batch_id, "owner", run_id)
    design = {"simulation_spec": {"testbenches": []}}
    monkeypatch.setattr(batch_spec, "verify", lambda *args: design)
    monkeypatch.setattr(campaigns.campaign_manifest, "_case_design", lambda *args: design)
    monkeypatch.setattr(campaigns, "_work", lambda design, settings, identity, allowance: identity)
    original = batch_orders.make(book, "project", batch_id, case, source, design)
    with pytest.raises(ValueError):
        batch_orders.make(book, "project", batch_id, dict(case, bench="other"), source, design)
    payload = orders.encode(original)
    restored = orders.decode(store, "project", run_id, payload)
    assert restored.bulk
    expected = {"batch_id": batch_id, "ordinal": 0, "run_id": run_id, "revision": revision,
                "bench": "b", "corner": "nominal", "campaign_id": None}
    assert restored.work(None) == expected
    data = json.loads(payload)
    for key, value in [("source", "page"), ("kind", "lab"), ("settings", {}),
                       ("profile", "passive"), ("revision", "c" * 32)]:
        changed = dict(data, **{key: value})
        with pytest.raises(ValueError):
            orders.decode(store, "project", run_id, json.dumps(changed))
    for meta in [{"type": "batch", "batch_id": batch_id, "ordinal": True},
                 {"type": "batch", "batch_id": batch_id, "ordinal": 2**100},
                 {"type": "batch", "batch_id": batch_id, "ordinal": 1},
                 {"type": "batch", "batch_id": batch_id, "ordinal": 0, "extra": 1}]:
        with pytest.raises(ValueError):
            orders.decode(store, "project", run_id, json.dumps(dict(data, hosted=meta)))
    with pytest.raises(ValueError):
        restored.on_result({"campaign_case": {}, "status": "simulated", "checks": []}, "result")
    from tracecad.sim.allowance import Ended

    book.stop(batch_id)
    with pytest.raises(Ended) as stopped:
        restored.work(None)
    assert stopped.value.code == "STOPPED"
    restored.on_result({"campaign_case": expected, "status": "simulated",
                        "checks": [{"status": "pass"}]}, "result")
    assert book.case(batch_id, 0)["status"] == "pass"
    with pytest.raises(ValueError):
        orders.decode(store, "project", run_id, payload)


@pytest.mark.parametrize(("report", "reason"), [
    ({"status": "unavailable", "diagnostics": [{"code": "SIMULATION_ERROR",
       "message": "secret /private/path"}]}, "SIMULATION_ERROR"),
    ({"status": "simulated", "checks": []}, "no checks"),
])
def test_batch_unknown_result_has_safe_reason(tmp_path, report, reason):
    from tracecad.sim import batch_ledger, batch_orders

    book = batch_ledger.BatchLedger(tmp_path / "campaigns.sqlite3")
    settings = {"bench": "b", "corner": "nominal"}
    source = {"campaign_id": None, "manifest": {"id": "c" * 64, "revision": "a" * 32, "cases": [settings]},
              "ordinals": [0], "changes": [], "spec_digest": "d"}
    batch_id, _ = book.create("request", {}, [source], "owner")
    case = book.claim(batch_id, "owner", "b" * 32)
    batch_orders.record(book, batch_id, case, {**report, "campaign_case": batch_orders.identity(batch_id, case)}, None)
    result = book.case(batch_id, 0)
    assert result["status"] == "unknown"
    assert reason in result["reason"]
    assert "secret" not in result["reason"]
    assert len(result["reason"]) <= 256


@pytest.mark.parametrize("private_kind", ["named", "resolved"])
def test_batch_decode_rejects_private_binding(tmp_path, monkeypatch, private_kind):
    from tracecad.sim import (
        batch_ledger,
        batch_orders,
        batch_spec,
        campaign_manifest,
        service,
    )

    monkeypatch.setattr(campaign_manifest.matrix, "matrix_identity", lambda *args: {"build": "one"})
    design = {"components": [{"ref": "R1", "value": "1k", "pins": {"1": "OUT", "2": "GND"}}],
              "simulation_spec": {"version": 1, "ground": "GND",
                                  "bindings": {"R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}},
                                  "testbenches": [{"id": "saved", "analysis": "op"}]}}
    revision, run_id = "a" * 32, "b" * 32
    store = SimpleNamespace(evidence_dir=lambda name: tmp_path / "evidence",
                            inspect=lambda name, rev: {"revision": revision, "design": design})
    selection = batch_spec.selection(revision, None, None)
    source = batch_spec.prepare(store, "project", selection)[0]
    book = batch_ledger.ledger(store, "project")
    batch_id, _ = book.create("request", selection, [source], "owner")
    case = book.claim(batch_id, "owner", run_id)
    payload = orders.encode(batch_orders.make(book, "project", batch_id, case, source, design))
    if private_kind == "named":
        design["simulation_spec"]["bindings"]["R1"]["model"] = "private-secret"
    else:
        monkeypatch.setattr(campaign_manifest.models, "resolve", lambda *_: {"private": True})
    monkeypatch.setattr(service, "inspect_design", lambda design: {"coverage": {"missing": []}})
    with pytest.raises(ValueError, match="private models"):
        orders.decode(store, "project", run_id, payload)
