"""Accept pulse firmware evidence from three separate emulator runs and store what they observed.

A passing `firmware-pulses` gate says the controller source, through the real IDF RMT driver, drove the modelled pins to the pulse pattern in every run, with matching shapes. It is never hardware evidence and says nothing about the physical pins. The controller sources and the ELF are named by the operator; this command does not tie them to the built binary. It writes only firmware evidence and pin traces, never design evidence, and it does not change a design.
"""

import hashlib
import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

from tracecad import evidence, pintrace
from tracecad.engine import Record
from tracecad.esp32 import emulator, flash, runs, scenarios, tap
from tracecad.esp32 import record as records
from tracecad.firmware.inventory import esp32_with_pins, is_classic_esp32_target
from tracecad.store import Store

CONTROLLER_SOURCES = records.CONTROLLER_SOURCES
TOOLCHAIN = {"platform": "espressif32@6.12.0", "framework": "arduino 2.0.17", "idf": "4.4.7"}
PULSE_MAC = bytes.fromhex("020000000001")
PACKAGE = "pico-d4"
EFUSE = flash.efuse(PULSE_MAC, PACKAGE)
BINARY = "/usr/local/bin/qemu-system-xtensa"
HASH_SCRIPT = 'sha256sum "$(command -v qemu-system-xtensa)"'
IMAGE_QUERY_TIMEOUT_S = 60.0
REMOVE_TIMEOUT_S = 10.0
QUERY_HEAD_BYTES = 4096
QUERY_TAIL_CHARS = 200
TAP_LIMIT = 8 * 1024 * 1024
UART_LIMIT = 1024 * 1024
MIN_RUNS, MAX_RUNS = evidence.MIN_FAULT_RUNS, evidence.MAX_FAULT_RUNS


class Fixture(Record):
    build: Path
    sources: Path
    source_commit: str


class Result(Record):
    record_sha256: str
    gate: evidence.GateResult
    scenarios: list[evidence.Scenario]
    stored: bool
    outcomes: list[str]
    source_commit_verified: bool
    subject_kind: str


def utc_now() -> datetime:
    return datetime.now(UTC)


def accept_pulses(
    store: Store, project: str, fixture: Fixture, *, image: str, qemu: Path,
    docker: str = "docker", runs: int = 3, end_ns: int = 12_000_000_000,
    wall_timeout_s: float = 300.0, seed: int = 1, now: Callable[[], datetime] = utc_now,
    query_timeout_s: float = IMAGE_QUERY_TIMEOUT_S,
) -> Result:
    if type(runs) is not int or not MIN_RUNS <= runs <= MAX_RUNS:
        raise ValueError("runs must be between 3 and 5")
    if not re.fullmatch(r"[0-9a-f]{40}", fixture.source_commit):
        raise ValueError("source commit must be 40 lower-case hex digits")
    prepared = prepare(store, project, fixture, image=image, qemu=qemu, docker=docker, end_ns=end_ns, seed=seed,
                       wall_timeout_s=wall_timeout_s, query_timeout_s=query_timeout_s)
    profile = prepared.record.acceptance_profile
    expected = expected_environment(prepared.options, end_ns, seed, prepared.runtime.image)

    statuses, observed, observations = [], [], []
    with tempfile.TemporaryDirectory(prefix="trace-esp32-flash-") as private:
        assemble_fixture(fixture, prepared.subject, Path(private))
        for _ in range(runs):
            kwargs = {"profile": profile} if profile is not None else {}
            status, seen, observation = _observe(Path(private), template=prepared.template,
                                                 runtime=prepared.runtime, expected=expected, **kwargs)
            statuses.append(status)
            observed.append(seen)
            observations.append(observation)

    scenario_list = scenarios.tier_a(observations, profile=profile)
    record = prepared.record
    item = records.assemble(
        method="emulated-peripheral", subject=prepared.subject, emulator=prepared.facts, models=prepared.models,
        scenarios=scenario_list,
        interventions=[*launch_interventions(prepared.options, seed, prepared.runtime.image),
                       records.build_record_intervention(record), *profile_interventions(profile)],
        created_at=now().astimezone(UTC).isoformat(),
    )
    item = bind_profile(item, profile, "pulses")
    gate = evidence.evaluate("firmware-profile-pulses" if profile is not None else "firmware-pulses", item)
    stored = observed[0] and scenario_list[0].pin_trace_sha256 is not None
    if stored:
        record_sha256 = records.write(
            item, [observations[0].decoded.trace], evidence_dir=store.evidence_dir(project),
            pin_trace_dir=store.pin_trace_dir(project),
        )
    else:
        record_sha256 = evidence.digest(item)
    return Result(record_sha256=record_sha256, gate=gate, scenarios=scenario_list, stored=stored,
                  outcomes=statuses, source_commit_verified=prepared.subject.source_commit_verified,
                  subject_kind=prepared.subject.kind)


def profile_interventions(profile):
    if profile is None:
        return []
    return [evidence.Intervention(id="acceptance-profile", kind="acceptance-profile",
                                  description="Captured acceptance profile.", image_sha256=profile.sha256)]


def bind_profile(item, profile, kind):
    if profile is None:
        return item
    bound = item.model_copy(update={"acceptance_profile": profile, "acceptance_profile_sha256": profile.sha256,
                                    "acceptance_kind": kind})
    return evidence.FirmwareEvidence.model_validate(bound.model_dump(by_alias=True))


class Prepared(NamedTuple):
    """What every launch of a command needs before the first run: the template, the runtime, the subject, the
    emulator's facts and options (without any schedule), and the build's record."""

    template: emulator.Launch
    runtime: emulator.Runtime
    subject: evidence.Subject
    models: list[evidence.Model]
    facts: evidence.Emulator
    options: list[str]
    record: records.BuildRecord


def read_fixture_record(fixture: Fixture) -> records.BuildRecord:
    """Read and validate the build record and its captured fixture sources."""
    try:
        record = records.read_build_record(fixture.build, fixture.source_commit)
    except OSError:
        raise ValueError("fixture files are missing or invalid") from None
    if record is None:
        raise ValueError("build record is required")
    if record.kind == "fixture":
        record = records.check_fixture_sources(record, fixture.sources)
    return record


def prepare(store: Store, project: str, fixture: Fixture, *, image: str, qemu: Path, docker: str, end_ns: int,
            seed: int, wall_timeout_s: float, query_timeout_s: float,
            record: records.BuildRecord | None = None) -> Prepared:
    given = runtime_for(image, docker)
    template = launch_template(end_ns, seed, wall_timeout_s)
    if record is None:
        record = read_fixture_record(fixture)
    require_esp32(store, project, profile=record.acceptance_profile)
    subject = subject_for(fixture, record)
    models = models_for(qemu)
    runtime = runtime_for(image_identifier(given, query_timeout_s), docker)
    binary = emulator_binary_hash(runtime, query_timeout_s)
    options = emulator.arguments(template, "/work")
    facts = emulator_facts(qemu, binary, [option.replace("/work/", "") for option in options], seed)
    return Prepared(template=template, runtime=runtime, subject=subject, models=models, facts=facts,
                    options=options, record=record)

def require_esp32(store: Store, project: str, *, profile=None) -> None:
    try:
        design = store.inspect(project)["design"]
    except FileNotFoundError:
        raise ValueError("unknown project") from None
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError("project cannot be read") from None
    relay_pins = evidence.FAULT_RELAY_PINS if profile is None else tuple(pulse.gpio for pulse in profile.pulses)
    try:
        supported = esp32_with_pins(design, relay_pins)
    except (KeyError, TypeError, ValueError):
        raise ValueError("project cannot be read") from None
    if supported is None or not is_classic_esp32_target(supported["target"]):
        pins = (str(relay_pins[0]) if len(relay_pins) == 1
                else f"{', '.join(str(gpio) for gpio in relay_pins[:-1])} and {relay_pins[-1]}")
        raise ValueError(f"the project needs one supported classic ESP32 with GPIO {pins} connected")


def runtime_for(image: str, docker: str) -> emulator.Runtime:
    try:
        return emulator.Runtime(image=image, docker=docker)
    except ValueError:
        raise ValueError("invalid image or Docker executable") from None


def launch_template(end_ns: int, seed: int, wall_timeout_s: float) -> emulator.Launch:
    try:
        return emulator.Launch(workdir=Path("/work"), end_ns=end_ns, seed=seed, uart="log", tap=True,
                               gdb=False, wall_timeout_s=float(wall_timeout_s))
    except ValueError:
        raise ValueError("invalid run parameters") from None


def subject_for(fixture: Fixture, record: records.BuildRecord) -> evidence.Subject:
    """Use the build record's kind, profile and verification claim."""
    try:
        return records.subject(
            record.kind, record.profile,
            build_record=record,
            source_commit=fixture.source_commit,
            source_commit_verified=record.verified,
            toolchain=TOOLCHAIN,
        )
    except (OSError, ValueError):
        raise ValueError("fixture files are missing or invalid") from None


def assemble_fixture(fixture: Fixture, subject: evidence.Subject, private: Path) -> None:
    build = fixture.build
    try:
        flash.assemble(private / "flash.bin", build / "bootloader.bin", build / "partitions.bin",
                       build / "firmware.bin", bootloader_sha256=subject.bootloader_sha256,
                       partitions_sha256=subject.partitions_sha256, firmware_sha256=subject.firmware_sha256)
    except flash.BuildOutputChanged:
        raise
    except (OSError, ValueError):
        raise ValueError("fixture cannot be assembled") from None
    (private / "efuse.bin").write_bytes(EFUSE)


def models_for(qemu: Path) -> list[evidence.Model]:
    try:
        return records.models(qemu / "models.json")
    except (OSError, ValueError):
        raise ValueError("models file is missing or invalid") from None


def emulator_facts(qemu: Path, binary: str, options: list[str], seed: int) -> evidence.Emulator:
    try:
        return records.emulator(qemu, binary_sha256=binary, options=options, seed=seed)
    except (OSError, ValueError):
        raise ValueError("emulator source metadata is missing or invalid") from None


def _environment() -> dict[str, str]:
    return {name: os.environ[name] for name in emulator.ENVIRONMENT if name in os.environ}


def image_identifier(runtime: emulator.Runtime, timeout: float) -> str:
    text = _query(runtime.docker, ["image", "inspect", "--format", "{{.Id}}", runtime.image], timeout=timeout)
    identifier = text.strip()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", identifier):
        raise ValueError("emulator image identifier is malformed")
    return identifier


def emulator_binary_hash(runtime: emulator.Runtime, timeout: float) -> str:
    name = f"trace-esp32-query-{secrets.token_hex(8)}"
    text = _query(runtime.docker, ["run", "--rm", "--pull", "never", "--network", "none", "--name", name,
                                   runtime.image, "sh", "-c", HASH_SCRIPT],
                  timeout=timeout, container=name)
    match = re.fullmatch(r"([0-9a-f]{64}) +(/.+)", text.split("\n", 1)[0].rstrip("\r"))
    if match is None:
        raise ValueError("emulator binary hash is malformed")
    return match[1]


def _query(docker: str, arguments: list[str], *, timeout: float, container: str | None = None) -> str:
    head: list[bytes] = []
    tail: list[bytes] = []
    started = []
    process = None
    try:
        try:
            process = subprocess.Popen([docker, *arguments], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, env=_environment())
        except OSError:
            raise ValueError("emulator image query could not run") from None
        readers = [
            threading.Thread(target=_drain_head, args=(process.stdout, head), daemon=True),
            threading.Thread(target=_drain_tail, args=(process.stderr, tail), daemon=True),
        ]
        for reader in readers:
            reader.start()
            started.append(reader)
        code = process.wait(timeout=timeout)
        for reader in readers:
            reader.join()
    except BaseException as error:
        if process is None:
            raise
        timed_out = isinstance(error, subprocess.TimeoutExpired)
        cause = ValueError("emulator image query timed out") if timed_out else error
        # A second interruption during cleanup is recorded, not handled by another cleanup pass.
        for name, action in (("kill", process.kill), ("reap", lambda: process.wait(timeout=REMOVE_TIMEOUT_S))):
            try:
                action()
            except BaseException as failure:  # noqa: BLE001 - preserve the original interruption
                cause.add_note(f"query cleanup {name}: {type(failure).__name__}: {failure}")
        for reader in started:
            try:
                reader.join(timeout=REMOVE_TIMEOUT_S)
                if reader.is_alive():
                    cause.add_note("query cleanup: output reader did not stop")
            except BaseException as failure:  # noqa: BLE001 - preserve the original interruption
                cause.add_note(f"query cleanup reader: {type(failure).__name__}: {failure}")
        if container is not None:
            removed = False
            try:
                removed = _remove(docker, container)
                if not removed:
                    cause.add_note("query cleanup: container removal failed")
            except BaseException as failure:  # noqa: BLE001 - preserve the original interruption
                cause.add_note(f"query cleanup removal: {type(failure).__name__}: {failure}")
            if timed_out and not removed:
                cause.args = ("emulator image query timed out; container removal failed",)
        if timed_out:
            raise cause from None
        raise
    if code != 0:
        message = _printable(tail[0] if tail else b"")
        raise ValueError(f"emulator image query failed: {message}")
    return (head[0] if head else b"").decode("utf-8", errors="replace")


def _drain_head(stream, sink: list[bytes]) -> None:
    kept = b""
    with stream:
        for chunk in iter(lambda: stream.read(4096), b""):
            if len(kept) < QUERY_HEAD_BYTES:
                kept += chunk[: QUERY_HEAD_BYTES - len(kept)]
    sink.append(kept)


def _drain_tail(stream, sink: list[bytes]) -> None:
    kept = b""
    with stream:
        for chunk in iter(lambda: stream.read(4096), b""):
            kept = (kept + chunk)[-QUERY_TAIL_CHARS:]
    sink.append(kept)


def _printable(data: bytes) -> str:
    text = data.decode("utf-8", errors="replace")
    return re.sub(r"[^\x20-\x7e]", "?", text)[-QUERY_TAIL_CHARS:].strip()


def _remove(docker: str, name: str) -> bool:
    try:
        result = subprocess.run([docker, "rm", "-f", name], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                env=_environment(), timeout=REMOVE_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _value(options: list[str], flag: str) -> str:
    return options[options.index(flag) + 1]


def expected_environment(options: list[str], end_ns: int, seed: int, image: str,
                         faults: str | None = None) -> dict:
    """The launch facts each outcome must report; a different outcome makes that run unobserved."""
    expected = {
        "seed": seed, "icount": _value(options, "-icount"), "rtc": _value(options, "-rtc"),
        "end_ns": end_ns, "runtime": "docker", "image": image, "flash_bytes": flash.FLASH_BYTES,
        "efuse_sha256": hashlib.sha256(EFUSE).hexdigest(),
    }
    if faults is not None:
        expected["faults"] = faults
    return expected


def launch_interventions(options: list[str], seed: int, image: str) -> list[evidence.Intervention]:
    mac = ":".join(f"{byte:02x}" for byte in PULSE_MAC)
    return [
        evidence.Intervention(id="synthetic-efuse", kind="environment",
                              description=f"synthetic eFuse MAC {mac}, package {PACKAGE}"),
        evidence.Intervention(id="rng-seed", kind="environment", description=f"RNG seed {seed}"),
        evidence.Intervention(id="icount", kind="environment",
                              description=f"icount options {_value(options, '-icount')}"),
        evidence.Intervention(id="rtc-base", kind="environment",
                              description=f"RTC options {_value(options, '-rtc')}"),
        evidence.Intervention(id="flash-image", kind="environment",
                              description=f"flash image assembled from the fixture partition table, "
                                          f"{flash.FLASH_BYTES} bytes"),
        evidence.Intervention(id="emulator-image", kind="environment", description=f"container image {image}"),
    ]


class Launched(NamedTuple):
    """One launch as the runner saw it: how it ended, whether its launch facts were the expected ones, and the
    bounded texts of its tap and UART files."""

    status: str
    environment_ok: bool
    tap_text: str
    uart_text: str


def launch_once(private: Path, *, template: emulator.Launch, runtime: emulator.Runtime,
                expected: dict) -> Launched:
    with runs.run_directory("trace-esp32-accept-") as workdir:
        shutil.copyfile(private / "flash.bin", workdir / "flash.bin")
        shutil.copyfile(private / "efuse.bin", workdir / "efuse.bin")
        launch = template.model_copy(update={"workdir": workdir})
        try:
            outcome = emulator.run(launch, runtime)
        except (ValueError, OSError):
            raise ValueError("emulator could not be started") from None
        if runs.ENGINE_CANNOT_SEE in outcome.stderr_tail:
            raise ValueError(runs.engine_cannot_see_message(workdir))
        tap_text = _read(workdir / "tap.txt", TAP_LIMIT)
        uart_text = _read(workdir / "uart.log", UART_LIMIT)
    return Launched(status=outcome.status, environment_ok=outcome.environment == expected,
                    tap_text=tap_text, uart_text=uart_text)


def _observe(private: Path, *, template: emulator.Launch, runtime: emulator.Runtime,
             expected: dict, profile=None) -> tuple[str, bool, scenarios.Run]:
    launched = launch_once(private, template=template, runtime=runtime, expected=expected)
    if not launched.environment_ok:
        return launched.status, False, _unobserved_run(template.end_ns)
    try:
        pins = scenarios.PINS if profile is None else scenarios._profile_pins(profile)
        kwargs = {} if profile is None else {"sequence_pads": tuple(pulse.gpio for pulse in profile.pulses)}
        decoded = tap.decode(launched.tap_text, pins=pins, duration_ns=template.end_ns,
                             method="emulated-peripheral", **kwargs)
    except Exception:  # noqa: BLE001 - an undecodable tap is not an observation
        return launched.status, False, _unobserved_run(template.end_ns)
    return launched.status, True, scenarios.Run(decoded=decoded, uart=launched.uart_text, status=launched.status)


def _read(path: Path, limit: int) -> str:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return ""
    try:
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return ""
            data = stream.read(limit + 1)
    except OSError:
        # An input error after the file was opened is the same as a file that cannot be read: it is not observed.
        return ""
    if len(data) > limit:
        return ""
    return data.decode("utf-8", errors="replace")


def _unobserved_run(end_ns: int) -> scenarios.Run:
    return scenarios.Run(decoded=unobserved_trace(end_ns), uart="", status="exited")


def unobserved_trace(end_ns: int) -> tap.Decoded:
    """Internal fail-closed placeholder for a run whose tap was not observed: every pad unknown, no events, no audits.

    It is never stored; it only makes the scenario checks fail.
    """
    trace = pintrace.PinTrace.model_validate({
        "schema": "trace.pin-trace/1", "time_base": "virtual_ns",
        "producer": {"backend": "qemu-esp32", "method": "emulated-peripheral"},
        "duration_ns": end_ns, "pins": list(scenarios.PINS),
        "initial": {str(pin): {"drive": "unknown", "pull": "unknown"} for pin in scenarios.PINS},
        "events": [], "resets": [], "audits": {}, "interventions": [], "circuit": None,
        "limitations": ["tap not observed"],
    })
    return tap.Decoded(trace=trace, unmodelled=[], truncated=True, dropped_tail="")
