"""Exercise the hosted firmware API against a disposable Compose stack."""

import base64
import http.cookiejar
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

URL = os.environ["TRACE_PUBLIC_URL"]
PASSWORD = os.environ["STACK_PASSWORD"]
PARTS = Path(sys.argv[1])
SCENARIOS = json.loads(Path(__file__).with_name("scenarios.json").read_text())
CLIENT = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def request(path, payload=None, expected=200):
    body = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        URL + path, data=body, headers={"Content-Type": "application/json", "X-Trace-Request": "1"},
    )
    try:
        response = CLIENT.open(req, timeout=30)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        text = response.read().decode("utf-8", errors="replace")
        try:
            result = json.loads(text)
        except ValueError:
            raise RuntimeError(f"{path}: HTTP {response.status}: non-JSON response: {text[:200]}") from None
        if response.status != expected:
            raise RuntimeError(f"{path}: HTTP {response.status}: {result}")
        return result


def design(name, component):
    default = {
        "ref": "U1", "value": "ESP32-MINI-1-N4", "mpn": "ESP32-MINI-1-N4",
        "footprint": "RF_Module:ESP32-MINI-1", "x": 20, "y": 20,
        "pins": {"11": "feedback", "13": "output", "15": "input"},
        "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "11", "25": "13", "27": "15"},
                "source": "https://www.espressif.com/sites/default/files/documentation/esp32-mini-1_datasheet_en.pdf"},
    }
    part = {**default, **component}
    if part["mcu"] is None:
        del part["mcu"]
    else:
        part["mcu"] = {**default["mcu"], **part["mcu"]}
    if "mpn" in component and "value" not in component:
        part["value"] = component["mpn"]
    return {
        "name": name, "width": 40, "height": 40, "layers": 2,
        "components": [part],
    }


def wait_for(path, predicate, timeout=150):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = request(path)
        if predicate(value):
            return value
        time.sleep(1)
    raise RuntimeError(f"Timed out waiting for {path}")


def run_scenario(row):
    name = row["project"]
    print(f"{name}: starting", flush=True)
    component = row.get("component", {})
    revision = request("/api/snapshots", {"design": design(name, component), "expected": None})["revision"]
    base = f"/api/projects/{name}/firmware"
    target = {"expected": revision, "ref": component.get("ref", "U1")}
    directory = (PARTS / row.get("firmware_dir", "lab-diagnostic")).resolve()
    directory.relative_to(PARTS.resolve())
    files = {name: (directory / f"{name}.bin").read_bytes() for name in ("bootloader", "partitions", "firmware")}
    if row.get("flash_bytes"):
        flash = bytearray(b"\xff" * row["flash_bytes"])
        for part_name, start, end in (("bootloader", 0x1000, 0x8000), ("partitions", 0x8000, 0x10000),
                                      ("firmware", 0x10000, len(flash))):
            data = files[part_name]
            if not data or len(data) > end - start:
                raise ValueError(f"Invalid {part_name} size")
            flash[start:start + len(data)] = data
        request(base + "/register", {**target, "flash_b64": base64.b64encode(flash).decode()})
    else:
        images = {key + "_b64": base64.b64encode(data).decode() for key, data in files.items()}
        request(base + "/build", {**target, **images})
    request(base + "/scenario", {**target, "scenario": row["scenario"]})
    capabilities = wait_for(base + "/capabilities", lambda value: value["available"])
    if "target" in row and not any(mcu["ref"] == target["ref"] and mcu["target"] == row["target"]
                                   for mcu in capabilities["mcus"]):
        raise RuntimeError(f"{name}: expected target {row['target']}")
    run = request(base + "/run", {**target, "scenario_id": row["scenario"]["id"]})
    status = wait_for(base + "/runs/" + run["id"], lambda value: value["status"] not in ("queued", "running"))
    if status["status"] != row["status"]:
        raise RuntimeError(f"{name}: expected {row['status']}, got {status}")
    checks = status["checks"]
    expected_checks = row["expected_checks"]
    if len(checks) != len(expected_checks) or any(
        any(actual.get(key) != value for key, value in expected.items())
        for actual, expected in zip(checks, expected_checks)
    ):
        raise RuntimeError(f"{name}: unexpected checks: {checks}")
    if "serial_contains" in row:
        serial = request(base + "/runs/" + run["id"] + "/serial")
        if row["serial_contains"] not in serial["text"]:
            raise RuntimeError(f"{name}: serial text missing")
    print(f"{name}: {status['status']}", flush=True)
    if "trace_pulse_gpio" in row:
        events = []
        cursor = 0
        while True:
            page = request(f"{base}/runs/{run['id']}/trace?after={cursor}&limit=512")
            events.extend(page["events"])
            if not page["more"]:
                break
            cursor = page["next"]
        gpio = row["trace_pulse_gpio"]
        levels = [event["level"] for event in events if event.get("kind") == "gpio" and event.get("gpio") == gpio]
        if not any(level == 1 and levels[index + 1] == 0 for index, level in enumerate(levels[:-1])):
            raise RuntimeError(f"GPIO{gpio} pulse missing")
        print(f"GPIO{gpio} pulse: pass", flush=True)
    if row["status"] == "pass":
        qualification = request(base + "/qualification")
        if qualification["status"] != "pass":
            raise RuntimeError(f"Qualification did not pass: {qualification}")
        print("Qualification: pass", flush=True)


request("/api/auth/login", {"email": "stack@example.test", "password": PASSWORD})
if sys.argv[2] == "run":
    for scenario in SCENARIOS:
        run_scenario(scenario)
elif sys.argv[2] == "old":
    row = next(scenario for scenario in SCENARIOS if scenario.get("old_compose"))
    base = f"/api/projects/{row['project']}/firmware"
    revision = request(f"/api/projects/{row['project']}")["revision"]
    wait_for(base + "/capabilities", lambda value: not value["available"])
    result = request(base + "/run", {
        "expected": revision, "ref": row.get("component", {}).get("ref", "U1"),
        "scenario_id": row["scenario"]["id"],
    }, 503)
    if result != {"detail": "Firmware runs are not available on this server."}:
        raise RuntimeError(f"Unexpected refusal: {result}")
    print("Old Compose: run refused with HTTP 503", flush=True)
else:
    raise ValueError("Expected mode: run or old")
