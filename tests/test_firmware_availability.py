"""Hosted firmware availability: refusal, capabilities, real worker locks and queue expiry."""

import base64
import os
import select
import sqlite3
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import anyio
import pytest
from fastapi.testclient import TestClient
from firmware_fakes import FakeBackend
from mcp.server.fastmcp.exceptions import ToolError
from test_firmware_routes import firmware_design
from test_firmware_uploads import C6_MPN, assembled, esp_build, esp_design

from tracecad.api import create_app
from tracecad.firmware import emulator_service, presence, worker
from tracecad.firmware.inventory import EMULATOR_PARTS
from tracecad.firmware.ledger import QUEUED_LIMIT_SECONDS, Ledger
from tracecad.firmware.service import (
    UNAVAILABLE_MESSAGE,
    FirmwareUnavailable,
    Lab,
    c6_presence_root,
)
from tracecad.mcp_server import create_server
from tracecad.store import Store

REVISION = "a" * 32


def _worker(root: Path, shown_as: str = "hosted-2") -> subprocess.Popen:
    """A child process that holds a worker lock until it is killed or its standard input closes."""
    directory = root / "firmware-workers"
    directory.mkdir(parents=True, exist_ok=True)
    code = textwrap.dedent(f"""
        import fcntl, sys, uuid
        from pathlib import Path
        handle = (Path({str(directory)!r}) / "{shown_as}.{{}}.lock".format(uuid.uuid4().hex)).open("a+b")
        fcntl.flock(handle, fcntl.LOCK_EX)
        print("ready", flush=True)
        sys.stdin.read()
    """)
    process = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 10
        ready = b""
        while not ready.endswith(b"\n"):
            remaining = deadline - time.monotonic()
            assert remaining > 0 and select.select([process.stdout], [], [], remaining)[0], "worker did not become ready"
            chunk = os.read(process.stdout.fileno(), 64)
            assert chunk, "worker exited before becoming ready"
            ready += chunk
        assert ready.strip() == b"ready"
    except BaseException:
        _stop(process, kill=True)
        raise
    return process


def _stop(process: subprocess.Popen, *, kill: bool) -> None:
    if kill:
        process.kill()
    else:
        process.stdin.close()
    process.wait(timeout=10)


def _queued_ledger(root: Path, origin: str = "hosted") -> tuple[Ledger, dict]:
    ledger = Ledger(root / "firmware-lab")
    ledger.assign(REVISION, "U1", "esp32-mini-1-n4", "b" * 64)
    ledger.save_scenario(REVISION, "U1", {"id": "functional", "end_ns": 100})
    run = ledger.enqueue(REVISION, "c" * 64, "U1", "functional", "qualification", origin)
    return ledger, run


def _submitted(ledger: Ledger, run_id: str) -> float | None:
    with sqlite3.connect(ledger.path) as db:
        return db.execute("SELECT submitted FROM runs WHERE id=?", (run_id,)).fetchone()[0]


def test_emulator_parts_name_the_emulator_and_chip():
    assert EMULATOR_PARTS["ESP32-C6-MINI-1-N4"]["target"] == "esp32-c6-mini-1-n4"
    for mpn, part in EMULATOR_PARTS.items():
        expected = {"ESP32-C6-MINI-1-N4": ("qemu-esp32c6", "esp32c6"), "STM32F411CEU6": ("renode-stm32f4", "stm32f4")}.get(mpn, ("qemu-esp32", "esp32"))
        assert (part["emulator"], part["chip"]) == expected


def test_no_worker_lock_means_unavailable(tmp_path):
    assert presence.available(tmp_path, "hosted") is False


def test_live_worker_lock_means_available_until_it_ends(tmp_path):
    worker = _worker(tmp_path)
    try:
        assert presence.available(tmp_path, "hosted") is True
    finally:
        _stop(worker, kill=True)
    assert presence.available(tmp_path, "hosted") is False


def test_closed_worker_releases_its_lock(tmp_path):
    worker = _worker(tmp_path)
    _stop(worker, kill=False)
    assert presence.available(tmp_path, "hosted") is False


def test_a_worker_of_an_older_version_gets_no_runs(tmp_path):
    worker = _worker(tmp_path, "hosted")
    try:
        assert presence.available(tmp_path, "hosted") is False
    finally:
        _stop(worker, kill=True)


def test_two_workers_keep_availability_until_both_end(tmp_path):
    first = _worker(tmp_path)
    try:
        second = _worker(tmp_path)
        try:
            _stop(first, kill=True)
            assert presence.available(tmp_path, "hosted") is True
        finally:
            _stop(second, kill=True)
    finally:
        if first.poll() is None:
            _stop(first, kill=True)
    assert presence.available(tmp_path, "hosted") is False


def test_stale_lock_file_without_holder_is_not_a_worker(tmp_path):
    directory = tmp_path / "firmware-workers"
    directory.mkdir()
    (directory / "hosted-2.0123456789abcdef0123456789abcdef.lock").touch()
    assert presence.available(tmp_path, "hosted") is False


def test_capabilities_report_availability_and_local_is_always_available(tmp_path):
    store = Store(tmp_path)
    store.save(firmware_design(), None)
    assert Lab(store, "local").capabilities("garage-controller")["available"] is True
    assert Lab(store, "hosted").capabilities("garage-controller")["available"] is False
    worker = _worker(tmp_path)
    try:
        assert Lab(store, "hosted").capabilities("garage-controller")["available"] is True
    finally:
        _stop(worker, kill=True)


def test_stm32_profile_presence_is_independent(tmp_path):
    from tracecad.firmware.service import profile_presence_root

    store = Store(tmp_path)
    store.save(firmware_design(), None)
    lab = Lab(store, "hosted")
    root = profile_presence_root(tmp_path, "renode-stm32f4")
    lease = presence.Lease(root, "hosted")
    lease.hold()
    try:
        result = lab.capabilities("garage-controller")
        assert not result["available"]
        assert result["profiles"]["stm32f411ceu6"]["available"]
        assert not result["profiles"]["esp32-c6-mini-1-n4"]["available"]
    finally:
        lease.release()


def test_hosted_run_is_refused_before_anything_is_stored(tmp_path):
    store = Store(tmp_path)
    store.save(firmware_design(), None)
    with pytest.raises(FirmwareUnavailable, match="^Firmware runs are not available on this server.$") as refused:
        Lab(store, "hosted").run("garage-controller", REVISION, "U1", "functional")
    assert str(refused.value) == UNAVAILABLE_MESSAGE
    assert not list(tmp_path.rglob("ledger.sqlite3"))


@pytest.mark.parametrize("c6", [False, True])
@pytest.mark.parametrize("other_worker", [False, True])
def test_unavailable_target_does_not_create_a_ledger(tmp_path, c6, other_worker):
    store = Store(tmp_path)
    design = esp_design("c6", C6_MPN) if c6 else firmware_design()
    revision = store.save(design, None)["revision"]
    lab = Lab(store, "hosted")
    other = presence.Lease(tmp_path if c6 else c6_presence_root(tmp_path), "hosted")
    if other_worker:
        other.hold()
    try:
        with pytest.raises(FirmwareUnavailable):
            lab.run(design["name"], revision, "U1", "functional")
        with pytest.raises(FirmwareUnavailable):
            lab.start(design["name"], revision, "U1")
        assert not list(tmp_path.rglob("ledger.sqlite3"))
    finally:
        other.release()


@pytest.mark.parametrize("operation", ["start", "live"])
def test_no_worker_refuses_sessions_before_missing_project_lookup(tmp_path, operation):
    lab = Lab(Store(tmp_path), "hosted")
    with pytest.raises(FirmwareUnavailable):
        getattr(lab, operation)("missing", REVISION, "U1")
    assert not list(tmp_path.rglob("ledger.sqlite3"))


def test_refusal_is_not_a_runtime_error():
    assert not issubclass(FirmwareUnavailable, RuntimeError)
    assert issubclass(FirmwareUnavailable, Exception)


def test_local_origin_reports_available_without_checking_workers(tmp_path, monkeypatch):
    monkeypatch.setattr(presence, "available", lambda root, origin: pytest.fail("local must not check presence"))
    assert Lab(Store(tmp_path), "local").available() is True


def test_http_run_is_refused_with_503_and_capabilities_say_so(tmp_path):
    store = Store(tmp_path)
    revision = store.save(firmware_design(), None)["revision"]
    client = TestClient(create_app(store, "secret"), base_url="http://localhost",
                        headers={"Authorization": "Bearer secret"})
    base = "/api/projects/garage-controller/firmware"
    response = client.post(f"{base}/run", json={"expected": revision, "ref": "U1", "scenario_id": "functional"})
    assert response.status_code == 503
    assert response.json() == {"detail": UNAVAILABLE_MESSAGE}
    capabilities = client.get(f"{base}/capabilities").json()
    assert capabilities["origin"] == "hosted"
    assert capabilities["available"] is False


def test_mcp_run_is_refused_with_the_same_sentence(tmp_path):
    server = create_server(Store(tmp_path), hosted=True)
    with pytest.raises(ToolError) as refused:
        anyio.run(server.call_tool, "firmware_run",
                  {"name": "garage-controller", "expected": REVISION, "ref": "U1", "scenario_id": "functional"})
    assert UNAVAILABLE_MESSAGE in str(refused.value)
    assert str(tmp_path) not in str(refused.value)
    assert not list(tmp_path.rglob("ledger.sqlite3"))


def test_queued_hosted_run_expires_at_the_boundary(tmp_path):
    ledger, run = _queued_ledger(tmp_path)
    submitted = _submitted(ledger, run["id"])
    ledger.expire_queued(QUEUED_LIMIT_SECONDS, now=submitted + QUEUED_LIMIT_SECONDS - 0.001)
    assert ledger.get(run["id"])["status"] == "queued"
    ledger.expire_queued(QUEUED_LIMIT_SECONDS, now=submitted + QUEUED_LIMIT_SECONDS)
    finished = ledger.get(run["id"])
    assert finished["status"] == "error"
    assert finished["checks"] == [{"status": "error", "detail": "no firmware worker took this run"}]
    usage = ledger.usage(run["id"])
    assert usage["status"] == "error"
    assert usage["started_at"] is None
    assert usage["finished_at"] is not None


def test_local_queued_run_never_expires(tmp_path):
    ledger, run = _queued_ledger(tmp_path, origin="local")
    ledger.expire_queued(QUEUED_LIMIT_SECONDS, now=_submitted(ledger, run["id"]) + 10 * QUEUED_LIMIT_SECONDS)
    assert ledger.get(run["id"])["status"] == "queued"


def test_old_ledger_run_without_submission_time_counts_from_first_sight(tmp_path):
    ledger, run = _queued_ledger(tmp_path)
    with sqlite3.connect(ledger.path) as db:
        db.execute("UPDATE runs SET submitted=NULL")
    ledger.expire_queued(QUEUED_LIMIT_SECONDS, now=1_000.0)
    assert _submitted(ledger, run["id"]) == 1_000.0
    ledger.expire_queued(QUEUED_LIMIT_SECONDS, now=1_000.0 + QUEUED_LIMIT_SECONDS - 1)
    assert ledger.get(run["id"])["status"] == "queued"
    ledger.expire_queued(QUEUED_LIMIT_SECONDS, now=1_000.0 + QUEUED_LIMIT_SECONDS)
    assert ledger.get(run["id"])["status"] == "error"


def test_existing_ledger_gains_the_submission_column(tmp_path):
    ledger, _ = _queued_ledger(tmp_path)
    with sqlite3.connect(ledger.path) as db:
        db.execute("ALTER TABLE runs DROP COLUMN submitted")
    reopened = Ledger(tmp_path / "firmware-lab")
    with sqlite3.connect(reopened.path) as db:
        assert "submitted" in {row[1] for row in db.execute("PRAGMA table_info(runs)")}


def test_claim_in_the_same_moment_is_not_expired(tmp_path):
    ledger, run = _queued_ledger(tmp_path)
    late = _submitted(ledger, run["id"]) + 2 * QUEUED_LIMIT_SECONDS
    claimed = ledger.claim("hosted")
    assert claimed["id"] == run["id"]
    ledger.expire_queued(QUEUED_LIMIT_SECONDS, now=late)
    assert ledger.get(run["id"])["status"] == "running"


def test_expiry_in_the_same_moment_prevents_the_claim(tmp_path):
    ledger, run = _queued_ledger(tmp_path)
    ledger.expire_queued(QUEUED_LIMIT_SECONDS, now=_submitted(ledger, run["id"]) + 2 * QUEUED_LIMIT_SECONDS)
    assert ledger.claim("hosted") is None
    assert ledger.get(run["id"])["status"] == "error"


@pytest.mark.parametrize("c6", [False, True])
@pytest.mark.parametrize("both", [False, True])
def test_live_worker_admits_a_hosted_run(tmp_path, c6, both):
    store = Store(tmp_path)
    design = esp_design("c6", C6_MPN) if c6 else firmware_design()
    name = design["name"]
    revision = store.save(design, None)["revision"]
    lab = Lab(store, "hosted")
    raw = assembled(esp_build(13), bootloader_offset=0) if c6 else b"x" * (4 * 1024 * 1024)
    roots = [c6_presence_root(tmp_path) if c6 else tmp_path]
    if both:
        roots.append(tmp_path if c6 else c6_presence_root(tmp_path))
    workers = []
    try:
        lab.register(name, revision, "U1", base64.b64encode(raw).decode())
        lab.scenario(name, revision, "U1", {"id": "functional", "end_ns": 100})
        for root in roots:
            workers.append(_worker(root))
        profiles = lab.capabilities(name)["profiles"]
        assert profiles["esp32-mini-1-n4"]["available"] is (not c6 or both)
        assert profiles["esp32-c6-mini-1-n4"]["available"] is (c6 or both)
        run = lab.run(name, revision, "U1", "functional")
        assert run["status"] == "queued"
        assert run["origin"] == "hosted"
        assert run["target"] == ("esp32-c6-mini-1-n4" if c6 else "esp32-mini-1-n4")
    finally:
        for process in workers:
            _stop(process, kill=True)


def test_worker_reconciliation_ends_runs_nobody_took(tmp_path):
    ledger, run = _queued_ledger(tmp_path)
    with sqlite3.connect(ledger.path) as db:
        db.execute("UPDATE runs SET submitted=submitted-?", (QUEUED_LIMIT_SECONDS + 1,))
    worker._reap_project("project", ledger.path.parent, FakeBackend().reap)
    assert ledger.get(run["id"])["status"] == "error"


def test_the_service_runs_exactly_what_the_parts_table_names():
    named = {(part["emulator"], part["chip"]) for part in EMULATOR_PARTS.values()}
    assert named == {(emulator_service.EMULATOR, emulator_service.CHIP), (emulator_service.C6, emulator_service.C6_CHIP),
                     (emulator_service.RENODE_STM32F4, emulator_service.RENODE_STM32F4_CHIP)}
    assert set(emulator_service.PARTS) == named
    for emulator, chip in named:
        assert emulator_service.machine(emulator) == chip
        assert emulator_service.PARTS[emulator, chip].profile == emulator
