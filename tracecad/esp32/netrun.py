"""One networked run: a Compose project from the netsim profile, the emulator and driver services, and the control executor.

The run is complete only when the emulator exits by itself with status 0 before the wall deadline, prints its bound
line with this run's own N, every control request was performed and acknowledged, and teardown succeeded. The driver
asks for host-clock actions through request files; the executor performs only the two broker actions and refuses
anything else.

The emulator's arguments reach the profile through a Compose override file written into the run's private parent
directory. The directory modes the profile needs are the simulator's (`tools/esp32/netsim`: the Runner interface section of its README).

Everything under the work directory is written by containers and is untrusted input. The control directory is opened
once without following links and every later access is relative to that descriptor; replies are created exclusively
under an unpredictable name and renamed into place. Teardown runs after every launch attempt, whatever happened, and the
directory is removed only after it.
"""

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Literal, NamedTuple

from pydantic import Field, model_validator

from tracecad import evidence, pintrace
from tracecad.engine import Record
from tracecad.esp32 import emulator, observations, runs, suite
from tracecad.esp32.record import VERSION_PATTERN
from tracecad.evidence import _json_loads

PROFILE = "firmware"
PROJECT_PREFIX = "trace-net-"
PROJECT_RANDOM_BYTES = 4
PROJECT_LABEL = "com.docker.compose.project"
MAX_END_NS = pintrace.MAX_DURATION_NS
ICOUNT = "shift=3,align=off,sleep=on"
RTC = "base=2026-01-01T00:00:00,clock=vm"
PASSPHRASE_FILE = "/run/netsim/wifi.pass"
SSID = re.compile(r"[A-Za-z0-9_-]{1,32}")
CONTAINER_ID = re.compile(r"[0-9a-f]{64}|[0-9a-f]{12}")
LISTING_LIMIT = 4096
INSPECT_LIMIT = 4096
# A request file is named by its number in canonical decimal: "1.request", never "01.request".
REQUEST_SHAPE = re.compile(r"[0-9]+\.request")
CANONICAL_REQUEST = re.compile(r"(?:0|[1-9][0-9]*)\.request")
UNANSWERED_REQUEST = "control request not served before the launch ended"
COMPOSE_NAME = "compose.yml"
EMU_MOUNT = "/emu"
WORK_MOUNT = "/work"
CONTROL_ACTIONS = {
    "stop-broker": ("stop", "broker"), "start-broker": ("start", "broker"),
}
MAX_CONTROL_ACTIONS = 8
MAX_CONTROL_ENTRIES = 1000
REQUEST_LIMIT = 512
TAP_LIMIT = 8 * 1024 * 1024
STDERR_TAIL = 64 * 1024
STDERR_LIMIT = 4 * 1024 * 1024
ERROR_TAIL_BYTES = 1024
ERROR_TAIL_CHARS = 400
POLL_S = 0.05
COMPOSE_TIMEOUT_S = 300
ACTION_TIMEOUT_S = 60
REMOVE_TIMEOUT_S = 120
NETWORK_SESSION_LIMIT_S = 1800
OVERRIDE_NAME = "override.yml"
# Directory and file modes, from the Runner interface section of tools/esp32/netsim/README.md.
PARENT_MODE = 0o700
EMU_MODE = 0o777
WORK_MODE = 0o777
CONTROL_MODE = 0o777
DRIVE_MODE = 0o666
REPLY_MODE = 0o644
EFUSE_LIMIT = 1024 * 1024


class SessionError(ValueError):
    """A networked run that could not start: nothing was observed and nothing may be stored."""


def wall_limit_s(end_ns: int) -> int:
    """The wall limit of a networked launch: ceil(N / 1e9 / 0.6) + 120 seconds, at most 1800."""
    return min(NETWORK_SESSION_LIMIT_S, -(-end_ns // 600_000_000) + 120)


class Plan(Record):
    scenario: suite.Identifier
    end_ns: int = Field(ge=1, le=MAX_END_NS)
    ntp_silent: bool
    controls: tuple[Literal["stop-broker", "start-broker"], ...]
    device_host: str
    ssid: str
    manifest_target: evidence.Target | None
    seed: int = Field(default=1, ge=0, lt=2**31)

    @model_validator(mode="after")
    def _values(self):
        if not SSID.fullmatch(self.ssid):
            raise ValueError("ssid must be 1 to 32 letters, digits, dashes or underscores")
        if not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?", self.device_host):
            raise ValueError("invalid device host")
        return self


# The outcomes of a launch that proves nothing: its files are not read and it contributes no observation.
UNPROVEN_STATUSES = ("unresolved", "identity-mismatch", "efuse-changed")


class Action(Record):
    n: int = Field(ge=1)
    action: Literal["stop-broker", "start-broker"]
    exit: int


class Session(Record):
    project: str
    # Issued by the runner when the launch starts: a version-4 UUID, lowercase, 32 hexadecimal characters.
    launch_id: str
    # "unresolved": a service did not have exactly one container identifier, so nothing was supervised or read.
    # "identity-mismatch": a container's image or the emulator's command could not be verified or did not match.
    # "efuse-changed": the eFuse image differs after the run from before it. The first three are launches that prove
    # nothing: none of their files is read and nothing from them is kept. "malformed-handshake": a line of
    # the access point's handshake report is not in its form; the run was read, and the evaluation cannot pass it.
    status: Literal["ended", "exited", "timed-out", "unresolved", "identity-mismatch", "efuse-changed",
                    "malformed-handshake"]
    # Whether both containers' image IDs and the emulator's command were inspected before teardown and matched.
    identity_ok: bool
    # Whether teardown succeeded. Whether the emulator's tap was read in full (present and within its limit): a bounded
    # read of a file the emulator wrote, not a seal. The seal is the emulator's own: its bound line and exit status.
    teardown_ok: bool
    tap_read_in_full: bool
    # The access point's completed handshakes below the bound, in order, when the image announced its handshake report:
    # an empty list means none completed inside the window. None means the image did not announce a
    # report, which the evaluation reads as unknown; a run whose report is malformed is `malformed-handshake`.
    handshakes: list[int] | None
    # The driver's standard error, for a driver that did not exit with status 0: the last 20 lines, each cut to 200
    # characters, with non-printable characters as "?". Shown to the person at the terminal; never stored.
    driver_diagnostics: list[str] = Field(default_factory=list)
    actions: list[Action]
    refusal: str | None
    teardown_error: str | None
    emulator_exit: int | None
    driver_exit: int | None
    bound_seen: bool
    observations: bytes | None
    tap: str
    environment: dict


def contributes_nothing(session: "Session") -> bool:
    """Whether a launch's files are not evidence: it proves nothing, or its teardown was not confirmed."""
    return session.status in UNPROVEN_STATUSES or not session.teardown_ok


def common_arguments() -> list[str]:
    """The emulator arguments common to every launch: the `arguments` list with the machine reduced to its model.

    The bound is per scenario; it is carried by the scenario's own intervention.
    """
    neutral = arguments(Plan(scenario="default", end_ns=1, ntp_silent=False, controls=(), device_host="device.local",
                             ssid="trace-netsim", manifest_target=None))
    machine = neutral.index("-machine") + 1
    return [("esp32" if index == machine else value) for index, value in enumerate(neutral)]


def arguments(plan: Plan) -> list[str]:
    """The emulator arguments of one launch, in order. The emulator's directory is mounted at /emu (drives, tap) and
    the work directory at /work (the serial socket)."""
    machine = f"esp32,trace-end-ns={plan.end_ns}"
    return [
        "-machine", machine, "-smp", "2", "-display", "none", "-monitor", "none",
        "-accel", emulator.ACCEL, "-icount", ICOUNT, "-seed", str(plan.seed), "-rtc", RTC,
        "-drive", f"file={EMU_MOUNT}/flash.bin,if=mtd,format=raw",
        "-drive", f"file={EMU_MOUNT}/efuse.bin,if=none,format=raw,id=efuse",
        "-global", "driver=nvram.esp32.efuse,property=drive,value=efuse",
        "-serial", f"unix:{WORK_MOUNT}/uart.sock,server=on,wait=off",
        "-chardev", f"file,id=tap,path={EMU_MOUNT}/tap.txt", "-global", "driver=esp32.gpio,property=tap,value=tap",
        "-nic", "user,model=esp32_wifi,id=n0,hostfwd=tcp::443-:443",
        "-global", f"esp32_wifi.ssid={plan.ssid}", "-global", "esp32_wifi.channel=1",
        "-global", f"esp32_wifi.passphrase-file={PASSPHRASE_FILE}",
    ]


def launch_command(plan: Plan) -> list[str]:
    """The command the emulator container is launched with: the binary and its arguments."""
    return ["qemu-system-xtensa", *arguments(plan)]


def override_text(plan: Plan) -> str:
    """The Compose override that gives the `emulator` service its command: the emulator's argument list."""
    return json.dumps({"services": {"emulator": {"command": launch_command(plan)}}}, indent=2) + "\n"


def _environment(plan: Plan, image: str, work: Path, emu: Path, suite_dir: Path) -> dict[str, str]:
    """The environment of every compose call. Each variable the Compose file interpolates is set here, so a `.env` file
    beside the Compose file cannot supply one."""
    env = {name: os.environ[name] for name in emulator.ENVIRONMENT if name in os.environ}
    env["TRACE_ESP32_IMAGE"] = image
    env["TRACE_ESP32_WORK"] = str(work)
    env["TRACE_ESP32_EMU"] = str(emu)
    env["NETSIM_WIFI_SSID"] = plan.ssid
    env["NETSIM_NTP_SILENT"] = "1" if plan.ntp_silent else "0"
    env["NETSIM_SUITE_DIR"] = str(suite_dir)
    env["NETSIM_DEVICE_HOST"] = plan.device_host
    return env


class _Call(NamedTuple):
    code: int
    tail: str
    timed_out: bool = False


def _tail_text(stream) -> str:
    stream.seek(0, os.SEEK_END)
    stream.seek(max(0, stream.tell() - ERROR_TAIL_BYTES))
    text = stream.read().decode("utf-8", errors="replace")
    return re.sub(r"[^\x20-\x7e]", "?", text).strip()[-ERROR_TAIL_CHARS:]


def _call(command: list[str], env: dict[str, str], timeout: float) -> _Call:
    """One Compose or inspect call; returns its exit status and a bounded tail of its standard error."""
    with tempfile.TemporaryFile() as errors:
        try:
            code = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors,
                                  env=env, timeout=timeout, check=False).returncode
        except subprocess.TimeoutExpired:
            return _Call(1, "", timed_out=True)
        except OSError:
            return _Call(1, "")
        return _Call(code, _tail_text(errors))


def _containers(compose: list[str], env: dict[str, str]) -> dict[str, str] | None:
    """The container identifier of each service, asked of the Compose client under the run's project and profile.

    None unless every service has exactly one identifier of 64 or 12 lowercase hexadecimal characters.
    """
    found: dict[str, str] = {}
    for service in ("emulator", "driver"):
        identifier = container_identifier(_listing([*compose, "--profile", PROFILE, "ps", "-a", "-q", service],
                                                   env, ACTION_TIMEOUT_S))
        if identifier is None:
            return None
        found[service] = identifier
    return found


def container_identifier(listed: str | None) -> str | None:
    """The one container identifier in a `compose ps -a -q` listing, or None: no listing, none, or more than one."""
    if listed is None:
        return None
    identifiers = listed.split()
    if len(identifiers) != 1 or not CONTAINER_ID.fullmatch(identifiers[0]):
        return None
    return identifiers[0]


def _captured(command: list[str], env: dict[str, str], timeout: float, limit: int) -> str | None:
    """The standard output of a command that succeeded. None when it failed, timed out, or printed more than `limit`
    bytes: a listing or state is never taken from a prefix."""
    with tempfile.TemporaryFile() as output:
        try:
            code = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL,
                                  env=env, timeout=timeout, check=False).returncode
        except (OSError, subprocess.TimeoutExpired):
            return None
        if code != 0:
            return None
        output.seek(0)
        data = output.read(limit + 1)
    if len(data) > limit:
        return None
    return data.decode("utf-8", errors="replace")


def _listing(command: list[str], env: dict[str, str], timeout: float) -> str | None:
    """The standard output of a Compose listing that succeeded, at most LISTING_LIMIT bytes."""
    return _captured(command, env, timeout, LISTING_LIMIT)


STATE_LINE = re.compile(r"([a-z]+) ([0-9]+)")


def parse_state(text: str) -> tuple[str, int] | None:
    """The status and exit code of an inspect line `<status> <exit code>`, the exit code one decimal integer, or None."""
    match = STATE_LINE.fullmatch(text.strip())
    return None if match is None else (match[1], int(match[2]))


IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")


def parse_identity(text: str) -> tuple[str, list[str]] | None:
    """The image ID and the command of an `inspect --format '{{.Image}} {{json .Config.Cmd}}'` line, or None."""
    image, _, rest = text.strip().partition(" ")
    if IMAGE_ID.fullmatch(image) is None:
        return None
    try:
        command = _json_loads(rest)
    except (ValueError, RecursionError):
        return None
    if type(command) is not list or not all(type(item) is str for item in command):
        return None
    return image, command


def _inspect(docker: str, name: str, env: dict[str, str], template: str, timeout: float) -> str | None:
    """The standard output of one `docker inspect` with a format, bounded; None when it did not succeed."""
    return _captured([docker, "inspect", "--format", template, name], env, timeout, INSPECT_LIMIT)


def _state(docker: str, name: str, env: dict[str, str], timeout: float = ACTION_TIMEOUT_S) -> tuple[str, int] | None:
    text = _inspect(docker, name, env, "{{.State.Status}} {{.State.ExitCode}}", timeout)
    return None if text is None else parse_state(text)


def _identity(docker: str, name: str, env: dict[str, str]) -> tuple[str, list[str]] | None:
    text = _inspect(docker, name, env, "{{.Image}} {{json .Config.Cmd}}", ACTION_TIMEOUT_S)
    return None if text is None else parse_identity(text)


def _identity_matches(docker: str, containers: dict[str, str], command: list[str], image: str,
                      simulator_image: str, env: dict[str, str]) -> bool:
    """The emulator's image and command and the driver's image, as launched. Anything not inspected does not match."""
    emulator = _identity(docker, containers["emulator"], env)
    driver = _identity(docker, containers["driver"], env)
    if emulator is None or driver is None:
        return False
    return emulator == (image, command) and driver[0] == simulator_image


def _read_regular(fd: int, limit: int, *, tail: bool = False) -> bytes | None:
    """Read a descriptor that must be a regular file; the whole file up to `limit`, or only its last `limit` bytes.

    The descriptor is always closed.
    """
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        size = os.fstat(fd).st_size
        if not tail and size > limit:
            return None
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            if tail:
                stream.seek(max(0, size - limit))
            data = stream.read(limit + 1)
    except OSError:
        return None
    finally:
        if fd >= 0:
            os.close(fd)
    return None if (not tail and len(data) > limit) else data


def _read(path: Path, limit: int) -> bytes | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    return _read_regular(fd, limit)


def _digest(path: Path) -> str | None:
    """The SHA-256 of a regular file the runner reads without following links, or None."""
    data = _read(path, EFUSE_LIMIT)
    return None if data is None else hashlib.sha256(data).hexdigest()


class _ControlDir:
    """The control directory, opened once without following links; later access is relative to the descriptor."""

    def __init__(self, path: Path):
        self.path = path
        self.fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        self._identity = os.fstat(self.fd)

    def unchanged(self) -> bool:
        try:
            current = os.stat(self.path, follow_symlinks=False)
        except OSError:
            return False
        return (stat.S_ISDIR(current.st_mode)
                and (current.st_dev, current.st_ino) == (self._identity.st_dev, self._identity.st_ino))

    def names(self) -> list[str] | None:
        """The entries of the opened directory, or None once there are more than MAX_CONTROL_ENTRIES.

        The listing stops one entry past the cap, so a directory filled while a slow action runs is not read whole.
        """
        found: list[str] = []
        with os.scandir(self.fd) as entries:
            for entry in entries:
                found.append(entry.name)
                if len(found) > MAX_CONTROL_ENTRIES:
                    return None
        return found

    def read_request(self, name: str) -> bytes | None:
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
        except OSError:
            return None
        return _read_regular(fd, REQUEST_LIMIT)

    def write_reply(self, number: int, code: int) -> None:
        """Publish the reply without replacing anything: it is created exclusively under an unpredictable name, then
        linked under its own name, which fails when that name already exists."""
        temporary = f".reply-{secrets.token_hex(16)}.tmp"
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, REPLY_MODE, dir_fd=self.fd)
        try:
            # The umask only removes bits, so the mode is set explicitly: the driver's uid must read the reply.
            os.fchmod(fd, REPLY_MODE)
            with os.fdopen(fd, "wb") as stream:
                fd = -1
                stream.write(json.dumps({"exit": code}).encode("utf-8"))
            os.link(temporary, f"{number}.done", src_dir_fd=self.fd, dst_dir_fd=self.fd, follow_symlinks=False)
        finally:
            if fd >= 0:
                os.close(fd)
            try:
                os.unlink(temporary, dir_fd=self.fd)
            except OSError:
                pass

    def close(self) -> None:
        os.close(self.fd)


def _request_action(data: bytes | None) -> str | None:
    if data is None:
        return None
    try:
        value = _json_loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if type(value) is not dict or set(value) != {"action"}:
        return None
    action = value["action"]
    if type(action) is not str or action not in CONTROL_ACTIONS:
        return None
    return action


def _request_numbers(names: list[str]) -> list[int]:
    return [int(name[:-len(".request")]) for name in names if CANONICAL_REQUEST.fullmatch(name)]


def _budget(own: float, deadline: float) -> float:
    """The limit of one call made during supervision: its own, or the time left to the deadline when that is smaller."""
    return min(own, max(0.0, deadline - time.monotonic()))


class _DeadlineExpired(Exception):
    """The wall deadline expired during supervision."""


def _unanswered(control: "_ControlDir", actions: list) -> bool:
    """Whether a request is present that was not served: a number above the last action, or a name that is not
    canonical. A request that was served stays in place (the driver leaves its request files), so it is not pending."""
    names = control.names()
    if names is None:
        return True
    if any(REQUEST_SHAPE.fullmatch(name) and not CANONICAL_REQUEST.fullmatch(name) for name in names):
        return True
    return any(number > len(actions) for number in _request_numbers(names))


def _serve(control: _ControlDir, compose: list[str], env: dict[str, str], actions: list,
           deadline: float, controls: tuple[str, ...]) -> str | None:
    """Perform at most one pending request, in order; return the refusal reason when the run must end.

    A request published again after it was served is ignored: the driver leaves its request files in place, so only a
    number above the last action is pending. The reply slot of the next action must be empty before the action runs.
    """
    if not control.unchanged():
        return "control directory was replaced"
    names = control.names()
    if names is None:
        return "control directory has too many entries"
    if any(REQUEST_SHAPE.fullmatch(name) and not CANONICAL_REQUEST.fullmatch(name) for name in names):
        return "control request name is not canonical"
    expected = len(actions) + 1
    pending = [number for number in _request_numbers(names) if number >= expected]
    if not pending:
        return None
    if expected > MAX_CONTROL_ACTIONS:
        return "too many control requests"
    if pending != [expected]:
        return "control request out of order"
    if f"{expected}.done" in names:
        return "control reply slot is not empty"
    action = _request_action(control.read_request(f"{expected}.request"))
    if action is None or expected > len(controls) or action != controls[expected - 1]:
        return "unsupported control request"
    verb, service = CONTROL_ACTIONS[action]
    timeout = _budget(COMPOSE_TIMEOUT_S, deadline)
    if timeout <= 0:
        raise _DeadlineExpired
    result = _call([*compose, verb, service], env, timeout)
    if (result.timed_out and timeout < COMPOSE_TIMEOUT_S) or time.monotonic() >= deadline:
        raise _DeadlineExpired
    code = result.code
    actions.append(Action(n=expected, action=action, exit=code))
    try:
        control.write_reply(expected, code)
    except OSError:
        return "control reply could not be written"
    return "control action failed" if code != 0 else None


def _stage(plan: Plan, flash_dir: Path, parent: Path, loaded: suite.Suite, *,
           running_version: str | None) -> tuple[Path, Path]:
    """Create `work` (with `work/control`) and `emu` with the profile's modes; copy the drives into `emu` and the
    scenario into `work`. Returns the two directories."""
    work = parent / "work"
    work.mkdir()
    os.chmod(work, WORK_MODE)
    emu = parent / "emu"
    emu.mkdir()
    os.chmod(emu, EMU_MODE)
    for name in ("flash.bin", "efuse.bin"):
        destination = emu / name
        shutil.copyfile(flash_dir / name, destination)
        os.chmod(destination, DRIVE_MODE)
    control = work / "control"
    control.mkdir()
    os.chmod(control, CONTROL_MODE)
    scenario = {"schema": "trace.network-scenario/1", "id": plan.scenario, "end_ns": plan.end_ns,
                "suite_sha256": loaded.sha256,
                "firmware_version": running_version, "manifest_target": plan.manifest_target}
    (work / "scenario.json").write_text(json.dumps(scenario), encoding="utf-8")
    # The umask only removes bits: the driver's uid must read the scenario whatever the runner's umask is.
    os.chmod(work / "scenario.json", 0o644)
    return work, emu


def _write_override(parent: Path, plan: Plan) -> Path:
    path = parent / OVERRIDE_NAME
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(override_text(plan))
    return path


class ComposeFile(NamedTuple):
    """The simulator's Compose file as the command read it once: its bytes, its permission bits, and the directory its
    relative paths are relative to (the Compose project directory)."""

    data: bytes
    mode: int
    directory: Path


def _write_compose(parent: Path, compose: ComposeFile) -> Path:
    """The launch's own copy of the Compose file: exactly the bytes the command read, created exclusively, with the
    original's permission bits."""
    path = parent / COMPOSE_NAME
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(compose.data)
    os.chmod(path, compose.mode)
    return path


HANDSHAKE = "wpa2-handshake"
HANDSHAKE_REPORT = "wpa2-handshake-report 1"
HANDSHAKE_LINE = re.compile(r"wpa2-handshake-complete (0|[1-9][0-9]*)")


class Handshakes(NamedTuple):
    """What the emulator's standard error says about the access point's handshakes."""

    # A line of the handshake words is not in its form, or unterminated, or a completion comes before the announcement.
    malformed: bool
    # None: no announcement, so the image does not report handshakes. A list: the image announced its report, and this
    # is every completion below the bound, in order; the list is empty when no handshake completed inside the window.
    reported: list[int] | None


def _before_bound(digits: str, end_ns: int) -> bool:
    """Whether a decimal token without leading zeros is below the bound, compared by digits: no conversion of a token
    at or after the bound is ever made."""
    bound = str(end_ns)
    return (len(digits), digits) < (len(bound), bound)


def _handshakes(emu: Path, end_ns: int) -> Handshakes:
    if not os.path.lexists(emu / "emulator.stderr"):
        return Handshakes(malformed=False, reported=None)
    data = _read(emu / "emulator.stderr", STDERR_LIMIT)
    if data is None:
        return Handshakes(malformed=True, reported=None)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return Handshakes(malformed=True, reported=None)
    *terminated, unterminated = text.split("\n")
    if unterminated.startswith(HANDSHAKE):
        return Handshakes(malformed=True, reported=None)
    announced = False
    inside = []
    for line in terminated:
        if not line.startswith(HANDSHAKE):
            continue
        if line == HANDSHAKE_REPORT and not announced:
            announced = True
            continue
        match = HANDSHAKE_LINE.fullmatch(line)
        if match is None or not announced:
            return Handshakes(malformed=True, reported=None)
        if _before_bound(match[1], end_ns):
            inside.append(int(match[1]))
    return Handshakes(malformed=False, reported=inside if announced else None)


def driver_tail(text: str) -> list[str]:
    """The last 20 lines of the driver's standard error, each cut to 200 characters, every character outside printable
    ASCII replaced by "?"."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return ["".join(char if " " <= char <= "~" else "?" for char in line)[:200] for line in lines[-20:]]


def _logs_tail(docker: str, name: str, env: dict[str, str]) -> str:
    """The standard error of the container's last log lines, bounded; empty when the engine did not answer."""
    with tempfile.TemporaryFile() as errors:
        try:
            subprocess.run([docker, "logs", "--tail", "20", name], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=errors, env=env, timeout=ACTION_TIMEOUT_S, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return ""
        errors.seek(0, os.SEEK_END)
        errors.seek(max(0, errors.tell() - STDERR_TAIL))
        return errors.read().decode("utf-8", errors="replace")


def _bound_seen(emu: Path, end_ns: int) -> bool:
    """Whether the bound line is a complete line of the emulator's standard error. Only the tail is read: its first line
    counts only when the tail starts at a line's beginning, and a last line without its line feed does not count."""
    try:
        fd = os.open(emu / "emulator.stderr", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        start = max(0, os.fstat(fd).st_size - STDERR_TAIL)
        # The tail starts inside a line unless the byte before its start is a line feed.
        partial = start > 0 and os.pread(fd, 1, start - 1) != b"\n"
    except OSError:
        os.close(fd)
        return False
    data = _read_regular(fd, STDERR_TAIL, tail=True)
    if data is None:
        return False
    lines = data.decode("utf-8", errors="replace").split("\n")
    complete = lines[1:-1] if partial else lines[:-1]
    return f"trace-end-ns reached {end_ns}" in complete


def _teardown(compose: list[str], env: dict[str, str], *, kill: bool) -> str | None:
    """Kill if asked, then remove the project; return the failure to report, or None.

    An interruption during `kill` does not stop `down`. If `down` is itself interrupted it is tried once more, and
    then the first interruption is re-raised.
    """
    interrupted: BaseException | None = None
    stop = [*compose, "--profile", PROFILE, "kill"]
    down = [*compose, "--profile", PROFILE, "down", "-v"]
    if kill:
        try:
            _call(stop, env, ACTION_TIMEOUT_S)
        except BaseException as error:  # noqa: BLE001 - an interruption is recorded and re-raised after `down`
            interrupted = error
    try:
        result = _call(down, env, REMOVE_TIMEOUT_S)
    except BaseException as error:  # noqa: BLE001 - an interruption of `down` is retried once, then re-raised
        interrupted = interrupted or error
        try:
            result = _call(down, env, REMOVE_TIMEOUT_S)
        except BaseException as again:  # noqa: BLE001 - recorded; the first interruption is re-raised
            interrupted = interrupted or again
            result = _Call(1, "")
    if interrupted is not None:
        raise interrupted
    if result.code != 0:
        # A failed removal may leave containers behind: one more kill and down before the failure is reported.
        _call(stop, env, ACTION_TIMEOUT_S)
        result = _call(down, env, REMOVE_TIMEOUT_S)
    if result.code == 0:
        return None
    return f"compose teardown exited {result.code}" + (f": {result.tail}" if result.tail else "")


def recovery_text(project: str, detail: str | None) -> str:
    """The line that tells the person how to find and remove a project whose teardown was not confirmed."""
    return (f"Compose project {project} may still be running: its teardown was not confirmed ({detail}). "
            f"List what is left with: docker ps -a --filter label=com.docker.compose.project={project} and "
            f"docker volume ls --filter label=com.docker.compose.project={project}; "
            "remove them with docker rm -f and docker volume rm.")


def _cleanup_after_error(project: str, compose_cmd: list[str], env: dict[str, str], error: BaseException) -> str | None:
    """Tear the project down after a failure or an interruption. Returns the recovery line when the teardown is not
    confirmed; the cause is noted on the error."""
    try:
        failure = _teardown(compose_cmd, env, kill=True)
    except BaseException as cleanup_error:  # noqa: BLE001 - preserve the original failure
        error.add_note(f"teardown interrupted by {type(cleanup_error).__name__}: {cleanup_error}")
        return recovery_text(project, f"interrupted by {type(cleanup_error).__name__}")
    if failure:
        error.add_note(f"teardown: {failure}")
        return recovery_text(project, failure)
    return None


def _remove_directory(path: Path) -> str | None:
    try:
        suite_dir = path / "suite"
        if suite_dir.is_dir() and not suite_dir.is_symlink():
            for root, dirs, _ in os.walk(suite_dir):
                os.chmod(root, 0o755)
        shutil.rmtree(path)
    except OSError as error:
        try:
            residue = ", ".join(sorted(os.listdir(path))[:20]) or "none listed"
        except OSError:
            residue = "unknown"
        return f"work directory removal failed ({type(error).__name__}) at {path}; residue: {residue}"
    return None


def _discard(path: Path, error: BaseException) -> None:
    """Attempt to remove a launch's directory while an error is in flight, noting a failure or interruption."""
    if not os.path.lexists(path):
        return
    try:
        failure = _remove_directory(path)
    except BaseException as interrupted:  # noqa: BLE001 - the first error stays the one raised
        error.add_note(f"work directory removal interrupted by {type(interrupted).__name__}; it may remain: {path}")
        return
    if failure:
        error.add_note(failure)


def run(plan: Plan, loaded: suite.Suite, *, image: str, simulator_image: str, docker: str, compose: ComposeFile,
        flash_dir: Path, running_version: str | None, wall_timeout_s: float | None = None) -> Session:
    """Run one networked scenario once. Raises SessionError when the profile cannot start.

    The launch identity is issued first, and the directory is created under a name that is known beforehand, so an
    interruption at any point leaves nothing that cleanup does not reach.
    """
    if running_version is not None and (type(running_version) is not str or
                                        not re.fullmatch(VERSION_PATTERN, running_version)):
        raise ValueError("running firmware version must be dotted numbers, a.b.c")
    if wall_timeout_s is not None and not 0 < wall_timeout_s <= NETWORK_SESSION_LIMIT_S:
        raise ValueError("wall timeout must be above 0 and at most 1800 seconds")
    launch_id = uuid.uuid4().hex
    # The directory is named after the Compose project. The exclusive mkdir makes a name in use a refusal that deletes
    # nothing, and the eight random digits are checked against the runtime before anything is started.
    project = PROJECT_PREFIX + secrets.token_hex(PROJECT_RANDOM_BYTES)
    parent = runs.root().resolve() / project
    owned = False
    try:
        os.mkdir(parent, 0o700)
        # An interruption between mkdir returning and this assignment can leave an empty directory, but deletes none.
        owned = True
        result = _launch(plan, loaded, image=image, simulator_image=simulator_image, docker=docker, compose=compose,
                         flash_dir=flash_dir, parent=parent, wall_timeout_s=wall_timeout_s,
                         launch_id=launch_id, running_version=running_version, project=project)
    except BaseException as error:
        if owned:
            _discard(parent, error)
        raise
    failure = _remove_directory(parent)
    if failure:
        # A launch that could not be cleaned up does not count as ended; any other outcome keeps its own status.
        status = "exited" if result.status == "ended" else result.status
        result = result.model_copy(update={
            "status": status, "teardown_error": "; ".join(item for item in (result.teardown_error, failure) if item)})
    return result


def _copy_suite(loaded: suite.Suite, parent: Path) -> Path:
    destination = parent / "suite"
    shutil.copytree(loaded.directory, destination)
    for root, _, files in os.walk(destination, topdown=False):
        for name in files:
            os.chmod(Path(root) / name, 0o444)
        os.chmod(root, 0o555)
    return destination


def _refuse_used_project(docker: str, project: str, env: dict[str, str]) -> None:
    """Refuse a project name that a container or a volume already carries, or whose listing gives no answer. Nothing is
    started or torn down for it then: another run may own it."""
    label = f"label={PROJECT_LABEL}={project}"
    for command in ([docker, "ps", "-a", "-q", "--filter", label], [docker, "volume", "ls", "-q", "--filter", label]):
        listed = _listing(command, env, ACTION_TIMEOUT_S)
        if listed is None or listed.strip():
            raise SessionError("the project name is in use or cannot be checked: nothing was started")


def _artifacts(plan, work, emu, efuse_before, confirmed, identity_ok):
    # Nothing under the run's directories is read unless teardown is confirmed.
    efuse_changed = confirmed and identity_ok and _digest(emu / "efuse.bin") != efuse_before
    proven = confirmed and identity_ok and not efuse_changed
    if proven:
        bound = _bound_seen(emu, plan.end_ns)
        observation_data = _read(work / "observations.jsonl", observations.MAX_BYTES)
        tap_bytes = _read(emu / "tap.txt", TAP_LIMIT)
        handshakes = _handshakes(emu, plan.end_ns)
    else:
        bound, observation_data, tap_bytes = False, None, None
        handshakes = Handshakes(malformed=False, reported=None)
    return efuse_changed, proven, bound, observation_data, tap_bytes, handshakes


def _launch(plan: Plan, loaded: suite.Suite, *, image: str, simulator_image: str, docker: str,
            compose: ComposeFile, flash_dir: Path, parent: Path, wall_timeout_s: float | None, launch_id: str,
            running_version: str | None, project: str) -> Session:
    limit = float(wall_timeout_s if wall_timeout_s is not None else wall_limit_s(plan.end_ns))
    os.chmod(parent, PARENT_MODE)
    work, emu = _stage(plan, flash_dir, parent, loaded, running_version=running_version)
    suite_dir = _copy_suite(loaded, parent)
    efuse_before = _digest(emu / "efuse.bin")
    if efuse_before is None:
        raise SessionError("the eFuse image cannot be read: nothing was started")
    override_sha256 = hashlib.sha256(override_text(plan).encode("utf-8")).hexdigest()
    override = _write_override(parent, plan)
    private_compose = _write_compose(parent, compose)
    control = None
    compose_cmd: list[str] | None = None
    env: dict[str, str] = {}
    actions: list = []
    torn_down = False
    try:
        control = _ControlDir(work / "control")
        env = _environment(plan, image, work, emu, suite_dir)
        # Checked before `compose_cmd` exists: a refusal here runs no teardown, which could touch another run's project.
        _refuse_used_project(docker, project, env)
        # Every Compose call of the launch uses the same files and the same project directory.
        compose_cmd = [docker, "compose", "-p", project, "--project-directory", str(compose.directory),
                       "-f", str(private_compose), "-f", str(override)]
        started = _call([*compose_cmd, "--profile", PROFILE, "up", "-d", "--no-build", "--pull", "never"],
                        env, COMPOSE_TIMEOUT_S)
        if started.code != 0:
            if runs.ENGINE_CANNOT_SEE in started.tail:
                raise SessionError(runs.engine_cannot_see_message(parent))
            message = "the networked run could not be started" + (f": {started.tail}" if started.tail else "")
            raise SessionError(message)
        containers = _containers(compose_cmd, env)
        refusal, timed_out, identity_ok, early = None, False, False, False
        emulator_state = driver_state = None
        if containers is not None:
            # The identity is checked once before the first request is served: no action runs for a container whose
            # image or command is not the launched one.
            early = _identity_matches(docker, containers, launch_command(plan), image, simulator_image, env)
            if early:
                refusal, timed_out, emulator_state, driver_state = _supervise(
                    docker, compose_cmd, containers, control, limit, env, actions, plan.controls)
            if refusal or timed_out:
                _call([*compose_cmd, "--profile", PROFILE, "kill"], env, ACTION_TIMEOUT_S)
                emulator_state = _state(docker, containers["emulator"], env)
                driver_state = _state(docker, containers["driver"], env)
            identity_ok = early and _identity_matches(docker, containers, launch_command(plan), image, simulator_image,
                                                      env)
        # The driver's last lines are read while its container still exists, and only from a container whose identity
        # was verified. They are kept only when the teardown is confirmed.
        diagnostics = []
        if identity_ok and driver_state is not None and driver_state[1] != 0:
            diagnostics = driver_tail(_logs_tail(docker, containers["driver"], env))
        teardown_error = _teardown(compose_cmd, env, kill=not early)
        torn_down = True
        confirmed = teardown_error is None
        efuse_changed, proven, bound, observation_data, tap_bytes, handshakes = _artifacts(
            plan, work, emu, efuse_before, confirmed, identity_ok)
        if not proven:
            diagnostics, actions = [], []
        status = _status(containers is not None, identity_ok, efuse_changed, timed_out, refusal, emulator_state,
                         driver_state, bound, teardown_error, tap_read_in_full=tap_bytes is not None,
                         handshakes_ok=not handshakes.malformed)
        return Session(
            project=project, launch_id=launch_id, status=status, identity_ok=identity_ok,
            teardown_ok=confirmed, tap_read_in_full=tap_bytes is not None,
            handshakes=handshakes.reported, driver_diagnostics=diagnostics, actions=actions, refusal=refusal,
            teardown_error=teardown_error,
            emulator_exit=emulator_state[1] if emulator_state else None,
            driver_exit=driver_state[1] if driver_state else None, bound_seen=bound,
            observations=observation_data, tap="" if tap_bytes is None else tap_bytes.decode("utf-8", "replace"),
            environment={"image": image, "seed": plan.seed, "end_ns": plan.end_ns, "icount": ICOUNT,
                         "rtc": RTC, "ssid": plan.ssid, "channel": 1,
                         "ntp_silent": plan.ntp_silent, "passphrase": "file", "wall_limit_s": int(limit),
                         "override_sha256": override_sha256},
        )
    except BaseException as error:
        # Every interruption or failure after `up` was attempted ends with kill and down, unless teardown completed.
        if compose_cmd is not None and not torn_down:
            recovery = _cleanup_after_error(project, compose_cmd, env, error)
            if recovery is not None:
                # A refusal keeps its text first; the recovery line follows it. An interruption has no refusal to follow.
                if isinstance(error, SessionError):
                    refusal = SessionError(f"{error} {recovery}")
                    for note in getattr(error, "__notes__", []):
                        refusal.add_note(note)
                    raise refusal from error
                print(recovery, file=sys.stderr)
        raise
    finally:
        if control is not None:
            control.close()


def _supervise(docker, compose, containers, control, limit, env, actions, controls):
    """Serve the requests and watch both services until both have exited, or the deadline passes.

    Returns the refusal (or None), whether the launch timed out, and both states when they were read after the last
    poll. The deadline is checked before each call and again after the states are read, so a call that outlasts it ends
    the launch as timed out. Each call waits at most the time left to the deadline.
    """
    deadline = time.monotonic() + limit
    while True:
        if time.monotonic() >= deadline:
            return None, True, None, None
        try:
            refusal = _serve(control, compose, env, actions, deadline, controls)
        except _DeadlineExpired:
            return None, True, None, None
        if time.monotonic() >= deadline:
            return None, True, None, None
        if refusal:
            return refusal, False, None, None
        timeout = _budget(ACTION_TIMEOUT_S, deadline)
        if timeout <= 0:
            return None, True, None, None
        emulator_state = _state(docker, containers["emulator"], env, timeout)
        timeout = _budget(ACTION_TIMEOUT_S, deadline)
        if timeout <= 0:
            return None, True, None, None
        driver_state = _state(docker, containers["driver"], env, timeout)
        if time.monotonic() >= deadline:
            return None, True, None, None
        if emulator_state and driver_state and emulator_state[0] == driver_state[0] == "exited":
            if not control.unchanged():
                return "control directory was replaced", False, None, None
            if _unanswered(control, actions):
                return UNANSWERED_REQUEST, False, None, None
            return None, False, emulator_state, driver_state
        time.sleep(POLL_S)


def _status(resolved, identity_ok, efuse_changed, timed_out, refusal, emulator_state, driver_state, bound,
            teardown_error, tap_read_in_full, handshakes_ok=True) -> str:
    """The run's closed outcome, in this precedence: unresolved, identity-mismatch, efuse-changed, timed-out, exited,
    malformed-handshake, ended. A malformed handshake line is reported only when the run would otherwise be ended."""
    if not resolved:
        return "unresolved"
    if not identity_ok:
        return "identity-mismatch"
    if efuse_changed:
        return "efuse-changed"
    if timed_out:
        return "timed-out"
    # Both services must have exited by themselves with status 0: a driver that failed is not a completed run.
    complete = (refusal is None and teardown_error is None and bound and emulator_state is not None
                and emulator_state[0] == "exited" and emulator_state[1] == 0
                and driver_state is not None and driver_state[0] == "exited" and driver_state[1] == 0
                and tap_read_in_full)
    if not complete:
        return "exited"
    return "ended" if handshakes_ok else "malformed-handshake"
