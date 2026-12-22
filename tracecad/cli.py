"""Trace workstation and single-host service entry points."""

import argparse
import json
import os
import re
from pathlib import Path

from .jobs import Jobs
from .store import Store

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ("led-circuit", "garage-controller")


def example(name: str) -> dict:
    if name not in EXAMPLES:
        raise ValueError("unknown example")
    bundled = Path(__file__).parent / "examples"
    directory = (bundled if bundled.is_dir() else ROOT / "examples") / name
    data = json.loads((directory / "design.json").read_text())
    if name == "garage-controller":
        for block in ("power", "usb"):
            fragment = json.loads((directory / f"{block}.json").read_text())
            for key in ("components", "notes"):
                data[key].extend(fragment[key])
        layout = json.loads((directory / "layout.json").read_text())
        data["routing"] = json.loads((directory / "routing.json").read_text())
        parts = {part["ref"]: part for part in data["components"]}
        for ref, part in parts.items():
            part["x"], part["y"] = layout["positions"][ref]
            part["rotation"] = layout["rotation"].get(ref, 0)
        for footprint, refs in layout["packages"].items():
            for ref in refs:
                parts[ref]["footprint"] = footprint
        data["notes"].extend(layout["notes"])
        data["constraints"]["assembly_references_only"] = True
        data["autoroute"] = True
    return data


def configure_kicad() -> None:
    contents = Path("/Applications/KiCad/KiCad.app/Contents")
    cli = Path(os.getenv("KICAD_CLI", contents / "MacOS/kicad-cli"))
    if cli.is_file():
        os.environ.setdefault("KICAD_CLI", str(cli.resolve()))
    for directory in (cli.parent.parent / "SharedSupport", Path("/usr/share/kicad")):
        if (directory / "footprints").is_dir():
            os.environ.setdefault("KICAD10_FOOTPRINT_DIR", str(directory / "footprints"))
            os.environ.setdefault("KICAD10_3DMODEL_DIR", str(directory / "3dmodels"))
            break


def _source_commit(value: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{40}", value):
        raise argparse.ArgumentTypeError("must be 40 lower-case hex digits")
    return value


def seed(store: Store) -> None:
    existing = {item["name"] for item in store.list()}
    for name in EXAMPLES:
        if name in existing:
            continue
        result = store.save(example(name), None)
        job = Jobs(store).submit(name, result["revision"], "preview")
        print(name, result["revision"], "preview", job["id"])


def main() -> None:
    parser = argparse.ArgumentParser(prog="tracecad")
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("mcp", "demo", "worker"):
        commands.add_parser(command)
    serve = commands.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8300)
    load = commands.add_parser("import")
    load.add_argument("design", type=Path)
    load.add_argument("--expected", help="Current revision for updating an existing design")
    bench = commands.add_parser("lab", help="Inspect a circuit or run a revision-bound simulation")
    bench.add_argument("name")
    bench.add_argument("--revision", help="Defaults to the current revision")
    bench.add_argument("--settings", help="JSON settings to run; omit to list defaults and models")
    bench.add_argument("--pin-trace", metavar="SHA256", help="Drive the run from a stored pin trace; needs --settings")
    esp32 = commands.add_parser("esp32", help="Firmware emulation evidence")
    esp32_commands = esp32.add_subparsers(dest="esp32_command", required=True)
    accept_parser = esp32_commands.add_parser("accept", help="Run the emulator three times and store pulse evidence")
    accept_parser.add_argument("--project", required=True)
    accept_parser.add_argument("--fixture-build", type=Path, required=True)
    accept_parser.add_argument("--fixture-sources", type=Path, required=True)
    accept_parser.add_argument("--source-commit", type=_source_commit, required=True)
    accept_parser.add_argument("--image", required=True)
    accept_parser.add_argument("--qemu", type=Path, default=Path("tools/esp32/qemu"))
    accept_parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    configure_kicad()
    store = Store(Path(os.environ.get("TRACE_HOME", ".trace")).resolve())
    match args.command:
        case "lab":
            from .lab import Run, inspect_lab, run_lab
            from .lab_stimulus import stimulus_for

            if args.pin_trace is not None and args.settings is None:
                parser.error("--pin-trace requires --settings")
            try:
                result = inspect_lab(store, args.name, args.revision)
                if args.settings is not None:
                    request = Run(revision=result["revision"], settings=json.loads(args.settings))
                    stimulus = None if args.pin_trace is None else stimulus_for(store, args.name, args.pin_trace)
                    result = run_lab(store, args.name, request, stimulus)
            except (ValueError, RuntimeError, FileNotFoundError) as error:
                parser.error(str(error))
            print(json.dumps(result, allow_nan=False))
        case "esp32":
            from .esp32 import accept as firmware

            fixture = firmware.Fixture(build=args.fixture_build, sources=args.fixture_sources,
                                       source_commit=args.source_commit)
            try:
                result = firmware.accept_pulses(store, args.project, fixture, image=args.image,
                                                qemu=args.qemu, runs=args.runs)
            except ValueError as error:
                parser.error(str(error))
            except Exception as error:  # noqa: BLE001 - unexpected failures exit 2, never as a blocked gate
                parser.error(type(error).__name__)
            print(json.dumps({
                "record_sha256": result.record_sha256,
                "stored": result.stored,
                "gate": {"gate": result.gate.gate, "passed": result.gate.passed,
                         "blockers": result.gate.blockers, "steered": result.gate.steered},
                "scenarios": [{"id": item.id, "passed": item.passed} for item in result.scenarios],
                "outcomes": result.outcomes,
                "not_evidence_for": result.gate.not_evidence_for,
                "source_commit_verified": result.source_commit_verified,
            }, allow_nan=False))
            raise SystemExit(0 if result.gate.passed else 1)
        case "demo":
            seed(store)
        case "import":
            result = store.save(json.loads(args.design.read_text()), args.expected)
            print(result["revision"])
        case "mcp":
            from .mcp_server import create_server

            create_server(store).run(transport="stdio")
        case "worker":
            Jobs(store).work()
        case "serve":
            token = os.getenv("TRACE_TOKEN") or None
            token_file = os.getenv("TRACE_TOKEN_FILE")
            if token_file:
                if token:
                    parser.error("Set only one of TRACE_TOKEN and TRACE_TOKEN_FILE")
                try:
                    token = Path(token_file).read_text().strip() or None
                except OSError as error:
                    parser.error(f"Cannot read TRACE_TOKEN_FILE: {error}")
            if args.host not in {"127.0.0.1", "::1"} and (not token or len(token.strip()) < 32):
                parser.error("Non-loopback listeners require a TRACE_TOKEN of at least 32 characters")
            import uvicorn

            from .api import create_app

            uvicorn.run(create_app(store, token), host=args.host, port=args.port, proxy_headers=False)
