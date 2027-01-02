import os
import shutil
import struct
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from firmware.stm32_guest.lab_stm32f4.build import build
from tools.renode.stm32_lab_tap import (
    REVIEWED_GPIOS,
    apply_bsrr,
    parse_lab_script,
    resolve_pin_state,
)
from tracecad.firmware.execution import RunFolder, open_directory
from tracecad.firmware.models import Scenario
from tracecad.firmware.recorder import Recorder

IMAGE = os.environ.get("TRACE_RENODE_IMAGE") or os.environ.get("TRACE_EMULATOR_IMAGE") or "trace:local"


def test_reviewed_gpios():
    assert REVIEWED_GPIOS == tuple(
        list(range(27)) + list(range(28, 32)) + list(range(45, 48)) + [112, 113]
    )
    assert len(REVIEWED_GPIOS) == 36


def test_bsrr_set_takes_precedence():
    bsrr = (1 << 21) | (1 << 5)
    assert apply_bsrr(1 << 5, bsrr) == 1 << 5
    assert apply_bsrr(0, bsrr) == 1 << 5


@pytest.mark.parametrize("pull,expected", list(enumerate(("N", "U", "D", "X"))))
def test_input_pulls(pull, expected):
    assert resolve_pin_state(5, 0, 0, pull << 10, 0, 0, 0) == ("Z", expected, "gpio")


@pytest.mark.parametrize(
    "open_drain,high,expected", [(0, 0, "L"), (0, 1, "H"), (1, 0, "L"), (1, 1, "Z")]
)
def test_output(open_drain, high, expected):
    assert resolve_pin_state(5, 1 << 10, open_drain << 5, 0, high << 5, 0, 0) == (
        expected, "N", "gpio"
    )


def test_alternate_functions():
    assert resolve_pin_state(9, 2 << 18, 0, 0, 0, 0, 7 << 4) == ("Z", "N", "gpio")
    assert resolve_pin_state(9, 2 << 18, 0, 0, 0, 0, 6 << 4) == ("X", "N", "unknown")


def test_parse_lab_script():
    assert parse_lab_script("P 5 1\nI 9 5 0\nI 3 2 1\n", 10) == (
        {5: 1}, [(3, 2, 1), (9, 5, 0)]
    )
    with pytest.raises(ValueError):
        parse_lab_script("I 10 5 0", 10)


@pytest.fixture
def run_dir():
    if not shutil.which("docker") or subprocess.run(
        ["docker", "image", "inspect", IMAGE], capture_output=True, check=False
    ).returncode:
        pytest.skip(f"{IMAGE} image unavailable")
    with tempfile.TemporaryDirectory(prefix=".trace-renode-", dir=Path.cwd()) as directory:
        path = Path(directory).resolve()
        path.chmod(0o700)
        yield path


def run_renode(run_dir, end_ns, timeout=120, while_running=None):
    tools_dir = Path(__file__).resolve().parent
    command = [
            "docker", "run", "--rm", "-i", "--network", "none", "--memory", "512m",
            "--user", f"{os.getuid()}:{os.getgid()}",
            "--cidfile", str(run_dir / "container.cid"),
            "-v", f"{run_dir}:/run",
            "-v", f"{tools_dir}:/tap:ro",
            "-e", "HOME=/tmp",
            "-e", "TRACE_RUN_ROOT=/run",
            "-e", f"TRACE_END_NS={end_ns}",
            "-e", "TRACE_CLOCK_PATH=/run/lab.clock",
            "-e", "TRACE_REPL_PATH=/tap/stm32f411ceu6.repl",
            "--entrypoint", "/opt/renode/renode", IMAGE,
            "--disable-xwt", "--console", "-e", "include @/tap/stm32_lab_tap.py",
        ]
    with (run_dir / "stdout").open("w+b") as stdout, (run_dir / "stderr").open("w+b") as stderr:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr)
        try:
            if while_running is not None:
                while_running(process)
            process.wait(timeout=timeout)
        except BaseException:
            process.kill()
            process.wait()
            cidfile = run_dir / "container.cid"
            if cidfile.exists():
                subprocess.run(["docker", "rm", "-f", cidfile.read_text().strip()],
                               capture_output=True, check=False)
            raise
        finally:
            process.stdin.close()
        stdout.seek(0)
        stderr.seek(0)
        return subprocess.CompletedProcess(command, process.returncode, stdout.read(), stderr.read())


def test_recorder_polls_while_renode_is_running(tmp_path, run_dir):
    _, binary = build(tmp_path)
    (run_dir / "flash.bin").write_bytes(binary.read_bytes())
    (run_dir / "lab.script").write_text("P 16 0\n")
    end_ns = 14_000_000_000
    scenario = Scenario(id="stm32", end_ns=end_ns, pulls={"16": 0})
    with open_directory(run_dir) as descriptor:
        stage = RunFolder(descriptor, run_dir)
        recorder = Recorder(stage, scenario, {5, 16}, evidence=True, profile="renode-stm32f4")
        partial = []

        def poll_running(process):
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline and process.poll() is None:
                clock = stage.clock()
                if clock is not None and 0 < clock < end_ns:
                    events, _ = recorder.poll()
                    partial.extend(events)
                    if events:
                        return
                time.sleep(0.001)
            pytest.fail("Renode did not provide partial events while running")

        result = run_renode(run_dir, end_ns, while_running=poll_running)
        assert result.returncode == 0, result.stderr.decode(errors="replace")
        assert partial
        list(recorder.finish(partial=False))
        assert recorder.c6_evidence["terminal_ns"] == end_ns


def test_renode_firmware_lab(tmp_path, run_dir):
    _, binary = build(tmp_path)
    (run_dir / "flash.bin").write_bytes(binary.read_bytes())
    (run_dir / "lab.script").write_text("P 16 0\nI 500000000 16 1\nI 700000000 16 0\n")
    result = run_renode(run_dir, 1_000_000_000)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert b"trace-end-ns reached 1000000000" in result.stderr
    assert (run_dir / "tap.txt").stat().st_uid == os.getuid()
    assert os.access(run_dir / "tap.txt", os.W_OK)
    uart = (run_dir / "uart.log").read_bytes()
    for line in (b"STM32F4 APP READY\n", b"STM32F4 PA5 HIGH\n", b"STM32F4 PA5 LOW\n"):
        assert line in uart
    events = (run_dir / "lab.events").read_text().splitlines()
    assert "I 0 16 0" in events
    assert any(line.startswith("B ") for line in events)
    assert "I 500000000 16 1" in events
    assert "I 700000000 16 0" in events
    assert bytes(int(line.split()[2]) for line in events if line.startswith("T ")) == uart
    tap = (run_dir / "tap.txt").read_bytes()
    assert events[-1] == f"E 1000000000 {len(tap)} {len(uart)}"
    assert struct.unpack("<Q", (run_dir / "lab.clock").read_bytes())[0] == 1_000_000_000
    states = [line.split() for line in tap.decode().splitlines() if line.startswith("P ")]
    jtag_pulls = {"13": "U", "14": "D", "15": "U", "19": "N", "20": "U"}
    assert all(
        row[3:6] == ["Z", jtag_pulls[row[2]], "reset"]
        for row in states if row[2] in jtag_pulls
    )
    assert any(row[2:4] == ["5", "H"] and 500_000_000 <= int(row[1]) < 600_000_000 for row in states)
    assert any(row[2:4] == ["5", "L"] and 700_000_000 <= int(row[1]) < 800_000_000 for row in states)
    scenario = Scenario(
        id="stm32", end_ns=1_000_000_000, pulls={"16": 0},
        inputs=[{"at_ns": 500_000_000, "gpio": 16, "level": 1},
                {"at_ns": 700_000_000, "gpio": 16, "level": 0}],
    )
    with open_directory(run_dir) as descriptor:
        recorder = Recorder(RunFolder(descriptor, run_dir), scenario, {5, 16},
                            evidence=True, profile="renode-stm32f4")
        list(recorder.finish(partial=False))
    app_ns = int(next(line.split()[1] for line in events if line.startswith("B ")))
    assert recorder.c6_evidence == {"app_ns": app_ns, "terminal_ns": 1_000_000_000}


def test_renode_software_reset(run_dir):
    image = struct.pack(
        "<IIHHHHHHHHII", 0x20020000, 0x08000009,
        0x22C8, 0x3A01, 0xD1FD, 0x4802, 0x4902, 0x6001, 0xE7FE, 0,
        0xE000ED0C, 0x05FA0004
    )
    (run_dir / "flash.bin").write_bytes(image)
    (run_dir / "lab.script").write_text("")
    result = run_renode(run_dir, 100_000)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    tap = (run_dir / "tap.txt").read_text().splitlines()
    events = (run_dir / "lab.events").read_text().splitlines()
    assert any(line.startswith("R ") and line.endswith(" f 3 3") for line in tap), (
        result.stdout.decode(errors="replace"), tap, events
    )
    assert sum(line.startswith("B ") for line in events) >= 2
    reset_time = next(int(line.split()[1]) for line in tap if line.endswith(" f 3 3"))
    boot_times = [int(line.split()[1]) for line in events if line.startswith("B ")]
    assert boot_times[0] < reset_time <= boot_times[1] < 100_000


def test_renode_release_reset_throughput(tmp_path, run_dir):
    _, binary = build(tmp_path)
    (run_dir / "flash.bin").write_bytes(binary.read_bytes())
    (run_dir / "lab.script").write_text("P 16 0\nI 10000000000 16 1\n")
    start = time.monotonic()
    result = run_renode(run_dir, 14_000_000_000)
    elapsed = time.monotonic() - start
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert elapsed < 25, f"14 seconds simulated took {elapsed:.2f} seconds"
    uart = (run_dir / "uart.log").read_bytes()
    assert b"STM32F4 PA5 RELEASED\n" in uart
    reset = uart.index(b"STM32F4 SOFTWARE RESET\n")
    assert uart.index(b"STM32F4 APP READY\n", reset) > reset
    tap = (run_dir / "tap.txt").read_text().splitlines()
    assert any(line.split()[2:4] == ["5", "Z"] for line in tap if line.startswith("P "))
    assert any(line.startswith("R ") and line.endswith(" f 3 3") for line in tap)
    events = (run_dir / "lab.events").read_text().splitlines()
    assert sum(line.startswith("B ") for line in events) >= 2
