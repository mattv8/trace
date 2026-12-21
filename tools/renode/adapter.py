"""Run trusted local STM32F4 firmware using a bounded Renode simulation."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import signal
import subprocess
import tempfile
import uuid
from pathlib import Path

IMAGE = "antmicro/renode:1.16.1"
MAX_DURATION_MS = 1000
TIMEOUT_SECONDS = 60
EVENT = re.compile(r"^TRACE_GPIO ([0-9.]+) 5 ([01])$")


def parse_events(output: str) -> list[dict]:
    events = []
    for line in output.splitlines():
        match = EVENT.fullmatch(line.strip())
        if match:
            events.append({"time_ms": float(match[1]), "pin": "PA5", "level": int(match[2])})
    return events


def run(firmware: Path, duration_ms: float, renode_native: Path | None = None) -> dict:
    if not math.isfinite(duration_ms) or not 0 < duration_ms <= MAX_DURATION_MS:
        raise ValueError(f"duration must be between 0 and {MAX_DURATION_MS} ms")
    if not firmware.is_file():
        raise ValueError("firmware must be a local file")
    if renode_native is not None and (
        not renode_native.is_absolute() or not renode_native.is_file() or not os.access(renode_native, os.X_OK)
    ):
        raise ValueError("native Renode must be an absolute path to a local executable")
    with tempfile.TemporaryDirectory(prefix=".trace-renode-", dir=Path.cwd()) as directory:
        scratch = Path(directory).resolve()
        scratch.chmod(0o700)
        shutil.copyfile(firmware, scratch / "firmware.elf")
        (scratch / "firmware.elf").chmod(0o600)
        shutil.copyfile(Path(__file__).with_name("capture.py"), scratch / "capture.py")
        shutil.copyfile(Path(__file__).with_name("stm32f4.repl"), scratch / "stm32f4.repl")
        asset_path = "" if renode_native else "/work/"
        (scratch / "run.resc").write_text(
            'mach create "trace"\n'
            f'machine LoadPlatformDescription @{asset_path}stm32f4.repl\n'
            f'sysbus LoadELF @{asset_path}firmware.elf\n'
            f'include @{asset_path}capture.py\n'
            f'emulation RunFor "{duration_ms / 1000:.9f}"\n'
            'python "print(\'TRACE_DONE\')"\n'
            'quit\n', encoding="utf-8"
        )
        if renode_native:
            command = [str(renode_native), "--disable-xwt", "--console", "run.resc"]
            with subprocess.Popen(
                command, cwd=scratch, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, start_new_session=True,
            ) as process:
                try:
                    stdout, stderr = process.communicate(timeout=TIMEOUT_SECONDS)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.communicate()
                    raise
            completed = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
        else:
            container = f"trace-renode-{uuid.uuid4().hex}"
            command = [
                "docker", "run", "--rm", "--name", container, "--pull", "never",
                "--user", f"{os.getuid()}:{os.getgid()}",
                "--env", "HOME=/tmp",
                "--platform", "linux/amd64", "--env", "DOTNET_EnableHWIntrinsic=0",
                "--env", "DOTNET_EnableAVX=0", "--network", "none", "--memory", "512m",
                "--cpus", "1", "--pids-limit", "256", "--mount",
                f"type=bind,src={scratch},dst=/work,readonly", IMAGE,
                "renode", "--disable-xwt", "--console", "/work/run.resc",
            ]
            try:
                completed = subprocess.run(command, capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=False)
            except subprocess.TimeoutExpired:
                subprocess.run(["docker", "rm", "-f", container], capture_output=True, timeout=10, check=False)
                raise
        if completed.returncode:
            raise RuntimeError(f"Renode failed: {completed.stdout}\n{completed.stderr}")
        if "TRACE_READY" not in completed.stdout or "TRACE_DONE" not in completed.stdout:
            raise RuntimeError(f"Renode capture did not complete: {completed.stdout} {completed.stderr}")
        if "TRACE_OVERFLOW" in completed.stdout:
            raise RuntimeError("Renode capture exceeded 10000 GPIO transitions")
        limitations = [
            "Only STM32F4 PA5 digital transitions are captured; timestamps have Renode scheduling granularity.",
            "This is a minimal platform, not a complete STM32F4 board or peripheral model.",
            "No analog behavior, board circuitry, real-time performance, or hardware validation is implied.",
            "Classic ESP32 and its RMT peripheral are not supported by this adapter.",
        ]
        if renode_native:
            limitations.append("Native execution has no Docker network, filesystem, or resource isolation.")
        return {
            "target": "STM32F4 GPIO PA5",
            "events": parse_events(completed.stdout),
            "limitations": limitations,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", type=Path, help="local trusted STM32F4 ELF")
    parser.add_argument("--duration-ms", type=float, default=10)
    parser.add_argument("--renode-native", type=Path, help="absolute path to a trusted local Renode executable")
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.firmware, args.duration_ms, args.renode_native)))
    except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"error: {error}\n")


if __name__ == "__main__":
    main()
