"""Trace workstation and single-host service entry points."""

import argparse
import getpass
import json
import os
from pathlib import Path

from .jobs import Jobs
from .store import Store

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ("led-circuit", "garage-controller")
EXAMPLE_FIXTURES = (*EXAMPLES, "amplifier")
MODEL_PAYLOAD_BYTES = 64 * 1024


def example(name: str) -> dict:
    if name not in EXAMPLE_FIXTURES:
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
    accounts = commands.add_parser("accounts")
    account_commands = accounts.add_subparsers(dest="account_command", required=True)
    account_commands.add_parser("migrate")
    bootstrap = account_commands.add_parser("bootstrap")
    bootstrap.add_argument("email")
    bootstrap.add_argument("--name")
    recover = account_commands.add_parser("recover")
    recover.add_argument("email")
    adopt = account_commands.add_parser("adopt")
    adopt.add_argument("email")
    adopt.add_argument("project")
    load = commands.add_parser("import")
    load.add_argument("design", type=Path)
    load.add_argument("--expected", help="Current revision for updating an existing design")
    bench = commands.add_parser("lab", help="Inspect a circuit or run a revision-bound simulation")
    bench.add_argument("name")
    bench.add_argument("--revision", help="Defaults to the current revision")
    bench.add_argument("--settings", help="JSON settings to run; omit to list defaults and models")
    model = commands.add_parser("model-import", help="Import a local model from an explicit JSON payload file")
    model.add_argument("payload", type=Path)
    args = parser.parse_args()
    configure_kicad()
    store = Store(Path(os.environ.get("TRACE_HOME", ".trace")).resolve())
    match args.command:
        case "accounts":
            db = identity_database(parser)
            if not db:
                parser.error("accounts requires TRACE_IDENTITY_DB or TRACE_IDENTITY_DB_FILE")
            if args.account_command == "migrate":
                from .identity.db import migrate

                migrate(db)
            elif args.account_command == "bootstrap":
                from .identity.auth import bootstrap

                password = getpass.getpass("Password: ")
                if password != getpass.getpass("Confirm password: "):
                    parser.error("Passwords do not match")
                bootstrap(db, args.email, password, args.name or args.email)
            elif args.account_command == "recover":
                from .identity.auth import recover

                token = recover(db, args.email)
                print(f"{os.getenv('TRACE_PUBLIC_URL', 'http://localhost:8300').rstrip('/')}/#/reset/{token}")
            else:
                from .identity.projects import adopt

                adopt(db, store, args.project, args.email)
        case "lab":
            from .lab import Run, inspect_lab, run_lab

            try:
                result = inspect_lab(store, args.name, args.revision)
                if args.settings is not None:
                    request = Run(revision=result["revision"], settings=json.loads(args.settings))
                    result = run_lab(store, args.name, request)
            except (ValueError, RuntimeError, FileNotFoundError) as error:
                parser.error(str(error))
            print(json.dumps(result, allow_nan=False))
        case "model-import":
            from .sim import models

            try:
                if args.payload.stat().st_size > MODEL_PAYLOAD_BYTES:
                    parser.error("model payload is too large")
                manifest = models.import_model(json.loads(args.payload.read_text(encoding="utf-8")))
            except (OSError, ValueError) as error:
                parser.error(str(error))
            summary = {key: manifest[key] for key in ("id", "digest", "kind", "verified", "private") if key in manifest}
            print(json.dumps(summary, allow_nan=False))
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
            db = identity_database(parser)
            token = os.getenv("TRACE_TOKEN") or None
            token_file = os.getenv("TRACE_TOKEN_FILE")
            if db and (token or token_file):
                parser.error("Accounts mode cannot use TRACE_TOKEN or TRACE_TOKEN_FILE")
            if args.host not in {"127.0.0.1", "::1"} and not db:
                parser.error("Non-loopback listeners require TRACE_IDENTITY_DB")
            if token_file:
                if token:
                    parser.error("Set only one of TRACE_TOKEN and TRACE_TOKEN_FILE")
                try:
                    token = Path(token_file).read_text().strip() or None
                except OSError as error:
                    parser.error(f"Cannot read TRACE_TOKEN_FILE: {error}")
            import uvicorn

            from .api import create_app

            app = create_app(store, token, identity_db=db) if db else create_app(store, token)
            uvicorn.run(app, host=args.host, port=args.port, proxy_headers=False)


def identity_database(parser: argparse.ArgumentParser) -> str | None:
    db = os.getenv("TRACE_IDENTITY_DB") or None
    db_file = os.getenv("TRACE_IDENTITY_DB_FILE")
    if db_file:
        if db:
            parser.error("Set only one of TRACE_IDENTITY_DB and TRACE_IDENTITY_DB_FILE")
        try:
            db = Path(db_file).read_text().strip()
        except OSError as error:
            parser.error(f"Cannot read TRACE_IDENTITY_DB_FILE: {error}")
        if not db:
            parser.error("TRACE_IDENTITY_DB_FILE is empty")
    return db
