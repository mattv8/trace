"""Shared test helpers: a stand-in QEMU and the emulator service as a real process."""

import os
import subprocess
import sys
import time
from pathlib import Path

from tracecad.firmware.emulator_service import check

ROOT = Path(__file__).resolve().parents[1]

STUB = """#!{python}
import json, os, signal, sys, time
MODE = {mode!r}
PIDFILE = {pidfile!r}
args = sys.argv[1:]
with open(PIDFILE + ".args", "w") as handle:
    json.dump(args, handle)
def values(flag):
    return [args[i + 1] for i, a in enumerate(args) if a == flag]
machine = values("-machine")[0]
end = machine.split("trace-end-ns=")[1].split(",")[0] if "trace-end-ns=" in machine else "0"
chardevs = values("-chardev")
tap = next(c.split("path=")[1] for c in chardevs if "id=tap" in c)
events = next(c.split("path=")[1] for c in chardevs if "id=lab-events" in c)
uart = values("-serial")[0].removeprefix("file:")
clock = next((a.split("lab-clock,value=")[1] for a in args if "lab-clock,value=" in a), None)
if MODE == "old-image" and clock:
    sys.exit("qemu-system-xtensa: can't apply global esp32.gpio.lab-clock=x: Property 'esp32.gpio.lab-clock' not found")
with open(PIDFILE, "w") as handle:
    handle.write(str(os.getpid()))
if MODE == "no-output":
    time.sleep(600)
for name in (tap, events, uart):
    if MODE == "without-" + os.path.basename(name):
        continue
    text = "trace-tap 1\\n" if name == tap else "trace-lab 1\\n"
    open(name, "w").write("" if MODE == "quiet" and name == uart else text)
if MODE == "oversize":
    with open(tap, "ab") as handle:
        handle.write(b"x" * (17 * 1024 * 1024))
    time.sleep(600)
elif MODE == "flood":
    sys.stderr.write("y" * (2 * 1024 * 1024))
    sys.stderr.flush()
    time.sleep(600)
elif MODE == "hang":
    time.sleep(600)
elif MODE == "fail":
    sys.exit(3)
elif MODE == "silent":
    sys.exit(0)
elif MODE in ("SIGKILL", "SIGXFSZ"):
    if MODE == "SIGXFSZ":
        signal.signal(signal.SIGXFSZ, signal.SIG_DFL)  # Python starts with it ignored.
    os.kill(os.getpid(), signal.Signals[MODE])
elif MODE in ("steps", "steps-in-place"):
    # A run of 100 steps of 20 ms: each writes a byte of serial output, then shows the clock.
    for step in range(1, 101):
        time.sleep(0.02)
        with open(uart, "a") as handle:
            handle.write("s")
        shown = (int(end) * step // 100).to_bytes(8, "little")
        if MODE == "steps-in-place":  # As QEMU does it.
            if step == 1:
                shown_in = os.open(clock, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o600)
            os.pwrite(shown_in, shown, 0)
            continue
        with open(clock + ".new", "wb") as handle:
            handle.write(shown)
        os.rename(clock + ".new", clock)
    sys.stderr.write("trace-end-ns reached " + end + "\\n")
elif MODE == "echo":
    for line in sys.stdin:
        with open(events, "a") as handle:
            handle.write(line)
        if line == "I 5 0\\n":
            break
    sys.stderr.write("trace-end-ns reached " + end + "\\n")
    sys.exit(0)
else:
    sys.stderr.write("trace-end-ns reached " + end + "\\n")
    sys.exit(0)
"""


def start_service(volume, binary):
    env = {**os.environ, "PYTHONPATH": str(ROOT), "TRACE_EMULATOR_DIR": str(volume)}
    code = ("import sys; from tracecad.firmware import emulator_service; "
            "emulator_service.BINARY = sys.argv.pop(); sys.exit(emulator_service.main())")
    process = subprocess.Popen(
        [sys.executable, "-c", code, str(binary)],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    deadline = time.monotonic() + 10
    while check(volume) != 0 and time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError(process.stderr.read().decode())
        time.sleep(0.02)
    return process


def start_seat_service(folder, files, binary, host="a", *arguments, prepare="", **environment):
    """The service of an emulator that asks for a seat. Where there is no system call filter, it goes without."""
    code = ("import socket, sys; from tracecad.firmware import confine, emulator_service, kisi, seats; "
            "emulator_service.BINARY, host = sys.argv[1:3]; arguments = sys.argv[3:]; sys.argv[1:] = []; "
            "socket.gethostname = lambda: host; seats.FULL_SECONDS = 0.2\n"
            "if sys.platform != 'linux': confine.is_possible, confine.confine = lambda: True, lambda: None\n"
            + prepare + "\nsys.exit(emulator_service.main())")
    env = {**os.environ, "PYTHONPATH": str(ROOT), "TRACE_EMULATOR_DIR": str(folder), "TRACE_EMULATOR_FILES": str(files), **environment}
    return subprocess.Popen([sys.executable, "-c", code, str(binary), host, *map(str, arguments)], env=env, stderr=subprocess.PIPE)


def wait_for_pid(stub):
    deadline = time.monotonic() + 10
    while not stub.pidfile.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    return int(stub.pidfile.read_text())


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True
