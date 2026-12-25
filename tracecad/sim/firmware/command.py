"""Command line of the closed loop, for `tracecad couple` and `python -m tracecad.sim.firmware.couple`."""

import argparse
import json
import tempfile
from collections.abc import Sequence
from pathlib import Path

_VERDICT = ("corner", "status", "assumes", "reasons", "inconclusive_from_s", "agreed_until_s", "events_sha256", "estimates",
            "refinement", "coverage", "variants", "unknown_states", "outside_range", "checks", "effort")


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """What to run on which circuit, apart from where the design comes from."""
    firmware = parser.add_mutually_exclusive_group(required=True)
    firmware.add_argument("--build", type=Path, help="PlatformIO build directory with the three binaries")
    firmware.add_argument("--flash", type=Path, help="assembled flash image of exactly the module's size")
    parser.add_argument("--image", required=True, help="local emulator image, for example trace-emulator:local")
    parser.add_argument("--coupling", help="declared coupling to run; default: the first one")
    parser.add_argument("--corner", action="append", help="bench corner to run; repeat it for more; default: all")
    parser.add_argument("--work", type=Path, help="private directory that Docker can mount; default: a temporary one")
    parser.add_argument("--report", type=Path, help="write the complete report to this file")
    parser.add_argument("--solvers", type=int, help="how many circuit solutions or emulator runs may run at the same time; it changes no result")


def run(design: dict, args: argparse.Namespace) -> int:
    """Run a declared coupling with real firmware and print its verdict.

    The result is 0 only if every loop is closed and verified and every check passes.
    """
    report = _coupled(design, args)
    if args.report:
        args.report.write_text(json.dumps(report, indent=1) + "\n")
    print(json.dumps(_verdict(report), indent=1))
    checks = {check["status"] for corner in report["corners"] for check in corner["checks"]}
    return 0 if report["status"] == "closed" and checks <= {"pass"} else 1


def _coupled(design: dict, args: argparse.Namespace) -> dict:
    # Loading the solver and the emulator would slow down every other command of tracecad.
    from .circuit import BenchCircuit, select
    from .couple import corner_names, couple
    from .coupling_contracts import Coupling
    from .esp32 import Esp32Firmware, Esp32Guest, assemble_flash, check_mapping

    declared = select(design, args.coupling)
    if args.solvers is not None:
        declared["budget"] = {**declared.get("budget", {}), "solvers": args.solvers}
    coupling = Coupling.model_validate(declared).model_dump(exclude_none=True)
    check_mapping(design, coupling)
    flash = args.flash.read_bytes() if args.flash else assemble_flash(args.build, coupling["target"])
    with tempfile.TemporaryDirectory(prefix="trace-couple-") as temporary:
        firmware = Esp32Firmware(flash, coupling["target"], image=args.image, work=(args.work or Path(temporary)).resolve(),
                                 fault=coupling.get("fault"), prior_run_s=coupling.get("prior_run_s"))
        corners = args.corner or corner_names(design, coupling)
        guest = Esp32Guest(firmware, coupling, BenchCircuit(design, coupling, corners[0]).horizon_s)
        return couple(design, guest, coupling_id=coupling["id"], corners=corners)


def _assumed(item: dict) -> str:
    also = "".join(f", {text}" for text in item["answers"])
    return (f"{item['text']} (from {item['from_s']:.6g} s, at most {item['longest_s'] * 1e6:.4g} µs, down to {item['lowest_v']:.4g} V{also}; "
            f"declared reason: {item['reason']})")


def in_one_line(corner: dict) -> str:
    """The verdict of one corner with everything it takes from the declaration."""
    assumed = " and that ".join(map(_assumed, corner.get("assumes", [])))
    return f"{corner['corner']}: {corner['status']}{f', assuming that {assumed}' if assumed else ''}"


def _verdict(report: dict) -> dict:
    """The report without its event lists."""
    return {"result": [in_one_line(corner) for corner in report["corners"]],
            **{key: value for key, value in report.items() if key != "corners"},
            "corners": [{key: corner[key] for key in _VERDICT if key in corner} for corner in report["corners"]]}


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tracecad.sim.firmware.couple", description=(
        "Run trusted ESP32 firmware in closed loop with a declared circuit, and verify the result."))
    parser.add_argument("design", type=Path, help="design JSON with simulation_spec.couplings")
    add_arguments(parser)
    args = parser.parse_args(arguments)
    try:
        return run(json.loads(args.design.read_text()), args)
    except (OSError, ValueError) as error:
        parser.error(str(error))
