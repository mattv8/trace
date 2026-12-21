import sys
import types

import httpx
import pytest
from fastapi.testclient import TestClient

from tracecad.api import create_app


class StoreStub:
    def __init__(self):
        self.head = None

    def inspect(self, name):
        return {"name": name, "design": {"name": name}, "revision": "local"}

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
    local = TestClient(create_app(store, None), base_url="http://localhost")
    assert local.post("/api/snapshots", json=payload).status_code == 404
    empty = TestClient(create_app(store, ""), base_url="http://localhost")
    assert empty.post("/api/snapshots", json=payload).status_code in (401, 404)


def test_snapshot_uses_real_store_validation_and_cas(tmp_path, monkeypatch):
    from tracecad.store import SOURCE_FILES, Store

    def generate(design, destination):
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
    assert client.get("/api/projects/demo", headers=headers).json()["revision"] == revision
    assert client.post("/api/snapshots", json={**payload, "expected": revision}, headers=headers).status_code == 200


def test_remote_push_and_inspect(monkeypatch):
    from tracecad import remote

    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"revision": "remote"})

    original = httpx.Client
    monkeypatch.setattr(remote.httpx, "Client", lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
    monkeypatch.setenv("TRACE_REMOTE_URL", "https://remote.example")
    monkeypatch.setenv("TRACE_REMOTE_TOKEN", "secret")
    assert remote.push(StoreStub(), "demo", None) == {"revision": "remote"}
    assert remote.get_remote("demo") == {"revision": "remote"}
    assert calls[0].url.path == "/api/snapshots"
    assert calls[0].headers["authorization"] == "Bearer secret"
    assert calls[0].content == b'{"design":{"name":"demo"},"expected":null}'
    assert calls[1].url.path == "/api/projects/demo"


@pytest.mark.parametrize("url", ["http://evil.test", "http://localhost.evil.test", "https://user:pass@example.com", "https://example.com/path", "https://example.com?x=1"])
def test_remote_rejects_untrusted_configuration(monkeypatch, url):
    from tracecad.remote import get_remote

    monkeypatch.setenv("TRACE_REMOTE_URL", url)
    monkeypatch.setenv("TRACE_REMOTE_TOKEN", "secret")
    with pytest.raises(ValueError):
        get_remote("demo")


def test_remote_rejects_redirects_and_invalid_names(monkeypatch):
    from tracecad import remote

    original = httpx.Client
    monkeypatch.setattr(remote.httpx, "Client", lambda **kwargs: original(
        transport=httpx.MockTransport(lambda request: httpx.Response(302, headers={"Location": "https://evil.test"})),
        **kwargs,
    ))
    monkeypatch.setenv("TRACE_REMOTE_URL", "http://localhost:1234")
    monkeypatch.setenv("TRACE_REMOTE_TOKEN", "secret")
    with pytest.raises(httpx.HTTPStatusError):
        remote.get_remote("demo")
    with pytest.raises(ValueError):
        remote.get_remote("../other")


def test_remote_requires_token(monkeypatch):
    from tracecad.remote import get_remote

    monkeypatch.setenv("TRACE_REMOTE_URL", "http://localhost")
    monkeypatch.delenv("TRACE_REMOTE_TOKEN", raising=False)
    with pytest.raises(ValueError):
        get_remote("demo")
