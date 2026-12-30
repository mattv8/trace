"""Trace workstation and single-host service entry points."""

import argparse
import contextlib
import getpass
import json
import logging
import os
import re
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import httpx

from .jobs import Jobs
from .logs import RequestIdMiddleware, configure_logging
from .own_code import module_command
from .sim.firmware.command import add_arguments as add_coupling_arguments
from .sim.firmware.command import run as run_coupling
from .sim.study.command import add_design_arguments as add_study_arguments
from .sim.study.command import run as run_study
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
    from .circuits import registry

    model = next((model for model in registry.CIRCUIT_MODELS if model.example == name), None)
    if model is not None and model.assemble is not None:
        return model.assemble(directory)
    return json.loads((directory / "design.json").read_text())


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


logger = logging.getLogger("tracecad.cli")
PROGRESS_SECONDS = 1.0
CANCEL_SECONDS = 30  # For the solver to end and its files to go. It takes well below one second.
TERMINATION_SIGNALS = (signal.SIGTERM, signal.SIGHUP)


def _exit_on_termination(signum: int, frame) -> None:
    """A termination signal becomes SystemExit, so the launcher's teardown runs before the process ends."""
    raise SystemExit(128 + signum)


class FirmwareChild:
    """The stack's firmware worker, as a child process of `tracecad worker`; it never ends the parent."""

    command = module_command("tracecad.firmware.worker", "--origin", "hosted", "--backend", "service")
    first_delay = 1
    max_delay = 30
    stable_seconds = 60

    def __init__(self):
        self.process = None
        self.started = 0.0
        self.delay = self.first_delay
        self.not_before = 0.0

    def check(self) -> None:
        """Keep the child running; after a stop, restart it after a delay that doubles from 1 s to 30 s."""
        now = time.monotonic()
        if self.process is not None:
            if self.process.poll() is None:
                if now - self.started >= self.stable_seconds:
                    self.delay = self.first_delay
                return
            self.process = None
            self.not_before = now + self.delay
            self.delay = min(self.delay * 2, self.max_delay)
            logger.warning("Firmware worker stopped; it will restart")
        if now >= self.not_before:
            try:
                self.process = subprocess.Popen(self.command)
            except OSError as error:
                self.not_before = now + self.delay
                self.delay = min(self.delay * 2, self.max_delay)
                logger.warning("Firmware worker not started: %s", type(error).__name__)
                return
            self.started = now

    def stop(self) -> None:
        process, self.process = self.process, None
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2)


def _has_emulators() -> bool:
    """Ends the process with one sentence when TRACE_EMULATORS is no number."""
    if not os.environ.get("TRACE_EMULATOR_DIR"):
        return False
    from .firmware.execution import MOST_EMULATORS, emulator_count, service_places

    try:
        has_emulators, count = bool(service_places()), emulator_count()
    except ValueError as error:
        raise SystemExit(str(error)) from None
    if count is not None and count > MOST_EMULATORS:
        logger.warning("TRACE_EMULATORS in .env is %d. Trace uses %d, the most that it supports.", count, MOST_EMULATORS)
    if not has_emulators:
        logger.info("TRACE_EMULATORS in .env is 0. Firmware runs and impedance are switched off.")
    return has_emulators


def run_worker(store: Store) -> None:
    """KiCad jobs in this process, with field calculations beside them; the firmware worker runs as a supervised child
    when there are emulators."""
    from .field_jobs import lanes

    child = FirmwareChild() if _has_emulators() else None
    jobs = Jobs(store)
    previous = {signum: signal.signal(signum, _exit_on_termination) for signum in TERMINATION_SIGNALS}
    try:
        with lanes(store):
            jobs.work(tick=child.check if child else None)
    finally:
        if child is not None:
            child.stop()
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def run_cad_worker(store: Store) -> None:
    from .field_jobs import lanes

    previous = {signum: signal.signal(signum, _exit_on_termination) for signum in TERMINATION_SIGNALS}
    try:
        with lanes(store, impedance=False):
            Jobs(store).work()
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def _esp32(parser: argparse.ArgumentParser, store: Store, args: argparse.Namespace) -> None:
    """Run a local firmware acceptance command; exit 0 when the gate passed, 1 when blocked, 2 for a refusal."""
    from .esp32 import accept as firmware
    from .esp32 import accept_faults as fault_cases
    from .esp32 import accept_network as network

    try:
        if args.esp32_command == "accept-network":
            previous = {signum: signal.signal(signum, _exit_on_termination) for signum in TERMINATION_SIGNALS}
            try:
                result = network.accept_network(
                    store, args.project, suite_dir=args.suite, build=args.build, scenario_ids=args.scenarios,
                    image=args.image, qemu=args.qemu, source_commit=args.source_commit, runs=args.runs,
                    compose_file=args.compose_file)
            finally:
                for signum, handler in previous.items():
                    signal.signal(signum, handler)
        elif args.esp32_command == "accept-faults":
            fixture = firmware.Fixture(build=args.fixture_build, sources=args.fixture_sources,
                                       source_commit=args.source_commit)
            result = fault_cases.accept_faults(store, args.project, fixture, image=args.image, qemu=args.qemu,
                                               runs=args.runs, cases=args.cases)
        else:
            fixture = firmware.Fixture(build=args.fixture_build, sources=args.fixture_sources,
                                       source_commit=args.source_commit)
            result = firmware.accept_pulses(store, args.project, fixture, image=args.image,
                                            qemu=args.qemu, runs=args.runs)
    except ValueError as error:
        parser.error(str(error))
    except Exception as error:  # noqa: BLE001 - unexpected failures exit 2, never as a blocked gate
        parser.error(type(error).__name__)
    summary = {
        "record_sha256": result.record_sha256,
        "stored": result.stored,
        "gate": {"gate": result.gate.gate, "passed": result.gate.passed,
                 "blockers": result.gate.blockers, "steered": result.gate.steered},
        "scenarios": [{"id": item.id, "passed": item.passed} for item in result.scenarios],
        "outcomes": result.outcomes,
        "not_evidence_for": result.gate.not_evidence_for,
        "source_commit_verified": result.source_commit_verified,
        # Beside the claim: a verified fixture is never read as the production image at its commit.
        "subject_kind": result.subject_kind,
    }
    if args.esp32_command == "accept-network":
        summary["observations"] = result.observations
        summary["gate"]["label"] = result.gate.label
    if args.esp32_command == "accept-faults":
        summary["gate"]["closures"] = result.gate.closures
        if result.gate.diagnostic_cases:
            summary["gate"]["diagnostic_cases"] = result.gate.diagnostic_cases
            for scenario in summary["scenarios"]:
                if scenario["id"] in result.gate.diagnostic_cases:
                    scenario.update(passed=False, disposition="diagnostic")
    print(json.dumps(summary, allow_nan=False))
    raise SystemExit(0 if result.gate.passed else 1)


def _lab(parser: argparse.ArgumentParser, store: Store, args: argparse.Namespace) -> None:
    """Inspect a circuit, run it, or list, stop and limit the runs of its project. Exit 1 if a run goes on after --stop."""
    from . import lab_runs
    from .lab import inspect_lab
    from .lab_runs.answers import Unavailable
    from .lab_runs.run import OPEN_STATES

    if args.fault_case is not None and (args.pin_trace is None or args.settings is None):
        parser.error("--fault-case requires --pin-trace and --settings")
    if args.pin_trace is not None and args.settings is None:
        parser.error("--pin-trace requires --settings")
    if args.max_seconds is not None and args.settings is None:
        parser.error("--max-seconds requires --settings")
    try:
        if args.limit is not None:
            store.inspect(args.name)
            result = {"max_seconds": lab_runs.set_limit(store, args.name, args.limit)}
        elif args.runs or args.stop is not None:
            result = _lab_runs(store, args)
        elif args.settings is None:
            result = inspect_lab(store, args.name, args.revision)
        else:
            result = _simulate(store, args)
    except Unavailable as error:
        print(error, file=sys.stderr)
        raise SystemExit(1) from None
    except (ValueError, RuntimeError, FileNotFoundError) as error:
        parser.error(str(error))
    finally:
        lab_runs.runs_of(store).release()
    print(json.dumps(result, allow_nan=False))
    if args.stop is not None and result["run"]["state"] in OPEN_STATES:
        print("It has not stopped yet.", file=sys.stderr)
        raise SystemExit(1)


def _firmware(parser: argparse.ArgumentParser, store: Store, args: argparse.Namespace) -> None:
    from .firmware.command import run
    from .lab_runs.answers import Unavailable

    try:
        status = run(store, args)
    except Unavailable as error:
        print(error, file=sys.stderr)
        raise SystemExit(1) from None
    except (ValueError, RuntimeError, FileNotFoundError) as error:
        parser.error(str(error))
    raise SystemExit(status)


def _lab_runs(store: Store, args: argparse.Namespace) -> dict:
    import asyncio

    from .lab_runs import answers

    store.inspect(args.name)
    if args.runs:
        return answers.listing(store, args.name, with_private=True)
    return {"run": answers.described(asyncio.run(answers.stop(store, args.name, args.stop)))}


def _simulate(store: Store, args: argparse.Namespace) -> dict:
    """Run and wait for the end. Without a report: the reason on error output, and exit 1."""
    from . import lab, lab_runs
    from .lab_runs import answers
    from .lab_stimulus import fault_stimulus_for, stimulus_for

    settings = json.loads(args.settings, object_pairs_hook=_unique_settings if args.fault_case is not None else None)
    request = lab.Run(revision=store.inspect(args.name, args.revision)["revision"], settings=settings, max_seconds=args.max_seconds)
    fault = None if args.fault_case is None else fault_stimulus_for(store, args.name, args.pin_trace, scenario_id=args.fault_case)
    stimulus = None if args.pin_trace is None or fault is not None else stimulus_for(store, args.name, args.pin_trace)
    runs = lab_runs.runs_of(store)
    previous = {signum: signal.signal(signum, _exit_on_termination) for signum in TERMINATION_SIGNALS}
    run = runs.start(lab.order(store, args.name, request, stimulus, source="cli", fault_stimulus=fault))
    try:
        _wait_for_run(run, lambda: answers.described(runs.row(run)))
    except (KeyboardInterrupt, SystemExit):
        runs.stop(args.name, run.id)
        run.finished.result(timeout=CANCEL_SECONDS)
        if run.order.is_built_in:
            _end_built_in(runs)
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
    if run.state != "done" and run.error is None:
        print(answers.for_agents(answers.described(runs.row(run)))["reason"]["text"], file=sys.stderr)
        runs.release()
        raise SystemExit(1)
    if run.error is not None:
        raise run.error
    return run.report


def _end_built_in(runs) -> None:
    """A built-in circuit hears no Stop, and after a failed solver it starts the next one. So end each until it is through:
    this program has no other child processes."""
    deadline = time.monotonic() + CANCEL_SECONDS
    while runs.is_working and time.monotonic() < deadline:
        listing = subprocess.run(["ps", "-axo", "pid=,ppid=,comm="], capture_output=True, text=True, check=False).stdout
        for pid, parent, command in (line.split(None, 2) for line in listing.splitlines()):
            if int(parent) == os.getpid() and Path(command).name != "ps":
                with contextlib.suppress(ProcessLookupError):
                    os.kill(int(pid), signal.SIGKILL)
        time.sleep(0.05)


def _wait_for_run(run, describe) -> None:
    """Once per second, write how far it is over the same line of a terminal."""
    from .lab_runs.texts import progress_text

    is_shown = sys.stderr.isatty()
    while True:
        try:
            run.finished.result(timeout=PROGRESS_SECONDS)
            break
        except TimeoutError:
            if is_shown:
                print(f"\r\033[K{progress_text(describe())}", end="", file=sys.stderr, flush=True)
    if is_shown:
        print("\r\033[K", end="", file=sys.stderr, flush=True)


def _fields(parser: argparse.ArgumentParser, store: Store, args: argparse.Namespace) -> None:
    """Print the ranked places of a result; with options, calculate first. Exit 0 when they are ready, else 1. With --stop,
    exit 1 only if a calculation goes on."""
    from . import field_store
    from .field_jobs import FieldLane

    try:
        result = args.result or field_store.newest(store, args.name)
        if args.stop:
            _stop_fields(store, args.name, result)
            return
        if args.options is not None:
            current = field_store.start(store, args.name, result, json.loads(args.options))
            lane = FieldLane(store)
            while current["state"] in {"waiting", *field_store.ACTIVE}:
                lane.run_result(args.name, result)
                time.sleep(0.2)
                current = field_store.state(store, args.name, result)
        answer = field_store.describe(store, args.name, result)
    except (ValueError, FileNotFoundError, field_store.SolverUnknown) as error:
        parser.error(str(error))
    print(answer["text"])
    raise SystemExit(0 if answer["state"] == "ready" else 1)


def _stop_fields(store: Store, name: str, result: str) -> None:
    """Exit 1 only if a calculation goes on, whatever fields there are afterwards."""
    from . import field_store
    from .lab_runs.answers import Unavailable

    try:
        if field_store.state(store, name, result)["state"] not in field_store.OPEN:
            print(f"No field calculation of result {result[:12]} is waiting or running.")
            return
        left = field_store.stop(store, name, result, None)
    except sqlite3.OperationalError:
        print(Unavailable(), file=sys.stderr)
        raise SystemExit(1) from None
    if left["state"] in field_store.OPEN:
        print("It has not stopped yet.", file=sys.stderr)
        raise SystemExit(1)
    if left["code"] != "STOPPED":
        print("The calculation had already ended.")
    else:
        print(left["reason"] + (" The earlier fields are back." if left["state"] == "ready" else ""))


def seed(store: Store) -> None:
    existing = {item["name"] for item in store.list()}
    for name in EXAMPLES:
        if name in existing:
            continue
        result = store.save(example(name), None)
        job = Jobs(store).submit(name, result["revision"], "preview")
        print(name, result["revision"], "preview", job["id"])


def _unique_settings(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate settings key: {key}")
        result[key] = value
    return result


def main() -> None:
    parser = argparse.ArgumentParser(prog="tracecad")
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("mcp", "demo", "worker", "cad-worker", "firmware-worker", "sim-worker"):
        commands.add_parser(command)
    serve = commands.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8300)
    serve.add_argument("--sim-worker", action="store_true")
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
    bench.add_argument("--pin-trace", metavar="SHA256", help="Drive the run from a stored pin trace; needs --settings")
    bench.add_argument("--fault-case", metavar="ID", help="Experimental recorded fault case; needs --pin-trace and --settings")
    bench.add_argument("--max-seconds", type=float, metavar="N", help="Time limit of this run; needs --settings. "
                                                                      "Without it the project's limit holds, 600 by default")
    manage = bench.add_mutually_exclusive_group()
    manage.add_argument("--runs", action="store_true", help="List waiting and running simulations and firmware runs, and those that ended early")
    manage.add_argument("--stop", metavar="RUN", help="Stop a simulation or a firmware run (fw-...), also one of the page or of an agent")
    manage.add_argument("--limit", type=float, metavar="N", help="Set how many seconds each simulation, field calculation "
                                                                 "and firmware run of the project may take, at least 10")
    firmware = commands.add_parser("firmware", help="Run firmware on the emulated chip, follow a run and read its record")
    firmware.add_argument("name")
    actions = firmware.add_subparsers(dest="action", required=True)
    record = actions.add_parser("record", help="Run the assigned firmware from power-on and record its pins and serial output")
    record.add_argument("ref", help="The module, such as U1")
    record.add_argument("--chip-seconds", type=float, metavar="N", help="How long to run, in seconds of the chip's own time; 10 by default")
    scenario = actions.add_parser("run", help="Run a saved scenario as a qualification")
    scenario.add_argument("ref", help="The module, such as U1")
    scenario.add_argument("scenario")
    scenario.add_argument("--experiment", action="store_true",
                          help="Run it as an experiment: no evidence, and it may last longer than 60 s of chip time")
    status = actions.add_parser("status", help="Say how far a run is, or how it ended")
    status.add_argument("run")
    status.add_argument("--wait", action="store_true", help="Wait for its end")
    trace = actions.add_parser("trace", help="Print the recorded pin events, one JSON object per line")
    trace.add_argument("run")
    trace.add_argument("--from", type=float, default=0, metavar="S", dest="from_seconds", help="Begin at this chip time, in seconds")
    serial = actions.add_parser("serial", help="Print what the firmware wrote to its serial port")
    serial.add_argument("run")
    fields = commands.add_parser("fields", help="Rank currents, losses and fields on the copper for a stored Lab result")
    fields.add_argument("name")
    fields.add_argument("--result", metavar="ID", help="Defaults to the newest result")
    fields.add_argument("--options", metavar="JSON", help="Calculate with these options first; {} takes the defaults. "
                             'With "remember": true or ["stack"], placement and stack stay for later runs')
    fields.add_argument("--stop", action="store_true", help="Stop the calculation; earlier fields come back")
    coupled = commands.add_parser("couple", help="Run trusted ESP32 firmware in closed loop with a declared circuit")
    coupled.add_argument("name")
    coupled.add_argument("--revision", help="Defaults to the current revision")
    add_coupling_arguments(coupled)
    varied = commands.add_parser("study", help="Vary a testbench's uncertain inputs together and report the worst margins found")
    varied.add_argument("name")
    varied.add_argument("--revision", help="Defaults to the current revision")
    add_study_arguments(varied)
    esp32 = commands.add_parser("esp32", help="Firmware emulation evidence")
    esp32_commands = esp32.add_subparsers(dest="esp32_command", required=True)
    accept_parser = esp32_commands.add_parser("accept", help="Run the emulator 3 to 5 times (default 3) and store pulse evidence")
    accept_parser.add_argument("--project", required=True)
    accept_parser.add_argument("--fixture-build", type=Path, required=True)
    accept_parser.add_argument("--fixture-sources", type=Path, required=True)
    accept_parser.add_argument("--source-commit", type=_source_commit, required=True)
    accept_parser.add_argument("--image", required=True)
    accept_parser.add_argument("--qemu", type=Path, default=Path("tools/esp32/qemu"))
    accept_parser.add_argument("--runs", type=int, default=3)
    network = esp32_commands.add_parser("accept-network", help="Run a network suite's scenarios on the simulated network: production firmware, three runs each by default")
    network.add_argument("--project", required=True)
    network.add_argument("--suite", type=Path, required=True, metavar="DIR", help="The network suite's directory")
    network.add_argument("--build", type=Path, required=True)
    network.add_argument("--source-commit", type=_source_commit, required=True)
    network.add_argument("--image", required=True)
    network.add_argument("--scenario", action="append", metavar="ID", dest="scenarios",
                         help="Run only this scenario of the suite; repeatable. Without it every scenario runs. "
                              "The gate is then blocked for each missing scenario.")
    network.add_argument("--qemu", type=Path, default=Path("tools/esp32/qemu"))
    network.add_argument("--compose-file", type=Path, default=Path("tools/esp32/netsim/compose.yml"),
                         help="The simulator's Compose file; a changed copy is trusted like the suite")
    network.add_argument("--runs", type=int, default=3)
    faults_parser = esp32_commands.add_parser(
        "accept-faults", help="Run the fault cases on the fixture: one scenario per case, three runs each by default")
    faults_parser.add_argument("--project", required=True)
    faults_parser.add_argument("--fixture-build", type=Path, required=True)
    faults_parser.add_argument("--fixture-sources", type=Path, required=True)
    faults_parser.add_argument("--source-commit", type=_source_commit, required=True)
    faults_parser.add_argument("--image", required=True)
    faults_parser.add_argument("--qemu", type=Path, default=Path("tools/esp32/qemu"))
    faults_parser.add_argument("--runs", type=int, default=3)
    faults_parser.add_argument(
        "--case", dest="cases", action="append", metavar="ID",
        help="Run only this fault case; repeatable. The record then lacks the other cases, and the gate is blocked "
             "for each missing id.")
    model = commands.add_parser("model-import", help="Import a local model from an explicit JSON payload file")
    model.add_argument("payload", type=Path)
    git = commands.add_parser("git", help="Manage a pinned project checkout")
    git_commands = git.add_subparsers(dest="git_command", required=True)
    git_init = git_commands.add_parser("init")
    git_init.add_argument("name")
    git_init.add_argument("--revision", required=True)
    git_init.add_argument("--firmware", action="append", default=[], metavar="REF:PATH:TARGET")
    git_init.add_argument("--url")
    git_init.add_argument("--ticket")
    git_sync = git_commands.add_parser("sync")
    git_sync.add_argument("--revision", required=True)
    git_sync.add_argument("--url")
    git_sync.add_argument("--ticket")
    git_commands.add_parser("check")
    args = parser.parse_args()
    if args.command in {"serve", "worker", "cad-worker", "firmware-worker", "sim-worker", "mcp"}:
        configure_logging(sys.stderr if args.command == "mcp" else None)
    configure_kicad()
    store = None if args.command == "git" and (args.git_command == "check" or args.url) else Store(
        Path(os.environ.get("TRACE_HOME", ".trace")).resolve()
    )
    match args.command:
        case "git":
            from . import git_checkout

            try:
                root = Path.cwd()
                if args.git_command == "check":
                    result = git_checkout.check(root)
                elif args.git_command == "init":
                    data = git_checkout.fetch(store, args.name, args.revision, args.url, args.ticket)
                    result = git_checkout.initialize(root, data, args.firmware)
                else:
                    project = git_checkout.checkout_project(root)
                    data = git_checkout.fetch(store, project, args.revision, args.url, args.ticket)
                    result = git_checkout.sync(root, data)
            except (ValueError, OSError, httpx.HTTPError) as error:
                parser.error(str(error))
            print(json.dumps(result, sort_keys=True))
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
            _lab(parser, store, args)
        case "firmware":
            _firmware(parser, store, args)
        case "fields":
            _fields(parser, store, args)
        case "couple" | "study":
            run = run_coupling if args.command == "couple" else run_study
            try:
                status = run(store.inspect(args.name, args.revision)["design"], args)
            except (ValueError, OSError) as error:
                parser.error(str(error))
            raise SystemExit(status)
        case "esp32":
            _esp32(parser, store, args)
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
            run_worker(store)
        case "cad-worker":
            run_cad_worker(store)
        case "firmware-worker":
            if not os.environ.get("TRACE_EMULATOR_DIR"):
                parser.error("firmware-worker requires TRACE_EMULATOR_DIR")
            _has_emulators()
            from .field_jobs import lanes
            from .firmware.health import running
            from .firmware.worker import work

            with lanes(store, field=False), running():
                work(store, origin="hosted", backend="service")
        case "sim-worker":
            from .lab_runs.worker import work

            work(store)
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

            options = {"identity_db": db} if db else {}
            if args.sim_worker:
                options["sim_worker"] = True
            app = create_app(store, token, **options)
            # Outside the app's own error handling, so that crashed requests keep their ID.
            uvicorn.run(RequestIdMiddleware(app), host=args.host, port=args.port, proxy_headers=False, log_config=None)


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
