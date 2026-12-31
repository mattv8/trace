import sys
import types

from fastapi.testclient import TestClient

from tracecad.api import create_app


class StoreStub:
    def __init__(self):
        self.head = None

    def save(self, design, expected):
        if expected != self.head:
            raise RuntimeError("conflict")
        self.head = "next"
        return {"design": design, "revision": self.head}


def test_snapshot_authentication_cas_and_body_limit():
    store = StoreStub()
    client = TestClient(create_app(store, "secret"), base_url="http://localhost")
    payload = {"design": {"name": "demo"}, "expected": None}
    assert client.post("/api/snapshots", json=payload).status_code == 401
    headers = {"Authorization": "Bearer secret"}
    assert client.post("/api/snapshots", json=payload, headers=headers).status_code == 200
    assert client.post("/api/snapshots", json=payload, headers=headers).status_code == 409
    assert client.post("/api/snapshots", json={**payload, "expected": "next"}, headers=headers).status_code == 200
    assert client.post("/api/snapshots", content=b"x" * (1024 * 1024 + 1), headers=headers).status_code == 413
    assert client.post("/api/snapshots", json={"design": {}, "expected": 4}, headers=headers).status_code == 400
    assert client.post("/api/snapshots", content=b'{"design":', headers=headers).status_code == 400
    local = TestClient(create_app(store, None), base_url="http://localhost")
    assert local.post("/api/snapshots", json=payload).status_code == 404
    empty = TestClient(create_app(store, ""), base_url="http://localhost")
    assert empty.post("/api/snapshots", json=payload).status_code in (401, 404)


def test_snapshot_uses_real_store_validation_and_cas(tmp_path, monkeypatch):
    from tracecad.store import SOURCE_FILES, Store

    def generate(design, destination, earlier_no_connects=()):
        if design.get("invalid"):
            raise ValueError("invalid design")
        for filename in SOURCE_FILES:
            (destination / filename).write_text('{"name":"demo"}')
        return []

    monkeypatch.setitem(sys.modules, "tracecad.engine", types.SimpleNamespace(generate=generate))
    client = TestClient(create_app(Store(tmp_path), "secret"), base_url="http://localhost")
    headers = {"Authorization": "Bearer secret"}
    payload = {"design": {"name": "demo"}, "expected": None}
    first = client.post("/api/snapshots", json=payload, headers=headers)
    assert first.status_code == 200
    revision = first.json()["revision"]
    assert client.post("/api/snapshots", json=payload, headers=headers).status_code == 409
    invalid = {"design": {"name": "demo", "invalid": True}, "expected": revision}
    assert client.post("/api/snapshots", json=invalid, headers=headers).status_code == 400
    assert client.post("/api/snapshots", content=b'{"design":', headers=headers).status_code == 400
    unchanged = client.get("/api/projects/demo", headers=headers).json()
    assert unchanged["revision"] == revision
    assert unchanged["history"] == [revision]
    assert client.post("/api/snapshots", json={**payload, "expected": revision}, headers=headers).status_code == 200
