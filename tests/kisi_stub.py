"""Stand-ins for kisi: a program that answers like it, and the emulator service that starts it."""

import os
import subprocess
import sys
import time
from pathlib import Path

from tracecad.firmware import kisi
from tracecad.firmware.emulator_service import check

ROOT = Path(__file__).resolve().parents[1]

NODE = """#!{python}
import json, os, pathlib, sys, time
MODE = {mode!r}
arguments = sys.argv[1:]
task, board, *rest = arguments[next(i for i, a in enumerate(arguments) if a.endswith("kisi.mjs") and not a.startswith("-")) + 1:]
with open({log!r}, "a") as log:
    log.write(json.dumps([os.getpid(), *arguments]) + "\\n")
if MODE == "hang" or MODE == "hang-net" and task == "net":
    time.sleep(600)
if MODE == "slow":
    time.sleep(1.5)
if MODE == "flood":
    while True:
        sys.stdout.write("x" * 65536)
if MODE == "greedy":
    held = bytearray(300 * 1024 * 1024)
    held[::1024] = b"x" * len(held[::1024])
    time.sleep(600)
if MODE == "refuse":
    print(json.dumps({{"error": "expected '(' (byte 0)"}}))
    sys.exit(1)
if MODE in ("cut", "nan", "other"):
    print({{"cut": '{{"classes": [', "nan": '{{"classes": NaN}}', "other": '{{"classes": 7}}'}}[MODE])
    sys.exit(0)
if task == "overview":
    project = json.loads(pathlib.Path(board).with_suffix(".kicad_pro").read_text())["net_settings"]["netclass_assignments"]
    ohm = 50.0 if "--formula" in rest else 51.0
    print(json.dumps({{"classes": [{{"class": name, "rough_formula_mm": 0, "worst": [{{"net": net, "z_mean": ohm}}]}}
                                 for net, (name,) in project.items()]}}))
else:
    print(json.dumps({{"net": rest[0], "differential": False, "mixed_mode": None, "impedance": {{"mean": 50.0}},
                      "accuracy": {{"impedance": {{"uncertainty_pct": 2}}}}, "via_details": [],
                      "crosstalk": {{"aggressors": [{{"net": "B", "next": 0.05, "fext": 0.01, "parallel_mm": 4, "gap_min_mm": 0.2}}]}}}}))
"""


class Stub:
    """A `node` whose behaviour is chosen by mode, with a file that passes for the released kisi."""

    def __init__(self, directory: Path):
        self.directory = directory
        self.log = directory / "starts"
        self.program = directory / "kisi.mjs"
        self.program.write_text("// stand-in\n")
        self.digest = kisi.digest(self.program)

    def node(self, mode: str = "complete") -> str:
        path = self.directory / f"node-{mode}"
        path.write_text(NODE.format(python=sys.executable, mode=mode, log=str(self.log)))
        path.chmod(0o755)
        return str(path)


def start_service(volume: Path, qemu: Path, stub: Stub, mode: str = "complete", seconds: float = 60) -> subprocess.Popen:
    """The real service as a process, with a stand-in QEMU, a stand-in kisi and a time limit for it."""
    code = ("import sys; from tracecad.firmware import emulator_service, kisi; "
            "qemu, kisi.NODE, kisi.SHA256, seconds = sys.argv[1:]; sys.argv[1:] = []; emulator_service.BINARY = qemu; "
            "kisi.Limits.__init__.__defaults__ = (float(seconds), 200 * 2**20, 6 * 2**20, 15 * 2**20); "
            "sys.exit(emulator_service.main())")
    process = subprocess.Popen(
        [sys.executable, "-c", code, str(qemu), stub.node(mode), stub.digest, str(seconds)],
        env={**os.environ, "PYTHONPATH": str(ROOT), "TRACE_EMULATOR_DIR": str(volume), "TRACE_KISI": str(stub.program)},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = time.monotonic() + 10
    while check(volume) != 0 and time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError(process.stderr.read().decode())
        time.sleep(0.02)
    return process
