import sys
import types

import anyio
import pytest
from fastapi.testclient import TestClient

from tracecad.api import create_app
from tracecad.cli import example
from tracecad.identity.tool_policy import HOSTED_TOOLS
from tracecad.mcp_server import create_server
from tracecad.store import RevisionConflict, Store


def test_http_persists_decision_and_withdrawal(tmp_path, monkeypatch):
    from tracecad.sim import qualification

    warning = {"id": "simulation:parameter:U6:delay", "kind": "simulation",
               "title": "Reset delay", "detail": "Above limit"}
    monkeypatch.setattr(qualification, "release_warnings", lambda design: [warning])
    store = Store(tmp_path)
    project = store.save(example("led-circuit"), None)
    client = TestClient(create_app(store, "secret"), base_url="http://localhost")
    headers = {"Authorization": "Bearer secret"}
    url = f"/api/projects/{project['name']}/release-decisions"
    state = client.get(url, headers=headers).json()
    proposal = {"expected": project["revision"], "fingerprint": state["fingerprint"],
                "item_id": warning["id"], "kind": "false_positive", "reason": "Reviewed"}
    response = client.post(url, json=proposal, headers=headers)
    assert response.status_code == 200, response.text
    decision = response.json()["items"][0]["decision"]
    assert client.get(url, headers=headers).json()["items"][0]["decision"]["id"] == decision["id"]
    assert client.post(url, json=proposal, headers=headers).status_code == 409
    response = client.post(url, headers=headers, json={
        "expected": project["revision"], "fingerprint": response.json()["fingerprint"], "withdraw": decision["id"]})
    assert response.status_code == 200, response.text
    assert client.get(url, headers=headers).json()["history"][0]["withdrawn"] is True


@pytest.fixture
def service(monkeypatch):
    calls = []

    def read(jobs, name, revision=None):
        calls.append(("read", name, revision))
        return {"revision": revision or "head", "items": [], "history": [], "fingerprint": "fp"}

    def decide(jobs, name, expected, fingerprint, item_id, kind, reason, *, agent):
        calls.append(("decide", name, expected, fingerprint, item_id, kind, reason, agent))
        if expected == "stale":
            raise RevisionConflict("stale")
        return read(jobs, name, expected)

    def withdraw(jobs, name, expected, fingerprint, withdraw, *, agent):
        calls.append(("withdraw", name, expected, fingerprint, withdraw, agent))
        return read(jobs, name, expected)

    module = types.SimpleNamespace(read=read, decide=decide, withdraw=withdraw)
    monkeypatch.setitem(sys.modules, "tracecad.release_decisions", module)
    monkeypatch.setattr("tracecad.release_decisions", module, raising=False)
    return calls


def test_http_decisions_and_strict_payloads(tmp_path, service):
    client = TestClient(create_app(Store(tmp_path), "secret"), base_url="http://localhost")
    headers = {"Authorization": "Bearer secret"}
    url = "/api/projects/board/release-decisions"
    assert client.get(url, params={"revision": "old"}, headers=headers).json()["revision"] == "old"
    proposal = {"expected": "rev", "fingerprint": "fp", "item_id": "item", "kind": "risk", "reason": "reason"}
    assert client.post(url, json=proposal, headers=headers).status_code == 200
    assert service[-2] == ("decide", "board", "rev", "fp", "item", "risk", "reason", False)
    assert client.post(url, json={"expected": "rev", "fingerprint": "fp", "withdraw": "d"}, headers=headers).status_code == 200
    assert service[-2] == ("withdraw", "board", "rev", "fp", "d", False)
    assert client.post(url, json={**proposal, "expected": "stale"}, headers=headers).status_code == 409
    for invalid in ({**proposal, "extra": 1}, {**proposal, "reason": 1}, {**proposal, "withdraw": "d"}, {}):
        assert client.post(url, json=invalid, headers=headers).status_code == 400
    assert client.get(url).status_code == 401


def test_mcp_decisions_and_permissions(tmp_path, service):
    server = create_server(Store(tmp_path), hosted=True)

    async def call(tool, **args):
        return await server.call_tool(tool, args)

    anyio.run(lambda: call("release_decisions", name="board", revision="old"))
    anyio.run(lambda: call("release_decide", name="board", expected="rev", fingerprint="fp",
                           item_id="item", kind="risk", reason="reason"))
    anyio.run(lambda: call("release_withdraw", name="board", expected="rev", fingerprint="fp", withdraw="d"))
    assert ("decide", "board", "rev", "fp", "item", "risk", "reason", True) in service
    assert ("withdraw", "board", "rev", "fp", "d", True) in service
    assert {name: HOSTED_TOOLS[name] for name in ("release_decisions", "release_decide", "release_withdraw")} == {
        "release_decisions": "read", "release_decide": "write", "release_withdraw": "write"
    }


def test_hosted_tool_authorization_uses_project_capabilities(monkeypatch):
    from tracecad.identity import tool_policy

    checked = []

    def authorize(name, capability):
        checked.append((name, capability))
        if capability == "write":
            raise PermissionError("read only")

    monkeypatch.setattr(tool_policy, "authorize", authorize)
    tool_policy.authorize_call("release_decisions", {"name": "board"})
    for tool in ("release_decide", "release_withdraw"):
        with pytest.raises(PermissionError):
            tool_policy.authorize_call(tool, {"name": "board"})
    assert checked == [("board", "read"), ("board", "write"), ("board", "write")]
