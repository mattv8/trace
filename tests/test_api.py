import asyncio
import sys
import threading
import types

import httpx
import pytest
from fastapi.testclient import TestClient

from tracecad.api import create_app


class StubStore:
    def __init__(self, root=None):
        self.root = root

    def notes_dir(self, name):
        return self.root / "notes"

    def list(self):
        return [{"name": "demo", "revision": "rev1", "modified_at": None}]

    def inspect(self, name, revision=None, *, include_revision_created_at=False):
        if name != "demo":
            raise FileNotFoundError("private path")
        result = {"name": name, "revision": revision or "rev1", "jobs": []}
        if include_revision_created_at:
            result["revision_created_at"] = {result["revision"]: None}
        return result


@pytest.fixture
def client(monkeypatch, tmp_path):
    artifact = tmp_path / "preview.svg"
    artifact.write_text("<svg/>")

    class StubJobs:
        def __init__(self, store):
            self.store = store

        def refreshed(self, project):
            return project

        def submit(self, name, revision, kind):
            return {"id": "a" * 32, "revision": revision, "kind": kind}

        def preview_summary(self, name, revision):
            return {"job_id": None, "revision": None, "file": None, "state": "missing"}

        def file(self, name, job_id, filename):
            if filename != "preview.svg":
                raise FileNotFoundError("private path")
            return artifact

    monkeypatch.setitem(sys.modules, "tracecad.jobs", types.SimpleNamespace(Jobs=StubJobs))
    return TestClient(create_app(StubStore(tmp_path), "secret"), base_url="http://localhost")


def test_review_route_passes_revision_to_reader(client, monkeypatch):
    from tracecad import review

    monkeypatch.setattr(review, "read", lambda store, jobs, name, revision: store.inspect(name, revision))
    headers = {"Authorization": "Bearer secret"}
    response = client.get("/api/projects/demo/review?revision=rev2", headers=headers)
    assert response.status_code == 200 and response.json()["revision"] == "rev2"
    assert client.get("/api/projects/missing/review", headers=headers).status_code == 404


def test_review_route_reads_a_real_project(tmp_path):
    from tracecad.cli import example
    from tracecad.store import Store

    store = Store(tmp_path)
    revision = store.save(example("led-circuit"), None)["revision"]
    client = TestClient(create_app(store, "secret"), base_url="http://localhost")
    response = client.get("/api/projects/led-circuit/review", headers={"Authorization": "Bearer secret"})
    assert response.status_code == 200
    assert response.json()["revision"] == revision
    assert response.json()["kicad"]["state"] == "unknown"


def test_stale_target_conflicts_before_unchanged_check(tmp_path):
    from tracecad.cli import example
    from tracecad.store import Store

    store = Store(tmp_path)
    original = store.save(example("led-circuit"), None)["revision"]
    client = TestClient(create_app(store, "secret"), base_url="http://localhost")
    headers = {"Authorization": "Bearer secret"}
    path = "/api/projects/led-circuit/fabrication"
    client.post(path, headers=headers, json={"expected": original, "profile": "jlcpcb", "scope": "assembly"})
    stale = client.post(path, headers=headers, json={"expected": original, "profile": "generic", "scope": "assembly"})
    assert stale.status_code == 409
    assert stale.json()["detail"] == "Manufacturing target conflict"


def test_fabrication_target_save_and_validation(tmp_path):
    from tracecad.cli import example
    from tracecad.store import Store

    store = Store(tmp_path)
    revision = store.save(example("led-circuit"), None)["revision"]
    client = TestClient(create_app(store, "secret"), base_url="http://localhost")
    headers = {"Authorization": "Bearer secret"}
    path = "/api/projects/led-circuit/fabrication"
    target = {"expected": revision, "profile": "jlcpcb", "scope": "assembly"}
    saved = client.post(path, headers=headers, json=target)
    assert saved.status_code == 200
    new_revision = saved.json()["revision"]
    assert new_revision != revision
    assert store.inspect("led-circuit")["design"]["fabrication"] == {"profile": "jlcpcb", "scope": "assembly"}
    stale = client.post(path, headers=headers, json={**target, "profile": "pcbway"})
    assert stale.status_code == 409
    assert stale.json()["detail"] == "Manufacturing target conflict"
    for changes in (
        {"profile": "oshpark", "scope": "assembly"},
        {"profile": "jlcpcb", "vendor": "Other"},
        {"profile": "generic", "vendor": "PCBWay"},
        {},
    ):
        response = client.post(path, headers=headers, json={**target, "expected": new_revision, **changes})
        assert response.status_code == 400


def test_pcbway_choices_http_round_trip(tmp_path):
    from tracecad.cli import example
    from tracecad.store import Store

    store = Store(tmp_path)
    revision = store.save(example("led-circuit"), None)["revision"]
    client = TestClient(create_app(store, "secret"), base_url="http://localhost")
    headers = {"Authorization": "Bearer secret"}
    path = "/api/projects/led-circuit/fabrication"
    target = {"expected": revision, "profile": "pcbway", "scope": "assembly",
              "pcbway": {"process": "standard", "outer_copper_oz": 1, "solder_mask_color": "black"}}
    result = client.post(path, headers=headers, json=target)
    assert result.status_code == 200
    saved = result.json()
    assert saved["design"]["fabrication"]["pcbway"] == target["pcbway"]
    updated = client.post(path, headers=headers, json={**target, "expected": saved["revision"],
                                                       "pcbway": {"solder_mask_color": "green"}})
    assert updated.status_code == 200
    assert updated.json()["revision"] != saved["revision"]
    assert updated.json()["design"]["fabrication"]["pcbway"]["process"] == "standard"
    invalid = client.post(path, headers=headers, json={**target, "expected": updated.json()["revision"],
                                                       "pcbway": {"outer_copper_oz": True}})
    assert invalid.status_code in (400, 422)
    rejected = client.post(path, headers=headers, json={**target, "expected": updated.json()["revision"],
                                                        "profile": "generic"})
    assert rejected.status_code in (400, 422)


def test_api_requires_token_but_health_is_public(client):
    assert client.get("/api/health/ready").status_code == 200
    assert client.get("/api/projects").status_code == 401
    assert client.get("/api/projects", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/projects", headers={"Authorization": "Bearer secret"}).json() == [
        {"name": "demo", "revision": "rev1", "modified_at": None,
         "preview": {"job_id": None, "revision": None, "file": None, "state": "missing"}}
    ]


def test_project_and_jobs_contract(client):
    headers = {"Authorization": "Bearer secret"}
    assert client.get("/api/projects/demo", headers=headers).json()["revision_created_at"] == {"rev1": None}
    assert client.get("/api/projects/demo/revisions/rev1", headers=headers).json()["revision"] == "rev1"
    assert client.get("/api/projects/demo/revisions/rev2", headers=headers).json()["revision_created_at"] == {"rev2": None}
    response = client.post(
        "/api/projects/demo/jobs", headers=headers, json={"revision": "rev1", "kind": "preview"}
    )
    assert response.status_code == 200
    assert response.json()["kind"] == "preview"
    assert client.get("/api/projects/missing", headers=headers).status_code == 404
    assert "private path" not in client.get("/api/projects/missing", headers=headers).text


def test_project_routes_include_actual_revision_creation_times(tmp_path):
    import json

    from tracecad.cli import example
    from tracecad.store import Store

    store = Store(tmp_path)
    first = store.save(example("led-circuit"), None)
    design = first["design"]
    design["notes"].append("Second revision")
    second = store.save(design, first["revision"])
    head_path = tmp_path / "projects" / "led-circuit" / "head.json"
    head = json.loads(head_path.read_text())
    head["history"].append("../bad")
    head_path.write_text(json.dumps(head))
    client = TestClient(create_app(store, "secret"), base_url="http://localhost")
    headers = {"Authorization": "Bearer secret"}
    current = client.get("/api/projects/led-circuit", headers=headers)
    historical = client.get(f"/api/projects/led-circuit/revisions/{first['revision']}", headers=headers)
    assert current.status_code == historical.status_code == 200
    for response in (current, historical):
        times = response.json()["revision_created_at"]
        assert set(times) == {first["revision"], second["revision"]}
        assert all(times.values())
        assert response.json()["history"] == head["history"]
    assert historical.json()["revision"] == first["revision"]


def test_project_http_refreshes_a_superseded_package(tmp_path):
    import json

    from tracecad.cli import example
    from tracecad.store import Store

    store = Store(tmp_path)
    created = store.save(example("led-circuit"), None)
    identifier = "a" * 32
    folder = store.job_dir("led-circuit", identifier)
    folder.mkdir(parents=True)
    job = {"id": identifier, "kind": "manufacturing", "revision": created["revision"],
           "created_at": "2020-01-01", "status": "ready", "files": ["manufacturing-submission.zip"],
           "gate": {"status": "eligible", "submission_files": ["manufacturing-submission.zip"]}}
    (folder / "job.json").write_text(json.dumps(job))
    design = created["design"]
    design["notes"].append("A new revision")
    store.save(design, created["revision"])
    client = TestClient(create_app(store, "secret"), base_url="http://localhost")
    response = client.get("/api/projects/led-circuit", headers={"Authorization": "Bearer secret"})
    assert response.status_code == 200
    package = next(row for row in response.json()["jobs"] if row["id"] == identifier)
    assert package["gate"]["status"] == "blocked"
    assert package["gate"]["submission_files"] == []
    assert "manufacturing-submission.zip" not in package["files"]


def test_artifact_is_authenticated_and_sandboxed(client):
    url = "/api/projects/demo/jobs/" + "a" * 32 + "/files/preview.svg"
    assert client.get(url).status_code == 401
    response = client.get(url, headers={"Authorization": "Bearer secret"})
    assert response.status_code == 200
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "attachment" in response.headers["content-disposition"]
    assert "sandbox" in response.headers["content-security-policy"]
    assert client.get(url.replace("preview.svg", "%2e%2e%2fsecret"), headers={"Authorization": "Bearer secret"}).status_code in (400, 404)


def test_rejects_untrusted_host_cross_origin_and_oversized_body(client):
    headers = {"Authorization": "Bearer secret"}
    assert client.get("/api/projects", headers={**headers, "Host": "evil.test"}).status_code == 400
    url = "/api/projects/demo/jobs"
    assert client.post(url, headers={**headers, "Origin": "http://evil.test"}, json={}).status_code == 403
    assert client.post(url, headers=headers, content=b"x" * 70000).status_code == 413


def test_local_mode_and_configured_host(monkeypatch):
    class StubJobs:
        def __init__(self, store):
            pass

        def preview_summary(self, name, revision):
            return {"job_id": None, "revision": None, "file": None, "state": "missing"}

    monkeypatch.setitem(sys.modules, "tracecad.jobs", types.SimpleNamespace(Jobs=StubJobs))
    monkeypatch.setenv("TRACE_PUBLIC_URL", "https://trace.example")
    local = TestClient(create_app(StubStore(), None), base_url="http://trace.example")
    assert local.get("/api/projects").status_code == 200
    assert local.get("/api/projects", headers={"Host": "other.example"}).status_code == 400


@pytest.mark.parametrize(("public_url", "origin"), [
    ("HTTPS://Trace.Example:443/", "https://trace.example"),
    ("https://trace.example:8443/", "https://trace.example:8443"),
])
def test_public_url_controls_host_and_origin(monkeypatch, public_url, origin):
    monkeypatch.setenv("TRACE_PUBLIC_URL", public_url)
    client = TestClient(create_app(StubStore(), "secret"), base_url="http://trace.example")
    headers = {"Authorization": "Bearer secret"}
    assert client.get("/api/health/ready").status_code == 200
    assert client.post("/api/health/ready", headers={**headers, "Origin": origin}).status_code != 403
    assert client.post("/api/health/ready", headers={**headers, "Origin": "http://trace.example"}).status_code == 403
    assert client.post("/api/health/ready", headers={**headers, "Origin": "https://trace.example:9999"}).status_code == 403
    assert client.get("/api/health/ready", headers={"Host": "trace.example.evil"}).status_code == 400
    for host in ("trace.example:bad", "trace.example:0", "trace.example/path", "user@trace.example"):
        assert client.get("/api/health/ready", headers={"Host": host}).status_code == 400


@pytest.mark.parametrize("public_url", ["", " ", "not a url", "http://trace.example", "https://trace.example/path", "https://trace.example:bad", "https://trace.example:0"])
def test_invalid_public_url_trusts_only_loopback(monkeypatch, public_url):
    monkeypatch.setenv("TRACE_PUBLIC_URL", public_url)
    monkeypatch.setenv("TRACE_HOST", "trace.example")
    client = TestClient(create_app(StubStore(), None), base_url="http://localhost")
    assert client.get("/api/health/ready").status_code == 200
    assert client.get("/api/health/ready", headers={"Host": "trace.example"}).status_code == 400
    assert client.post("/api/health/ready", headers={"Origin": "http://localhost"}).status_code != 403


def test_job_request_validation(client):
    url = "/api/projects/demo/jobs"
    headers = {"Authorization": "Bearer secret"}
    for data in ({}, {"revision": "rev1", "kind": "unknown"}, {"revision": [], "kind": "preview"}):
        assert client.post(url, headers=headers, json=data).status_code == 400
    assert client.post(url, headers={**headers, "Origin": "http://localhost"}, json={"revision": "rev1", "kind": "checks"}).status_code == 200


def test_lab_stimulus_request_fields_rejected_at_both_levels(tmp_path):
    from tracecad.cli import example
    from tracecad.store import Store

    store = Store(tmp_path)
    head = store.save(example("garage-controller"), None)
    client = TestClient(create_app(store, None), base_url="http://localhost")
    url = "/api/projects/garage-controller/lab"
    body = {"revision": head["revision"], "settings": {}}
    assert client.post(url, json={**body, "stimulus": {}}).status_code == 400
    assert client.post(url, json={**body, "settings": {"stimulus": {}}}).status_code == 400


@pytest.mark.parametrize("operation", ["snapshot", "job"])
def test_readiness_remains_available_during_write(monkeypatch, operation):
    started = threading.Event()
    release = threading.Event()

    def block():
        started.set()
        completed = release.wait(10)
        assert completed, "write handler did not release readiness gate (event loop may be blocked)"
        return {"ok": True}

    class BlockingStore(StubStore):
        def save(self, design, expected):
            return block()

    class BlockingJobs:
        def __init__(self, store):
            pass

        def submit(self, name, revision, kind):
            return block()

    monkeypatch.setitem(sys.modules, "tracecad.jobs", types.SimpleNamespace(Jobs=BlockingJobs))
    app = create_app(BlockingStore(), "secret")

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
            if operation == "snapshot":
                url, data = "/api/snapshots", {"design": {}, "expected": None}
            else:
                url, data = "/api/projects/demo/jobs", {"revision": "rev1", "kind": "preview"}
            write = asyncio.create_task(client.post(url, json=data, headers={"Authorization": "Bearer secret"}))
            try:
                assert await asyncio.to_thread(started.wait, 3)
                response = await client.get("/api/health/ready")
                assert response.status_code == 200
                assert not write.done()
            finally:
                release.set()
                await write

    asyncio.run(exercise())


@pytest.mark.parametrize("operation", ["snapshot", "job"])
@pytest.mark.parametrize(("error", "status"), [(FileNotFoundError, 404), (ValueError, 400), (RuntimeError, 409)])
def test_write_errors_keep_api_mapping(monkeypatch, operation, error, status):
    def fail():
        raise error("private detail")

    class FailingStore(StubStore):
        def save(self, design, expected):
            return fail()

    class FailingJobs:
        def __init__(self, store):
            pass

        def submit(self, name, revision, kind):
            return fail()

    monkeypatch.setitem(sys.modules, "tracecad.jobs", types.SimpleNamespace(Jobs=FailingJobs))
    client = TestClient(create_app(FailingStore(), "secret"), base_url="http://localhost")
    if operation == "snapshot":
        url, data = "/api/snapshots", {"design": {}, "expected": None}
    else:
        url, data = "/api/projects/demo/jobs", {"revision": "rev1", "kind": "preview"}
    response = client.post(url, json=data, headers={"Authorization": "Bearer secret"})
    assert response.status_code == status
    assert "private detail" not in response.text
