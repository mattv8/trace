import hashlib
import json
import math
import os
import re
import stat
import sys
import tempfile
import time
import types
from pathlib import Path

import pytest

from tracecad.esp32 import netrun, runs, suite

IMAGE = "sha256:" + "a" * 64
SIMULATOR = "sha256:" + "b" * 64
SUITE = Path(__file__).resolve().parent / "data" / "network_suite"


def test_network_plan_accepts_general_scenario_and_controls():
    value = netrun.Plan(scenario="hello", end_ns=1, ntp_silent=False, controls=("stop-broker",),
                        device_host="demo-sensor.local", ssid="demo", manifest_target=None)
    assert value.controls == ("stop-broker",)


def test_scenario_file_contains_suite_identity_and_optional_fields(tmp_path):
    loaded = suite.load(SUITE, tmp_path / "private")
    flash = flash_dir(tmp_path)
    parent = tmp_path / "launch"
    parent.mkdir()
    value = netrun.Plan(scenario="hello", end_ns=1, ntp_silent=False, controls=(),
                        device_host="demo-sensor.local", ssid="demo", manifest_target=None)
    work, _ = netrun._stage(value, flash, parent, loaded, running_version=None)
    assert json.loads((work / "scenario.json").read_text()) == {
        "schema": "trace.network-scenario/1", "id": "hello", "end_ns": 1,
        "suite_sha256": loaded.sha256, "firmware_version": None, "manifest_target": None,
    }


def test_control_request_must_match_the_plan(tmp_path, monkeypatch):
    directory = tmp_path / "control"
    directory.mkdir()
    (directory / "1.request").write_text('{"action":"start-broker"}')
    control = netrun._ControlDir(directory)
    monkeypatch.setattr(netrun, "_call", lambda *args: pytest.fail("unexpected action"))
    try:
        assert netrun._serve(control, [], {}, [], time.monotonic() + 10, ("stop-broker",)) == \
            "unsupported control request"
        assert not (directory / "1.done").exists()
    finally:
        control.close()


def test_launch_suite_copy_is_readable_and_not_writable(tmp_path):
    loaded = suite.load(SUITE, tmp_path / "private")
    parent = tmp_path / "launch"
    parent.mkdir()
    copied = netrun._copy_suite(loaded, parent)
    assert copied != loaded.directory
    assert (copied / "suite.json").read_bytes() == (loaded.directory / "suite.json").read_bytes()
    assert stat.S_IMODE(copied.stat().st_mode) == 0o555
    assert stat.S_IMODE((copied / "driver" / "script.py").stat().st_mode) == 0o444
    assert netrun._remove_directory(parent) is None
STANDIN = r'''#!__PYTHON__
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

here = Path(__file__).resolve().parent
config = json.loads((here / "config.json").read_text(encoding="utf-8"))
state_dir = here / "state"
state_dir.mkdir(exist_ok=True)


def container_id(project, service):
    """A stand-in container identifier: 64 hexadecimal characters, one per service of a project."""
    return hashlib.sha256((project + "/" + service).encode("utf-8")).hexdigest()


def set_state(name, status, code):
    temporary = state_dir / (name + ".tmp")
    temporary.write_text(json.dumps({"status": status, "code": code}), encoding="utf-8")
    temporary.replace(state_dir / (name + ".json"))


def get_state(name):
    path = state_dir / (name + ".json")
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def stop_marker(project):
    return state_dir / (project + ".stop")


def stop_services(project):
    stop_marker(project).touch()
    with (state_dir / (project + ".lock")).open("a") as lifetime:
        fcntl.flock(lifetime, fcntl.LOCK_EX)


def emulator_service(project, emu, override):
    name = container_id(project, "emulator")
    if config["efuse_write"] is not None:
        (emu / "efuse.bin").write_text(config["efuse_write"], encoding="utf-8")
    if config["emulator_hang"]:
        while not stop_marker(project).exists():
            time.sleep(0.02)
        return
    time.sleep(config["emulator_delay_s"])
    if config["tap"] is not None:
        (emu / "tap.txt").write_text(config["tap"], encoding="utf-8")
    if override:
        arguments = json.loads(Path(override).read_text(encoding="utf-8"))["services"]["emulator"]["command"]
    else:
        arguments = json.loads(os.environ["TRACE_ESP32_ARGS"])
    end = arguments[arguments.index("-machine") + 1].split("trace-end-ns=", 1)[1].split(",")[0]
    if config["bound"]:
        padding = "x" * config["stderr_padding"]
        (emu / "emulator.stderr").write_text(padding + "\nboot\ntrace-end-ns reached " + end + "\n",
                                              encoding="utf-8")
    if config["stderr_extra"] is not None:
        with (emu / "emulator.stderr").open("a", encoding="utf-8") as stream:
            stream.write(config["stderr_extra"])
    set_state(name, "exited", config["emulator_exit"])


def driver_service(project, work):
    name = container_id(project, "driver")
    code = config["driver_exit"]
    control = work / "control"
    done_modes = {}
    for file_name, target in config["work_links"].items():
        (work / file_name).symlink_to(target)
    for file_name in config["work_fifos"]:
        os.mkfifo(work / file_name)
    for index in range(config["control_entries"]):
        (control / ("x" + str(index))).write_text("", encoding="utf-8")
    for file_name, target in config["links"].items():
        (control / file_name).symlink_to(target)
    for file_name in config["dirs"]:
        (control / file_name).mkdir()
    if config["replace_control"]:
        control.rename(work / "control.old")
        control.symlink_to(config["replace_control"], target_is_directory=True)
    for file_name, body in config["burst"].items():
        (control / file_name).write_text(body, encoding="utf-8")
    def record_refused_done(done):
        temporary = here / "refused_done_exists.json.tmp"
        temporary.write_text(json.dumps(done.exists()), encoding="utf-8")
        os.replace(temporary, here / "refused_done_exists.json")

    for index, body in enumerate(config["requests"], 1):
        temporary = work / (str(index) + ".request.tmp")
        temporary.write_text(body, encoding="utf-8")
        os.replace(temporary, control / (str(index) + ".request"))
        done = control / (str(index) + ".done")
        deadline = time.monotonic() + config["done_wait_s"]
        while not done.exists() and time.monotonic() < deadline:
            if stop_marker(project).exists():
                record_refused_done(done)
                return
            time.sleep(0.02)
        if not done.exists():
            record_refused_done(done)
            code = 1
            break
        done_modes[str(index)] = oct(os.stat(done).st_mode & 0o777)
    (here / "done_modes.json").write_text(json.dumps(done_modes), encoding="utf-8")
    if config["driver_tap"] is not None:
        (work / "tap.txt").write_text(config["driver_tap"], encoding="utf-8")
    if config["driver_stderr"] is not None:
        (work / "emulator.stderr").write_text(config["driver_stderr"], encoding="utf-8")
    if code == 0 and config["observations"] is not None:
        (work / "observations.jsonl").write_text(config["observations"], encoding="utf-8")
    set_state(name, "exited", code)


def services(project, work, emu, override):
    threads = [threading.Thread(target=emulator_service, args=(project, emu, override)),
               threading.Thread(target=driver_service, args=(project, work))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


if sys.argv[1:2] == ["services"]:
    services(sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]), sys.argv[5])
    sys.exit(0)

args = sys.argv[1:]
files = [args[index + 1] for index, argument in enumerate(args[:-1]) if argument == "-f"]
extra = {}
if len(files) > 1 and Path(files[1]).exists():
    extra["override"] = Path(files[1]).read_text(encoding="utf-8")
if "up" in args:
    work_dir = Path(os.environ["TRACE_ESP32_WORK"])
    emu_dir = Path(os.environ["TRACE_ESP32_EMU"])
    paths = {"parent": work_dir.parent, "work": work_dir, "emu": emu_dir, "control": work_dir / "control",
             "flash": emu_dir / "flash.bin", "efuse": emu_dir / "efuse.bin"}
    extra["modes"] = {name: oct(os.stat(path).st_mode & 0o777) for name, path in paths.items() if path.exists()}
    extra["work"], extra["emu"] = os.environ["TRACE_ESP32_WORK"], os.environ["TRACE_ESP32_EMU"]
    suite_dir = Path(os.environ["NETSIM_SUITE_DIR"])
    extra["suite_dir"] = str(suite_dir)
    extra["suite_host"] = os.environ["NETSIM_DEVICE_HOST"]
    extra["suite_manifest"] = json.loads((suite_dir / "suite.json").read_text())
    extra["suite_modes"] = [oct(os.stat(suite_dir).st_mode & 0o777),
                            oct(os.stat(suite_dir / "suite.json").st_mode & 0o777)]
with (here / "calls.jsonl").open("a", encoding="utf-8") as log:
    log.write(json.dumps({"args": args, "env": sorted(os.environ),
                          "image": os.environ.get("TRACE_ESP32_IMAGE"), **extra}) + "\n")
if args[:2] == ["image", "inspect"]:
    image_id = config["driver_image"] if args[-1] == "trace-netsim:local" else config["image_id"]
    sys.stdout.write(image_id + "\n")
    sys.exit(0)
if any("sha256sum" in argument for argument in args):
    sys.stdout.write(config["hash_line"] + "\n")
    sys.exit(0)
if args[:1] == ["inspect"] and "{{.Image}} {{json .Config.Cmd}}" in args:
    identity = json.loads((state_dir / (args[-1] + ".identity.json")).read_text(encoding="utf-8")) \
        if (state_dir / (args[-1] + ".identity.json")).exists() else None
    if identity is None:
        sys.exit(1)
    print(identity["image"] + " " + json.dumps(identity["cmd"]))
    sys.exit(0)
if args[:1] == ["inspect"]:
    state = get_state(args[-1])
    if state is None:
        sys.exit(1)
    print(state["status"] + " " + str(state["code"]))
    sys.exit(0)
if args[:1] == ["logs"]:
    if config["driver_logs"] is not None:
        sys.stderr.write(config["driver_logs"])
    sys.exit(0)
if args[:2] == ["volume", "ls"]:
    if config.get("volume_ls_exit", 0):
        sys.exit(config["volume_ls_exit"])
    sys.stdout.write(config.get("volume_ls_output", ""))
    sys.exit(0)
if "ps" in args and any(item.startswith("label=") for item in args):
    if config.get("label_ps_exit", 0):
        sys.exit(config["label_ps_exit"])
    sys.stdout.write(config.get("label_ps_output", ""))
    sys.exit(0)
if "ps" in args:
    service = args[-1]
    if config["ps_exit"]:
        sys.exit(config["ps_exit"])
    sys.stdout.write(config["ps_output"].get(service, container_id(args[args.index("-p") + 1], service) + "\n"))
    sys.exit(0)
verb = next(argument for argument in args if argument in ("up", "stop", "start", "kill", "down"))
project = args[args.index("-p") + 1]
if verb == "up":
    if config["up_exit"]:
        sys.stderr.write(config["up_stderr"])
        sys.exit(config["up_exit"])
    set_state(container_id(project, "emulator"), "running", 0)
    set_state(container_id(project, "driver"), "running", 0)
    override = files[1] if len(files) > 1 else ""
    override_cmd = json.loads(Path(override).read_text(encoding="utf-8"))["services"]["emulator"]["command"] \
        if override else []
    for container, identity in ((container_id(project, "emulator"),
                                 {"image": config["emulator_image"] or os.environ["TRACE_ESP32_IMAGE"],
                                  "cmd": config["emulator_cmd"] or override_cmd}),
                                (container_id(project, "driver"),
                                 {"image": config["driver_image"], "cmd": ["network"]})):
        (state_dir / (container + ".identity.json")).write_text(json.dumps(identity), encoding="utf-8")
    # The child inherits the lock, so teardown cannot return while either service can still write.
    with (state_dir / (project + ".lock")).open("a") as lifetime:
        fcntl.flock(lifetime, fcntl.LOCK_EX)
        subprocess.Popen([sys.executable, __file__, "services", project, os.environ["TRACE_ESP32_WORK"],
                          os.environ["TRACE_ESP32_EMU"], override],
                         start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, pass_fds=(lifetime.fileno(),))
    sys.exit(0)
if verb in ("stop", "start"):
    sys.exit(config["control_exit"].get(verb + " " + args[-1], 0))
if verb == "kill":
    if config["kill_exit"]:
        sys.exit(config["kill_exit"])
    stop_services(project)
    set_state(container_id(project, "emulator"), "exited", 137)
    set_state(container_id(project, "driver"), "exited", 137)
    sys.exit(0)
if verb == "down":
    stop_services(project)
    sys.exit(config["down_exit"])
sys.exit(2)
'''


@pytest.fixture
def standin(tmp_path):
    directory = tmp_path / "standin"
    directory.mkdir()
    client = directory / "docker"
    client.write_text(STANDIN.replace("__PYTHON__", sys.executable), encoding="utf-8")
    client.chmod(0o755)
    config = {"up_exit": 0, "control_exit": {}, "down_exit": 0, "emulator_hang": False, "tap": "",
              "bound": True, "emulator_exit": 0, "requests": [], "burst": {}, "observations": None,
              "links": {}, "dirs": [], "replace_control": None,
              "up_stderr": "", "emulator_delay_s": 0, "stderr_padding": 0,
              "work_links": {}, "work_fifos": [], "control_entries": 0,
              "driver_exit": 0, "done_wait_s": 3, "kill_exit": 0, "image_id": "sha256:" + "e" * 64,
              "ps_output": {}, "ps_exit": 0, "driver_tap": None, "driver_stderr": None, "efuse_write": None,
              "stderr_extra": None, "driver_logs": None,
              "emulator_image": None, "emulator_cmd": None, "driver_image": SIMULATOR,
              "hash_line": "%s  /usr/local/bin/qemu-system-xtensa" % ("a" * 64)}
    return {"dir": directory, "client": client, "config": config}


def configure(standin, **changes):
    standin["config"].update(changes)
    (standin["dir"] / "config.json").write_text(json.dumps(standin["config"]), encoding="utf-8")


def calls(standin):
    path = standin["dir"] / "calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(line)["args"] for line in path.read_text(encoding="utf-8").splitlines()]


def flash_dir(tmp_path):
    directory = tmp_path / "flash"
    directory.mkdir()
    (directory / "flash.bin").write_bytes(b"flash" * 10)
    (directory / "efuse.bin").write_bytes(b"efuse")
    return directory


@pytest.fixture(autouse=True)
def runs_root_under_the_test(tmp_path, monkeypatch):
    """Every run of a test creates its directories under the test's own directory, so residue a test leaves on
    purpose (a removal that is refused) never reaches the user's runs root."""
    root = tmp_path / "runs-root"
    root.mkdir()
    monkeypatch.delenv(runs.RUNS_ENVIRONMENT, raising=False)
    monkeypatch.setattr(runs, "RUNS_ROOT", root)


def plan(**changes):
    fields = {"scenario": "hello", "end_ns": 40_000_000_000, "ntp_silent": False, "controls": (),
              "device_host": "demo-sensor.local", "ssid": "trace-netsim-test", "manifest_target": "test-board"}
    fields.update(changes)
    return netrun.Plan(**fields)


def test_plan_accepts_missing_manifest_target():
    assert plan(manifest_target=None).manifest_target is None


def test_plan_refuses_a_faults_field_because_networked_runs_schedule_no_fault():
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        plan(faults=[])


@pytest.mark.parametrize("target", ["", "Bad", "a/b"])
def test_plan_rejects_malformed_manifest_targets(target):
    with pytest.raises(ValueError) as error:
        plan(manifest_target=target)
    assert error.value.errors()[0]["type"] == "string_pattern_mismatch"


def test_scenario_file_carries_the_manifest_target(tmp_path):
    flash = flash_dir(tmp_path)
    parent = tmp_path / "parent"
    parent.mkdir()
    target_plan = plan(manifest_target="some-board.v2")
    loaded = suite.load(SUITE, tmp_path / "private")
    work, _ = netrun._stage(target_plan, flash, parent, loaded, running_version="1.2.0")
    assert json.loads((work / "scenario.json").read_text(encoding="utf-8"))["manifest_target"] == "some-board.v2"


def compose_input(text=b"services: {}\n", directory="/nonexistent"):
    """The simulator's Compose file as the command reads it: its bytes, its mode and its project directory."""
    return netrun.ComposeFile(data=text, mode=0o644, directory=Path(directory))


def run(standin, tmp_path, *, the_plan=None, wall=20.0, running_version="1.2.0", compose=None):
    configure(standin)
    if the_plan is None:
        controls = []
        for request in standin["config"]["requests"]:
            try:
                action = json.loads(request).get("action")
                if action in netrun.CONTROL_ACTIONS:
                    controls.append(action)
            except (ValueError, AttributeError, TypeError):
                pass
        the_plan = plan(controls=tuple(controls))
    loaded = suite.load(SUITE, Path(tempfile.mkdtemp(dir=tmp_path)))
    return netrun.run(the_plan, loaded, image=IMAGE, simulator_image=SIMULATOR, docker=str(standin["client"]),
                      compose=compose or compose_input(), flash_dir=flash_dir(tmp_path), wall_timeout_s=wall,
                      running_version=running_version)


def wait_for_services_to_exit(standin):
    """Blocks until both services of the stand-in have written their exit state."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        states = [path for path in (standin["dir"] / "state").glob("*.json") if not path.name.endswith(".identity.json")]
        if len(states) == 2 and all(json.loads(path.read_text(encoding="utf-8"))["status"] == "exited" for path in states):
            return
        time.sleep(0.02)
    raise AssertionError("the stand-in's services did not exit")


OBS = "\n".join([
    '{"t_ns":0,"kind":"start","schema":"trace.network-observations/1","scenario":"hello",'
    f'"suite_sha256":"{"a" * 64}","driver_sha256":"{"d" * 64}"' + "}",
    '{"t_ns":1,"kind":"end","status":"complete"}',
]) + "\n"


def test_arguments_follow_section_13_exactly():
    args = netrun.arguments(plan(end_ns=40_000_000_000))
    assert args == [
        "-machine", "esp32,trace-end-ns=40000000000",
        "-smp", "2", "-display", "none", "-monitor", "none", "-accel", "tcg,tb-size=128",
        "-icount", "shift=3,align=off,sleep=on", "-seed", "1", "-rtc", "base=2026-01-01T00:00:00,clock=vm",
        "-drive", "file=/emu/flash.bin,if=mtd,format=raw",
        "-drive", "file=/emu/efuse.bin,if=none,format=raw,id=efuse",
        "-global", "driver=nvram.esp32.efuse,property=drive,value=efuse",
        "-serial", "unix:/work/uart.sock,server=on,wait=off",
        "-chardev", "file,id=tap,path=/emu/tap.txt", "-global", "driver=esp32.gpio,property=tap,value=tap",
        "-nic", "user,model=esp32_wifi,id=n0,hostfwd=tcp::443-:443",
        "-global", "esp32_wifi.ssid=trace-netsim-test", "-global", "esp32_wifi.channel=1",
        "-global", "esp32_wifi.passphrase-file=/run/netsim/wifi.pass",
    ]
    assert "-gdb" not in args and "-nic" in args and "none" not in args[args.index("-nic") + 1]


def test_arguments_without_faults_have_no_trace_faults_and_no_gdb():
    args = netrun.arguments(plan())
    assert "trace-faults" not in args[1] and "-gdb" not in args


@pytest.mark.parametrize("limit", [
    (60_000_000_000, 220), (520_000_000_000, 987), (600_000_000_000, 1120), (1_000_000_000, 122),
])
def test_wall_limit_is_the_documented_formula(limit):
    end_ns, expected = limit
    assert netrun.wall_limit_s(end_ns) == expected
    assert netrun.wall_limit_s(end_ns) == min(1800, math.ceil(end_ns / 1e9 / 0.6) + 120)


@pytest.mark.parametrize("change", [
    {"ssid": "bad,ssid"}, {"ssid": "x" * 33}, {"ssid": ""}, {"scenario": "BAD"},
    {"end_ns": 0}, {"end_ns": 900_000_000_001},
])
def test_invalid_plans_are_refused(change):
    with pytest.raises(ValueError):
        plan(**change)


def test_a_passing_run_returns_observations_tap_and_one_up_call(standin, tmp_path):
    configure(standin, observations=OBS, tap="trace-tap 1\n", bound=True)
    result = run(standin, tmp_path)
    assert result.status == "ended" and result.refusal is None and result.teardown_error is None
    assert result.observations == OBS.encode("utf-8") and result.tap == "trace-tap 1\n"
    assert result.emulator_exit == 0 and result.driver_exit == 0 and result.bound_seen
    assert result.actions == []
    up = [call for call in calls(standin) if "up" in call]
    assert len(up) == 1
    assert up[0][:3] == ["compose", "-p", result.project]
    assert up[0][3:5] == ["--project-directory", "/nonexistent"]
    assert up[0][5] == "-f" and up[0][6].endswith("compose.yml")
    assert up[0][7] == "-f" and up[0][8].endswith("override.yml")
    assert up[0][9:] == ["--profile", "firmware", "up", "-d", "--no-build", "--pull", "never"]


def test_the_profile_environment_carries_the_image_and_arguments_not_secrets(standin, tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_UNRELATED_SECRET", "hidden")
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    configure(standin, observations=OBS)
    result = run(standin, tmp_path, the_plan=plan(ntp_silent=True))
    records = [json.loads(line) for line in (standin["dir"] / "calls.jsonl").read_text().splitlines()]
    up = next(record for record in records if "up" in record["args"])
    assert up["args"][-2:] == ["--pull", "never"]
    assert "TRACE_UNRELATED_SECRET" not in up["env"]
    assert "TRACE_ESP32_WORK" in up["env"] and "TRACE_ESP32_IMAGE" in up["env"]
    assert up["suite_host"] == "demo-sensor.local"
    assert up["suite_manifest"]["id"] == "demo-sensor"
    assert up["suite_modes"] == ["0o555", "0o444"]
    assert up["suite_dir"].startswith(str(tmp_path / "runs-root" / "trace-net-"))
    assert all("NETSIM_SUITE_DIR" in record["env"] and "NETSIM_DEVICE_HOST" in record["env"] for record in records)
    assert result.status == "ended"


def test_a_control_request_is_performed_with_the_compose_stop_or_start_verb(standin, tmp_path):
    configure(standin, observations=OBS, requests=['{"action": "start-broker"}'])
    result = run(standin, tmp_path)
    assert result.refusal is None and result.status == "ended"
    assert result.actions == [netrun.Action(n=1, action="start-broker", exit=0)]
    starts = [call for call in calls(standin) if "start" in call and "broker" in call]
    assert len(starts) == 1
    assert starts[0][:2] == ["compose", "-p"] and starts[0][-2:] == ["start", "broker"]


@pytest.mark.parametrize("body", [
    '{"action": "reboot-router"}', '{"action": "stop-broker", "extra": 1}', "not json", '[]',
    '{"action": "stop-ntp"}', '{"action": "start-ntp"}',
])
def test_unsupported_control_requests_end_the_run_as_refused(standin, tmp_path, body):
    configure(standin, observations=OBS, requests=[body])
    result = run(standin, tmp_path)
    assert result.refusal is not None and result.status == "exited"
    assert not [call for call in calls(standin) if "stop" in call or "start" in call]
    assert any("kill" in call for call in calls(standin))


@pytest.mark.parametrize("version", ["1.2", "1.2.10000", "a.b.c", ""])
def test_a_running_version_of_the_wrong_shape_is_refused_before_anything_starts(standin, tmp_path, version):
    with pytest.raises(ValueError, match="running firmware version"):
        run(standin, tmp_path, running_version=version)
    assert calls(standin) == []


def test_an_out_of_order_request_is_refused(standin, tmp_path):
    configure(standin, observations=OBS, burst={"2.request": '{"action": "start-broker"}'})
    result = run(standin, tmp_path)
    assert result.refusal is not None and "order" in result.refusal
    assert result.status == "exited" and result.actions == []
    assert not [call for call in calls(standin) if "start" in call and "broker" in call]


def test_a_refused_request_gets_no_done_file_so_the_driver_cannot_proceed(standin, tmp_path):
    configure(standin, observations=OBS, requests=['{"action": "reboot-router"}'], done_wait_s=0.5)
    result = run(standin, tmp_path)
    assert result.refusal is not None and result.status == "exited"
    assert result.observations is None
    assert json.loads((standin["dir"] / "refused_done_exists.json").read_text()) is False


def test_a_failed_control_action_is_refused(standin, tmp_path):
    configure(standin, observations=OBS, requests=['{"action": "stop-broker"}'],
              control_exit={"stop broker": 1})
    result = run(standin, tmp_path)
    assert result.refusal is not None and result.status == "exited"
    assert result.actions == [netrun.Action(n=1, action="stop-broker", exit=1)]


def test_a_start_failure_refuses_and_still_tears_down(standin, tmp_path):
    configure(standin, up_exit=1)
    with pytest.raises(ValueError, match="could not be started"):
        run(standin, tmp_path)
    assert any("down" in call for call in calls(standin))


def test_a_run_past_its_wall_limit_is_killed_and_timed_out(standin, tmp_path):
    configure(standin, observations=OBS, emulator_hang=True)
    result = run(standin, tmp_path, wall=1.0)
    assert result.status == "timed-out"
    assert any("kill" in call for call in calls(standin))
    assert any("down" in call for call in calls(standin))


def test_an_exit_without_the_bound_line_is_not_a_completed_run(standin, tmp_path):
    configure(standin, observations=OBS, bound=False)
    result = run(standin, tmp_path)
    assert result.status == "exited" and not result.bound_seen


def test_a_non_zero_emulator_exit_is_not_a_completed_run(standin, tmp_path):
    configure(standin, observations=OBS, emulator_exit=3)
    assert run(standin, tmp_path).status == "exited"


def test_a_failed_teardown_is_reported_and_the_run_is_not_ended(standin, tmp_path):
    configure(standin, observations=OBS, down_exit=1)
    result = run(standin, tmp_path)
    assert result.teardown_error is not None and "1" in result.teardown_error
    assert result.status == "exited"


def test_missing_or_oversized_observation_file_is_none(standin, tmp_path):
    configure(standin, observations=None)
    assert run(standin, tmp_path).observations is None


def test_oversized_observation_file_is_none(standin, tmp_path):
    configure(standin, observations="x" * (8 * 1024 * 1024 + 1))
    assert run(standin, tmp_path).observations is None


def test_oversized_tap_is_read_as_empty(standin, tmp_path):
    configure(standin, observations=OBS, tap="x" * (8 * 1024 * 1024 + 1))
    result = run(standin, tmp_path)
    assert result.tap == ""
    assert result.tap_read_in_full is False and result.teardown_ok is True
    assert result.status == "exited"


def test_the_work_directory_is_removed_afterwards(standin, tmp_path, monkeypatch):
    created = []
    real_launch = netrun._launch

    def recording(*args, **kwargs):
        created.append(kwargs["parent"])
        return real_launch(*args, **kwargs)

    monkeypatch.setattr(netrun, "_launch", recording)
    configure(standin, observations=OBS)
    run(standin, tmp_path)
    assert created and not created[0].exists()


def test_environment_facts_name_the_image_and_the_launch(standin, tmp_path):
    configure(standin, observations=OBS)
    result = run(standin, tmp_path, the_plan=plan(ntp_silent=True))
    assert result.environment["image"] == IMAGE
    assert result.environment["icount"] == "shift=3,align=off,sleep=on"
    assert "faults" not in result.environment
    assert result.environment["ntp_silent"] is True
    assert result.environment["ssid"] == "trace-netsim-test" and result.environment["channel"] == 1


# ---- the control directory is written by containers and is untrusted --------------------------

def compose_calls(standin, verb):
    return [call for call in calls(standin) if verb in call and "-p" in call]


def control_run(standin, tmp_path, **changes):
    configure(standin, observations=OBS, **changes)
    return run(standin, tmp_path, wall=20.0)


def test_a_pre_created_done_temporary_link_cannot_truncate_a_host_file(standin, tmp_path):
    target = tmp_path / "host-file"
    target.write_text("KEEP", encoding="utf-8")
    result = control_run(standin, tmp_path, requests=['{"action": "start-broker"}'],
                         links={"1.done.tmp": str(target)})
    assert target.read_text(encoding="utf-8") == "KEEP"
    assert result.refusal is None or "control" in result.refusal


def test_a_request_that_is_a_link_is_refused_not_read(standin, tmp_path):
    target = tmp_path / "outside-request"
    target.write_text('{"action": "start-broker"}', encoding="utf-8")
    result = control_run(standin, tmp_path, links={"1.request": str(target)})
    assert result.refusal is not None
    assert not compose_calls(standin, "start")


def test_a_control_directory_replaced_by_a_link_is_refused_and_nothing_is_written_outside(standin, tmp_path):
    host = tmp_path / "host-control"
    host.mkdir()
    (host / "1.request").write_text('{"action": "start-broker"}', encoding="utf-8")
    result = control_run(standin, tmp_path, replace_control=str(host))
    assert result.refusal is not None
    assert not (host / "1.done").exists()
    assert not compose_calls(standin, "start")


def test_a_request_that_is_a_directory_is_refused(standin, tmp_path):
    result = control_run(standin, tmp_path, dirs=["1.request"])
    assert result.refusal is not None and result.status == "exited"


def test_a_reply_name_that_is_a_directory_refuses_the_run(standin, tmp_path):
    result = control_run(standin, tmp_path, requests=['{"action": "start-broker"}'], dirs=["1.done"])
    assert result.refusal is not None and result.status == "exited"


def test_a_request_above_the_size_bound_is_refused_even_when_its_json_is_valid(standin, tmp_path):
    body = '{"action": "start-broker"}' + " " * 5000
    result = control_run(standin, tmp_path, requests=[body])
    assert result.refusal is not None
    assert not compose_calls(standin, "start")


# ---- teardown after every launch attempt ------------------------------------------------

def has_call(standin, word):
    return any(word in call for call in calls(standin))


def test_an_exception_during_supervision_still_kills_and_tears_down(standin, tmp_path, monkeypatch):
    configure(standin, observations=OBS)

    def failing(*args, **kwargs):
        raise RuntimeError("supervision failed")

    monkeypatch.setattr(netrun, "_supervise", failing)
    with pytest.raises(RuntimeError, match="supervision failed"):
        run(standin, tmp_path)
    assert has_call(standin, "kill") and has_call(standin, "down")


def test_an_interruption_during_supervision_still_kills_and_tears_down(standin, tmp_path, monkeypatch):
    configure(standin, observations=OBS)

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr(netrun, "_supervise", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run(standin, tmp_path)
    assert has_call(standin, "kill") and has_call(standin, "down")


def test_the_work_directory_is_removed_only_after_teardown(standin, tmp_path, monkeypatch):
    configure(standin, observations=OBS)
    order = []
    real_rmtree = netrun.shutil.rmtree

    def failing(*args, **kwargs):
        raise RuntimeError("supervision failed")

    def recording_rmtree(path, *args, **kwargs):
        order.append(has_call(standin, "down"))
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(netrun, "_supervise", failing)
    monkeypatch.setattr(netrun.shutil, "rmtree", recording_rmtree)
    with pytest.raises(RuntimeError):
        run(standin, tmp_path)
    assert order == [True]


def test_a_failed_teardown_after_a_start_failure_is_reported(standin, tmp_path):
    configure(standin, up_exit=1, down_exit=1)
    with pytest.raises(ValueError) as error:
        run(standin, tmp_path)
    assert any("teardown" in note for note in getattr(error.value, "__notes__", []))

def test_start_failure_survives_interrupted_teardown(standin, tmp_path, monkeypatch):
    configure(standin, up_exit=1)

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr(netrun, "_teardown", interrupted)
    with pytest.raises(netrun.SessionError) as error:
        run(standin, tmp_path)
    assert any("KeyboardInterrupt" in note for note in error.value.__notes__)


def test_a_failed_teardown_during_an_exception_is_attached_to_it(standin, tmp_path, monkeypatch):
    configure(standin, observations=OBS, down_exit=1)

    def failing(*args, **kwargs):
        raise RuntimeError("supervision failed")

    monkeypatch.setattr(netrun, "_supervise", failing)
    with pytest.raises(RuntimeError) as error:
        run(standin, tmp_path)
    assert any("teardown" in note for note in error.value.__notes__)


# ---- request types and the request count -------------------------------------------------

@pytest.mark.parametrize("action", ['["start-broker"]', '{"name": "start-broker"}', "1", "null"])
def test_a_non_string_action_is_refused_not_a_crash(standin, tmp_path, action):
    result = control_run(standin, tmp_path, requests=[f'{{"action": {action}}}'])
    assert result.refusal is not None
    assert not compose_calls(standin, "start")


def test_a_ninth_control_request_fails_the_run(standin, tmp_path):
    requests = ['{"action": "start-broker"}', '{"action": "stop-broker"}'] * 4 + ['{"action": "start-broker"}']
    result = control_run(standin, tmp_path, requests=requests, done_wait_s=1)
    assert result.refusal is not None
    assert len(result.actions) == 8
    assert len(compose_calls(standin, "start")) + len(compose_calls(standin, "stop")) == 8


# ---- lifecycle minors ---------------------------------------------------------------

def call_args(standin, *words):
    return [call for call in calls(standin) if all(word in call for word in words)]


def call_entries(standin, *words):
    """The full log entries (arguments plus the environment and extras the stand-in records) of matching calls."""
    path = standin["dir"] / "calls.jsonl"
    entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
    return [entry for entry in entries if all(word in entry["args"] for word in words)]


class FakeClock:
    """A monotonic clock that reads 0 once, then 100 seconds; the run's wall limit is then already past."""

    def __init__(self):
        self.reads = 0

    def monotonic(self):
        self.reads += 1
        return 0.0 if self.reads == 1 else 100.0

    def sleep(self, seconds):
        return None


def test_the_deadline_is_checked_before_a_run_is_declared_ended(standin, tmp_path, monkeypatch):
    configure(standin, observations=OBS)
    monkeypatch.setattr(netrun, "time", FakeClock())
    monkeypatch.setattr(netrun, "_state", lambda docker, name, env: ("exited", 0))
    result = run(standin, tmp_path, wall=1.0)
    assert result.status == "timed-out"


def test_kill_carries_the_firmware_profile_as_down_does(standin, tmp_path):
    configure(standin, observations=OBS, emulator_hang=True)
    run(standin, tmp_path, wall=1.0)
    kills = call_args(standin, "kill")
    assert kills and all(call[call.index("--profile"):call.index("--profile") + 2] == ["--profile", "firmware"]
                         for call in kills)


def test_up_never_pulls_the_image(standin, tmp_path):
    configure(standin, observations=OBS)
    run(standin, tmp_path)
    up = call_args(standin, "up")[0]
    assert up[up.index("--pull") + 1] == "never"


def test_a_large_emulator_stderr_is_read_by_its_tail(standin, tmp_path):
    configure(standin, observations=OBS, stderr_padding=2 * 1024 * 1024)
    result = run(standin, tmp_path)
    assert result.bound_seen and result.status == "ended"


def test_a_failed_compose_call_carries_a_bounded_tail_of_its_error(standin, tmp_path):
    configure(standin, up_exit=1, up_stderr="no such service: emulator " + "x" * 5000 + " END")
    with pytest.raises(ValueError) as error:
        run(standin, tmp_path)
    message = str(error.value)
    # Only the tail of the client's standard error is kept: its end is there, its start is not, and the size is bounded.
    assert message.endswith("END") and "no such service" not in message and len(message) < 1000


def test_a_failed_work_directory_removal_is_reported_not_ignored(standin, tmp_path, monkeypatch):
    configure(standin, observations=OBS)

    def refusing(path, *args, **kwargs):
        raise OSError("busy")

    monkeypatch.setattr(netrun.shutil, "rmtree", refusing)
    result = run(standin, tmp_path)
    assert result.status == "exited"
    assert result.teardown_error is not None and "work directory" in result.teardown_error
    assert str(tmp_path / "runs-root") in result.teardown_error
    assert result.teardown_ok and result.observations == OBS.encode()


@pytest.mark.parametrize("wall", [0.0, -1.0, 1800.5, 3600.0])
def test_the_public_wall_timeout_is_bounded(standin, tmp_path, wall):
    configure(standin, observations=OBS)
    with pytest.raises(ValueError):
        run(standin, tmp_path, wall=wall)
    assert not call_args(standin, "up")


def test_every_client_call_carries_the_image_environment(standin, tmp_path):
    configure(standin, observations=OBS)
    run(standin, tmp_path)
    entries = call_entries(standin)
    assert len(entries) > 4
    assert all(entry["image"] == IMAGE and "TRACE_ESP32_WORK" in entry["env"] and "TRACE_ESP32_EMU" in entry["env"]
               for entry in entries)


# ---- the emulator's arguments reach the profile through an override file -------------

def test_the_emulator_command_is_a_json_list_in_a_compose_override(standin, tmp_path):
    configure(standin, observations=OBS)
    the_plan = plan(ntp_silent=True)
    run(standin, tmp_path, the_plan=the_plan)
    override = json.loads(call_entries(standin, "up")[0]["override"])
    assert override["services"]["emulator"]["command"] == ["qemu-system-xtensa", *netrun.arguments(the_plan)]


def test_the_override_is_the_second_compose_file_and_lives_in_the_private_parent(standin, tmp_path):
    configure(standin, observations=OBS)
    run(standin, tmp_path)
    up = call_args(standin, "up")[0]
    files = [up[index + 1] for index, word in enumerate(up[:-1]) if word == "-f"]
    assert len(files) == 2 and Path(files[0]).name == "compose.yml" and Path(files[1]).name == "override.yml"
    assert Path(files[0]).parent == Path(files[1]).parent
    assert up[up.index("--project-directory") + 1] == "/nonexistent"
    assert Path(files[1]).name == "override.yml"
    assert "override" in call_entries(standin, "up")[0]


def test_the_arguments_environment_variable_is_gone(standin, tmp_path):
    configure(standin, observations=OBS)
    run(standin, tmp_path)
    assert "TRACE_ESP32_ARGS" not in call_entries(standin, "up")[0]["env"]


def test_the_directories_have_the_modes_the_profile_needs(standin, tmp_path):
    configure(standin, observations=OBS)
    run(standin, tmp_path)
    modes = call_entries(standin, "up")[0]["modes"]
    assert modes == {"parent": "0o700", "work": "0o777", "emu": "0o777", "control": "0o777",
                     "flash": "0o666", "efuse": "0o666"}


def test_the_runner_reply_is_readable_by_the_driver(standin, tmp_path):
    configure(standin, observations=OBS, requests=['{"action": "start-broker"}'])
    run(standin, tmp_path)
    modes = json.loads((standin["dir"] / "done_modes.json").read_text(encoding="utf-8"))
    assert modes == {"1": "0o644"}


# ---- interruptions during a run and during teardown ----------------------------------------------------------------------

def recording_rmtree(standin, monkeypatch):
    """Record whether `down` had been called when the work directory is removed."""
    order = []
    real_rmtree = netrun.shutil.rmtree

    def recording(path, *args, **kwargs):
        order.append(has_call(standin, "down"))
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(netrun.shutil, "rmtree", recording)
    return order


def test_an_interruption_after_supervision_still_kills_and_tears_down(standin, tmp_path, monkeypatch):
    configure(standin, observations=OBS)
    order = recording_rmtree(standin, monkeypatch)
    exited = ("exited", 0)
    monkeypatch.setattr(netrun, "_supervise", lambda *args, **kwargs: (None, False, exited, exited))
    identity_checks = []

    def interrupted_late(*args, **kwargs):
        # The first check is the one made before the requests are served; the second is the late check.
        identity_checks.append(True)
        if len(identity_checks) == 2:
            raise KeyboardInterrupt()
        return True

    monkeypatch.setattr(netrun, "_identity_matches", interrupted_late)
    with pytest.raises(KeyboardInterrupt):
        run(standin, tmp_path)
    assert has_call(standin, "kill") and has_call(standin, "down")
    assert order == [True]


def test_a_system_exit_during_supervision_still_tears_down(standin, tmp_path, monkeypatch):
    configure(standin, observations=OBS)

    def exiting(*args, **kwargs):
        raise SystemExit(2)

    monkeypatch.setattr(netrun, "_supervise", exiting)
    with pytest.raises(SystemExit):
        run(standin, tmp_path)
    assert has_call(standin, "down")


def test_an_interruption_at_up_still_tears_down(standin, tmp_path, monkeypatch):
    configure(standin, observations=OBS)
    real_call = netrun._call

    def interrupting_up(command, env, timeout):
        if "up" in command:
            raise KeyboardInterrupt()
        return real_call(command, env, timeout)

    monkeypatch.setattr(netrun, "_call", interrupting_up)
    with pytest.raises(KeyboardInterrupt):
        run(standin, tmp_path)
    assert has_call(standin, "down")


def test_an_interruption_during_kill_still_runs_down(standin, tmp_path, monkeypatch):
    configure(standin, observations=OBS)
    real_call = netrun._call

    def interrupting_kill(command, env, timeout):
        if "kill" in command:
            raise KeyboardInterrupt()
        return real_call(command, env, timeout)

    monkeypatch.setattr(netrun, "_call", interrupting_kill)
    monkeypatch.setattr(netrun, "_supervise", lambda *args, **kwargs: ("control request out of order", False, None, None))
    with pytest.raises(KeyboardInterrupt):
        run(standin, tmp_path)
    assert has_call(standin, "down")


def test_a_second_interruption_during_teardown_is_reraised_after_a_retry_of_down(standin, tmp_path,
                                                                                    monkeypatch):
    configure(standin, observations=OBS)
    real_call = netrun._call
    attempts = []

    def interrupting_down(command, env, timeout):
        if "down" in command:
            attempts.append(1)
            raise KeyboardInterrupt()
        return real_call(command, env, timeout)

    monkeypatch.setattr(netrun, "_call", interrupting_down)
    monkeypatch.setattr(netrun, "_supervise", lambda *args, **kwargs: (None, False, ("exited", 0), ("exited", 0)))
    with pytest.raises(KeyboardInterrupt):
        run(standin, tmp_path)
    assert len(attempts) >= 2


def test_a_system_exit_during_teardown_is_not_silently_swallowed(standin, tmp_path, monkeypatch):
    configure(standin, observations=OBS)
    exited = ("exited", 0)
    monkeypatch.setattr(netrun, "_supervise", lambda *args, **kwargs: (None, False, exited, exited))
    monkeypatch.setattr(netrun, "_identity_matches", lambda *args, **kwargs: (_ for _ in ()).throw(SystemExit(143)))
    with pytest.raises(SystemExit):
        run(standin, tmp_path)
    assert has_call(standin, "down")


def test_the_control_directory_operations_are_relative_to_the_descriptor(tmp_path):
    """Open the control directory, swap `control` for a link to another directory, then list and reply:
    the reply and the listing must stay in the directory that was opened, and the other stays empty."""
    original = tmp_path / "control"
    original.mkdir()
    (original / "1.request").write_text('{"action": "start-broker"}', encoding="utf-8")
    other = tmp_path / "other"
    other.mkdir()
    control = netrun._ControlDir(original)
    try:
        original.rename(tmp_path / "control.old")
        original.symlink_to(other, target_is_directory=True)
        assert "1.request" in control.names()
        control.write_reply(1, 0)
        assert list(other.iterdir()) == []
        assert (tmp_path / "control.old" / "1.done").exists()
    finally:
        control.close()


def test_the_reply_is_created_under_a_random_name_not_the_done_name(standin, tmp_path, monkeypatch):
    configure(standin, observations=OBS, requests=['{"action": "start-broker"}'])
    names = []
    real_link = netrun.os.link

    def recording(src, dst, **kwargs):
        names.append(src)
        return real_link(src, dst, **kwargs)

    monkeypatch.setattr(netrun.os, "link", recording)
    run(standin, tmp_path)
    assert names and names[0] != "1.done.tmp"
    assert re.fullmatch(r"\.reply-[0-9a-f]{32}\.tmp", names[0])


def test_a_pre_created_done_link_refuses_the_action_and_its_target_is_untouched(standin, tmp_path):
    target = tmp_path / "host-file"
    target.write_text("KEEP", encoding="utf-8")
    result = control_run(standin, tmp_path, requests=['{"action": "stop-broker"}'], links={"1.done": str(target)})
    assert target.read_text(encoding="utf-8") == "KEEP"
    assert result.refusal == "control reply slot is not empty" and result.actions == []
    assert not compose_calls(standin, "stop")


@pytest.mark.parametrize("name", ["observations.jsonl"])
def test_a_fifo_or_link_under_a_work_output_is_refused_without_a_hang(standin, tmp_path, name):
    target = tmp_path / "elsewhere"
    target.write_text("outside", encoding="utf-8")
    configure(standin, observations=None, tap=None, bound=False, work_fifos=[name])
    (tmp_path / "fifo-run").mkdir()
    result = run(standin, tmp_path / "fifo-run")
    assert result.observations is None and result.tap == "" and result.bound_seen is False
    configure(standin, observations=None, tap=None, bound=False, work_fifos=[], work_links={name: str(target)})
    (tmp_path / "link-run").mkdir()
    result = run(standin, tmp_path / "link-run")
    assert result.observations is None and result.tap == "" and result.bound_seen is False


def test_a_request_with_a_duplicate_key_is_refused_not_acted_on(standin, tmp_path):
    result = control_run(standin, tmp_path, requests=['{"action": "stop-broker", "action": "stop-broker"}'])
    assert result.refusal is not None and not call_args(standin, "stop")


def test_a_recursion_error_while_reading_a_request_is_a_refusal_not_a_crash(standin, tmp_path, monkeypatch):
    # A request is at most 512 bytes, so nesting cannot reach the recursion limit through the file; the reader
    # must still refuse if its parser raises one.
    real_loads = netrun._json_loads

    def recursing(text, *args, **kwargs):
        if text == '{"action": "start-broker"}':
            raise RecursionError("maximum recursion depth exceeded")
        return real_loads(text, *args, **kwargs)

    monkeypatch.setattr(netrun, "_json_loads", recursing)
    result = control_run(standin, tmp_path, requests=['{"action": "start-broker"}'])
    assert result.refusal is not None and not call_args(standin, "start")


def test_a_control_directory_with_too_many_entries_fails_the_run(standin, tmp_path):
    result = control_run(standin, tmp_path, control_entries=1001, emulator_hang=True)
    assert result.refusal is not None and "entries" in result.refusal


def test_an_interruption_before_the_reply_is_written_leaves_no_temporary_file(standin, tmp_path, monkeypatch):
    configure(standin, observations=OBS, requests=['{"action": "start-broker"}'])
    leftovers = []
    real_remove = netrun._remove_directory

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt()

    def inspecting(path):
        leftovers.extend(path.rglob(".reply-*"))
        return real_remove(path)

    monkeypatch.setattr(netrun.os, "fchmod", interrupted)
    monkeypatch.setattr(netrun, "_remove_directory", inspecting)
    with pytest.raises(KeyboardInterrupt):
        run(standin, tmp_path)
    assert leftovers == []


def test_a_work_directory_that_cannot_be_removed_reports_its_residue(standin, tmp_path, monkeypatch):
    configure(standin, observations=OBS)

    def refusing(path, *args, **kwargs):
        raise OSError("busy")

    monkeypatch.setattr(netrun.shutil, "rmtree", refusing)
    result = run(standin, tmp_path)
    assert result.status == "exited" and "residue" in result.teardown_error


def test_an_unresolved_launch_whose_directory_cannot_be_removed_stays_unresolved(standin, tmp_path, monkeypatch):
    configure(standin, observations=OBS, ps_output={"driver": ""})

    def refusing(path, *args, **kwargs):
        raise OSError("busy")

    monkeypatch.setattr(netrun.shutil, "rmtree", refusing)
    result = run(standin, tmp_path)
    assert result.status == "unresolved" and "residue" in result.teardown_error


def test_a_timed_out_launch_whose_directory_cannot_be_removed_stays_timed_out(standin, tmp_path, monkeypatch):
    configure(standin, observations=OBS, emulator_hang=True)

    def refusing(path, *args, **kwargs):
        raise OSError("busy")

    monkeypatch.setattr(netrun.shutil, "rmtree", refusing)
    result = run(standin, tmp_path, wall=1.0)
    assert result.status == "timed-out" and "residue" in result.teardown_error


@pytest.mark.parametrize("service, output", [
    ("emulator", ""), ("driver", ""),
    ("emulator", "c" * 11 + "\n"), ("driver", "a" * 64 + "\n" + "b" * 64 + "\n"),
])
def test_item4_a_service_without_exactly_one_identifier_is_unresolved_and_torn_down(standin, tmp_path, service,
                                                                                    output):
    configure(standin, ps_output={service: output})
    result = run(standin, tmp_path)
    assert result.status == "unresolved"
    assert result.emulator_exit is None and result.driver_exit is None
    assert has_call(standin, "down")


def test_item4_a_failed_container_lookup_is_unresolved_and_torn_down(standin, tmp_path):
    configure(standin, ps_exit=1)
    result = run(standin, tmp_path)
    assert result.status == "unresolved"
    assert has_call(standin, "down")


def test_item4_the_container_lookup_uses_the_same_project_files_and_profile_as_up(standin, tmp_path):
    run(standin, tmp_path)
    lookups = [args for args in call_args(standin, "ps") if "--profile" in args]
    assert len(lookups) == 2
    for args in lookups:
        assert args[args.index("--profile") + 1] == netrun.PROFILE
        assert args[args.index("-p") + 1].startswith(netrun.PROJECT_PREFIX)
        assert args.count("-f") == 2


# ---- tests that must fail when the behaviour they name is broken --------------------------
# Each unit test below is built so that the result differs between following a link or FIFO and refusing it.

BOUND_LINE = "trace-end-ns reached 40000000000\n"


def test_a_bound_line_behind_a_link_is_not_seen(tmp_path):
    target = tmp_path / "real-stderr"
    target.write_text("boot\n" + BOUND_LINE, encoding="utf-8")
    emu = tmp_path / "emu"
    emu.mkdir()
    (emu / "emulator.stderr").symlink_to(target)
    assert netrun._bound_seen(emu, 40_000_000_000) is False


def test_a_bound_line_in_a_fifo_is_not_seen(tmp_path):
    emu = tmp_path / "emu"
    emu.mkdir()
    fifo = emu / "emulator.stderr"
    os.mkfifo(fifo)
    holder = os.open(fifo, os.O_RDWR)  # keeps data readable without blocking on either side
    try:
        os.write(holder, BOUND_LINE.encode("utf-8"))
        assert netrun._bound_seen(emu, 40_000_000_000) is False
    finally:
        os.close(holder)


def test_a_tap_in_a_fifo_is_not_read(tmp_path):
    fifo = tmp_path / "tap.txt"
    os.mkfifo(fifo)
    holder = os.open(fifo, os.O_RDWR)
    try:
        os.write(holder, b"trace-tap 1\nR 0 f 1 1\n")
        assert netrun._read(fifo, netrun.TAP_LIMIT) is None
    finally:
        os.close(holder)


def test_a_tap_behind_a_link_is_not_read(tmp_path):
    target = tmp_path / "real-tap"
    target.write_text("trace-tap 1\n", encoding="utf-8")
    link = tmp_path / "tap.txt"
    link.symlink_to(target)
    assert netrun._read(link, netrun.TAP_LIMIT) is None


def test_a_reply_is_readable_by_the_driver_under_a_restrictive_umask(standin, tmp_path):
    previous = os.umask(0o077)
    try:
        configure(standin, observations=OBS, requests=['{"action": "start-broker"}'])
        run(standin, tmp_path)
    finally:
        os.umask(previous)
    modes = json.loads((standin["dir"] / "done_modes.json").read_text(encoding="utf-8"))
    assert modes == {"1": "0o644"}


def test_a_teardown_kill_carries_the_firmware_profile(standin, tmp_path):
    # An unresolved service sends the run straight to teardown, which kills before it removes the project.
    configure(standin, observations=OBS, ps_output={"driver": ""})
    result = run(standin, tmp_path)
    assert result.status == "unresolved"
    kills = call_args(standin, "kill")
    assert kills
    assert all(call[call.index("--profile"):call.index("--profile") + 2] == ["--profile", "firmware"]
               for call in kills)


def test_a_down_interrupted_inside_teardown_is_tried_once_more_before_the_interruption_is_raised(monkeypatch):
    attempts = []

    def interrupted_once(command, env, timeout):
        if "down" in command:
            attempts.append(command)
            if len(attempts) == 1:
                raise KeyboardInterrupt
        return netrun._Call(0, "")

    monkeypatch.setattr(netrun, "_call", interrupted_once)
    with pytest.raises(KeyboardInterrupt):
        netrun._teardown(["docker", "compose"], {}, kill=False)
    assert len(attempts) == 2


def test_a_failed_down_is_followed_by_one_more_kill_and_down_before_it_is_reported(monkeypatch):
    calls = []
    downs = iter([1, 0])

    def failing_then_fine(command, env, timeout):
        if "down" in command:
            calls.append("down")
            return netrun._Call(next(downs), "")
        calls.append("kill")
        return netrun._Call(0, "")

    monkeypatch.setattr(netrun, "_call", failing_then_fine)
    assert netrun._teardown(["docker", "compose"], {}, kill=False) is None
    assert calls == ["down", "kill", "down"]


# ---- the scenario file's mode, and the control listing's read cap -------------------------------------------------------------------------------------

def test_the_scenario_file_is_readable_by_the_driver_under_a_restrictive_umask(tmp_path):
    flash = tmp_path / "flash"
    flash.mkdir()
    (flash / "flash.bin").write_bytes(b"f")
    (flash / "efuse.bin").write_bytes(b"e")
    parent = tmp_path / "parent"
    parent.mkdir()
    previous = os.umask(0o077)
    try:
        loaded = suite.load(SUITE, tmp_path / "private")
        netrun._stage(plan(), flash, parent, loaded, running_version="1.2.0")
    finally:
        os.umask(previous)
    assert stat.S_IMODE(os.stat(parent / "work" / "scenario.json").st_mode) == 0o644


def test_the_control_listing_reads_no_more_than_one_past_the_cap(tmp_path, monkeypatch):
    control = tmp_path / "control"
    control.mkdir()
    for index in range(netrun.MAX_CONTROL_ENTRIES + 500):
        (control / f"x{index}").write_text("", encoding="utf-8")
    read = []
    real_scandir = os.scandir

    class Counting:
        def __init__(self, fd):
            self.entries = real_scandir(fd)

        def __enter__(self):
            return self.gen()

        def gen(self):
            for entry in self.entries:
                read.append(entry.name)
                yield entry

        def __exit__(self, *exc):
            self.entries.close()
            return False

    monkeypatch.setattr(netrun.os, "scandir", lambda fd: Counting(fd))
    holder = netrun._ControlDir(control)
    try:
        assert holder.names() is None
    finally:
        holder.close()
    assert len(read) == netrun.MAX_CONTROL_ENTRIES + 1


# ---- the driver cannot reach the emulator's evidence ----

def test_the_drives_are_staged_in_emu_and_not_in_work(tmp_path):
    flash = tmp_path / "flash"
    flash.mkdir()
    (flash / "flash.bin").write_bytes(b"f")
    (flash / "efuse.bin").write_bytes(b"e")
    parent = tmp_path / "parent"
    parent.mkdir()
    loaded = suite.load(SUITE, tmp_path / "private")
    work, emu = netrun._stage(plan(), flash, parent, loaded, running_version="1.2.0")
    assert (emu / "flash.bin").read_bytes() == b"f" and (emu / "efuse.bin").read_bytes() == b"e"
    assert not (work / "flash.bin").exists() and not (work / "efuse.bin").exists()
    assert stat.S_IMODE(os.stat(emu).st_mode) == 0o777
    assert stat.S_IMODE(os.stat(emu / "flash.bin").st_mode) == 0o666
    assert stat.S_IMODE(os.stat(emu / "efuse.bin").st_mode) == 0o666


def test_the_driver_cannot_forge_the_tap_or_the_bound_line(standin, tmp_path):
    forged_tap = "trace-tap 1\nP 0 25 H N sig87 p\n"
    configure(standin, observations=OBS, driver_tap=forged_tap, driver_stderr=BOUND_LINE, bound=False)
    result = run(standin, tmp_path)
    assert result.tap == "" and result.bound_seen is False


def test_the_emulator_outputs_are_read_from_emu(standin, tmp_path):
    configure(standin, observations=OBS, tap="trace-tap 1\n", stderr_padding=0)
    result = run(standin, tmp_path)
    assert result.tap == "trace-tap 1\n" and result.bound_seen and result.status == "ended"


def test_an_efuse_changed_during_the_run_ends_it_with_its_own_status(standin, tmp_path):
    configure(standin, observations=OBS, efuse_write="changed by the emulator")
    result = run(standin, tmp_path)
    assert result.status == "efuse-changed"
    assert has_call(standin, "down")


def test_an_unchanged_efuse_is_not_flagged(standin, tmp_path):
    configure(standin, observations=OBS)
    assert run(standin, tmp_path).status == "ended"


def test_the_arguments_of_every_call_name_the_emulator_directory_in_the_environment(standin, tmp_path):
    configure(standin, observations=OBS)
    run(standin, tmp_path)
    env = call_entries(standin, "up")[0]["env"]
    assert "TRACE_ESP32_EMU" in env and "TRACE_ESP32_WORK" in env


# ---- identity before teardown -----------------

def inspect_calls(standin):
    return [index for index, call in enumerate(calls(standin)) if "{{.Image}} {{json .Config.Cmd}}" in call]


def test_the_images_and_the_emulator_command_are_compared_before_teardown_and_they_match(standin, tmp_path):
    configure(standin, observations=OBS)
    result = run(standin, tmp_path)
    assert result.identity_ok is True and result.status == "ended"
    downs = [index for index, call in enumerate(calls(standin)) if "down" in call]
    inspects = inspect_calls(standin)
    # Each container is inspected for its identity before the requests are served and again at the end.
    assert len(inspects) == 4 and max(inspects) < min(downs)


def test_an_emulator_from_another_image_is_an_identity_mismatch(standin, tmp_path):
    configure(standin, observations=OBS, emulator_image="sha256:" + "c" * 64)
    result = run(standin, tmp_path)
    assert result.status == "identity-mismatch" and result.identity_ok is False


def test_an_emulator_with_another_command_is_an_identity_mismatch(standin, tmp_path):
    configure(standin, observations=OBS, emulator_cmd=["qemu-system-xtensa", "-machine", "esp32"])
    assert run(standin, tmp_path).status == "identity-mismatch"


def test_a_driver_from_another_image_is_an_identity_mismatch(standin, tmp_path):
    configure(standin, observations=OBS, driver_image="sha256:" + "c" * 64)
    assert run(standin, tmp_path).status == "identity-mismatch"


def test_an_identity_mismatch_outranks_an_efuse_change(standin, tmp_path):
    configure(standin, observations=OBS, emulator_image="sha256:" + "c" * 64, efuse_write="changed")
    assert run(standin, tmp_path).status == "identity-mismatch"


def test_an_unresolved_run_outranks_an_identity_mismatch(standin, tmp_path):
    configure(standin, observations=OBS, emulator_image="sha256:" + "c" * 64, ps_output={"driver": ""})
    assert run(standin, tmp_path).status == "unresolved"


def test_the_override_text_is_hashed_into_the_session(standin, tmp_path):
    configure(standin, observations=OBS)
    the_plan = plan()
    result = run(standin, tmp_path, the_plan=the_plan)
    assert result.environment["override_sha256"] == hashlib.sha256(
        netrun.override_text(the_plan).encode("utf-8")).hexdigest()


def test_the_common_arguments_are_the_emulator_arguments_with_the_machine_reduced_to_its_model():
    common = netrun.common_arguments()
    full = netrun.arguments(plan(ssid="trace-netsim"))
    assert common == [("esp32" if index == full.index("-machine") + 1 else value) for index, value in enumerate(full)]
    assert common[common.index("-machine") + 1] == "esp32"
    assert not any("trace-end-ns" in value or "trace-faults" in value for value in common)


def test_the_run_directories_are_handed_to_compose_by_their_real_paths(standin, tmp_path, monkeypatch):
    # A runs root reached through a link must not reach compose through it: the engine's file sharing sees real paths.
    real = tmp_path / "real-runs"
    real.mkdir()
    link = tmp_path / "linked-runs"
    link.symlink_to(real, target_is_directory=True)
    monkeypatch.setattr(runs, "RUNS_ROOT", link)
    configure(standin, observations=OBS)
    run(standin, tmp_path)
    entry = call_entries(standin, "up")[0]
    assert entry["work"].startswith(str(real.resolve()) + os.sep)
    assert entry["work"] == os.path.realpath(entry["work"]) and entry["emu"] == os.path.realpath(entry["emu"])


def test_the_run_directories_are_created_under_the_runs_root_the_engine_shares(standin, tmp_path, monkeypatch):
    # Colima, the engine on this machine, shares the user's home directory with its virtual machine and not the
    # temporary directory; a bind source elsewhere does not exist for the engine (the trial failed on it).
    root = tmp_path / "chosen-root"
    root.mkdir()
    monkeypatch.setattr(runs, "RUNS_ROOT", root)
    configure(standin, observations=OBS)
    run(standin, tmp_path)
    entry = call_entries(standin, "up")[0]
    assert entry["work"].startswith(str(root.resolve()) + os.sep)
    assert entry["emu"].startswith(str(root.resolve()) + os.sep)


# ---- the run directories' place: an environment variable, and a refusal that says why the engine cannot see them ---

def test_the_environment_names_where_the_run_directories_go(standin, tmp_path, monkeypatch):
    root = tmp_path / "shared-with-the-engine"
    root.mkdir()
    monkeypatch.setenv("TRACE_ESP32_RUNS", str(root))
    configure(standin, observations=OBS)
    run(standin, tmp_path)
    entry = call_entries(standin, "up")[0]
    assert entry["work"].startswith(str(root.resolve()) + os.sep)


def test_a_refusal_for_a_directory_the_engine_cannot_see_says_so_and_names_the_setting(standin, tmp_path):
    configure(standin, up_exit=1, up_stderr=(
        'Error response from daemon: invalid mount config for type "bind": bind source path does not exist: '
        "/var/folders/x/T/trace-net-abc/work"))
    with pytest.raises(ValueError) as error:
        run(standin, tmp_path)
    message = str(error.value)
    assert "TRACE_ESP32_RUNS" in message and "cannot see" in message
    assert "bind source path does not exist" not in message


def test_a_driver_that_exits_non_zero_makes_the_run_exited_not_ended(standin, tmp_path):
    # A run ends only when both services exited with status 0.
    configure(standin, observations=OBS, driver_exit=1)
    result = run(standin, tmp_path)
    assert result.driver_exit == 1
    assert result.status == "exited"


# ---- a launch identity issued by the runner for each launch --------------------------------------------------

def test_each_launch_is_issued_its_own_version_four_identity(standin, tmp_path):
    import uuid
    configure(standin, observations=OBS)
    (tmp_path / "first").mkdir()
    (tmp_path / "second").mkdir()
    first = run(standin, tmp_path / "first")
    second = run(standin, tmp_path / "second")
    for session in (first, second):
        assert re.fullmatch(r"[0-9a-f]{32}", session.launch_id)
        assert uuid.UUID(session.launch_id).version == 4
    assert first.launch_id != second.launch_id


# ---- one closed outcome per run; a clean end with an unread tap is not an ended run ---------------------------

def test_a_clean_run_reports_its_tap_read_and_its_teardown(standin, tmp_path):
    configure(standin, observations=OBS, tap="trace-tap 1\n")
    result = run(standin, tmp_path)
    assert result.tap_read_in_full is True and result.teardown_ok is True and result.status == "ended"


# ---- the ordered control actions are kept in order, with their exit statuses, even when one fails ---------

def test_the_actions_keep_their_order_and_exit_statuses_when_one_fails(standin, tmp_path):
    configure(standin, observations=OBS, requests=['{"action": "start-broker"}', '{"action": "stop-broker"}'],
              control_exit={"stop broker": 1})
    result = run(standin, tmp_path)
    assert [(action.n, action.action, action.exit) for action in result.actions] == [
        (1, "start-broker", 0), (2, "stop-broker", 1)]
    assert result.status == "exited"


# ---- the access point's handshake lines, read from the emulator's standard error ---------------------------

def test_the_handshake_lines_are_listed_in_order(standin, tmp_path):
    configure(standin, observations=OBS, stderr_extra="wpa2-handshake-report 1\n"
                                                      "wpa2-handshake-complete 1000000000\n"
                                                      "wpa2-handshake-complete 5000000000\n")
    result = run(standin, tmp_path)
    assert result.handshakes == [1_000_000_000, 5_000_000_000] and result.status == "ended"


def test_no_announcement_and_no_line_gives_no_list(standin, tmp_path):
    configure(standin, observations=OBS)
    result = run(standin, tmp_path)
    assert result.handshakes is None and result.status == "ended"


@pytest.mark.parametrize("line", [
    "wpa2-handshake-complete -5", "wpa2-handshake-complete 5.0", "wpa2-handshake-complete",
    "wpa2-handshake-complete 0500000000", "wpa2-handshake-complete 12 extra",
])
def test_a_malformed_handshake_line_makes_the_run_inadmissible(standin, tmp_path, line):
    configure(standin, observations=OBS, stderr_extra="wpa2-handshake-report 1\n" + line + "\n")
    result = run(standin, tmp_path)
    assert result.status == "malformed-handshake" and result.handshakes is None


# ---- the scenario file has exactly the network schema keys ----------------------------------------------------

def test_the_scenario_file_has_exactly_the_network_schema_keys(tmp_path):
    flash = tmp_path / "flash"
    flash.mkdir()
    (flash / "flash.bin").write_bytes(b"f")
    (flash / "efuse.bin").write_bytes(b"e")
    parent = tmp_path / "parent"
    parent.mkdir()
    loaded = suite.load(SUITE, tmp_path / "private")
    work, _ = netrun._stage(plan(), flash, parent, loaded, running_version="1.2.0")
    scenario = json.loads((work / "scenario.json").read_text(encoding="utf-8"))
    assert scenario == {"schema": "trace.network-scenario/1", "id": "hello", "end_ns": 40_000_000_000,
                        "suite_sha256": loaded.sha256,
                        "firmware_version": "1.2.0", "manifest_target": "test-board"}


@pytest.mark.parametrize("scenario", ["BAD", "", "hello_world", "x" * 65])
def test_a_plan_refuses_an_invalid_scenario_id(scenario):
    with pytest.raises(ValueError):
        plan(scenario=scenario)


# ---- the driver's standard error (printed when the driver failed, never stored) --------------------------

def test_driver_status_zero_prints_nothing(standin, tmp_path):
    configure(standin, observations=OBS, driver_logs="a driver line\n")
    result = run(standin, tmp_path)
    assert result.driver_diagnostics == []


def test_driver_failure_keeps_the_last_twenty_lines_cut_and_printable(standin, tmp_path):
    text = "".join(f"line {number} {'x' * 300}\n" for number in range(500)) + "tab\there \u00e9\n"
    configure(standin, observations=OBS, driver_exit=1, driver_logs=text)
    result = run(standin, tmp_path)
    assert result.driver_exit == 1
    assert len(result.driver_diagnostics) == 20
    assert all(len(line) <= 200 for line in result.driver_diagnostics)
    assert result.driver_diagnostics[-2].startswith("line 499 ")
    assert result.driver_diagnostics[-1] == "tab?here ?"


def test_the_tail_replaces_every_non_printable_character_and_cuts_each_line():
    assert netrun.driver_tail("a\x1b[0mb\u00e9\n") == ["a?[0mb?"]
    assert netrun.driver_tail("x" * 250) == ["x" * 200]
    assert netrun.driver_tail("") == []
    assert len(netrun.driver_tail("\n".join(str(n) for n in range(30)))) == 20


# ---- handshake lines follow the half-open window; an unterminated line counts as malformed ----------------

def test_a_handshake_at_the_bound_is_outside_the_window_and_ignored(standin, tmp_path):
    configure(standin, observations=OBS, stderr_extra="wpa2-handshake-report 1\nwpa2-handshake-complete 40000000000\n")
    result = run(standin, tmp_path)
    assert result.handshakes == [] and result.status == "ended"


def test_a_handshake_above_the_bound_is_ignored_and_the_run_stays_ended(standin, tmp_path):
    configure(standin, observations=OBS, stderr_extra="wpa2-handshake-report 1\nwpa2-handshake-complete 40000000001\n")
    result = run(standin, tmp_path)
    assert result.handshakes == [] and result.status == "ended"


def test_an_unterminated_handshake_line_is_malformed(standin, tmp_path):
    configure(standin, observations=OBS, stderr_extra="wpa2-handshake-complete 5")
    result = run(standin, tmp_path)
    assert result.status == "malformed-handshake"


def test_a_malformed_handshake_line_does_not_outrank_a_timeout_or_an_exit():
    base = {"resolved": True, "identity_ok": True, "efuse_changed": False, "refusal": None,
            "driver_state": ("exited", 0), "bound": True, "teardown_error": None, "tap_read_in_full": True,
            "handshakes_ok": False}
    assert netrun._status(timed_out=True, emulator_state=("exited", 0), **base) == "timed-out"
    assert netrun._status(timed_out=False, emulator_state=("exited", 1), **base) == "exited"
    assert netrun._status(timed_out=False, emulator_state=("exited", 0), **base) == "malformed-handshake"


# ---- the access point announces that it reports handshakes ------------------------------------------

def test_an_announcement_with_no_completion_is_an_empty_list(standin, tmp_path):
    configure(standin, observations=OBS, stderr_extra="wpa2-handshake-report 1\n")
    result = run(standin, tmp_path)
    assert result.handshakes == [] and result.status == "ended"


def test_a_completion_without_the_announcement_is_malformed(standin, tmp_path):
    configure(standin, observations=OBS, stderr_extra="wpa2-handshake-complete 5\n")
    result = run(standin, tmp_path)
    assert result.status == "malformed-handshake" and result.handshakes is None


@pytest.mark.parametrize("text", [
    "wpa2-handshake-report 1\nwpa2-handshake-report 1\n",
    "wpa2-handshake-complete 5\nwpa2-handshake-report 1\n",
    "wpa2-handshake-report 2\n",
    "wpa2-handshake-report 1",
])
def test_a_second_early_late_or_unterminated_announcement_is_malformed(standin, tmp_path, text):
    configure(standin, observations=OBS, stderr_extra=text)
    result = run(standin, tmp_path)
    assert result.status == "malformed-handshake" and result.handshakes is None


def test_a_four_thousand_digit_completion_is_outside_the_window_and_raises_nothing(standin, tmp_path):
    configure(standin, observations=OBS, stderr_extra="wpa2-handshake-report 1\n"
                                                      "wpa2-handshake-complete " + "7" * 4500 + "\n")
    result = run(standin, tmp_path)
    assert result.handshakes == [] and result.status == "ended"


def test_the_bound_is_compared_by_digits_before_any_conversion(standin, tmp_path):
    configure(standin, observations=OBS, stderr_extra="wpa2-handshake-report 1\n"
                                                      "wpa2-handshake-complete 39999999999\n"
                                                      "wpa2-handshake-complete 40000000000000000\n")
    result = run(standin, tmp_path)
    assert result.handshakes == [39_999_999_999] and result.status == "ended"


# ---- a launch that proves nothing contributes nothing; the driver's log is read before teardown ------------------------

HANDSHAKE_AND_BOUND = "wpa2-handshake-report 1\nwpa2-handshake-complete 5\n"


def assert_nothing_read(result):
    assert result.observations is None and result.tap == ""
    assert result.handshakes is None and result.bound_seen is False
    assert result.tap_read_in_full is False and result.actions == [] and result.driver_diagnostics == []


def test_an_identity_mismatch_reads_nothing_from_the_launch(standin, tmp_path):
    configure(standin, observations=OBS, stderr_extra=HANDSHAKE_AND_BOUND, driver_exit=1,
              driver_logs="DRIVER-LINE\n", emulator_image="sha256:" + "c" * 64)
    result = run(standin, tmp_path)
    assert result.status == "identity-mismatch"
    assert_nothing_read(result)


def test_an_efuse_change_reads_nothing_from_the_launch(standin, tmp_path):
    configure(standin, observations=OBS, stderr_extra=HANDSHAKE_AND_BOUND, efuse_write="changed by the emulator")
    result = run(standin, tmp_path)
    assert result.status == "efuse-changed"
    assert_nothing_read(result)


def test_an_unresolved_launch_reads_nothing(standin, tmp_path):
    configure(standin, observations=OBS, stderr_extra=HANDSHAKE_AND_BOUND, ps_output={"driver": ""})
    result = run(standin, tmp_path)
    assert result.status == "unresolved"
    assert_nothing_read(result)


def test_the_driver_log_is_read_before_the_driver_is_torn_down(standin, tmp_path):
    configure(standin, observations=OBS, driver_exit=1, driver_logs="DRIVER-TAIL\n")
    result = run(standin, tmp_path)
    assert "DRIVER-TAIL" in "\n".join(result.driver_diagnostics)
    names = calls(standin)
    logs = next(index for index, call in enumerate(names) if "logs" in call)
    down = next(index for index, call in enumerate(names) if "down" in call)
    assert logs < down


# ---- a launch whose teardown is not confirmed reads nothing of its run -------------------------------------------

@pytest.mark.parametrize("kill_exit, down_exit", [(1, 1), (0, 1)])
def test_an_unconfirmed_teardown_reads_nothing_of_the_run(standin, tmp_path, monkeypatch, kill_exit, down_exit):
    configure(standin, observations=OBS, kill_exit=kill_exit, down_exit=down_exit, tap="trace-tap 1\n")
    torn_down, reads, logs = [], [], []
    real_teardown = netrun._teardown

    def teardown(*args, **kwargs):
        result = real_teardown(*args, **kwargs)
        torn_down.append(True)
        return result

    def spying(name, real):
        def wrapper(*args, **kwargs):
            if torn_down:
                reads.append(name)
            return real(*args, **kwargs)
        return wrapper

    monkeypatch.setattr(netrun, "_teardown", teardown)
    for name in ("_read", "_digest", "_bound_seen", "_handshakes"):
        monkeypatch.setattr(netrun, name, spying(name, getattr(netrun, name)))
    monkeypatch.setattr(netrun, "_logs_tail", lambda *args: logs.append(args) or "")
    result = run(standin, tmp_path)
    assert reads == []
    assert logs == []
    assert result.teardown_ok is False and result.status == "exited"
    assert result.observations is None and result.tap == "" and result.handshakes is None
    assert result.driver_diagnostics == [] and result.actions == []
    assert result.teardown_error.startswith("compose teardown exited")


# ---- the last poll ------------------------------------------------------------------------------------------------

def test_action_timeout_exhausting_budget_does_not_publish_a_reply(tmp_path, monkeypatch):
    control_path = tmp_path / "control"
    control_path.mkdir()
    (control_path / "1.request").write_text('{"action":"stop-broker"}', encoding="utf-8")
    control = netrun._ControlDir(control_path)
    now = [0.0]
    monkeypatch.setattr(netrun.time, "monotonic", lambda: now[0])

    def timed_out(*args, **kwargs):
        now[0] = 2.0
        raise netrun.subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(netrun.subprocess, "run", timed_out)
    actions = []
    try:
        result = netrun._supervise("docker", ["compose"], {"emulator": "e", "driver": "d"},
                                   control, 2.0, {}, actions, ("stop-broker",))
        assert result[1] is True
        assert not actions and not (control_path / "1.done").exists()
    finally:
        control.close()


def test_nonzero_action_inside_budget_is_still_refused(tmp_path, monkeypatch):
    control_path = tmp_path / "control"
    control_path.mkdir()
    (control_path / "1.request").write_text('{"action":"stop-broker"}', encoding="utf-8")
    control = netrun._ControlDir(control_path)
    monkeypatch.setattr(netrun.time, "monotonic", lambda: 0.0)
    monkeypatch.setattr(netrun, "_call", lambda *args: netrun._Call(1, ""))
    actions = []
    try:
        assert netrun._supervise("docker", ["compose"], {"emulator": "e", "driver": "d"},
                                 control, 2.0, {}, actions, ("stop-broker",))[:2] == ("control action failed", False)
        assert actions[0].exit == 1
    finally:
        control.close()


def test_no_second_inspection_when_first_exhausts_budget(tmp_path, monkeypatch):
    control_path = tmp_path / "control"
    control_path.mkdir()
    control = netrun._ControlDir(control_path)
    now = [0.0]
    inspected = []
    monkeypatch.setattr(netrun.time, "monotonic", lambda: now[0])

    def inspect(docker, name, env, timeout):
        inspected.append(name)
        now[0] = 2.0
        return ("exited", 0)

    monkeypatch.setattr(netrun, "_state", inspect)
    try:
        assert netrun._supervise("docker", ["compose"], {"emulator": "e", "driver": "d"},
                                 control, 2.0, {}, [], ())[1] is True
        assert inspected == ["e"]
    finally:
        control.close()


def test_a_deadline_that_passes_during_the_inspection_ends_the_launch_as_timed_out(standin, tmp_path, monkeypatch):
    configure(standin, observations=OBS)
    now = [0.0]
    monkeypatch.setattr(netrun, "time", types.SimpleNamespace(monotonic=lambda: now[0], sleep=time.sleep))
    real_state = netrun._state

    def slow_state(docker, name, env, timeout=netrun.ACTION_TIMEOUT_S):
        # Both services have exited when the state is read, and the read itself outlasts the deadline: it is given its
        # full limit, not the time left, so only the check after the inspection can end the launch.
        wait_for_services_to_exit(standin)
        state = real_state(docker, name, env, netrun.ACTION_TIMEOUT_S)
        now[0] += 2.0
        return state

    monkeypatch.setattr(netrun, "_state", slow_state)
    result = run(standin, tmp_path, wall=1.0)
    assert result.status == "timed-out"


def test_a_request_published_after_the_last_serve_is_a_refusal_not_a_clean_end(standin, tmp_path, monkeypatch):
    configure(standin, observations=OBS)
    real_state = netrun._state
    published = []

    def publishing_state(docker, name, env, timeout=netrun.ACTION_TIMEOUT_S):
        if not published:
            # The request is published after the last serve, between the states' exit and the final check.
            wait_for_services_to_exit(standin)
            (control,) = (tmp_path / "runs-root").glob("trace-net-*/work/control")
            (control / "1.request").write_text('{"action": "start-broker"}', encoding="utf-8")
            published.append(True)
        return real_state(docker, name, env, timeout)

    monkeypatch.setattr(netrun, "_state", publishing_state)
    result = run(standin, tmp_path)
    assert result.refusal == netrun.UNANSWERED_REQUEST
    assert result.status == "exited" and result.actions == []


def test_a_control_call_waits_at_most_the_time_left_to_the_deadline(tmp_path, monkeypatch):
    control_path = tmp_path / "control"
    control_path.mkdir()
    (control_path / "1.request").write_text('{"action": "stop-broker"}', encoding="utf-8")
    control = netrun._ControlDir(control_path)
    limits = []
    monkeypatch.setattr(netrun.time, "monotonic", lambda: 1.25)

    def recording(command, env, timeout):
        limits.append(timeout)
        return netrun._Call(0, "")

    monkeypatch.setattr(netrun, "_call", recording)
    try:
        assert netrun._serve(control, ["compose"], {}, [], 2.0, ("stop-broker",)) is None
        assert limits == [0.75]
    finally:
        control.close()


# ---- the control channel's first and last moments -----------------------------------------------------------------

def test_a_reply_slot_that_is_not_empty_refuses_before_the_action(standin, tmp_path):
    result = control_run(standin, tmp_path, burst={"1.done": "{}"}, requests=['{"action": "stop-broker"}'])
    assert result.refusal == "control reply slot is not empty"
    assert result.actions == []
    assert not compose_calls(standin, "stop")


def test_a_driver_from_another_image_stops_before_any_action_is_performed(standin, tmp_path):
    result = control_run(standin, tmp_path, driver_image="sha256:" + "c" * 64, requests=['{"action": "stop-broker"}'])
    assert result.status == "identity-mismatch"
    assert result.actions == []
    assert not compose_calls(standin, "stop")


def test_a_request_name_with_a_leading_zero_is_refused_as_not_canonical(standin, tmp_path):
    result = control_run(standin, tmp_path, burst={"01.request": '{"action": "stop-broker"}'})
    assert result.refusal == "control request name is not canonical"
    assert not compose_calls(standin, "stop")


def test_a_reply_is_published_without_replacing_an_existing_name(tmp_path):
    control_dir = tmp_path / "control"
    control_dir.mkdir()
    (control_dir / "1.done").write_text("old", encoding="utf-8")
    control = netrun._ControlDir(control_dir)
    try:
        with pytest.raises(FileExistsError):
            control.write_reply(1, 0)
        assert (control_dir / "1.done").read_text(encoding="utf-8") == "old"
    finally:
        control.close()


# ---- what the launch reads back, and what runs before it --------------------------------------------------------------

def test_a_bound_line_without_its_line_feed_is_not_seen(tmp_path):
    emu = tmp_path / "emu"
    emu.mkdir()
    (emu / "emulator.stderr").write_text("boot\ntrace-end-ns reached 40000000000", encoding="utf-8")
    assert netrun._bound_seen(emu, 40_000_000_000) is False


def test_a_tail_that_starts_inside_a_line_does_not_count_that_line(tmp_path, monkeypatch):
    emu = tmp_path / "emu"
    emu.mkdir()
    marker = "trace-end-ns reached 40000000000\n"
    (emu / "emulator.stderr").write_text("X" + marker, encoding="utf-8")
    monkeypatch.setattr(netrun, "STDERR_TAIL", len(marker))
    assert netrun._bound_seen(emu, 40_000_000_000) is False


def test_a_tail_that_starts_at_a_line_beginning_still_counts_its_line(tmp_path, monkeypatch):
    emu = tmp_path / "emu"
    emu.mkdir()
    marker = "trace-end-ns reached 40000000000\n"
    (emu / "emulator.stderr").write_text("boot\n" + marker, encoding="utf-8")
    monkeypatch.setattr(netrun, "STDERR_TAIL", len(marker))
    assert netrun._bound_seen(emu, 40_000_000_000) is True


def test_a_listing_over_its_limit_is_refused_not_taken_as_a_prefix(standin, tmp_path):
    configure(standin, observations=OBS, ps_output={"driver": "a" * 64 + " " * 5000})
    assert run(standin, tmp_path).status == "unresolved"


@pytest.mark.parametrize("text", ["running --1", "exited 1x", "exited", "exited 0 1"])
def test_a_state_token_must_be_one_decimal_integer(text):
    assert netrun.parse_state(text) is None


def test_a_command_output_over_its_limit_is_refused(tmp_path):
    env = dict(os.environ)
    assert netrun._captured([sys.executable, "-c", "print('x' * 5000)"], env, 10, 4096) is None
    assert netrun._captured([sys.executable, "-c", "print('ok')"], env, 10, 4096) == "ok\n"


def test_an_initial_efuse_image_that_cannot_be_hashed_refuses_before_up(standin, tmp_path):
    configure(standin, observations=OBS)
    flash = flash_dir(tmp_path)
    (flash / "efuse.bin").write_bytes(b"x" * (netrun.EFUSE_LIMIT + 1))
    with pytest.raises(netrun.SessionError, match="eFuse"):
        netrun.run(plan(), suite.load(SUITE, tmp_path / "private"), image=IMAGE,
                   simulator_image=SIMULATOR, docker=str(standin["client"]),
                   compose=compose_input(), flash_dir=flash, wall_timeout_s=20.0, running_version="1.2.0")
    assert calls(standin) == []


def test_a_final_efuse_read_is_skipped_for_a_launch_that_proves_nothing(standin, tmp_path, monkeypatch):
    configure(standin, observations=OBS, ps_output={"driver": ""})
    reads = []
    real_digest = netrun._digest
    monkeypatch.setattr(netrun, "_digest", lambda path: (reads.append(path), real_digest(path))[1])
    result = run(standin, tmp_path)
    assert result.status == "unresolved"
    assert len(reads) == 1


# ---- the run's directory: identity first, and the first error is kept -------------------------------------------------

def test_existing_run_directory_is_not_removed_when_acquisition_fails(standin, tmp_path, monkeypatch):
    existing = tmp_path / "runs-root" / "trace-net-1a2b3c4d"
    existing.mkdir()
    marker = existing / "marker"
    marker.write_text("keep", encoding="utf-8")
    monkeypatch.setattr(netrun.secrets, "token_hex", lambda size: "1a2b3c4d")
    with pytest.raises(FileExistsError):
        run(standin, tmp_path)
    assert marker.read_text(encoding="utf-8") == "keep"


def test_an_interruption_before_the_directory_leaves_nothing_under_the_runs_root(standin, tmp_path, monkeypatch):
    configure(standin, observations=OBS)

    def interrupted():
        raise KeyboardInterrupt

    monkeypatch.setattr(netrun.uuid, "uuid4", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run(standin, tmp_path)
    assert list((tmp_path / "runs-root").iterdir()) == []


def test_an_interruption_of_the_cleanup_keeps_the_first_error(standin, tmp_path, monkeypatch):
    configure(standin, observations=OBS)

    def failing_launch(*args, **kwargs):
        raise RuntimeError("the first error")

    def interrupted_removal(path):
        raise KeyboardInterrupt

    monkeypatch.setattr(netrun, "_launch", failing_launch)
    monkeypatch.setattr(netrun, "_remove_directory", interrupted_removal)
    caught = None
    try:
        run(standin, tmp_path)
    except BaseException as error:  # noqa: BLE001 - whatever escapes is checked below
        caught = error
    assert isinstance(caught, RuntimeError) and str(caught) == "the first error"
    assert any("interrupted" in note for note in caught.__notes__)


# ---- the Compose input -------------------------------------------------------------------------------------------------

def test_every_launch_call_uses_the_same_files_and_project_directory(standin, tmp_path):
    configure(standin, observations=OBS)
    run(standin, tmp_path, compose=compose_input(directory="/nonexistent/project"))
    project_calls = [call for call in calls(standin) if "-p" in call]
    assert project_calls
    for call in project_calls:
        assert call[call.index("--project-directory") + 1] == "/nonexistent/project"
        files = [call[index + 1] for index, word in enumerate(call[:-1]) if word == "-f"]
        assert files[0].endswith("compose.yml") and files[1].endswith("override.yml")


def test_a_launch_whose_teardown_is_not_confirmed_contributes_nothing():
    from types import SimpleNamespace

    assert netrun.contributes_nothing(SimpleNamespace(status="exited", teardown_ok=False)) is True
    assert netrun.contributes_nothing(SimpleNamespace(status="ended", teardown_ok=True)) is False
    assert netrun.contributes_nothing(SimpleNamespace(status="unresolved", teardown_ok=True)) is True


# ---- the project's name: eight hexadecimal digits, and a name in use is refused before anything starts -----------------

def started_verbs(standin):
    """The calls that start, stop or remove anything: `up`, `kill` and `down`."""
    return [args for args in calls(standin) if {"up", "kill", "down"} & set(args)]


def test_the_project_is_named_after_its_launch_directory_with_eight_hexadecimal_digits(standin, tmp_path):
    configure(standin, observations=OBS)
    session = run(standin, tmp_path)
    project = next(args[args.index("-p") + 1] for args in calls(standin) if "up" in args)
    assert re.fullmatch(r"trace-net-[0-9a-f]{8}", project)
    assert session.project == project
    assert re.fullmatch(r"[0-9a-f]{32}", session.launch_id)


@pytest.mark.parametrize("change", [
    {"label_ps_output": "0123456789abcdef" * 4 + "\n"},
    {"volume_ls_output": "trace-net-1a2b3c4d_default\n"},
    {"label_ps_exit": 1},
    {"volume_ls_exit": 1},
])
def test_a_project_name_in_use_or_unchecked_refuses_before_anything_starts(standin, tmp_path, change):
    configure(standin, observations=OBS, **change)
    with pytest.raises(netrun.SessionError):
        run(standin, tmp_path)
    assert started_verbs(standin) == []
    assert not any("up" in args for args in calls(standin))
