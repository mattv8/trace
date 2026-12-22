"""Check every downloaded wheel against the firmware's CI pins, or on arm64 the tool's own pins.

Exit status 1 when any wheel is not pinned, or when no wheel was downloaded.
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pins


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel_dir", type=Path)
    parser.add_argument("--arch", required=True, choices=("arm64", "amd64"))
    parser.add_argument("--pins", type=Path, action="append", required=True)
    parser.add_argument("--tool-lock", type=Path, required=True)
    parser.add_argument("--provenance-out", type=Path, required=True)
    args = parser.parse_args()

    firmware_pins: dict[tuple[str, str], str] = {}
    for path in args.pins:
        firmware_pins.update(pins.parse_pins(path.read_text(encoding="utf-8")))
    tool = json.loads(args.tool_lock.read_text(encoding="utf-8"))
    tool_wheels = {wheel["file"]: wheel["sha256"] for wheel in tool.get("wheels", [])}

    wheels = sorted(args.wheel_dir.glob("*.whl"))
    problems = [] if wheels else ["no wheels were downloaded"]
    provenance = []
    for wheel in wheels:
        digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
        source = pins.wheel_source(wheel.name, digest, firmware_pins, args.arch, tool_wheels)
        print(f"{digest}  {wheel.name}  {source or 'REFUSED'}")
        if source is None:
            problems.append(f"{wheel.name}: sha256 {digest} is not pinned")
        else:
            provenance.append({"file": wheel.name, "sha256": digest, "source": source})
    args.provenance_out.write_text(json.dumps(provenance, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
