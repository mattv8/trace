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
