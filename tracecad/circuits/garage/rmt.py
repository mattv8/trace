"""Offline capture of relay waveforms from the adjacent firmware checkout."""

import argparse
import hashlib
import json
import math
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from .firmware import CHANNEL_PIN

CAPTURE = Path(__file__).with_name("rmt_capture.json")
HOST = Path(__file__).resolve().parents[3] / "firmware" / "rmt_host"
PINS = dict(CHANNEL_PIN)
SOURCES = ("relay_controller.cpp", "relay_controller.h", "pulse_state.h")


def validate(capture: dict) -> dict[str, float]:
    outputs = capture["outputs"]
    if set(outputs) != set(PINS):
        raise ValueError("unexpected capture outputs")
    result = {}
    for name, pin in PINS.items():
        item = outputs[name]
        ticks, rate = item["high_ticks"], item["ticks_per_ms"]
        if (item["pin"] != pin or type(ticks) is not int or type(rate) is not int
                or ticks <= 0 or rate <= 0 or not math.isfinite(ticks / rate)
                or ticks / rate > 10000):
            raise ValueError(f"invalid capture for {name}")
        result[name] = ticks / rate
    return result


def pulses() -> dict[str, float]:
    return validate(json.loads(CAPTURE.read_text()))


def capture(firmware: Path, build_dir: Path) -> dict:
    source = firmware / "src" / "control"
    hashes = {name: hashlib.sha256((source / name).read_bytes()).hexdigest() for name in SOURCES}
    executable = build_dir / "relay_capture"
    subprocess.run(
        ["c++", "-std=c++17", "-I", str(HOST), "-I", str(source),
         str(HOST / "capture.cpp"), str(source / "relay_controller.cpp"), "-o", str(executable)],
        check=True,
    )
    outputs = json.loads(subprocess.check_output([str(executable)], text=True))
    result = {"captured_at": datetime.now(UTC).isoformat(), "source_sha256": hashes, "outputs": outputs}
    validate(result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m tracecad.circuits.garage.rmt", description=__doc__)
    parser.add_argument("firmware", type=Path, help="local garage-door-opener checkout")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        result = capture(args.firmware, Path(directory))
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
