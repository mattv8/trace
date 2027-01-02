import pytest
from stack import client


class RunSubmitted(Exception):
    pass


@pytest.mark.parametrize("project", [
    "stm32f4-mirror-elf", "stm32f4-mirror-raw", "stm32f4-no-stimulus-fail", "stm32f4-release-reset",
    "firmware-pass", "c6-mirror-raw",
])
def test_stack_waits_for_its_own_target(monkeypatch, tmp_path, project):
    row = next(row for row in client.SCENARIOS if row["project"] == project)
    target = row.get("target", client.CLASSIC_TARGET)
    fixture = tmp_path / row.get("firmware_dir", "lab-diagnostic")
    fixture.mkdir()
    for name in ("firmware.elf", "firmware.bin", "bootloader.bin", "partitions.bin"):
        (fixture / name).write_bytes(b"fixture")
    base = f"/api/projects/{project}/firmware"
    probes = iter([
        {"available": target != client.STM32_TARGET,
         "profiles": {client.CLASSIC_TARGET: {"available": target != client.CLASSIC_TARGET},
                      client.C6_TARGET: {"available": target != client.C6_TARGET},
                      client.STM32_TARGET: {"available": target != client.STM32_TARGET}}},
        {"available": target == client.CLASSIC_TARGET,
         "profiles": {target: {"available": True}}},
    ])

    def respond(path, payload=None):
        if path == "/api/snapshots":
            return {"revision": "revision"}
        if path in (base + "/build", base + "/register", base + "/scenario"):
            return {}
        if path == base + "/capabilities":
            answer = next(probes)
            answer["mcus"] = [{"ref": "U1", "target": target}]
            return answer
        if path == base + "/run":
            assert next(probes, None) is None
            raise RunSubmitted
        pytest.fail(f"Unexpected request: {path}")

    monkeypatch.setattr(client, "request", respond)
    monkeypatch.setattr(client.time, "sleep", lambda _: None)
    with pytest.raises(RunSubmitted):
        client.run_scenario(row, tmp_path)


def test_stm32_does_not_use_legacy_classic_availability():
    assert not client.scenario_available({"available": True}, client.STM32_TARGET)
