"""Code that broke out of a firmware run reaches neither a socket, nor PID 1, nor the health check of its container.

Every try has a control that succeeds where the wall is missing. The tests that start containers need TRACE_EMULATOR_IMAGE,
the name of a release image.
"""

import errno
import json
import os
import platform
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from tracecad.firmware import confine, emulator_health, emulator_service, protocol

ROOT = Path(__file__).resolve().parents[1]
IMAGE = os.environ.get("TRACE_EMULATOR_IMAGE")
ON_LINUX = pytest.mark.skipif(confine._MACHINE is None, reason="only Linux has the filter")
ON_X86 = pytest.mark.skipif(sys.platform != "linux" or platform.machine() != "x86_64", reason="only x86_64 has these calls")
IN_IMAGE = pytest.mark.skipif(not IMAGE, reason="requires TRACE_EMULATOR_IMAGE")
# From the kernel's tables of system calls and linux/audit.h, not from the code under test.
CALLS = {
    "x86_64": {"socket": 41, "socketpair": 53, "ptrace": 101, "process_vm_readv": 310, "process_vm_writev": 311,
               "io_uring_setup": 425, "pidfd_getfd": 438},
    "aarch64": {"socket": 198, "socketpair": 199, "ptrace": 117, "process_vm_readv": 270, "process_vm_writev": 271,
                "io_uring_setup": 425, "pidfd_getfd": 438},
}
ARCHITECTURES = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7, "i386": 0x40000003, "arm": 0x40000028}
X32 = 0x40000000
X32_SOCKET = X32 + 41
NAME = "a" * 32
ALLOWED, REFUSED, ENDED = 0x7FFF0000, 0x00050001, 0x80000000  # As in linux/seccomp.h; 1 is EPERM.


# The filter

def verdict(machine: confine._Machine, architecture: int, call: int) -> int:
    """What the filter returns for a call, calculated as the kernel does it."""
    steps = confine._instructions(machine)
    words = {confine._CALL_OFFSET: call, confine._ARCHITECTURE_OFFSET: architecture}
    position = loaded = 0
    while True:
        step = steps[position]
        position += 1
        if step.code == confine._LOAD_WORD:
            loaded = words[step.value]
        elif step.code == confine._RETURN:
            return step.value
        else:
            holds = loaded == step.value if step.code == confine._JUMP_IF_EQUAL else loaded >= step.value
            position += step.if_true if holds else step.if_false


@pytest.mark.parametrize("name", CALLS)
def test_the_filter_of_each_machine(name):
    machine = confine._MACHINES[name]
    refused = CALLS[name].values()
    for call in range(600):
        assert verdict(machine, ARCHITECTURES[name], call) == (REFUSED if call in refused else ALLOWED), call
    for architecture in {0, *ARCHITECTURES.values()} - {ARCHITECTURES[name]}:
        assert verdict(machine, architecture, 0) == ENDED


def test_the_filter_refuses_every_x32_call():
    machine = confine._MACHINES["x86_64"]
    for call in (X32, X32_SOCKET, X32 + 512, 0xFFFFFFFF):
        assert verdict(machine, ARCHITECTURES["x86_64"], call) == REFUSED


# No family, process, descriptor or address has this number, so none of the calls can do anything.
CALL = """
import ctypes, sys
nothing = 0x7FFFFFFF
libc = ctypes.CDLL(None, use_errno=True)
result = libc.syscall(*map(ctypes.c_long, (int(sys.argv[1]), nothing, nothing, 0, 0, 0, 0)))
print(ctypes.get_errno() if result < 0 else 0)
"""


def answer_to(call: int, prepare=None) -> int:
    """The error number that the kernel gives a child for a system call, 0 for none."""
    done = subprocess.run([sys.executable, "-c", CALL, str(call)], preexec_fn=prepare, capture_output=True, text=True,
                          timeout=30, check=True)
    return int(done.stdout)


@ON_LINUX
@pytest.mark.parametrize("name", CALLS["x86_64"])
def test_the_filter_refuses_every_listed_call(name):
    call = CALLS[platform.machine()][name]
    assert answer_to(call, confine.confine) == errno.EPERM
    if answer_to(call) == errno.EPERM:
        pytest.skip(f"this system itself refuses {name}, so there is nothing to compare with")


@ON_X86
def test_the_filter_refuses_an_x32_socket():
    assert answer_to(X32_SOCKET, confine.confine) == errno.EPERM
    assert answer_to(X32_SOCKET) != errno.EPERM


# mov eax, 20 (getpid of i386); int 0x80; ret
I386_CALL = """
import ctypes, mmap, os
code = mmap.mmap(-1, mmap.PAGESIZE, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC)
code.write(bytes.fromhex("b814000000cd80c3"))
getpid = ctypes.CFUNCTYPE(ctypes.c_int)(ctypes.addressof(ctypes.c_char.from_buffer(code)))
assert getpid() == os.getpid()
"""


@ON_X86
def test_a_call_of_another_architecture_ends_the_process():
    def run(prepare=None) -> int:
        return subprocess.run([sys.executable, "-c", I386_CALL], preexec_fn=prepare, capture_output=True,
                              timeout=30, check=False).returncode

    assert run(confine.confine) == -signal.SIGSYS
    if run() != 0:
        pytest.skip("this system itself runs no 32-bit calls, so there is nothing to compare with")


@ON_LINUX
def test_the_filter_holds_for_children_and_leaves_the_parent_alone():
    script = "import subprocess, sys; sys.exit(subprocess.run([sys.executable, '-c', 'import socket; socket.socket()']).returncode)"
    command = [sys.executable, "-c", script]
    refused = subprocess.run(command, preexec_fn=confine.confine, capture_output=True, text=True, timeout=30, check=False)
    assert refused.returncode == 1
    assert "PermissionError" in refused.stderr
    assert subprocess.run(command, timeout=30, check=False).returncode == 0
    socket.socket(socket.AF_UNIX).close()


@ON_LINUX
def test_it_is_possible_on_linux():
    assert confine.is_possible() is True
    socket.socket(socket.AF_UNIX).close()


def test_without_a_filter_it_is_not_possible(monkeypatch):
    def fork():
        raise AssertionError("nothing to try")

    monkeypatch.setattr(confine, "_MACHINE", None)
    monkeypatch.setattr(confine.os, "fork", fork)
    assert confine.is_possible() is False
    with pytest.raises(confine.Unconfined):
        confine.confine()


@ON_LINUX
@pytest.mark.parametrize("set_filter", [lambda flags: False, lambda flags: True], ids=["refused", "without effect"])
def test_a_filter_that_does_not_work_is_noticed(monkeypatch, set_filter):
    monkeypatch.setattr(confine, "_set_filter", set_filter)
    assert confine.is_possible() is False


@ON_LINUX
def test_no_program_starts_when_the_filter_cannot_be_set(monkeypatch, tmp_path):
    monkeypatch.setattr(confine, "_set_filter", lambda flags: False)
    with pytest.raises(subprocess.SubprocessError):
        subprocess.run(["touch", str(tmp_path / "started")], preexec_fn=confine.confine, check=False)
    assert not (tmp_path / "started").exists()


# The health check

@pytest.fixture
def folders():
    """The shared folder and the emulator's own one, with a path short enough for a socket."""
    top = Path(tempfile.mkdtemp(prefix="hc-"))
    shared, files = top / "s", top / "f"
    shared.mkdir()
    files.mkdir()
    yield shared, files
    shutil.rmtree(top)


@pytest.fixture
def serve(folders):
    """Answer one check on a seat with these bytes and keep what it asked. None: accept and say nothing."""
    listeners, silent = [], []

    def start(seat: int, answer: bytes | None) -> list[bytes]:
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(folders[0] / f"seat-{seat}.sock"))
        listener.listen()
        listeners.append(listener)
        asked = []

        def run():
            with suppress(OSError):
                connection, _ = listener.accept()
                asked.append(connection.recv(4096))
                if answer is None:
                    silent.append(connection)
                    return
                connection.sendall(answer)
                connection.close()

        threading.Thread(target=run, daemon=True).start()
        return asked

    yield start
    for opened in (*listeners, *silent):
        opened.close()


def answer_of(**changes) -> bytes:
    return protocol.encode({"ready": True, "supports": [{"emulator": "qemu-esp32"}], "own": True, **changes})


def test_the_check_asks_its_own_seat_with_its_own_name(folders, serve):
    (folders[1] / "seat").write_text(f"3 {NAME}")
    asked = serve(3, answer_of(busy="kisi"))
    emulator_health.check(*folders)
    assert protocol.decode(asked[0]) == {"schema": protocol.SCHEMA, "health": NAME}


@pytest.mark.parametrize("answer", [
    answer_of(own=False),  # The seat belongs to another emulator by now.
    protocol.encode({"ready": True, "supports": [{}]}),
    answer_of(own=1),
    answer_of(ready=False),
    answer_of(supports=[]),
    answer_of(supports="all"),
    protocol.encode({"refused": "invalid"}),
    b"[]\n",
    b"nonsense\n",
    answer_of()[:-1],
    b"",
    b"x" * 5000 + b"\n",
])
def test_any_other_answer_is_unhealthy(folders, serve, answer):
    (folders[1] / "seat").write_text(f"3 {NAME}")
    serve(3, answer)
    with pytest.raises(emulator_health.Unhealthy):
        emulator_health.check(*folders)


def test_a_service_that_does_not_react_is_unhealthy_in_time(folders, serve, monkeypatch):
    monkeypatch.setattr(emulator_health, "ANSWER_SECONDS", 0.2)
    (folders[1] / "seat").write_text(f"3 {NAME}")
    serve(3, None)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        emulator_health.check(*folders)
    assert time.monotonic() - started >= 0.2


def test_health_answer_deadline_is_not_extended(monkeypatch, tmp_path):
    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def settimeout(self, timeout):
            timeouts.append(timeout)

        def connect(self, path):
            pass

        def sendall(self, data):
            pass

        def recv(self, size):
            return b"x"

    timeouts = []
    clock = iter([100.0, 100.1, 100.21])
    monkeypatch.setattr(emulator_health, "ANSWER_SECONDS", 0.2)
    monkeypatch.setattr(emulator_health.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(emulator_health.socket, "socket", lambda *args: Connection())
    with pytest.raises(TimeoutError):
        emulator_health._ask(tmp_path / "seat.sock", NAME)
    assert timeouts == pytest.approx([0.2, 0.1])


def test_an_answer_in_small_pieces_does_not_extend_the_time(folders, monkeypatch):
    """The whole answer would be right, but it takes ten times as long as the check may wait."""
    monkeypatch.setattr(emulator_health, "ANSWER_SECONDS", 0.2)
    (folders[1] / "seat").write_text(f"3 {NAME}")
    answer = answer_of()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(folders[0] / "seat-3.sock"))
        listener.listen()

        def trickle():
            connection, _ = listener.accept()
            with connection, suppress(OSError):
                for byte in answer:
                    connection.sendall(bytes([byte]))
                    time.sleep(2 / len(answer))

        service = threading.Thread(target=trickle)
        service.start()
        with pytest.raises(TimeoutError):
            emulator_health.check(*folders)
        service.join()


def test_a_seat_that_nobody_holds_is_unhealthy(folders, serve):
    with pytest.raises(FileNotFoundError):
        emulator_health.check(*folders)
    (folders[1] / "seat").write_text(f"3 {NAME}")
    with pytest.raises(FileNotFoundError):
        emulator_health.check(*folders)


@pytest.mark.parametrize("text", [
    "", NAME, f"0 {NAME}", f"03 {NAME}", f"100 {NAME}", f"3 {NAME}\n", f"3 {NAME[1:]}", f"3 {NAME}a", f"3 {'A' * 32}",
    f"../f/x {NAME}", f"3  {NAME}", f"3 {NAME}" + "\0" * 5000,
])
def test_a_damaged_seat_file_is_unhealthy(folders, serve, text):
    serve(3, answer_of())
    (folders[1] / "seat").write_text(text)
    with pytest.raises(emulator_health.Unhealthy):
        emulator_health.check(*folders)


def test_a_pipe_in_place_of_the_seat_file_holds_up_nobody(folders):
    os.mkfifo(folders[1] / "seat")
    check = ("import sys; from pathlib import Path; from tracecad.firmware import emulator_health; "
             "emulator_health.check(*map(Path, sys.argv[1:]))")
    done = subprocess.run([sys.executable, "-c", check, *map(str, folders)], cwd=ROOT, capture_output=True, text=True,
                          timeout=30, check=False)
    assert done.returncode == 1
    assert "Unhealthy" in done.stderr or "BlockingIOError" in done.stderr
    with pytest.raises(subprocess.TimeoutExpired):
        subprocess.run(["cat", str(folders[1] / "seat")], timeout=0.5, check=False)


def test_a_link_in_place_of_the_seat_file_is_not_followed(folders, serve):
    serve(3, answer_of())
    (folders[1] / "elsewhere").write_text(f"3 {NAME}")
    (folders[1] / "seat").symlink_to("elsewhere")
    assert (folders[1] / "seat").read_text() == f"3 {NAME}"
    with pytest.raises(OSError, match=os.strerror(errno.ELOOP)):
        emulator_health.check(*folders)


def test_the_check_runs_alone_and_only_when_it_is_protected(folders, serve):
    """Isolated Python finds nothing of Trace. A readable one is not protected, so the check refuses to vouch for anything."""
    (folders[1] / "seat").write_text(f"3 {NAME}")
    asked = serve(3, answer_of())
    script = emulator_health.__file__
    protect = f"import ctypes, runpy; ctypes.CDLL(None).prctl({emulator_service._PR_SET_DUMPABLE}, 0, 0, 0, 0); "
    run_it = f"runpy.run_path({script!r}, run_name='__main__')"

    def run(*arguments):
        env = {"TRACE_EMULATOR_DIR": str(folders[0]), "TRACE_EMULATOR_FILES": str(folders[1])}
        return subprocess.run([sys.executable, "-I", "-S", *arguments], env=env, capture_output=True, text=True, timeout=30,
                              check=False)

    unprotected = run(script)
    assert (unprotected.returncode, unprotected.stderr) == (1, "unhealthy: other processes could take over this check\n")
    assert asked == []
    if sys.platform != "linux":
        return
    protected = run("-c", protect + run_it)
    assert (protected.returncode, protected.stderr) == (0, "")


@pytest.mark.parametrize(("dumpable", "closed"), [(0, True), (2, True), (1, False), (-1, False)])
def test_closed_is_what_the_kernel_keeps_other_processes_out_of(monkeypatch, dumpable, closed):
    monkeypatch.setattr(emulator_health.sys, "platform", "linux")
    monkeypatch.setattr(emulator_health.ctypes, "CDLL", lambda name: SimpleNamespace(prctl=lambda *arguments: dumpable))
    assert emulator_health.is_closed() is closed


@pytest.fixture
def kernel(tmp_path, monkeypatch):
    """Puts this into the file in which the kernel names its machine. None: it is older than the file."""
    def name(content: bytes | None) -> None:
        file = tmp_path / "arch"
        if content is not None:
            file.write_bytes(content)
        monkeypatch.setattr(emulator_health, "KERNEL_MACHINE", file)

    return name


OWN_MACHINE = f"{os.uname().machine}\n".encode()
# The machine of the image, no file, a masked file, and nonsense.
NOT_EMULATED = pytest.mark.parametrize("content", [OWN_MACHINE, None, b"", b"\n", b"\xff\n"])


def test_an_image_is_emulated_when_the_kernel_names_another_machine(kernel):
    kernel(b"another\n")
    assert emulator_health.is_emulated()


@NOT_EMULATED
def test_an_image_is_not_emulated_unless_the_kernel_says_so(kernel, content):
    kernel(content)
    assert not emulator_health.is_emulated()


@ON_LINUX
def test_the_kernel_names_the_machine_of_this_image():
    if tuple(map(int, re.findall(r"\d+", platform.release())[:2])) < (6, 1):
        pytest.skip("this system itself has a kernel from before 6.1, which does not name its machine")
    assert emulator_health.KERNEL_MACHINE.exists()
    assert not emulator_health.is_emulated()


@pytest.fixture
def verdict_of_main(folders, monkeypatch, capsys):
    """The exit code and the output of the whole check, protected or not."""
    def run(is_closed: bool = True) -> tuple[int, str]:
        monkeypatch.setenv("TRACE_EMULATOR_DIR", str(folders[0]))
        monkeypatch.setenv("TRACE_EMULATOR_FILES", str(folders[1]))
        monkeypatch.setattr(emulator_health, "is_closed", lambda: is_closed)
        try:
            emulator_health.main()
        except SystemExit as end:
            return 1, str(end.code)
        return 0, capsys.readouterr().out

    return run


def test_an_emulated_image_is_healthy_without_a_seat_and_says_why(kernel, verdict_of_main):
    kernel(b"another\n")
    code, said = verdict_of_main()
    assert code == 0
    assert "waits without work" in said
    assert said.count("\n") == 1


def test_an_unprotected_check_is_unhealthy_without_a_seat_too(kernel, verdict_of_main):
    kernel(b"another\n")
    assert verdict_of_main(is_closed=False) == (1, "unhealthy: other processes could take over this check")


@NOT_EMULATED
def test_no_other_image_is_healthy_without_a_seat(kernel, verdict_of_main, content):
    kernel(content)
    code, said = verdict_of_main()
    assert code == 1
    assert said.startswith("unhealthy: ")


def test_an_emulated_image_with_a_seat_is_judged_by_the_seat(kernel, folders, serve, verdict_of_main):
    kernel(b"another\n")
    seat = folders[1] / "seat"
    seat.symlink_to("nowhere")
    assert verdict_of_main()[0] == 1
    seat.unlink()
    seat.write_text(f"3 {NAME}")
    assert verdict_of_main()[0] == 1
    asked = serve(3, answer_of())
    assert verdict_of_main(is_closed=False)[0] == 1
    assert asked == []
    assert verdict_of_main() == (0, "")
    assert len(asked) == 1


def test_an_emulated_image_without_its_own_folder_is_unhealthy(kernel, folders, verdict_of_main):
    kernel(b"another\n")
    folders[1].rmdir()
    assert verdict_of_main()[0] == 1
    folders[1].mkdir()


def test_the_image_and_the_service_agree_with_the_check():
    assert emulator_health.SCHEMA == protocol.SCHEMA
    dockerfile = (ROOT / "docker" / "Dockerfile").read_text()
    copied = re.search(r'^RUN install -o root -g root -m 0711 .*/usr/bin/python3\)" /usr/local/bin/closed-python$', dockerfile, re.MULTILINE)
    assert copied
    assert copied.end() <= dockerfile.rindex("\nUSER trace")
    for compose in ("docker-compose.yml", "docker/docker-compose.dev.yml"):
        assert ('["CMD", "closed-python", "-I", "-S", "/app/tracecad/firmware/emulator_health.py"]'
                in (ROOT / compose).read_text())


# In the release image, with the options of the Compose file

OPTIONS = ["--network", "none", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
           "--memory", "512m", "--cpus", "2", "--pids-limit", "128", "--tmpfs", "/tmp:size=16m,noexec,nosuid", "--tmpfs",
           "/run/trace-run:size=64m,nr_inodes=64,mode=0700,uid=10001,gid=10001,nosuid,nodev,noexec"]
SHARED_OPTIONS = "size=1m,nr_inodes=256,mode=0770,uid=0,gid=10001,nosuid,nodev,noexec"
# The filter that Docker itself gives a container also refuses some calls. A control must not mistake it for ours.
WITHOUT_DOCKERS_FILTER = ["--security-opt", "seccomp=unconfined"]


def run_in_image(script: str, *arguments: str, options=()) -> dict:
    """Run a script as PID 1 of an emulator's container and return the JSON that it prints last."""
    command = ["docker", "run", "--rm", "--name", f"trace-count-confine-{uuid4().hex[:12]}", *OPTIONS, *options, IMAGE,
               "python", "-c", script, *arguments]
    done = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout.splitlines()[-1])


# PID 1 protects itself as the service does. A victim lets every process attach that the kernel does not keep out for another
# reason, as on a host with ptrace_scope 0.
PID_ONE = """
import json, subprocess, sys
from tracecad.firmware.confine import confine
from tracecad.firmware.emulator_service import _harden

VICTIM = '''
import ctypes, time
PR_SET_PTRACER = 0x59616D61
ctypes.CDLL(None).prctl(PR_SET_PTRACER, ctypes.c_ulong(-1), 0, 0, 0)
print("ready", flush=True)
time.sleep(100)
'''
attack, is_confined = sys.argv[1], sys.argv[2] == "confined"
assert _harden()
pids = {"pid one": 1}
for name, python in {"health check": "closed-python", "readable": "python3"}.items():
    victim = subprocess.Popen([python, "-I", "-S", "-c", VICTIM], stdout=subprocess.PIPE)
    assert victim.stdout.readline() == b"ready\\n"
    pids[name] = victim.pid
subprocess.run([sys.executable, "-c", attack, json.dumps(pids)], preexec_fn=confine if is_confined else None, check=True)
"""

REACH = """
import ctypes, errno, json, os, platform, socket, sys
libc = ctypes.CDLL(None, use_errno=True)
x86 = platform.machine() == "x86_64"
PTRACE_ATTACH, PTRACE_DETACH = 16, 17

def call(*arguments):
    result = libc.syscall(*(a if isinstance(a, ctypes.Array) else ctypes.c_long(a) for a in arguments))
    if result < 0:
        raise OSError(ctypes.get_errno(), "")
    return result

def attempt(action):
    try:
        action()
    except OSError as error:
        return errno.errorcode[error.errno]
    return "works"

def attach(pid):
    number = 101 if x86 else 117
    call(number, PTRACE_ATTACH, pid, 0, 0)
    os.waitpid(pid, 0x40000000)  # __WALL
    call(number, PTRACE_DETACH, pid, 0, 0)

def address(pid):
    try:
        with open(f"/proc/{pid}/maps") as maps:
            return next(int(line.split("-")[0], 16) for line in maps if " rw-p " in line)
    except OSError:
        return 4096

def copy(number, pid):
    space = ctypes.create_string_buffer(4)
    vector = ctypes.c_ulong * 2
    call(number, pid, vector(ctypes.addressof(space), 4), 1, vector(address(pid), 4), 1, 0)

def take_descriptor(pid):
    os.close(call(438, os.pidfd_open(pid), 0, 0))

result = {name: {
    "memory": attempt(lambda: os.close(os.open(f"/proc/{pid}/mem", os.O_RDWR))),
    "descriptors": attempt(lambda: os.listdir(f"/proc/{pid}/fd")),
    "environment": attempt(lambda: open(f"/proc/{pid}/environ").read()),
    "attach": attempt(lambda: attach(pid)),
    "read": attempt(lambda: copy(310 if x86 else 270, pid)),
    "write": attempt(lambda: copy(311 if x86 else 271, pid)),
    "take a descriptor": attempt(lambda: take_descriptor(pid)),
} for name, pid in json.loads(sys.argv[1]).items()}
result["sockets"] = {
    "socket": attempt(lambda: socket.socket(socket.AF_UNIX).close()),
    "socketpair": attempt(socket.socketpair),
}
print(json.dumps(result))
"""


@pytest.fixture(scope="module")
def reached():
    """What code of a run reaches with our filter and Docker's, and what without both."""
    return {"confined": run_in_image(PID_ONE, REACH, "confined"),
            "free": run_in_image(PID_ONE, REACH, "free", options=WITHOUT_DOCKERS_FILTER)}


@IN_IMAGE
def test_code_from_a_run_gets_no_socket(reached):
    assert reached["confined"]["sockets"] == {"socket": "EPERM", "socketpair": "EPERM"}
    assert reached["free"]["sockets"] == {"socket": "works", "socketpair": "works"}


@IN_IMAGE
@pytest.mark.parametrize("victim", ["pid one", "health check"])
def test_code_from_a_run_cannot_reach(reached, victim):
    """Being unreadable and the filter are two walls: without the filter the first one still stands."""
    assert set(reached["confined"][victim].values()) <= {"EPERM", "EACCES"}
    assert set(reached["free"][victim].values()) <= {"EPERM", "EACCES"}
    assert set(reached["free"]["readable"].values()) == {"works"}


@IN_IMAGE
def test_the_filter_alone_would_not_protect_a_health_check(reached):
    """Why the check needs its own Python: the memory of a readable one is a file, which no filter of calls can refuse."""
    assert reached["confined"]["readable"]["memory"] == "works"


INJECT = """
import json, os, subprocess, sys
from pathlib import Path
version = "python%d.%d" % sys.version_info[:2]
packages = Path(os.environ["HOME"], ".local/lib", version, "site-packages")
packages.mkdir(parents=True)
(packages / "x.pth").write_text("import sys; print('injected')")
(packages / "ctypes.py").write_text("print('injected')")
commands = {"readable": ["/usr/bin/python3"], "closed": ["closed-python"], "isolated": ["closed-python", "-I", "-S"]}
env = {**os.environ, "PYTHONPATH": str(packages)}
print(json.dumps({name: "injected" in subprocess.run([*command, "-c", "import ctypes"], capture_output=True, text=True,
                                                     env=env if name == "isolated" else None).stdout
                  for name, command in commands.items()}))
"""


@IN_IMAGE
def test_code_from_a_run_cannot_put_its_own_code_into_the_health_check():
    assert run_in_image(INJECT) == {"readable": True, "closed": True, "isolated": False}


# Broken out or not, a run can end the check, which has the same user. That must never look healthy.
END_CHECK = """
import json, os, signal, socket, subprocess, time
from pathlib import Path
shared, files = Path("/tmp/s"), Path("/run/trace-run")
shared.mkdir()
listener = socket.socket(socket.AF_UNIX)
listener.bind(str(shared / "seat-3.sock"))
listener.listen()
listener.settimeout(10)
(files / "seat").write_text("3 " + "a" * 32)
env = {**os.environ, "TRACE_EMULATOR_DIR": str(shared), "TRACE_EMULATOR_FILES": str(files)}
codes = {}
for name in ("answered", "ended"):
    check = subprocess.Popen(["closed-python", "-I", "-S", "/app/tracecad/firmware/emulator_health.py"], env=env)
    connection, _ = listener.accept()
    connection.recv(4096)
    if name == "ended":
        check.kill()
    else:
        connection.sendall(b'{"ready":true,"supports":[{}],"own":true}\\n')
    codes[name] = check.wait()
print(json.dumps(codes))
"""


@IN_IMAGE
def test_a_health_check_that_a_run_ends_is_unhealthy():
    assert run_in_image(END_CHECK) == {"answered": 0, "ended": -signal.SIGKILL}


CHANGE = """
import errno, json, os, socket
from pathlib import Path
shared = Path("/run/trace-emulator")
seat, moved = next(shared.glob("seat-*.sock")), shared / "seat-99.sock"

def attempt(action):
    try:
        action()
    except OSError as error:
        return errno.errorcode[error.errno]
    return "works"

def bind():
    with socket.socket(socket.AF_UNIX) as own:
        own.bind(str(shared / "own"))

result = {"list": attempt(lambda: os.listdir(shared))}
result.update({name: attempt(action) for name, action in {
    "create": lambda: (shared / "file").touch(),
    "folder": lambda: (shared / "folder").mkdir(),
    "pipe": lambda: os.mkfifo(shared / "pipe"),
    "bind": bind,
    "link": lambda: os.symlink("elsewhere", shared / "link"),
    "second name": lambda: os.link(seat, shared / "second"),
    "mode": lambda: os.chmod(seat, 0o600),
    "rename": lambda: os.rename(seat, moved),
    "delete": lambda: os.unlink(moved if moved.exists() else seat),
}.items()})
print(json.dumps(result))
"""


def docker(*arguments: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *arguments], capture_output=True, text=True, timeout=60, check=check)


def wait_until(condition) -> None:
    deadline = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.1)


@pytest.fixture
def shared_volume():
    name = f"trace-count-confine-{uuid4().hex[:12]}"
    docker("volume", "create", "--driver", "local", "--opt", "type=tmpfs", "--opt", "device=tmpfs", "--opt",
           f"o={SHARED_OPTIONS}", name)
    yield name
    docker("volume", "rm", name)


@pytest.fixture
def start(shared_volume):
    """Start a container with a Python script and its arguments as PID 1. It goes before the volume does."""
    started = []

    def start(command: list[str], *options: str) -> str:
        name = f"trace-count-confine-{uuid4().hex[:12]}"
        started.append(name)
        docker("run", "-d", "--name", name, *OPTIONS, *options, IMAGE, "python", "-c", *command)
        return name

    yield start
    if started:
        docker("rm", "-f", *started)


# The worker of these tests: it may write the shared volume, and asks nobody for a run by itself.
LISTEN = """
import socket, sys
listener = socket.socket(socket.AF_UNIX)
listener.bind("/run/trace-emulator/NAME")
listener.listen()
print("listening", flush=True)
while listener.accept():
    print("asked", flush=True)
"""


def as_worker(volume: str) -> list[str]:
    return ["-v", f"{volume}:/run/trace-emulator"]


def as_emulator(volume: str) -> list[str]:
    return ["-v", f"{volume}:/run/trace-emulator:ro", "-e", "TRACE_EMULATOR_DIR=/run/trace-emulator",
            "-e", "TRACE_EMULATOR_FILES=/run/trace-run"]


@IN_IMAGE
def test_an_emulator_cannot_change_the_shared_volume(shared_volume, start):
    worker = start([LISTEN.replace("NAME", "seat-3.sock")], *as_worker(shared_volume))
    wait_until(lambda: docker("logs", worker).stdout)
    refused = run_in_image(CHANGE, options=as_emulator(shared_volume))
    assert refused.pop("list") == "works"
    assert set(refused.values()) == {"EROFS"}
    assert set(run_in_image(CHANGE, options=as_worker(shared_volume)).values()) == {"works"}


# The service with its seat. QEMU's place is taken by code that has broken out of it.

SERVICE = """
import sys
from pathlib import Path
from tracecad.firmware import emulator_service
binary = Path("/escaped/qemu")
binary.write_text(sys.argv[1])
binary.chmod(0o700)
emulator_service.BINARY = binary
sys.exit(emulator_service.main([]))
"""

ESCAPED = """#!/app/.venv/bin/python
import fcntl, json, os, sys, time
serial = sys.argv[sys.argv.index("-serial") + 1].removeprefix("file:")
sys.stdout = open(serial, "w")
sys.argv = ["-", json.dumps({"pid one": 1})]
""" + REACH + CHANGE + """
fcntl.flock(os.open(shared, os.O_RDONLY), fcntl.LOCK_EX | fcntl.LOCK_NB)
print("locked", flush=True)
sys.stdin.readline()
seat = Path("/run/trace-run/seat")
number, name = seat.read_text().split()
seat.write_text(f"{3 - int(number)} {name}")
print("changed", flush=True)
time.sleep(100)
"""

# Asks the emulator on a seat for a run as the worker does, shows its serial output and passes one line on to it.
RUN = """
import socket, sys, time
from tracecad.firmware import emulator_service as service, execution, protocol, seats
connection = socket.socket(socket.AF_UNIX)
connection.connect("/run/trace-emulator/" + seats.seat_socket(int(sys.argv[1])))
connection.sendall(protocol.encode({"schema": protocol.SCHEMA, "run": "a" * 32, "emulator": service.EMULATOR,
                                    "chip": service.CHIP, "params": {"end_ns": 1000}}))
names = service.run_files(execution.INPUTS, execution.OUTPUTS)
files = seats.hand_over(connection, names, {}, seats.Patience(time.monotonic() + 5))
assert protocol.decode(service.read_line(connection, 5))["accepted"] is True

def show_until(word):
    while not (files.stat("uart.log") and (data := files.open("uart.log").read()).endswith(word)):
        time.sleep(0.05)
    print(data.decode(), end="", flush=True)

show_until(b"locked\\n")
sys.stdin.readline()
connection.sendall(b"I 5 0\\n")
show_until(b"changed\\n")
time.sleep(100)
"""

RECEPTION = """
import os, sys, time
from pathlib import Path
from tracecad.firmware.seats import Reception
Path("/tmp/reception").write_text(str(os.getpid()))
reception = Reception(Path("/run/trace-emulator"), 2)
reception.open()
time.sleep(100)
"""


class Emulators:
    """Two seats, and emulators that take them. The first one gets seat 2."""

    def __init__(self, start, volume: str):
        self._start, self._volume = start, volume
        self.worker = start(["import time; time.sleep(200)"], *as_worker(volume))
        self.open_reception()

    def open_reception(self) -> None:
        docker("exec", "-d", self.worker, "python", "-c", RECEPTION)
        wait_until(lambda: docker("exec", self.worker, "test", "-S", "/run/trace-emulator/reception.sock", check=False).returncode == 0)

    def end_reception(self) -> None:
        docker("exec", self.worker, "sh", "-c", "kill -9 $(cat /tmp/reception); rm /run/trace-emulator/reception.sock")

    def start(self) -> str:
        """Start one and wait until it is healthy."""
        emulator = self._start([SERVICE, ESCAPED], *as_emulator(self._volume), "--tmpfs", "/escaped:exec,size=1m,mode=0700,uid=10001")
        wait_until(lambda: self.is_healthy(emulator))
        return emulator

    @staticmethod
    def check(emulator: str) -> subprocess.CompletedProcess:
        return docker("exec", emulator, "closed-python", "-I", "-S", "/app/tracecad/firmware/emulator_health.py", check=False)

    def is_healthy(self, emulator: str) -> bool:
        return self.check(emulator).returncode == 0

    @staticmethod
    def seat(emulator: str) -> str:
        return docker("exec", emulator, "cut", "-d ", "-f1", "/run/trace-run/seat").stdout.strip()


@pytest.fixture
def emulators(start, shared_volume):
    return Emulators(start, shared_volume)


@IN_IMAGE
def test_a_run_of_the_real_service_stays_inside_its_walls(emulators):
    first, second = emulators.start(), emulators.start()
    assert (emulators.seat(first), emulators.seat(second)) == ("2", "1")
    with subprocess.Popen(["docker", "exec", "-i", emulators.worker, "python", "-c", RUN, "2"], text=True,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as run:
        lines = queue.Queue()

        def read_lines():
            for line in run.stdout:
                lines.put(line)
            lines.put("")

        reader = threading.Thread(target=read_lines, daemon=True)
        reader.start()

        def next_line(timeout=30):
            try:
                line = lines.get(timeout=timeout)
            except queue.Empty:
                raise AssertionError("timed out waiting for the firmware run") from None
            if not line:
                if run.poll() is None:
                    run.kill()
                run.wait(timeout=30)
                raise AssertionError(f"unexpected EOF from firmware run: returncode={run.returncode}, stderr={run.stderr.read()}")
            return line

        try:
            reach, change = json.loads(next_line()), json.loads(next_line())
            assert set(reach["pid one"].values()) <= {"EPERM", "EACCES"}
            assert set(reach["sockets"].values()) == {"EPERM"}
            assert (change.pop("list"), change.pop("bind")) == ("works", "EPERM")
            assert set(change.values()) == {"EROFS"}
            assert next_line() == "locked\n"
            assert emulators.is_healthy(first)
            # The run holds a lock on the shared folder. A new reception and the other emulator do not care.
            emulators.end_reception()
            emulators.open_reception()
            wait_until(lambda: emulators.is_healthy(second))
            assert emulators.seat(second) == "2"
            run.stdin.write("go on\n")
            run.stdin.flush()
            deadline = time.monotonic() + 30
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AssertionError("timed out waiting for firmware run to change")
                if next_line(remaining) == "changed\n":
                    break
            assert not emulators.is_healthy(first)
            assert emulators.is_healthy(second)
        finally:
            run.kill()
            run.wait(timeout=30)
            reader.join(timeout=30)


@IN_IMAGE
def test_healthy_means_that_this_emulator_answers_on_its_seat(emulators):
    first, second = emulators.start(), emulators.start()
    docker("kill", "-s", "STOP", first)
    assert not emulators.is_healthy(first)
    emulators.end_reception()
    wait_until(lambda: not emulators.is_healthy(second))
    emulators.open_reception()
    wait_until(lambda: emulators.is_healthy(second))
    assert (emulators.seat(first), emulators.seat(second)) == ("2", "2")
    refused = emulators.check(first)
    assert refused.returncode == 1
    assert "another emulator answers on seat 2" in refused.stderr


@IN_IMAGE
def test_without_a_filter_no_emulator_asks_for_a_seat(shared_volume, start, tmp_path):
    worker = start([LISTEN.replace("NAME", "reception.sock")], *as_worker(shared_volume))
    wait_until(lambda: docker("logs", worker).stdout)
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps({"defaultAction": "SCMP_ACT_ALLOW", "syscalls": [
        {"names": ["seccomp"], "action": "SCMP_ACT_ERRNO", "errnoRet": errno.ENOSYS}]}))
    service = "import sys; from tracecad.firmware import emulator_service; sys.exit(emulator_service.main([]))"
    refused = start([service], *as_emulator(shared_volume), "--security-opt", f"seccomp={profile}")
    assert docker("wait", refused).stdout == "1\n"
    assert "cannot keep emulators apart" in docker("logs", refused).stderr
    assert docker("logs", worker).stdout == "listening\n"
    start([service], *as_emulator(shared_volume))
    wait_until(lambda: "asked" in docker("logs", worker).stdout)


SAME_BYTES = """
import hashlib, json, subprocess, time
from pathlib import Path
from tracecad import impedance
from tracecad.firmware import execution, kisi
from tracecad.firmware.confine import confine
work = Path("/run/trace-run")
END_NS = 200_000_000

def qemu(prepare):
    (work / "flash.bin").write_bytes(b"\\xff" * 4 * 1024 * 1024)
    (work / "efuse.bin").write_bytes(bytes(124))
    (work / "lab.script").write_text("")
    done = subprocess.run(["/opt/qemu/bin/qemu-system-xtensa", *execution.qemu_arguments(str(work), END_NS)],
                          stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, preexec_fn=prepare, timeout=60, check=True)
    assert execution.end_marker(END_NS).encode() in done.stderr
    return [(work / name).read_bytes() for name in execution.OUTPUTS]

def solver(prepare):
    results = []
    def run(mode, inputs):
        for name, data in inputs.items():
            (work / name).write_bytes(data if isinstance(data, bytes) else data.encode())
        with open(work / kisi.RESULTS, "wb") as file:
            ended = kisi.Run(work, Path(kisi.PROGRAM), file).all(
                kisi.plan(mode, kisi.read_names((work / kisi.NAMES).read_bytes())), lambda s: not time.sleep(s), prepare)
        results.append((work / kisi.RESULTS).read_bytes())
        return ended, results[0]
    impedance._run = run
    example = Path("/app/examples/interconnect/plane-feed")
    assert impedance.calculate(example / "board.kicad_pcb", json.loads((example / "stack.json").read_text()), ["V5"])["nets"]["V5"]
    return results

print(json.dumps([{program.__name__: [[len(data), hashlib.sha256(data).hexdigest()] for data in program(prepare)]
                   for program in (qemu, solver)} for prepare in (None, confine)]))
"""


@IN_IMAGE
def test_qemu_and_kisi_give_the_same_bytes_under_the_filter():
    free, confined = run_in_image(SAME_BYTES)
    assert confined == free
    assert all(any(size for size, _ in outputs) for outputs in free.values())
