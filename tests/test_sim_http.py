import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tracecad import lab
from tracecad.api import create_app
from tracecad.sim import models
from tracecad.store import Store

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/amplifier/design.json"
HEADERS = {"Authorization": "Bearer secret"}
MODEL = ".model secretfixture D (is=2.345e-14 n=1.37)"


@pytest.fixture
def setup_http(tmp_path, monkeypatch):
    registry = tmp_path / "models"
    registry.mkdir()
    monkeypatch.setenv("TRACE_MODEL_DIR", str(registry))
    private = models.import_model({
        "mpn": "synthetic", "manufacturer": "Fixture", "footprint": "Resistor_SMD:R_0805_2012Metric",
        "source": "local fixture", "license": "local-use", "version": "1", "spice": MODEL,
    })
    design = json.loads(EXAMPLE.read_text())
    store = Store(tmp_path / "store")
    revision = store.save(design, None)["revision"]
    client = TestClient(create_app(store, "secret"), base_url="http://localhost")
    return client, store, design, revision, private


def bind_private(design, private):
    resistor = next(part for part in design["components"] if part["ref"] == "R1")
    resistor["mpn"] = "synthetic"
    design["simulation_spec"]["bindings"]["R1"] = {
        "model": private["id"], "digest": private["digest"], "pin_map": {"a": "1", "k": "2"},
    }


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_http_amplifier_get_and_post_are_revision_bound(setup_http):
    client, _, _, revision, _ = setup_http
    url = "/api/projects/amplifier/lab"
    assert client.get(url).status_code == 401
    assert client.post(url, json={"revision": revision, "settings": {}}).status_code == 401
    info = client.get(url, headers=HEADERS)
    assert info.status_code == 200
    assert info.json()["revision"] == revision
    assert info.json()["profile"] == "general"
    response = client.post(url, headers=HEADERS,
                           json={"revision": revision, "settings": {"bench": "operating-point"}})
    assert response.status_code == 200
    report = response.json()
    assert report["revision"] == revision
    assert report["status"] == "simulated"
    assert report["traces"][0]["values"][-1] == pytest.approx(3, abs=0.02)


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_http_lab_refuses_private_before_delegation(setup_http, monkeypatch, method):
    client, store, design, revision, private = setup_http
    bind_private(design, private)
    assert models.resolve(next(p for p in design["components"] if p["ref"] == "R1"),
                          design["simulation_spec"]["bindings"]["R1"])["private"]
    revision = store.save(design, revision)["revision"]

    def unexpected(*args, **kwargs):
        pytest.fail("private revision must not reach Lab")

    monkeypatch.setattr(lab, "inspect_lab" if method == "GET" else "_analyze", unexpected)
    url = "/api/projects/amplifier/lab"
    response = (client.get(url, headers=HEADERS) if method == "GET" else
                client.post(url, headers=HEADERS, json={"revision": revision, "settings": {}}))
    assert response.status_code == 400
    assert response.json() == {"detail": "Invalid request"}
    assert MODEL not in response.text
    assert private["id"] not in response.text


def test_get_pins_head_revision_before_delegation(setup_http, monkeypatch):
    client, store, design, revision, private = setup_http
    original = lab.inspect_lab

    def change_head_before_lab(store_arg, name, selected=None):
        bind_private(design, private)
        store.save(design, revision)
        return original(store_arg, name, selected)

    monkeypatch.setattr(lab, "inspect_lab", change_head_before_lab)
    response = client.get("/api/projects/amplifier/lab", headers=HEADERS)
    assert response.status_code == 200
    assert response.json()["revision"] == revision
    assert private["id"] not in response.text


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_http_selected_public_revision_survives_private_head(setup_http):
    client, store, design, revision, private = setup_http
    bind_private(design, private)
    private_revision = store.save(design, revision)["revision"]
    url = "/api/projects/amplifier/lab"
    assert client.get(url, headers=HEADERS).status_code == 400
    assert client.get(url, headers=HEADERS, params={"revision": private_revision}).status_code == 400
    assert client.get(url, headers=HEADERS, params={"revision": revision}).json()["revision"] == revision
    response = client.post(url, headers=HEADERS,
                           json={"revision": revision, "settings": {"bench": "operating-point"}})
    assert response.status_code == 200
    assert response.json()["revision"] == revision
    assert response.json()["status"] == "simulated"


def test_http_snapshot_rejects_embedded_model_definition(setup_http):
    client, _, design, revision, _ = setup_http
    design["simulation_spec"]["bindings"]["R1"]["spice"] = MODEL
    response = client.post("/api/snapshots", headers=HEADERS, json={"design": design, "expected": revision})
    assert response.status_code == 400
    assert MODEL not in response.text


def test_diagnostic_suite_http_timeline_and_validation(setup_http):
    client, store, _, revision, _ = setup_http
    url = f"/api/projects/amplifier/revisions/{revision}/diagnostic-suite"
    head = store._project("amplifier") / "head.json"
    design = store.source("amplifier", revision) / "design.json"
    before = (head.read_bytes(), design.read_bytes())
    assert client.get(url, headers=HEADERS).json()["digest"] is None
    saved = client.put(url, headers=HEADERS,
                       json={"spec": {"testbenches": [{"id": "diagnostic", "analysis": "op"}]}}).json()
    assert client.get(url + "/history", headers=HEADERS).json()["history"][0]["digest"] == saved["digest"]
    assert client.put(url, headers=HEADERS, json={"spec": {}}).status_code == 409
    assert client.put(url, headers=HEADERS, json={"spec": {"unknown": 1},
                                                   "expected_digest": saved["digest"]}).status_code == 400
    restored = client.post(url + "/restore", headers=HEADERS,
                           json={"target_digest": saved["digest"], "expected_digest": saved["digest"]})
    assert restored.status_code == 200
    copied = client.post(url + "/copy", headers=HEADERS,
                         json={"from_revision": revision, "expected_digest": restored.json()["digest"]})
    assert copied.status_code == 200
    assert client.post(url + "/copy", headers=HEADERS, json={"from_revision": revision, "extra": 1}).status_code == 400
    assert (head.read_bytes(), design.read_bytes()) == before


def test_diagnostic_suite_http_refuses_private_revision(setup_http):
    client, store, design, revision, private = setup_http
    bind_private(design, private)
    revision = store.save(design, revision)["revision"]
    url = f"/api/projects/amplifier/revisions/{revision}/diagnostic-suite"
    assert client.get(url, headers=HEADERS).status_code == 400
    assert client.put(url, headers=HEADERS, json={"spec": {}}).status_code == 400


def test_diagnostic_suite_copy_refuses_private_source(setup_http):
    from tracecad.sim import diagnostic_suite

    client, store, design, public_revision, private = setup_http
    bind_private(design, private)
    private_revision = store.save(design, public_revision)["revision"]
    saved = diagnostic_suite.apply(store, "amplifier", private_revision,
                                   {"testbenches": [{"id": "diagnostic", "analysis": "op"}]})
    url = f"/api/projects/amplifier/revisions/{public_revision}/diagnostic-suite/copy"
    response = client.post(url, headers=HEADERS, json={"from_revision": private_revision})
    assert response.status_code == 400
    assert "private models" in response.json()["detail"].lower()
    assert saved["digest"] not in response.text
    assert "copied" not in response.text and "skipped" not in response.text


def test_fields_real_result_diagnostics(setup_http, monkeypatch):
    from tracecad import lab_results
    from tracecad.sim import tools

    client, store, _, revision, _ = setup_http
    report = {"status": "simulated", "engine": "test", "x": [0], "traces": [], "checks": []}
    lab_result = lab_results.remember(store, "amplifier", revision, "agent", json.dumps(report))
    summary = tools.persist_submission(store, "amplifier", revision, {}, report, lab_result=lab_result)
    monkeypatch.setattr(lab_results, "MAX_RESULTS", 1)
    lab_results.remember(store, "amplifier", revision, "agent", json.dumps({**report, "x": [1]}))
    base = "/api/projects/amplifier/lab/results/"
    for method in (client.get, client.post):
        response = method(base + summary["id"] + "/fields", headers=HEADERS)
        assert response.status_code == 404
        assert "simulation summary ID" in response.json()["detail"]
        assert f"Stored lab_result: {lab_result}" in response.json()["detail"]
        response = method(base + lab_result + "/fields", headers=HEADERS)
        assert response.status_code == 404 and "evicted" in response.json()["detail"]
        response = method(base + "f" * 64 + "/fields", headers=HEADERS)
        assert response.status_code == 404 and response.json() == {"detail": "Not found"}


def test_fields_diagnostics_and_capacity_are_exposed_safely(setup_http, monkeypatch):
    from tracecad import field_store, lab_results

    client, _, _, _, _ = setup_http
    url = "/api/projects/amplifier/lab/results/" + "a" * 64 + "/fields"
    for error, detail in [
        (field_store.ResultDiagnostic("pass lab_result instead"), "pass lab_result instead"),
        (field_store.ResultDiagnostic("result was evicted"), "result was evicted"),
        (lab_results.ResultNotFound("secret"), "Not found"),
        (FileNotFoundError("private project"), "Not found"),
    ]:
        def fail(*args, _error=error, **kwargs):
            raise _error

        monkeypatch.setattr(field_store, "state", fail)
        response = client.get(url, headers=HEADERS)
        assert response.status_code == 404
        assert response.json()["detail"] == detail

    def full(*args, **kwargs):
        raise field_store.ExplicitWaitingCapacity()

    monkeypatch.setattr(field_store, "start", full)
    response = client.post(url, headers=HEADERS, json={})
    assert response.status_code == 409


def test_http_project_keeps_job_routed_paths(setup_http):
    from tracecad.jobs import Jobs

    client, store, _, revision, _ = setup_http
    job = Jobs(store).submit("amplifier", revision, "checks")
    routed = {"revision": revision, "rules": [{"rule_id": "path", "status": "pass"}]}
    job["routed_paths"] = routed
    (store.job_dir("amplifier", job["id"]) / "job.json").write_text(json.dumps(job))
    response = client.get("/api/projects/amplifier", headers=HEADERS)
    assert response.json()["jobs"][0]["routed_paths"] == routed
