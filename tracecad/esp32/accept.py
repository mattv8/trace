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

from tracecad import evidence, lab, pintrace
from tracecad.engine import Record
from tracecad.esp32 import emulator, flash, scenarios, tap
from tracecad.esp32 import record as records
from tracecad.store import Store

CONTROLLER_SOURCES = ("relay_controller.cpp", "relay_controller.h", "pulse_state.h")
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
MIN_RUNS, MAX_RUNS = 3, 5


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


def _utc_now() -> datetime:
    return datetime.now(UTC)


def accept_pulses(
    store: Store, project: str, fixture: Fixture, *, image: str, qemu: Path,
    docker: str = "docker", runs: int = 3, end_ns: int = 12_000_000_000,
    wall_timeout_s: float = 300.0, seed: int = 1, now: Callable[[], datetime] = _utc_now,
    query_timeout_s: float = IMAGE_QUERY_TIMEOUT_S,
) -> Result:
    if type(runs) is not int or not MIN_RUNS <= runs <= MAX_RUNS:
        raise ValueError("runs must be between 3 and 5")
    if not re.fullmatch(r"[0-9a-f]{40}", fixture.source_commit):
        raise ValueError("source commit must be 40 lower-case hex digits")
    given = _runtime(image, docker)
    _require_garage(store, project)
    template = _template(end_ns, seed, wall_timeout_s)
    subject = _subject(fixture)
    models = _models(qemu)
    runtime = _runtime(_image_id(given, query_timeout_s), docker)
    binary = _binary_hash(runtime, query_timeout_s)
    options = emulator.arguments(template, "/work")
    facts = _emulator(qemu, binary, [option.replace("/work/", "") for option in options], seed)
    expected = _expected_environment(options, end_ns, seed, runtime.image)

    statuses, observed, observations = [], [], []
    with tempfile.TemporaryDirectory(prefix="trace-esp32-flash-") as private:
        _assemble_once(fixture, subject, Path(private))
        for _ in range(runs):
            status, seen, observation = _observe(Path(private), template=template, runtime=runtime,
                                                 expected=expected)
            statuses.append(status)
            observed.append(seen)
            observations.append(observation)

    scenario_list = scenarios.tier_a(observations)
    item = records.assemble(
        method="emulated-peripheral", subject=subject, emulator=facts, models=models,
        scenarios=scenario_list, interventions=_interventions(options, seed, runtime.image),
        created_at=now().astimezone(UTC).isoformat(),
    )
    gate = evidence.evaluate("firmware-pulses", item)
    stored = observed[0] and scenario_list[0].pin_trace_sha256 is not None
    if stored:
        record_sha256 = records.write(
            item, [observations[0].decoded.trace], evidence_dir=store.evidence_dir(project),
            pin_trace_dir=store.pin_trace_dir(project),
        )
    else:
        record_sha256 = evidence.digest(item)
    return Result(record_sha256=record_sha256, gate=gate, scenarios=scenario_list, stored=stored,
                  outcomes=statuses, source_commit_verified=subject.source_commit_verified)


def _require_garage(store: Store, project: str) -> None:
    try:
        design = store.inspect(project)["design"]
    except FileNotFoundError:
        raise ValueError("unknown project") from None
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError("project cannot be read") from None
    try:
        profile = lab._profile(design)[0]
    except (KeyError, TypeError, ValueError):
        raise ValueError("project cannot be read") from None
    if profile != "garage":
        raise ValueError("project is not a garage project")


def _runtime(image: str, docker: str) -> emulator.Runtime:
    try:
        return emulator.Runtime(image=image, docker=docker)
    except ValueError:
        raise ValueError("invalid image or Docker executable") from None


def _template(end_ns: int, seed: int, wall_timeout_s: float) -> emulator.Launch:
    try:
        return emulator.Launch(workdir=Path("/work"), end_ns=end_ns, seed=seed, uart="log", tap=True,
                               gdb=False, wall_timeout_s=float(wall_timeout_s))
    except ValueError:
        raise ValueError("invalid run parameters") from None


def _subject(fixture: Fixture) -> evidence.Subject:
    build = fixture.build
    try:
        return records.subject(
            "fixture", "tinypico", firmware=build / "firmware.bin", elf=build / "firmware.elf",
            bootloader=build / "bootloader.bin", partitions=build / "partitions.bin",
            source_commit=fixture.source_commit, source_commit_verified=False,
            controller_sources={name: fixture.sources / name for name in CONTROLLER_SOURCES},
            toolchain=TOOLCHAIN,
        )
    except (OSError, ValueError):
        raise ValueError("fixture files are missing or invalid") from None


def _assemble_once(fixture: Fixture, subject: evidence.Subject, private: Path) -> None:
    build = fixture.build
    try:
        inputs = flash.assemble(private / "flash.bin", build / "bootloader.bin", build / "partitions.bin",
                                build / "firmware.bin")
    except (OSError, ValueError):
        raise ValueError("fixture cannot be assembled") from None
    flashed = (inputs.bootloader_sha256, inputs.partitions_sha256, inputs.firmware_sha256)
    named = (subject.bootloader_sha256, subject.partitions_sha256, subject.firmware_sha256)
    if flashed != named:
        raise ValueError("fixture changed while it was read")
    (private / "efuse.bin").write_bytes(EFUSE)


def _models(qemu: Path) -> list[evidence.Model]:
    try:
        return records.models(qemu / "models.json")
    except (OSError, ValueError):
        raise ValueError("models file is missing or invalid") from None


def _emulator(qemu: Path, binary: str, options: list[str], seed: int) -> evidence.Emulator:
    try:
        return records.emulator(qemu, binary_sha256=binary, options=options, seed=seed)
    except (OSError, ValueError):
        raise ValueError("emulator source metadata is missing or invalid") from None


def _environment() -> dict[str, str]:
    return {name: os.environ[name] for name in emulator.ENVIRONMENT if name in os.environ}


def _image_id(runtime: emulator.Runtime, timeout: float) -> str:
    text = _query(runtime.docker, ["image", "inspect", "--format", "{{.Id}}", runtime.image], timeout=timeout)
    identifier = text.strip()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", identifier):
        raise ValueError("emulator image identifier is malformed")
    return identifier


def _binary_hash(runtime: emulator.Runtime, timeout: float) -> str:
    name = f"trace-esp32-query-{secrets.token_hex(8)}"
    text = _query(runtime.docker, ["run", "--rm", "--pull", "never", "--network", "none", "--name", name,
                                   runtime.image, "sh", "-c", HASH_SCRIPT],
                  timeout=timeout, container=name)
    match = re.fullmatch(r"([0-9a-f]{64}) +(/.+)", text.split("\n", 1)[0].rstrip("\r"))
    if match is None:
        raise ValueError("emulator binary hash is malformed")
    return match[1]


def _query(docker: str, arguments: list[str], *, timeout: float, container: str | None = None) -> str:
    try:
        process = subprocess.Popen([docker, *arguments], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, env=_environment())
    except OSError:
        raise ValueError("emulator image query could not run") from None
    head: list[bytes] = []
    tail: list[bytes] = []
    readers = [
        threading.Thread(target=_drain_head, args=(process.stdout, head), daemon=True),
        threading.Thread(target=_drain_tail, args=(process.stderr, tail), daemon=True),
    ]
    for reader in readers:
        reader.start()
    try:
        code = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        for reader in readers:
            reader.join()
        if container is not None and not _remove(docker, container):
            raise ValueError("emulator image query timed out; container removal failed") from None
        raise ValueError("emulator image query timed out") from None
    for reader in readers:
        reader.join()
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


def _expected_environment(options: list[str], end_ns: int, seed: int, image: str) -> dict:
    """The launch facts each outcome must report; a different outcome makes that run unobserved."""
    return {
        "seed": seed, "icount": _value(options, "-icount"), "rtc": _value(options, "-rtc"),
        "end_ns": end_ns, "runtime": "docker", "image": image, "flash_bytes": flash.FLASH_BYTES,
        "efuse_sha256": hashlib.sha256(EFUSE).hexdigest(),
    }


def _interventions(options: list[str], seed: int, image: str) -> list[evidence.Intervention]:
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


def _observe(private: Path, *, template: emulator.Launch, runtime: emulator.Runtime,
             expected: dict) -> tuple[str, bool, scenarios.Run]:
    workdir = Path(tempfile.mkdtemp(prefix="trace-esp32-accept-"))
    try:
        shutil.copyfile(private / "flash.bin", workdir / "flash.bin")
        shutil.copyfile(private / "efuse.bin", workdir / "efuse.bin")
        launch = template.model_copy(update={"workdir": workdir})
        try:
            outcome = emulator.run(launch, runtime)
        except (ValueError, OSError):
            raise ValueError("emulator could not be started") from None
        tap_text = _read(workdir / "tap.txt", TAP_LIMIT)
        uart_text = _read(workdir / "uart.log", UART_LIMIT)
    finally:
        shutil.rmtree(workdir)
    if outcome.environment != expected:
        return outcome.status, False, _unobserved_run(template.end_ns)
    try:
        decoded = tap.decode(tap_text, pins=scenarios.PINS, duration_ns=template.end_ns,
                             method="emulated-peripheral")
    except Exception:  # noqa: BLE001 - an undecodable tap is not an observation
        return outcome.status, False, _unobserved_run(template.end_ns)
    return outcome.status, True, scenarios.Run(decoded=decoded, uart=uart_text, status=outcome.status)


def _read(path: Path, limit: int) -> str:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return ""
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            return ""
        data = stream.read(limit + 1)
    if len(data) > limit:
        return ""
    return data.decode("utf-8", errors="replace")


def _unobserved_run(end_ns: int) -> scenarios.Run:
    return scenarios.Run(decoded=_unobserved(end_ns), uart="", status="exited")


def _unobserved(end_ns: int) -> tap.Decoded:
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
