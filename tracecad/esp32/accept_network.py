"""Run a network suite's scenarios on the simulated network, and store the record.

The suite is a directory given by path. Its judge and driver are trusted code of the person who runs the command, as the
firmware is. Each selected scenario is launched `runs` times (3 to 5); each run's observation file is validated, and the
suite's judge evaluates the runs. The record names the suite and lists each launched scenario. A scenario that was not
selected is missing from the record, and the gate names it. A passing gate is never hardware evidence, and it says
nothing about the physical network or the release key. The command writes only firmware evidence and observation and
pin-trace files under the project, never design evidence, and it does not change a design. Blocked records are stored.
"""

import hashlib
import os
import re
import stat
import sys
import tempfile
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

from tracecad import evidence
from tracecad.engine import Record
from tracecad.esp32 import accept, flash, netjudge, netrun, observations, suite, tap
from tracecad.esp32 import record as records
from tracecad.store import Store

SSID = "trace-netsim"
SIMULATOR_IMAGE = "trace-netsim:local"
COMPOSE_FILE = Path("tools/esp32/netsim/compose.yml")
EMQX_DIGEST = re.compile(r"image:\s*emqx:[^\s@]+@(sha256:[0-9a-f]{64})")
SOURCE = re.compile(r"[0-9a-f]{40}")
COMPOSE_LIMIT = 256 * 1024
COMMON_LIMITATION = ("The message broker, time server and update client are simulated, and these results do not "
                     "establish behavior on physical hardware.")
DRIVER_LIMITATION = ("The evaluation relies on the simulator's driver, whose image and digests are recorded, having "
                     "written the observation file.")
# The driver digest of a record with no accepted run. Such a record is never stored, so the digest is not evidence.
NO_DRIVER_DIGEST = "0" * 64


class Result(Record):
    record_sha256: str
    gate: evidence.GateResult
    scenarios: list[evidence.Scenario]
    stored: bool
    outcomes: list[str]
    observations: list[str]
    source_commit_verified: bool
    subject_kind: str


def _utc_now() -> datetime:
    return datetime.now(UTC)


def accept_network(
    store: Store, project: str, *, suite_dir: Path, build: Path, scenario_ids: Sequence[str] | None, image: str,
    qemu: Path, docker: str = "docker", source_commit: str, runs: int = 3, compose_file: Path = COMPOSE_FILE,
    now: Callable[[], datetime] = _utc_now, wall_timeout_s: float | None = None,
    query_timeout_s: float = accept.IMAGE_QUERY_TIMEOUT_S,
) -> Result:
    """Run each selected scenario of the suite `runs` times, and store the record.

    No scenario ids selects every scenario of the suite. The refusals come first, before the first call to the
    container runtime of any kind, in this order: the run count, the source commit, the project, the suite, the
    scenario ids, the build record, a test-key image, and what the selected scenarios need from the build record.
    Only then are the images queried, the Compose file is taken and the launches start.
    """
    if type(runs) is not int or not 3 <= runs <= 5:
        raise ValueError("runs must be between 3 and 5")
    if not SOURCE.fullmatch(source_commit):
        raise ValueError("source commit must be 40 lower-case hex digits")
    _require_project(store, project)
    with tempfile.TemporaryDirectory(prefix="trace-esp32-network-") as private:
        loaded = _load_suite(suite_dir, Path(private))
        selected = _select(loaded.manifest, scenario_ids)
        try:
            record = records.read_build_record(build, source_commit)
        except OSError:
            raise ValueError("production build files are missing or invalid") from None
        if record is None:
            raise ValueError("build record is required")
        if record.manifest_target is not None and not re.fullmatch(evidence.TARGET_PATTERN, record.manifest_target):
            raise ValueError("build record has a malformed manifest_target")
        subject = _subject(source_commit, record)
        if subject.kind == "test-key-image":
            raise ValueError("a test-key image is not covered in this version: the accepted update is not run")
        _check_needs(selected, record)
        compose = _read_compose(compose_file)
        resolved = accept.image_identifier(accept.runtime_for(image, docker), query_timeout_s)
        runtime = accept.runtime_for(resolved, docker)
        binary = accept.emulator_binary_hash(runtime, query_timeout_s)
        models = _models(qemu)
        # emulator.options: what every launch shares. The bound is per scenario (its own intervention).
        options = [argument.replace("/emu/", "").replace("/work/", "") for argument in netrun.common_arguments()]
        emulator_facts = _emulator(qemu, binary, options)
        simulator = accept.image_identifier(accept.runtime_for(SIMULATOR_IMAGE, docker), query_timeout_s)
        broker = _broker_digest(compose.data)
        compose_sha256 = _digest(compose.data)
        _assemble(build, Path(private), subject)

        outcomes: list[str] = []
        per_scenario: dict[str, list[_Entry]] = {}
        plans: dict[str, netrun.Plan] = {}
        overrides: dict[str, str] = {}
        for item in selected:
            plan = _plan(loaded.manifest, item, record.manifest_target)
            plans[item.id] = plan
            entries, sessions = [], []
            for _ in range(runs):
                session = netrun.run(plan, loaded, image=resolved, simulator_image=simulator, docker=docker,
                                     compose=compose, flash_dir=Path(private), wall_timeout_s=wall_timeout_s,
                                     running_version=record.firmware_version)
                entry = _run_input(loaded, plan, session, record.firmware_version)
                _show_driver_output(session)
                _show_unconfirmed_teardown(session)
                entries.append(entry)
                sessions.append(session)
                outcomes.append(f"{item.id}:{session.status}" + (f":{entry.reason}" if entry.reason else ""))
            overrides[item.id] = _override_sha256(plan, sessions)
            per_scenario[item.id] = entries
        ids = [item.id for item in selected]
        # The driver's digest is the first accepted start of any launched scenario; without one nothing is evaluated.
        driver = _driver_hash([entry for sid in ids for entry in per_scenario[sid]])
        evaluated = [] if driver is None else [_evaluated(loaded, sid, per_scenario[sid], driver) for sid in ids]
        interventions = _interventions(options, resolved, simulator, broker, loaded, plans, per_scenario,
                                       compose_sha256=compose_sha256, overrides=overrides, driver=driver,
                                       record=record)
        limitations = [COMMON_LIMITATION, DRIVER_LIMITATION, *(item.limitation for item in selected)]
        assembled = records.assemble(method="emulated-system", subject=subject, emulator=emulator_facts,
                                     models=models, scenarios=evaluated, interventions=interventions,
                                     limitations=limitations, created_at=now().astimezone(UTC).isoformat(),
                                     network_suite=_network_suite(loaded, driver))
        gate = evidence.evaluate("firmware-network", assembled)
        # The record is stored when there is a driver digest and the first run of every launched scenario has a pin
        # trace; a run whose observations were rejected or missing is listed as such in the outcomes.
        stored = driver is not None and all(
            per_scenario[sid][0].run.decoded is not None and scenario.pin_trace_sha256 is not None
            for sid, scenario in zip(ids, evaluated))
        digests = [entry.digest for sid in ids for entry in per_scenario[sid]]
        if stored:
            traces = _traces(ids, per_scenario, evaluated)
            try:
                records.validate(assembled, traces)
            except ValueError as error:
                # Refused before any file is published: nothing of this record is written.
                raise ValueError(f"the record cannot be stored: {error}") from None
            record_sha256 = _store(store, project, assembled, per_scenario, ids, traces)
        else:
            record_sha256 = evidence.digest(assembled)
    return Result(record_sha256=record_sha256, gate=gate, scenarios=evaluated, stored=stored,
                  outcomes=outcomes, observations=digests,
                  source_commit_verified=subject.source_commit_verified, subject_kind=subject.kind)


def _require_project(store: Store, project: str) -> None:
    try:
        store.inspect(project)
    except FileNotFoundError:
        raise ValueError("unknown project") from None
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError("project cannot be read") from None


def _load_suite(suite_dir: Path, private: Path) -> suite.Suite:
    try:
        return suite.load(Path(suite_dir), private)
    except OSError:
        raise ValueError("network suite is missing or invalid") from None


def _select(manifest: suite.Manifest, scenario_ids: Sequence[str] | None) -> list[suite.SuiteScenario]:
    """The selected scenarios in the suite's order; no selection selects every scenario of the suite."""
    if not scenario_ids:
        return list(manifest.scenarios)
    ids = list(scenario_ids)
    known = {item.id for item in manifest.scenarios}
    if len(set(ids)) != len(ids) or any(item not in known for item in ids):
        raise ValueError("scenario ids must be unique and from the network suite")
    return [item for item in manifest.scenarios if item.id in ids]


def _check_needs(selected: Sequence[suite.SuiteScenario], record: records.BuildRecord) -> None:
    for item in selected:
        if "firmware_version" in item.needs and record.firmware_version is None:
            raise ValueError(f"scenario {item.id} needs a verified running firmware version: the build names none")
        if "manifest_target" in item.needs and record.manifest_target is None:
            raise ValueError(f"scenario {item.id} needs the build record's manifest target")


def _show_unconfirmed_teardown(session: netrun.Session) -> None:
    """Report unconfirmed Compose teardown or failed host-directory removal on standard error."""
    if not session.teardown_ok:
        print(netrun.recovery_text(session.project, session.teardown_error), file=sys.stderr)
    elif session.teardown_error:
        print(session.teardown_error, file=sys.stderr)


def _show_driver_output(session: netrun.Session) -> None:
    """Prints a failed driver's last lines to standard error; they are never stored or written to standard output."""
    if session.driver_diagnostics:
        print(DRIVER_OUTPUT_HEADER, file=sys.stderr)
        for line in session.driver_diagnostics:
            print(line, file=sys.stderr)


def _plan(manifest: suite.Manifest, item: suite.SuiteScenario, manifest_target: str | None) -> netrun.Plan:
    return netrun.Plan(scenario=item.id, end_ns=item.end_ns, ntp_silent=item.ntp_silent,
                       controls=tuple(item.controls), device_host=manifest.device_host, ssid=SSID,
                       manifest_target=manifest_target)


def _subject(source_commit: str, record: records.BuildRecord) -> evidence.Subject:
    """Use the build record's kind, profile and verification claim."""
    try:
        return records.subject(
            record.kind, record.profile,
            build_record=record,
            source_commit=source_commit,
            source_commit_verified=record.verified,
            toolchain=record.toolchain or {},
        )
    except (OSError, ValueError):
        raise ValueError("production build files are missing or invalid") from None


def _assemble(build: Path, private: Path, subject: evidence.Subject) -> None:
    try:
        flash.assemble(private / "flash.bin", build / "bootloader.bin", build / "partitions.bin",
                       build / "firmware.bin", bootloader_sha256=subject.bootloader_sha256,
                       partitions_sha256=subject.partitions_sha256, firmware_sha256=subject.firmware_sha256)
    except (OSError, ValueError):
        raise ValueError("production build cannot be assembled") from None
    (private / "efuse.bin").write_bytes(accept.EFUSE)


def _models(qemu: Path) -> list[evidence.Model]:
    try:
        return records.models(qemu / "models.json")
    except (OSError, ValueError):
        raise ValueError("models file is missing or invalid") from None


def _emulator(qemu: Path, binary: str, options: list[str]) -> evidence.Emulator:
    try:
        return records.emulator(qemu, binary_sha256=binary, options=options, seed=1)
    except (OSError, ValueError):
        raise ValueError("emulator source metadata is missing or invalid") from None


def _read_compose(path: Path) -> netrun.ComposeFile:
    """The simulator's Compose file, read once: its bytes, its permission bits, and the directory its relative paths
    are relative to."""
    path = Path(path)
    try:
        with path.open("rb") as stream:
            text = stream.read(COMPOSE_LIMIT + 1)
            mode = stat.S_IMODE(os.fstat(stream.fileno()).st_mode)
    except OSError:
        raise ValueError("simulator compose file is missing") from None
    if len(text) > COMPOSE_LIMIT:
        raise ValueError("simulator compose file is too large")
    return netrun.ComposeFile(data=text, mode=mode, directory=Path(os.path.abspath(path)).parent)


def _broker_digest(text: bytes) -> str:
    match = EMQX_DIGEST.search(text.decode("utf-8", errors="replace"))
    if match is None:
        raise ValueError("broker image digest is not in the simulator compose file")
    return match[1]


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _override_sha256(plan: netrun.Plan, sessions: Sequence[netrun.Session]) -> str:
    """The SHA-256 of the scenario's override text. Two runs of one scenario must have written the same text."""
    expected = _digest(netrun.override_text(plan).encode("utf-8"))
    if any(session.environment.get("override_sha256") != expected for session in sessions):
        raise ValueError("override text differs between runs of one scenario")
    return expected


def _driver_hash(entries: "list[_Entry]") -> str | None:
    """The driver's digest from the start line of the first accepted run, over every launched scenario in order, or
    None. A launch that proves nothing, or whose observations were not accepted, never supplies it."""
    for entry in entries:
        if entry.reason is None and entry.run.driver_sha256 is not None:
            return entry.run.driver_sha256
    return None


DRIVER_OUTPUT_HEADER = ("The lines below are the driver's own standard error, from a driver that did not exit with "
                        "status 0. They are not evidence and are not stored.")
OBSERVATIONS_NONE = "observations-none"
OBSERVATIONS_REJECTED = "observations-rejected"


EMPTY_DIGEST = hashlib.sha256(b"").hexdigest()


class _Entry(NamedTuple):
    run: netjudge.NetRun
    # The canonical bytes the observation file stores: empty unless the observations were accepted.
    canonical: bytes
    # The SHA-256 of the canonical bytes, as the parser gives it; the empty digest when nothing was accepted.
    digest: str
    # The closed reason a run has no accepted observations, or None when they were accepted.
    reason: str | None


def _evaluated(loaded: suite.Suite, scenario_id: str, entries: list["_Entry"], driver: str | None) -> evidence.Scenario:
    """Evaluate one scenario's runs against the record's driver digest; the record lists each run's observation digest
    and launch identity."""
    scenario = netjudge.evaluate(loaded, scenario_id, [entry.run for entry in entries], driver_sha256=driver)
    return scenario.model_copy(update={
        "observations_sha256": [entry.digest for entry in entries],
        "launch_ids": [entry.run.launch_id for entry in entries]})


def _run_input(loaded: suite.Suite, plan: netrun.Plan, session: netrun.Session,
               running_version: str | None) -> _Entry:
    """The run as the evaluation takes it: what the launch showed when it proves something, and nothing otherwise."""
    if netrun.contributes_nothing(session):
        # Such a launch contributes its outcome and its identity, and nothing it showed.
        run = netjudge.NetRun(rows=(), complete=False, suite_sha256=None, driver_sha256=None, decoded=None,
                              status=session.status, actions=[], ntp_silent=plan.ntp_silent, observed=False,
                              launch_id=session.launch_id, capture_intact=None, ap_handshake_ns=None,
                              firmware_version=None, end_ns=plan.end_ns, teardown_ok=session.teardown_ok)
        return _Entry(run, b"", EMPTY_DIGEST, None)
    rows, complete, canonical, digest, reason = (), False, b"", EMPTY_DIGEST, OBSERVATIONS_NONE
    suite_sha256 = driver_sha256 = None
    if session.observations is not None:
        try:
            parsed = observations.parse(session.observations, scenario=plan.scenario)
        except ValueError:
            # The validation message may quote the driver's bytes; only the closed reason leaves this function.
            reason = OBSERVATIONS_REJECTED
        else:
            rows, complete, canonical, digest = parsed.rows, parsed.complete, parsed.canonical, parsed.digest
            suite_sha256, driver_sha256, reason = parsed.suite_sha256, parsed.driver_sha256, None
    try:
        decoded = tap.decode(session.tap, pins=loaded.manifest.pins, duration_ns=plan.end_ns, method="emulated-system")
    except (ValueError, TypeError):
        decoded = None
    # `observed` says only that the observation file was present and accepted; the status is the runner's own.
    run = netjudge.NetRun(rows=rows, complete=complete, suite_sha256=suite_sha256, driver_sha256=driver_sha256,
                          decoded=decoded, status=session.status, actions=session.actions,
                          ntp_silent=plan.ntp_silent, observed=reason is None, launch_id=session.launch_id,
                          capture_intact=session.tap_read_in_full,
                          # None when the image did not announce its handshake report; [] when it did and
                          # none completed inside the window.
                          ap_handshake_ns=session.handshakes, firmware_version=running_version,
                          end_ns=plan.end_ns, teardown_ok=session.teardown_ok)
    return _Entry(run, canonical, digest, reason)


def _network_suite(loaded: suite.Suite, driver: str | None) -> evidence.NetworkSuite:
    manifest = loaded.manifest
    return evidence.NetworkSuite(
        id=manifest.id, title=manifest.title, sha256=loaded.sha256,
        driver_sha256=driver or NO_DRIVER_DIGEST,
        scenarios=[evidence.NetworkSuiteScenario(id=item.id, title=item.title, checks=item.checks)
                   for item in manifest.scenarios])


def _interventions(options, resolved, simulator, broker, loaded: suite.Suite, plans: dict[str, netrun.Plan],
                   per_scenario, *, compose_sha256: str, overrides: dict[str, str], driver: str | None,
                   record: records.BuildRecord) -> list[evidence.Intervention]:
    items = {item.id: item for item in accept.launch_interventions(options, 1, resolved)}
    # The production flash image is assembled from the build's own files, for either subject kind.
    items["flash-image"] = evidence.Intervention(
        id="flash-image", kind="environment",
        description=f"flash image assembled from the build's bootloader.bin, partitions.bin and firmware.bin, "
                    f"{flash.FLASH_BYTES} bytes")
    extra = [
        evidence.Intervention(id="simulator-image", kind="environment", description=f"simulator image {simulator}"),
        evidence.Intervention(id="broker-digest", kind="environment", description=f"broker image {broker}"),
        evidence.Intervention(id="access-point", kind="environment",
                              description=f"emulated access point SSID {SSID}, channel 1"),
        evidence.Intervention(id="passphrase-file", kind="environment",
                              description="access point passphrase read from a file, never an argument"),
        evidence.Intervention(id="compose-file", kind="environment",
                              description=f"simulator compose file sha256 {compose_sha256}"),
        records.build_record_intervention(record),
        evidence.Intervention(id="network-suite", kind="environment",
                              description=f"network suite {loaded.manifest.id} sha256 {loaded.sha256}"),
    ]
    if driver is not None:
        extra.append(evidence.Intervention(id="driver", kind="environment",
                                           description=f"driver sha256 {driver} (start line of the first observed run)"))
    for item in extra:
        items[item.id] = item
    for sid, plan in plans.items():
        items[f"override-{sid}"] = evidence.Intervention(id=f"override-{sid}", kind="environment",
                                                         description=f"override sha256 {overrides[sid]} for {sid}")
        items[f"bound-{sid}"] = evidence.Intervention(id=f"bound-{sid}", kind="environment",
                                                      description=f"trace-end-ns {plan.end_ns} for {sid}")
        if plan.ntp_silent:
            items[f"ntp-silent-{sid}"] = evidence.Intervention(
                id=f"ntp-silent-{sid}", kind="environment", description=f"time server silent for {sid}")
        for number, entry in enumerate(per_scenario[sid], 1):
            if entry.run.actions:
                described = ", ".join(f"{action.action} (exit {action.exit})" for action in entry.run.actions)
                key = f"control-{sid}-{number}"
                items[key] = evidence.Intervention(
                    id=key, kind="environment",
                    description=f"control actions of run {number} of {sid}, in order: {described}")
    return list(items.values())


def _traces(ids, per_scenario, evaluated) -> list:
    """The pin trace of each launched scenario's first run, once per digest."""
    by_digest = {}
    for sid, scenario in zip(ids, evaluated):
        by_digest[scenario.pin_trace_sha256] = per_scenario[sid][0].run.decoded.trace
    return list(by_digest.values())


def _store(store: Store, project: str, item, per_scenario, ids, traces) -> str:
    evidence_dir = store.evidence_dir(project)
    pin_dir = store.pin_trace_dir(project)
    observation_dir = store.observation_dir(project)
    for sid in ids:
        for entry in per_scenario[sid]:
            # A launch that contributed no observations has no blob: its empty digest is the record's marker of absence.
            if entry.canonical:
                records.write_blob(entry.canonical, directory=observation_dir)
    return records.write(item, traces, evidence_dir=evidence_dir, pin_trace_dir=pin_dir)
