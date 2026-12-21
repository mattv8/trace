import json

import pytest
from fastapi.testclient import TestClient

from tracecad.api import create_app
from tracecad.cli import example
from tracecad.store import Store


@pytest.fixture
def bench(tmp_path):
    store = Store(tmp_path)
    head = store.save(example("garage-controller"), None)
    client = TestClient(create_app(store, "lab-token"), base_url="http://localhost")
    client.headers["Authorization"] = "Bearer lab-token"
    return client, store, head


URL = "/api/projects/garage-controller/lab"


def test_lab_replays_revision_and_rejects_rewired_esp(bench):
    client, store, head = bench
    original = head["revision"]
    head["design"]["components"][0]["pins"]["13"] = "GPIO26"
    new = store.save(head["design"], original)
    assert client.get(URL).json()["profile"] == "unsupported"
    refused = client.post(URL, json={"revision": new["revision"], "settings": {}}).json()
    assert refused["status"] == "unavailable"
    assert not refused["traces"]
    info = client.get(URL, params={"revision": original}).json()
    assert info["profile"] == "garage"
    assert len(info["models"]) == 53
    result = client.post(URL, json={"revision": original, "settings": {"scenario": "lock"}}).json()
    assert result["revision"] == original
    assert result["status"] == "partial"
    assert result["settings"]["scenario"] == "lock"
    assert result["limitations"] and result["traces"]
    assert all(len(t["values"]) == len(result["x"]) for t in result["traces"])
    assert store.inspect("garage-controller")["revision"] == new["revision"]


def test_lab_protected_and_bounded(bench):
    client, _, head = bench
    body = {"revision": head["revision"], "settings": {}}
    for bad in ({"voltage": 31}, {"voltage": True}, {"scenario": "raw"}, {"file": "/tmp/x"}):
        assert client.post(URL, json={**body, "settings": bad}).status_code == 400
    assert client.post(URL, json={"settings": {}}).status_code == 400
    assert client.post(URL, content=" " * 66000).status_code == 413
    assert client.post(URL, json=body, headers={"Origin": "https://example.org"}).status_code == 403
    client.headers.clear()
    assert client.get(URL).status_code == 401
    assert client.post(URL, json=body).status_code == 401


def test_lab_passive_sweep_and_pinned_probes(tmp_path):
    store = Store(tmp_path)
    design = example("led-circuit")
    design["name"] = "divider"
    _, first, second = design["components"]
    second.update(ref="R2", value="330", footprint=first["footprint"])
    design["components"] = [first, second]
    head = store.save(design, None)
    client = TestClient(create_app(store, None), base_url="http://localhost")
    url = "/api/projects/divider/lab"
    settings = {"mode": "dc", "supply": "VCC", "output": "LED_A", "voltage": 5}
    result = client.post(url, json={"revision": head["revision"], "settings": settings}).json()
    json.dumps(result, allow_nan=False)
    assert result["axis"] == "V"
    assert any(t["values"][-1] == pytest.approx(2.5) for t in result["traces"])
    settings["output"] = "MISSING"
    assert client.post(url, json={"revision": head["revision"], "settings": settings}).status_code == 400
    first["value"] = "4k7"
    store.save(design, head["revision"])
    info = client.get(url).json()
    assert info["profile"] == "unsupported"
    assert "R1" in info["models"][0]["model"]


def test_cli_replays_saved_revision(bench, monkeypatch, capsys):
    from tracecad.cli import main

    _, store, head = bench
    monkeypatch.setenv("TRACE_HOME", str(store.root))
    monkeypatch.setattr("sys.argv", ["tracecad", "lab", "garage-controller", "--revision",
                                    head["revision"], "--settings", '{"scenario":"door"}'])
    main()
    report = json.loads(capsys.readouterr().out)
    assert report["revision"] == head["revision"]
    assert report["capture"]["outputs"]["door"]["pin"] == 25
    assert next(c for c in report["checks"] if c["name"] == "Command pulse width")["status"] == "pass"


def test_zero_sweep_is_one_point(bench):
    client, _, head = bench
    body = {"revision": head["revision"], "settings": {"scenario": "sweep", "voltage": 0}}
    assert client.post(URL, json=body).json()["x"] == [0]
