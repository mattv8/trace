"""Exercise the hosted firmware API against a disposable Compose stack."""

import base64
import http.cookiejar
import json
import os
import queue
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from itertools import groupby
from pathlib import Path

SCENARIOS = json.loads(Path(__file__).with_name("scenarios.json").read_text())
CLASSIC_TARGET = "esp32-mini-1-n4"
C6_TARGET = "esp32-c6-mini-1-n4"
STM32_TARGET = "stm32f411ceu6"
C6_GPIO_RESPONSE_NS = 200_000_000
STM32_GPIO_RESPONSE_NS = 200_000_000
ENDLESS_RUN_NS = 3600_000_000_000  # No machine gets to its end during this test.
LONG_RUN_NS = 11_000_000_000  # Above 10 s a run is a long one.
SHORT_RUN_NS = 1_000_000_000
IMPEDANCE_WAITS_SECONDS = 5
CLIENT = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def request(path, payload=None, expected=200):
    body = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        os.environ["TRACE_PUBLIC_URL"] + path, data=body,
        headers={"Content-Type": "application/json", "X-Trace-Request": "1"},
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
        "mcu": {"target": CLASSIC_TARGET, "pads": {"32": "11", "25": "13", "27": "15"},
                "source": "https://www.espressif.com/sites/default/files/documentation/esp32-mini-1_datasheet_en.pdf"},
    }
    part = {**default, **component}
    if part["mcu"] is None:
        del part["mcu"]
    else:
        part["mcu"] = {**default["mcu"], **part["mcu"]}
    if "mpn" in component and "value" not in component:
        part["value"] = component["mpn"]
    result = {
        "name": name, "width": 40, "height": 40, "layers": 2,
        "components": [part],
    }
    if part["footprint"] == "Project:c6-module":
        # The emulation fixture represents the 22 reviewed GPIO pads.
        result["project_footprints"] = {
            "c6-module": json.loads(Path(__file__).with_name("c6-footprint.json").read_text()),
        }
    if part["footprint"] == "Project:stm32f411-ufqfpn48":
        result["project_footprints"] = {
            "stm32f411-ufqfpn48": json.loads(Path(__file__).with_name("stm32f4-footprint.json").read_text()),
        }
    return result


def wait_for(path, predicate, timeout=150):
    deadline = time.monotonic() + timeout
    while True:
        value = request(path)
        if predicate(value):
            return value
        if time.monotonic() >= deadline:
            raise RuntimeError(f"Timed out after {timeout} s waiting for {path}. Its last answer: {json.dumps(value)[:4000]}")
        time.sleep(1)


class SessionWatch:
    def __init__(self, base, run_id):
        self.base = base
        self.run_id = run_id
        self.events = []
        self.serial = b""
        self.events_after = 0
        self.serial_after = 0
        self.phase = ""
        self.answer = None

    def path(self):
        return (f"{self.base}/runs/{self.run_id}/live?events_after={self.events_after}"
                f"&serial_after={self.serial_after}&phase={self.phase}&wait=10")

    def poll(self):
        answer = request(self.path())
        self.events.extend(answer["events"])
        self.events_after = answer["next"]
        self.phase = answer["phase"]
        self.answer = answer
        if answer["serial"] is not None:
            self.serial += base64.b64decode(answer["serial"]["data"])
            self.serial_after = answer["serial"]["next"]

    def until(self, predicate, description, timeout=30):
        deadline = time.monotonic() + timeout
        while not predicate(self):
            if self.phase == "off":
                raise RuntimeError(f"{self.run_id}: session ended before {description}: {self.answer['session']}")
            if time.monotonic() >= deadline:
                raise RuntimeError(f"{self.run_id}: timed out waiting for {description}")
            self.poll()


def run_sessions(name):
    base = f"/api/projects/{name}/firmware"
    revision = request(f"/api/projects/{name}")["revision"]
    target = {"expected": revision, "ref": "U1"}
    before = request(base + "/qualification")

    recorded = request(base + "/start", target)
    if recorded["kind"] != "start":
        raise RuntimeError(f"{name}: expected start run: {recorded}")
    status = wait_for(base + "/runs/" + recorded["id"],
                      lambda value: value["status"] not in ("queued", "running"))
    if status["status"] != "unknown" or status["checks"] != []:
        raise RuntimeError(f"{name}: unexpected start result: {status}")
    serial = request(base + "/runs/" + recorded["id"] + "/serial")
    if "LAB_DIAGNOSTIC" not in serial["text"]:
        raise RuntimeError(f"{name}: start serial missing LAB_DIAGNOSTIC")
    print(f"{name}: recorded start: pass", flush=True)

    for turn in range(2):
        run = request(base + "/live", target)
        if run["kind"] != "live":
            raise RuntimeError(f"{name}: expected live run: {run}")
        watch = SessionWatch(base, run["id"])
        watch.until(lambda value: value.phase == "on", "phase on", timeout=120)
        if turn == 0:
            refusal = request(base + "/live", target, 409)
            if refusal.get("code") != "already-on":
                raise RuntimeError(f"{name}: unexpected duplicate live refusal: {refusal}")
            watch.until(lambda value: b"LAB_DIAGNOSTIC READY" in value.serial, "LAB_DIAGNOSTIC READY")
            command = {"expected": revision, "run_id": run["id"], "level": 1}
            request(base + "/inject", {**command, "gpio": 27})
            watch.until(lambda value: any(event.get("kind") == "gpio" and event.get("gpio") == 25
                                          and event.get("level") == 1 for event in value.events),
                        "GPIO25 high")
            request(base + "/inject", {**command, "gpio": 32})
            watch.until(lambda value: b"LAB_DIAGNOSTIC PASS OUTPUT_LOW" in value.serial,
                        "LAB_DIAGNOSTIC PASS OUTPUT_LOW")
            print(f"{name}: live pin commands: pass", flush=True)
        request(base + "/stop", {"run_id": run["id"]})
        watch.until(lambda value: value.phase == "off", "phase off")
        if watch.answer["session"] is None or watch.answer["session"]["reason"] != "stopped":
            raise RuntimeError(f"{name}: unexpected live stop: {watch.answer}")
        status = request(base + "/runs/" + run["id"])
        elapsed = watch.answer["session"]["elapsed_ms"]
        checks = [{"kind": "session", "status": "unknown", "detail": "stopped", "elapsed_ms": elapsed}]
        if (type(elapsed) is not int or not 0 <= elapsed <= 60000
                or status["status"] != "unknown" or status["checks"] != checks):
            raise RuntimeError(f"{name}: unexpected live result: {status}")
        stored = request(base + "/runs/" + run["id"] + "/serial")
        if stored["text"] != watch.serial.decode("utf-8", errors="replace"):
            raise RuntimeError(f"{name}: live and stored serial differ")
        print(f"{name}: live session {turn + 1}: pass", flush=True)

    if request(base + "/qualification") != before:
        raise RuntimeError(f"{name}: qualification changed after sessions")
    print(f"{name}: qualification unchanged: pass", flush=True)


def upload_payload(row, files):
    if row.get("image_file"):
        return "/register", {"flash_b64": base64.b64encode(files[row["image_file"]]).decode()}
    if not row.get("flash_bytes"):
        return "/build", {key + "_b64": base64.b64encode(data).decode() for key, data in files.items()}

    # Independently assemble the pinned PlatformIO fixture layout to exercise raw upload.
    flash = bytearray(b"\xff" * row["flash_bytes"])
    for part_name, start, end in (("bootloader", row["bootloader_offset"], 0x8000),
                                  ("partitions", 0x8000, 0x10000),
                                  ("firmware", 0x10000, len(flash))):
        data = files[part_name]
        if not data or not 0 <= start <= end - len(data):
            raise ValueError(f"Invalid {part_name} size or offset")
        flash[start:start + len(data)] = data
    return "/register", {"flash_b64": base64.b64encode(flash).decode()}


def trace_events(run_path):
    cursor = 0
    while True:
        page = request(f"{run_path}/trace?after={cursor}&limit=512")
        yield from page["events"]
        if not page["more"]:
            return
        cursor = page["next"]


def check_c6_mirror(scenario, edges, resets, markers):
    start = scenario["observe_from_ns"]
    initial = next((level for at, level in reversed(edges) if at <= start), None)
    changes = [(at, level) for at, level in edges if at > start]
    if initial != 0 or [level for _, level in changes] != [1, 0] or resets:
        raise RuntimeError(f"Expected GPIO3 low, one high pulse and no reset: {edges=}, {resets=}")
    for (at, level), stimulus in zip(changes, scenario["inputs"], strict=True):
        if level != stimulus["level"] or not 0 <= at - stimulus["at_ns"] <= C6_GPIO_RESPONSE_NS:
            raise RuntimeError(f"GPIO3 edge {(at, level)} did not follow GPIO2 stimulus {stimulus}")
    if markers != ["C6 APP READY", "C6 GPIO3 HIGH", "C6 GPIO3 LOW"]:
        raise RuntimeError(f"Unexpected C6 UART markers: {markers}")
    rise, fall = (at for at, _ in changes)
    print(f"GPIO3 high at {rise} ns, low at {fall} ns, width {fall - rise} ns, no reset", flush=True)


def check_c6_reset(edges, resets, markers):
    if (len(resets) != 1 or resets[0]["scope"] != "digital"
            or resets[0]["detail"] not in ("SW", "SW_CPU")):
        raise RuntimeError(f"Expected one digital software reset: {resets}")
    reset = resets[0]["at_ns"]
    before = [(at, level) for at, level in edges if at < reset]
    after = [(at, level) for at, level in edges if at > reset]
    if (len(before) < 3 or [level for _, level in before[-3:]] != [0, 1, "Z"]
            or not after or after[-1][1] != 0):
        raise RuntimeError(f"Expected GPIO3 to drive low, high, release, and recover low: {edges}")
    released = before[-1][0]
    if not 400_000_000 <= reset - released <= 700_000_000:
        raise RuntimeError(f"GPIO3 release at {released} ns did not precede reset at {reset} ns by 500 ms")
    expected = ["C6 APP READY", "C6 GPIO3 HIGH", "C6 GPIO3 RELEASED", "C6 SOFTWARE RESET", "C6 APP READY"]
    if markers[:len(expected)] != expected or markers.count("C6 APP READY") != 2:
        raise RuntimeError(f"Expected release and reset markers followed by a second app boot: {markers}")
    print(f"GPIO3 released at {released} ns, software reset at {reset} ns, app rebooted", flush=True)


def check_c6_run(row, run_path, checks):
    scenario = row["scenario"]
    evidence = checks[0].get("c6_evidence", {})
    app = evidence.get("app_ns")
    if (type(app) is not int or not 0 <= app < scenario["observe_from_ns"]
            or evidence.get("terminal_ns") != scenario["end_ns"]
            or any(check.get("c6_evidence") != evidence for check in checks)):
        raise RuntimeError(f"Missing complete C6 application and terminal evidence: {checks}")
    events = list(trace_events(run_path))
    resets = [event for event in events if event["kind"] == "reset"]
    output = [event for event in events if event["kind"] == "gpio" and event["gpio"] == 3 and not event.get("boot")]
    edges = [(next(same)["at_ns"], level) for level, same in groupby(output, key=lambda event: event["level"])]
    serial = request(run_path + "/serial")
    markers = [line for line in serial["text"].splitlines()
               if line.startswith(("C6 APP READY", "C6 GPIO3 ", "C6 SOFTWARE RESET"))]
    if row["status"] == "pass":
        check_c6_mirror(scenario, edges, resets, markers)
    else:
        check_c6_reset(edges, resets, markers)
    print(f"C6 application entry {app} ns, terminal {evidence['terminal_ns']} ns", flush=True)


def check_stm32_run(row, run_path, checks):
    scenario = row["scenario"]
    evidence = checks[0].get("c6_evidence", {})
    app = evidence.get("app_ns")
    if (type(app) is not int or not 0 <= app < scenario["observe_from_ns"]
            or evidence.get("terminal_ns") != scenario["end_ns"]
            or any(check.get("c6_evidence") != evidence for check in checks)):
        raise RuntimeError(f"Missing complete STM32 application and terminal evidence: {checks}")
    events = list(trace_events(run_path))
    resets = [event for event in events if event["kind"] == "reset"]
    output = [event for event in events if event["kind"] == "gpio" and event["gpio"] == 5 and not event.get("boot")]
    edges = [(next(same)["at_ns"], level) for level, same in groupby(output, key=lambda event: event["level"])]
    serial = request(run_path + "/serial")
    markers = [line for line in serial["text"].splitlines()
               if line.startswith(("STM32F4 APP READY", "STM32F4 PA5 ", "STM32F4 SOFTWARE RESET"))]
    if row["status"] == "pass":
        initial = next((level for at, level in reversed(edges) if at <= scenario["observe_from_ns"]), None)
        changes = [(at, level) for at, level in edges if at > scenario["observe_from_ns"]]
        if initial != 0 or [level for _, level in changes] != [1, 0] or resets:
            raise RuntimeError(f"Expected PA5 low, one pulse and no reset: {edges=}, {resets=}")
        for (at, level), stimulus in zip(changes, scenario["inputs"], strict=True):
            if level != stimulus["level"] or not 0 <= at - stimulus["at_ns"] <= STM32_GPIO_RESPONSE_NS:
                raise RuntimeError(f"PA5 edge {(at, level)} did not follow PB0 stimulus {stimulus}")
        if markers != ["STM32F4 APP READY", "STM32F4 PA5 HIGH", "STM32F4 PA5 LOW"]:
            raise RuntimeError(f"Unexpected STM32 UART markers: {markers}")
    elif row["status"] == "fail":
        if resets or any(level == 1 for _, level in edges):
            raise RuntimeError(f"Expected no PA5 pulse or reset: {edges=}, {resets=}")
    else:
        if (len(resets) != 1 or resets[0]["scope"] != "digital"
                or resets[0]["detail"] not in ("SW", "SW_CPU")):
            raise RuntimeError(f"Expected one digital software reset: {resets}")
        reset = resets[0]["at_ns"]
        before = [(at, level) for at, level in edges if at < reset]
        after = [(at, level) for at, level in edges if at > reset]
        if (len(before) < 3 or [level for _, level in before[-3:]] != [0, 1, "Z"]
                or not after or after[-1][1] != 0 or not 400_000_000 <= reset - before[-1][0] <= 700_000_000):
            raise RuntimeError(f"Expected PA5 release before reset and recovery: {edges}")
        expected = ["STM32F4 APP READY", "STM32F4 PA5 HIGH", "STM32F4 PA5 RELEASED",
                    "STM32F4 SOFTWARE RESET", "STM32F4 APP READY"]
        if markers[:len(expected)] != expected or markers.count("STM32F4 APP READY") != 2:
            raise RuntimeError(f"Expected release, reset and second boot: {markers}")


def scenario_available(capabilities, target):
    profile = capabilities.get("profiles", {}).get(target)
    if profile is not None:
        return profile["available"]
    # Older servers only advertised classic readiness.
    return target not in (C6_TARGET, STM32_TARGET) and capabilities["available"]


def run_scenario(row, parts):
    name = row["project"]
    print(f"{name}: starting", flush=True)
    component = row.get("component", {})
    revision = request("/api/snapshots", {"design": design(name, component), "expected": None})["revision"]
    base = f"/api/projects/{name}/firmware"
    target = {"expected": revision, "ref": component.get("ref", "U1")}
    directory = (parts / row.get("firmware_dir", "lab-diagnostic")).resolve()
    directory.relative_to(parts.resolve())
    if row.get("image_file"):
        files = {row["image_file"]: (directory / row["image_file"]).read_bytes()}
    else:
        files = {name: (directory / f"{name}.bin").read_bytes() for name in ("bootloader", "partitions", "firmware")}
    upload_path, images = upload_payload(row, files)
    request(base + upload_path, {**target, **images})
    request(base + "/scenario", {**target, "scenario": row["scenario"]})
    scenario_target = row.get("target", CLASSIC_TARGET)
    capabilities = wait_for(base + "/capabilities", lambda value: scenario_available(value, scenario_target))
    if "target" in row and not any(mcu["ref"] == target["ref"] and mcu["target"] == row["target"]
                                   for mcu in capabilities["mcus"]):
        raise RuntimeError(f"{name}: expected target {row['target']}")
    run = request(base + "/run", {**target, "scenario_id": row["scenario"]["id"]})
    run_path = f"{base}/runs/{run['id']}"
    status = wait_for(run_path, lambda value: value["status"] not in ("queued", "running"))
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
        serial = request(run_path + "/serial")
        if row["serial_contains"] not in serial["text"]:
            raise RuntimeError(f"{name}: serial text missing")
    print(f"{name}: {status['status']}", flush=True)
    if "trace_pulse_gpio" in row:
        gpio = row["trace_pulse_gpio"]
        levels = [event["level"] for event in trace_events(run_path)
                  if event.get("kind") == "gpio" and event.get("gpio") == gpio]
        if not any(level == 1 and levels[index + 1] == 0 for index, level in enumerate(levels[:-1])):
            raise RuntimeError(f"GPIO{gpio} pulse missing")
        print(f"GPIO{gpio} pulse: pass", flush=True)
    c6 = row.get("target") == C6_TARGET
    if c6:
        check_c6_run(row, run_path, checks)
    stm32 = row.get("target") == STM32_TARGET
    if stm32:
        check_stm32_run(row, run_path, checks)
    if row["status"] == "pass" or c6 or stm32:
        qualification = request(base + "/qualification")
        expected = "pass" if row["status"] == "pass" else "blocked"
        if (qualification["status"] != expected
                or (c6 or stm32) and [item["status"] for item in qualification["rows"]] != [row["status"]]):
            raise RuntimeError(f"{name}: expected {expected} qualification, got {qualification}")
        print(f"Qualification: {expected}", flush=True)


class ImpedanceRequest:
    """impedance.py in the worker's container, started by `command`, and what it says."""

    def __init__(self, command):
        with Path(__file__).with_name("impedance.py").open() as script:
            self.process = subprocess.Popen(command, stdin=script, stdout=subprocess.PIPE, text=True)
        self.lines = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            for line in self.process.stdout:
                self.lines.put(line)
        finally:
            self.lines.put(None)

    def next(self, event, timeout=150):
        try:
            line = self.lines.get(timeout=timeout)
        except queue.Empty:
            self.process.kill()
            self.process.wait()
            raise TimeoutError(f"impedance: timed out after {timeout}s waiting for {event}") from None
        said = json.loads(line) if line else {"event": f"its end with code {self.process.wait(timeout=10)}"}
        if said["event"] != event:
            raise RuntimeError(f"impedance: expected {event}, got {said}")
        return said

    def expect_waiting(self, timeout):
        try:
            line = self.lines.get(timeout=timeout)
        except queue.Empty:
            return
        raise RuntimeError(f"impedance: expected to wait, got {line!r}")


def seconds(moment):
    return datetime.fromisoformat(moment).timestamp()


def check_places(name, count):
    wait_for(f"/api/projects/{name}/firmware/capabilities", lambda value: value["available"] == (count > 0))
    wait_for(f"/api/projects/{name}/lab/runs", lambda value: value["places"] == count)


def check_stored():
    """What the first installation proved is still read from its stored runs."""
    for row in SCENARIOS:
        if row["status"] == "pass":
            status = request(f"/api/projects/{row['project']}/firmware/qualification")["status"]
            if status != "pass":
                raise RuntimeError(f"{row['project']}: the stored qualification became {status}")
    print("Stored runs: pass", flush=True)


def start(name, end_ns):
    """Start a recording and return its path among the runs of the project."""
    revision = request(f"/api/projects/{name}")["revision"]
    run = request(f"/api/projects/{name}/firmware/start", {"expected": revision, "ref": "U1", "end_ns": end_ns})
    return f"/api/projects/{name}/lab/runs/fw-{run['id']}"


def at_end(path):
    return wait_for(path, lambda value: value["run"]["ended"], timeout=300)["run"]


def check_done(path):
    run = at_end(path)
    if run["state"] != "done":
        raise RuntimeError(f"unexpected end: {run}")


def works_with(name, count):
    check_places(name, count)
    check_stored()
    check_done(start(name, SHORT_RUN_NS))
    print(f"{count} emulators: a run works: pass", flush=True)


def simulation():
    source = Path(__file__).resolve().parents[2] / "examples/amplifier/design.json"
    circuit = json.loads(source.read_text())
    circuit["name"] = "stack-simulation"
    revision = request("/api/snapshots", {"design": circuit, "expected": None})["revision"]
    base = "/api/projects/stack-simulation/lab"
    inputs = {"id": "a" * 32, "revision": revision, "settings": {"bench": "operating-point"}}
    run = request(base + "?wait=0", inputs, 202)["run"]
    path = base + "/runs/" + run["id"]
    finished = wait_for(path, lambda value: value["run"]["ended"], timeout=180)
    if finished["run"]["state"] != "done":
        raise RuntimeError(f"Simulation did not finish: {finished}")
    report = request(base + "/results/" + finished["run"]["result"])["report"]
    voltage = report["traces"][0]["values"][-1]
    if report["status"] != "simulated" or abs(voltage - 3) > 0.02:
        raise RuntimeError(f"Unexpected stored simulation report: {report}")
    print("Hosted simulation and stored voltage: pass", flush=True)


def simulation_offline():
    if request("/api/health/ready")["status"] != "ready":
        raise RuntimeError("Web is not ready without the simulation worker")
    base = "/api/projects/stack-simulation/lab"
    revision = request("/api/projects/stack-simulation")["revision"]
    request(base, {"id": "b" * 32, "revision": revision, "settings": {"bench": "operating-point"}}, 503)
    print("Web ready and simulation unavailable: pass", flush=True)


def cad_restart(name, command):
    path = start(name, ENDLESS_RUN_NS)
    wait_for(path, lambda value: value["run"]["reached"])
    subprocess.run(command, check=True, timeout=120)
    run = request(path)["run"]
    if run["ended"] or not run["started"]:
        raise RuntimeError(f"Firmware did not survive CAD worker restart: {run}")
    request(path + "/stop", {})
    if at_end(path)["state"] != "stopped":
        raise RuntimeError("Firmware run did not stop cleanly after CAD worker restart")
    print("Firmware survives CAD worker restart: pass", flush=True)


def qualify(name):
    """Run the scenario of the project once more."""
    base, scenario = scenario_of(name)
    run = request(base + "/run", scenario)
    status = wait_for(f"{base}/runs/{run['id']}", lambda value: value["status"] not in ("queued", "running"))["status"]
    if status != "pass":
        raise RuntimeError(f"{name}: the new qualification run ended as {status}")
    print(f"{name}: a new qualification run: pass", flush=True)


def leave_waiting(name, note):
    """A member may have two long runs at once. They work side by side, or in turn on a small machine, where the second one
    begins after a minute. A third one waits, and its path goes into the file `note`."""
    working = [start(name, ENDLESS_RUN_NS) for _ in range(2)]
    for path in working:
        wait_for(path, lambda value: value["run"]["started"])
    waiting = start(name, LONG_RUN_NS)
    wait_for(waiting, lambda value: value["run"]["waits_for"] == "member")
    note.write_text(json.dumps({"working": working, "waiting": waiting}))
    print("Two long runs have begun and a third one waits: pass", flush=True)


def scenario_of(name):
    """The firmware path of a project, and what asks for a run of its scenario."""
    row = next(scenario for scenario in SCENARIOS if scenario["project"] == name)
    revision = request(f"/api/projects/{name}")["revision"]
    return f"/api/projects/{name}/firmware", {
        "expected": revision, "ref": row.get("component", {}).get("ref", "U1"), "scenario_id": row["scenario"]["id"],
    }


def refuses(name):
    base, scenario = scenario_of(name)
    result = request(base + "/run", scenario, 503)
    if result != {"detail": "Firmware runs are not available on this server."}:
        raise RuntimeError(f"Unexpected refusal: {result}")


def switched_off(name, note, command):
    """TRACE_EMULATORS=0: no runs and no impedance, the working runs have ended, and the waiting one still waits."""
    check_places(name, 0)
    check_stored()
    refuses(name)
    asking = ImpedanceRequest(command)
    asking.next("asked")
    answer = asking.next("answer")
    if answer["state"] != "unavailable" or "TRACE_EMULATORS is 0" not in answer["reason"]:
        raise RuntimeError(f"impedance: {answer}")
    runs = json.loads(note.read_text())
    for path in runs["working"]:
        reason = at_end(path)["reason"]
        # Compose stops the worker and the emulators side by side. If an emulator goes first, its run counts as crashed.
        if reason is None or reason["code"] not in ("INTERRUPTED", "CRASHED"):
            raise RuntimeError(f"{path}: expected the end of its emulator, got {reason}")
    waiting = request(runs["waiting"])["run"]
    if waiting["state"] != "waiting":
        raise RuntimeError(f"the waiting run did not stay: {waiting}")
    print("No emulators: runs and impedance are off, and the waiting run stays: pass", flush=True)


def take_turns(name, command):
    """One emulator: an impedance request waits for a long run, and the next long run for the impedance request."""
    check_places(name, 1)
    first = start(name, ENDLESS_RUN_NS)
    wait_for(first, lambda value: value["run"]["reached"])
    asking = ImpedanceRequest(command)
    asked = asking.next("asked")["at"]
    asking.expect_waiting(IMPEDANCE_WAITS_SECONDS)
    request(first + "/stop", {})
    works = asking.next("works")["at"]
    second = start(name, LONG_RUN_NS)
    worked = asking.next("worked")["until"]
    answer = asking.next("answer")
    first, second = at_end(first), at_end(second)

    # Its `ended` comes a moment after its emulator is free again, so how long it worked says more.
    worked_until = seconds(first["started"]) + first["seconds"]
    moments = [("first run started", seconds(first["started"])), ("impedance asked", asked),
               ("first run worked until", worked_until), ("impedance began", works),
               ("second run requested", seconds(second["created"])), ("impedance ended", worked),
               ("second run started", seconds(second["started"]))]
    print("One emulator: " + ", ".join(f"{what} {at - moments[0][1]:.2f} s" for what, at in moments), flush=True)
    if [at for _, at in moments] != sorted(at for _, at in moments):
        raise RuntimeError("the runs and the impedance request did not take turns")
    if answer["state"] != "ready" or not answer["ohm"]:
        raise RuntimeError(f"impedance: {answer}")
    if [run["state"] for run in (first, second)] != ["stopped", "done"]:
        raise RuntimeError(f"unexpected ends: {first}, {second}")
    print("One emulator: long runs and impedance take turns: pass", flush=True)


def main():
    request("/api/auth/login", {"email": "stack@example.test", "password": os.environ["STACK_PASSWORD"]})
    mode, details = sys.argv[2], sys.argv[3:]
    project = SCENARIOS[0]["project"]
    if mode == "run":
        parts = Path(sys.argv[1])
        for scenario in SCENARIOS:
            run_scenario(scenario, parts)
        run_sessions(project)
    elif mode == "simulation":
        simulation()
    elif mode == "simulation-offline":
        simulation_offline()
    elif mode == "cad-restart":
        cad_restart(project, details)
    elif mode == "works":
        works_with(project, int(details[0]))
    elif mode == "qualify":
        qualify(project)
    elif mode == "wait":
        leave_waiting(project, Path(details[0]))
    elif mode == "off":
        switched_off(project, Path(details[0]), details[1:])
    elif mode == "go-on":
        check_done(json.loads(Path(details[0]).read_text())["waiting"])
        print("The run that waited has worked: pass", flush=True)
    elif mode == "one":
        check_stored()
        take_turns(project, details)
    elif mode == "old":
        check_places(project, 0)
        check_stored()
        refuses(project)
        print("Old Compose: run refused with HTTP 503", flush=True)
    else:
        raise ValueError("Unknown mode: " + mode)


if __name__ == "__main__":
    main()
