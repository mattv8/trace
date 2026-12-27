"""Run trusted, locally built controller fixtures; never upload untrusted firmware."""

import argparse
import json
import tempfile
from pathlib import Path

from tracecad.circuits.garage.controller import controller_report
from tracecad.lab_firmware import (
    OUTPUT_LIMIT,
    _bootloader_entry_line,
    _collect_output,
    make_flash,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True, type=Path)
    parser.add_argument("--build", required=True, type=Path)
    parser.add_argument("--target", required=True, choices=("native-rmt", "timed-fake-rmt"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="trace-esp32-guest-") as directory:
        flash = Path(directory) / "flash.bin"
        make_flash(
            flash, *(args.build / name for name in ("bootloader.bin", "partitions.bin", "firmware.bin")),
            flash_profile="esp32-issi-16m",
        )
        boot_entry = _bootloader_entry_line(flash)
        output, termination, _ = _collect_output(args.qemu, flash, 18)
        report = controller_report(output, args.target)
        report["bootloader_marker"] = boot_entry in output.splitlines()
        report["application_marker"] = b"app_main" in output.lower()
        report["termination"] = termination
        if len(output) > OUTPUT_LIMIT:
            report["pass"] = False
        print(json.dumps(report))
        raise SystemExit(0 if report["pass"] else 1)


if __name__ == "__main__":
    main()
