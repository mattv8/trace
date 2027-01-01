import pytest
from stack import client


class RunSubmitted(Exception):
    """Stop at the run submission boundary; these tests do not emulate firmware."""


@pytest.mark.parametrize(("project", "availability"), [
    pytest.param("c6-mirror-split", [(False, False, True)], id="c6-only-ready"),
    pytest.param("c6-mirror-raw", [(True, True, False), (True, True, True)], id="classic-cannot-start-c6"),
    pytest.param("c6-release-reset", [(True, None, None), (False, False, True)], id="c6-needs-profile"),
    pytest.param("firmware-pass", [(False, False, True), (True, True, True)], id="c6-cannot-start-classic"),
    pytest.param("firmware-pass", [(True, None, None)], id="classic-legacy-response"),
    pytest.param("analog-large", [(False, False, True), (True, True, True)], id="classic-wroom-uses-own-profile"),
])
def test_stack_waits_for_the_scenario_target(monkeypatch, tmp_path, project, availability):
    row = next(row for row in client.SCENARIOS if row["project"] == project)
    target = row.get("target", "esp32-mini-1-n4")
    classic = "esp32-mini-1-n4" if target == client.C6_TARGET else target
    fixture = tmp_path / row.get("firmware_dir", "lab-diagnostic")
    fixture.mkdir()
    for name in ("bootloader", "partitions", "firmware"):
        (fixture / f"{name}.bin").write_bytes(name.encode())
    base = f"/api/projects/{project}/firmware"
    calls = []
    probes = iter(availability)

    def respond(path, payload=None):
        calls.append(path)
        if path == "/api/snapshots":
            return {"revision": "fixture-revision"}
        if path in (base + "/build", base + "/register", base + "/scenario"):
            return {}
        if path == base + "/capabilities":
            state = next(probes, None)
            assert state is not None, "matching worker was ready but /run was never submitted"
            available, classic_ready, c6_ready = state
            answer = {"available": available, "mcus": [{"ref": "U1", "target": target}]}
            if classic_ready is not None:
                answer["profiles"] = {classic: {"available": classic_ready}, client.C6_TARGET: {"available": c6_ready}}
            return answer
        if path == base + "/run":
            assert next(probes, None) is None, "submitted /run before the target's readiness lease appeared"
            assert payload["ref"] == "U1"
            raise RunSubmitted
        pytest.fail(f"Unexpected HTTP request: {path}")

    monkeypatch.setattr(client, "request", respond)
    monkeypatch.setattr(client.time, "sleep", lambda _seconds: None)
    with pytest.raises(RunSubmitted):
        client.run_scenario(row, tmp_path)
    upload = "/register" if row.get("flash_bytes") else "/build"
    assert calls[:3] == ["/api/snapshots", base + upload, base + "/scenario"]
