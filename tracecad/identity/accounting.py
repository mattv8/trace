"""Hosted usage accounting, with offline job reconciliation."""

import fcntl
import json
import logging
import os
import sqlite3
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import chain, repeat
from pathlib import Path

import psycopg
from fastapi import HTTPException

from tracecad.firmware import owners
from tracecad.firmware.ledger import QUEUED_LIMIT_SECONDS, Reader
from tracecad.firmware.owners import FIRMWARE_BUDGET_BYTES
from tracecad.firmware.refusals import Conflict
from tracecad.store import RevisionConflict

from .context import Principal, current, require
from .db import audit, connect, now, uid
from .policy import effective_role, project_access

OFFLINE_KINDS = ("preview", "checks", "manufacturing")
MONTH_SECONDS = 30 * 24 * 60 * 60
MAX_PENDING_RUNS = 4  # Of a member: a long one, one of an agent, a live view and a short one.
PENDING_JOBS = 2
LISTS_AGAIN_SECONDS = (1, 5, 30, 60)
RUN_RESERVE_BYTES = 5 * 1024 * 1024
AUDIT_CATEGORIES = {
    "sign-ins": ["login", "logout", "logout-all", "session.revoke", "password.change",
                 "recovery.request", "user.password_reset", "account.recover",
                 "github.login", "github.verify", "github.password"],
    "access": ["oauth.consent", "oauth.issue", "oauth.refresh", "oauth.revoke", "token.create", "token.revoke",
               "invitation.create", "invitation.revoke", "invitation.accept", "user.status",
               "user.reset", "account.bootstrap", "github.request", "github.link", "github.unlink",
               "github.password.remove", "github.password.set", "github.request.approve", "github.request.reject"],
    "projects": ["project.adopt", "project.save", "project.restore", "project.archive",
                 "project.unarchive", "project.member.grant", "project.member.revoke",
                 "project.access.update", "project.member.leave", "project.owner.transfer", "project.note.remove"],
    "jobs": ["job.submit", "job.sign_off", "first_article.approve", "simulation.start", "simulation.finish", "firmware.run"],
}
_LOG = logging.getLogger(__name__)


def _files_size(root: Path) -> tuple[int, int]:
    size = count = 0
    if root.is_symlink() or not root.is_dir():
        return size, count
    for directory, folders, files in os.walk(root, followlinks=False):
        folders[:] = [name for name in folders if not (Path(directory) / name).is_symlink()]
        for name in files:
            path = Path(directory) / name
            try:
                if not path.is_symlink() and path.is_file():
                    size += path.stat().st_size
                    count += 1
            except FileNotFoundError:
                continue
    return size, count


def _reconcile(conn, store, user_id=None):
    rows = conn.execute(
        """SELECT j.id, j.job_id, p.slug FROM job_usage j
           JOIN projects p ON p.id = j.project_id
           WHERE j.job_kind IN ('preview', 'checks', 'manufacturing', 'route_candidate')
             AND j.status IN ('queued', 'running')
             AND (%s::text IS NULL OR j.user_id = %s) FOR UPDATE OF j""", (user_id, user_id),
    ).fetchall()
    for row in rows:
        try:
            directory = store.job_dir(row["slug"], row["job_id"])
            job = json.loads((directory / "job.json").read_text())
            if job.get("id") != row["job_id"] or job.get("status") not in {
                "queued", "running", "ready", "partial", "failed",
            }:
                continue
            artifact_bytes, _ = _files_size(directory / "files")
            conn.execute(
                """UPDATE job_usage SET status = %s, started_at = %s, finished_at = %s,
                   duration_ms = %s, artifact_bytes = %s WHERE id = %s""",
                (job["status"], job.get("started_at"), job.get("finished_at"),
                 job.get("duration_ms"), artifact_bytes, row["id"]),
            )
        except (OSError, ValueError, TypeError):
            continue


def _firmware_ledger(store, name):
    from tracecad.firmware.ledger import Ledger

    root = store._project(name) / "firmware-lab"
    if not (root / "ledger.sqlite3").is_file():
        return None
    return Ledger(root)


@contextmanager
def _publish_lock(root, *, blocking):
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".publish.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _update_firmware_usage(conn, row, usage):
    status = usage["status"] if usage else "error"
    status = {"pass": "ready", "fail": "ready", "unknown": "ready", "error": "failed"}.get(status, status)
    conn.execute(
        """UPDATE job_usage SET status = %s, started_at = %s, finished_at = %s,
           duration_ms = %s WHERE id = %s""",
        (status, usage["started_at"] if usage else None, usage["finished_at"] if usage else None,
         usage["duration_ms"] if usage else None, row["id"]),
    )


def _reconcile_firmware(conn, store, user_id=None, owner_id=None):
    rows = conn.execute(
        """SELECT j.id, j.job_id, p.slug FROM job_usage j
           JOIN projects p ON p.id = j.project_id
           WHERE j.job_kind LIKE 'firmware:%%' AND j.status IN ('queued', 'running')
             AND (%s::text IS NULL OR j.user_id = %s OR p.owner_id = %s)
           FOR UPDATE OF j""", (user_id, user_id, owner_id),
    ).fetchall()
    for row in rows:
        try:
            ledger = _firmware_ledger(store, row["slug"])
            if ledger:
                ledger.expire_queued(QUEUED_LIMIT_SECONDS)
            usage = ledger.usage(row["job_id"]) if ledger else None
        except KeyError:
            usage = None
        except (sqlite3.Error, OSError):
            continue
        if usage is None:
            root = store._project(row["slug"]) / "firmware-lab"
            try:
                with _publish_lock(root, blocking=False) as acquired:
                    if not acquired:
                        continue
                    ledger = _firmware_ledger(store, row["slug"])
                    try:
                        usage = ledger.usage(row["job_id"]) if ledger else None
                    except KeyError:
                        usage = None
                    _update_firmware_usage(conn, row, usage)
            except (sqlite3.Error, OSError):
                continue
            continue
        _update_firmware_usage(conn, row, usage)


def lock_firmware(conn, user_id: str) -> None:
    """One admission at a time for this member, as a starter of runs and as an owner of storage."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('firmware:' || %s, 0))", (user_id,))


def _owner_firmware_scan(conn, store, owner_id, *, exclude_project: str | None = None):
    projects = conn.execute("SELECT slug FROM projects WHERE owner_id = %s", (owner_id,)).fetchall()
    unpublished = conn.execute(
        """SELECT p.slug, j.job_id FROM job_usage j JOIN projects p ON p.id = j.project_id
           WHERE p.owner_id=%s AND j.job_kind LIKE 'firmware:%%'
             AND j.status IN ('queued', 'running')""", (owner_id,),
    ).fetchall()
    pending_by_project = defaultdict(list)
    for row in unpublished:
        pending_by_project[row["slug"]].append(row["job_id"])
    used = reserved = 0
    owner_inodes = {}
    other_project_inodes = set()
    try:
        for project in projects:
            name = project["slug"]
            reader = Reader(store._project(name) / "firmware-lab")
            known_runs = set()
            pending = 0
            if reader.path.exists():
                with reader._db() as db:
                    known_runs = {row[0] for row in db.execute("SELECT id FROM runs")}
                    pending = db.execute(
                        "SELECT count(*) FROM runs WHERE status IN ('queued', 'running')"
                    ).fetchone()[0]
            for run_id in pending_by_project[name]:
                if run_id not in known_runs:
                    reserved += RUN_RESERVE_BYTES
            db_bytes, inodes = reader.retained_usage()
            used += db_bytes
            owner_inodes.update(inodes)
            reserved += pending * RUN_RESERVE_BYTES
            if name != exclude_project:
                other_project_inodes.update(inodes)
    except (sqlite3.Error, OSError) as error:
        raise Conflict("storage-unavailable", "firmware storage unavailable") from error
    return used, reserved, owner_inodes, other_project_inodes


def _firmware_totals(conn, store, owner_id):
    used, reserved, owner_inodes, _ = _owner_firmware_scan(conn, store, owner_id)
    return used + sum(owner_inodes.values()), reserved


def _storage_access(conn, principal, name, *, archived_owner=False):
    owner_id = principal.user_id
    project_id = None
    if name is not None:
        row = conn.execute("SELECT owner_id FROM projects WHERE slug = %s", (name,)).fetchone()
        if not row:
            raise FileNotFoundError(name)
        owner_id = row["owner_id"]
    for user_id in sorted({principal.user_id, owner_id}):
        lock_firmware(conn, user_id)
    if name is not None:
        row = conn.execute("SELECT id, owner_id, state FROM projects WHERE slug = %s FOR UPDATE", (name,)).fetchone()
        if not row:
            raise FileNotFoundError(name)
        if row["owner_id"] != owner_id:
            raise RuntimeError("project owner changed; retry")
        if archived_owner and row["state"] == "archived" and owner_id == principal.user_id:
            project_id = row["id"]
        else:
            project_id, _ = project_access(conn, name, principal.user_id, "read")
    return project_id, owner_id


def _storage_clear(store, principal, name, ids):
    with connect(principal.db, write=True) as conn:
        project_id, owner_id = _storage_access(conn, principal, name, archived_owner=True)
        if owner_id != principal.user_id:
            raise PermissionError("only the project owner may delete firmware records")
        _reconcile_firmware(conn, store._store, principal.user_id, owner_id)
        with store._store._lock(name):
            ledger = _firmware_ledger(store._store, name)
            if ledger is None or not set(ids).issubset({row["id"] for row in ledger.disposable()}):
                raise ValueError("run is missing or protected")
            _ensure_settled(conn, project_id, ids)
            audit(conn, principal.user_id, "firmware.storage.clear.intent", project_id=project_id,
                  target_type="project", target_id=project_id, source=principal.source, metadata={"ids": ids})

    with connect(principal.db, write=True) as conn:
        checked_project, checked_owner = _storage_access(conn, principal, name, archived_owner=True)
        if checked_project != project_id or checked_owner != principal.user_id:
            raise PermissionError("only the project owner may delete firmware records")
        with store._store._lock(name):
            _ensure_settled(conn, project_id, ids)
            ledger = _firmware_ledger(store._store, name)
            if ledger is None:
                raise ValueError("run is missing or protected")
            freed = ledger.clear_selected(ids)

    with connect(principal.db, write=True) as conn:
        audit(conn, principal.user_id, "firmware.storage.clear", project_id=project_id,
              target_type="project", target_id=project_id, source=principal.source,
              metadata={"ids": ids, "freed_bytes": freed})
    return freed


def _ensure_settled(conn, project_id, ids):
    pending = conn.execute(
        """SELECT 1 FROM job_usage WHERE project_id=%s AND job_id=ANY(%s)
           AND job_kind LIKE 'firmware:%%' AND status IN ('queued', 'running') LIMIT 1""",
        (project_id, ids),
    ).fetchone()
    if pending:
        raise Conflict("storage-unavailable", "firmware usage is not settled")


def firmware_storage(store, name: str | None = None, ids: list[str] | None = None,
                     scenario_id: str | None = None) -> dict:
    from .scoped_store import ScopedStore

    if not isinstance(store, ScopedStore):
        raise TypeError("firmware storage requires a scoped store")
    if ids is not None and name is None:
        raise ValueError("project required for deletion")
    principal = require()
    freed = _storage_clear(store, principal, name, ids) if ids is not None else None
    with connect(principal.db, write=True) as conn:
        _, owner_id = _storage_access(conn, principal, name, archived_owner=ids is not None)
        is_owner = owner_id == principal.user_id
        _reconcile_firmware(conn, store._store, principal.user_id, owner_id)
        used, reserved = _firmware_totals(conn, store._store, owner_id)
        result = {"used_bytes": used, "reserved_bytes": reserved,
                  "available_bytes": max(0, FIRMWARE_BUDGET_BYTES - used - reserved),
                  "limit_bytes": FIRMWARE_BUDGET_BYTES}
        if is_owner:
            records = []
            try:
                for project in conn.execute("SELECT slug FROM projects WHERE owner_id = %s ORDER BY slug", (owner_id,)):
                    ledger = _firmware_ledger(store._store, project["slug"])
                    if ledger:
                        records.extend({"project": project["slug"], **{k: row[k] for k in
                                       ("id", "kind", "scenario", "estimated_bytes")}}
                                       for row in ledger.disposable())
            except (sqlite3.Error, OSError) as error:
                raise Conflict("storage-unavailable", "firmware storage unavailable") from error
            result["records"] = records
            if scenario_id is not None and name is not None:
                matches = [row for row in records if row["project"] == name and row["scenario"] == scenario_id]
                if matches:
                    result["estimate_bytes"] = matches[-1]["estimated_bytes"]
            if freed is not None:
                result["freed_bytes"] = freed
        return result


def _write_owner_list(conn, root: Path, owner_id: str) -> None:
    rows = conn.execute("SELECT slug FROM projects WHERE owner_id = %s", (owner_id,)).fetchall()
    owners.write(root, owner_id, (row["slug"] for row in rows))


def write_owner_lists(dsn: str, root: Path, owner_ids: Iterable[str]) -> None:
    """Tell the worker again which projects these owners have, each as the database says under the lock on the owner."""
    for owner_id in owner_ids:
        with connect(dsn, write=True) as conn:
            lock_firmware(conn, owner_id)
            _write_owner_list(conn, root, owner_id)


def write_all_owner_lists(dsn: str, store) -> None:
    """At the start of the server. Lists of owners who have no project any more are written too: they may name one."""
    with connect(dsn) as conn:
        known = {row["owner_id"] for row in conn.execute("SELECT DISTINCT owner_id FROM projects")}
    write_owner_lists(dsn, store.root, sorted(known | owners.listed(store.root)))
    owners.write_ready(store.root)


def _has_written(write: Callable[[], None]) -> bool:
    try:
        write()
    except Exception as error:  # noqa: BLE001 - the database or the disk may be away for a while
        _LOG.warning("Lists of owners not written: %s", type(error).__name__)
        return False
    return True


def insist(write: Callable[[], None]) -> None:
    """Try again until the lists stand. Each attempt asks the database anew, so a late one writes nothing old."""
    for pause in chain(LISTS_AGAIN_SECONDS, repeat(LISTS_AGAIN_SECONDS[-1])):
        if _has_written(write):
            return
        time.sleep(pause)


def insist_in_background(write: Callable[[], None]) -> None:
    threading.Thread(target=insist, args=(write,), name="owner-lists", daemon=True).start()


def write_now_or_insist(write: Callable[[], None]) -> None:
    """Whoever asks gets an answer after the first attempt."""
    if not _has_written(write):
        insist_in_background(write)


class _FirmwareAccount:
    def __init__(self, conn=None, store=None, principal=None, project_id=None, owner_id=None, revision=None, name=None):
        self.conn = conn
        self.store = store
        self.principal = principal
        self.project_id = project_id
        self.owner_id = owner_id
        self.revision = revision
        self.project_name = name
        self.pending_record = None
        self.committed = False
        self.commit_detail = ""

    def mark_committed(self, detail: str = "") -> None:
        self.committed = True
        self.commit_detail = detail

    def admit_bytes(self, ledger, incoming, *, preserve_source=False, image=None) -> int:
        """Admit `incoming` bytes, and the image `image` = (inode, size, linked) if the owner does not already retain it.

        Returns the image bytes charged. One scan of the owner's ledgers decides both the quota and that credit.
        """
        if self.conn is None:
            return 0 if image is None or image[2] else image[1]
        if not preserve_source:
            _reconcile_firmware(self.conn, self.store, self.principal.user_id, self.owner_id)
        db_bytes, reserved, owner_inodes, other_project_inodes = _owner_firmware_scan(
            self.conn, self.store, self.owner_id, exclude_project=self.project_name
        )
        try:
            total = db_bytes + reserved + sum(owner_inodes.values())
            image_bytes = 0 if image is None or image[0] in owner_inodes else image[1]
            missing = total + incoming + image_bytes - FIRMWARE_BUDGET_BYTES
            if missing > 0 and not preserve_source and ledger is not None:
                missing -= ledger.reclaim(self.revision, missing, shared_inodes=other_project_inodes)
        except (sqlite3.Error, OSError) as error:
            raise Conflict("storage-unavailable", "firmware storage unavailable") from error
        if missing > 0:
            error = Conflict("storage-full", "firmware storage budget reached")
            error.shortfall_bytes = missing
            error.image_bytes = image_bytes
            raise error
        return image_bytes

    def other_project_inodes(self) -> set[tuple[int, int]]:
        """The images that the owner's other projects keep, so that removing them here frees nothing."""
        return _owner_firmware_scan(self.conn, self.store, self.owner_id, exclude_project=self.project_name)[3]

    def check_upload_budget(self, reader: Reader, metadata_bytes: int, image_bytes: int, *,
                            image_inode: tuple[int, int] | None = None, allow_over_budget: bool = False) -> dict | None:
        """Refuse an upload that would not fit even after reclaiming, without reclaiming anything yet.

        `allow_over_budget` only reports, for an image the project already stores: its commit admits and reclaims no bytes.
        """
        if self.conn is None:
            return None
        _reconcile_firmware(self.conn, self.store, self.principal.user_id, self.owner_id)
        db_bytes, reserved, owner_inodes, other_project_inodes = _owner_firmware_scan(
            self.conn, self.store, self.owner_id, exclude_project=self.project_name
        )
        used = db_bytes + sum(owner_inodes.values())
        charged_image_bytes = 0 if image_inode is not None and image_inode in owner_inodes else image_bytes
        additional_bytes = 0 if allow_over_budget else charged_image_bytes + metadata_bytes
        raw_missing = 0 if allow_over_budget else max(0, used + reserved + additional_bytes - FIRMWARE_BUDGET_BYTES)
        max_reclaimable = 0
        if raw_missing > 0:
            try:
                max_reclaimable, _ = reader.reclaimable_upper_bound(self.revision, shared_inodes=other_project_inodes)
            except (sqlite3.Error, OSError) as error:
                raise Conflict("storage-unavailable", "firmware storage unavailable") from error
        if raw_missing > max_reclaimable:
            error = Conflict("storage-full", "firmware storage budget reached")
            error.shortfall_bytes = raw_missing - max_reclaimable
            error.image_bytes = charged_image_bytes
            error.additional_bytes = {"image_bytes": charged_image_bytes, "metadata_bytes": metadata_bytes,
                                      "total_bytes": additional_bytes}
            raise error
        return {"used_bytes": used, "reserved_bytes": reserved,
                "available_bytes": max(0, FIRMWARE_BUDGET_BYTES - used - reserved),
                "limit_bytes": FIRMWARE_BUDGET_BYTES, "estimated_additional_bytes": additional_bytes,
                "reclaim_needed_bytes": raw_missing}

    def admit_run(self, ledger, source_run=None):
        if self.conn is None:
            return
        _reconcile_firmware(self.conn, self.store, self.principal.user_id, self.owner_id)
        pending = self.conn.execute(
            """SELECT count(*) AS n FROM job_usage WHERE user_id = %s
               AND job_kind LIKE 'firmware:%%' AND status IN ('queued', 'running')""",
            (self.principal.user_id,),
        ).fetchone()["n"]
        if pending >= MAX_PENDING_RUNS:
            raise Conflict("too-many-runs", "too many pending firmware runs")
        ledger.check_run_capacity()
        self.admit_bytes(ledger, RUN_RESERVE_BYTES, preserve_source=source_run is not None)

    def prepare_run(self, kind):
        run_id = uid()
        if self.conn is None:
            return run_id
        self.conn.execute(
            """INSERT INTO job_usage (id, job_kind, job_id, project_id, user_id, submitted_at, status)
               VALUES (%s, %s, %s, %s, %s, %s, 'queued')""",
            (uid(), f"firmware:{kind}", run_id, self.project_id, self.principal.user_id, now()),
        )
        audit(self.conn, self.principal.user_id, "firmware.run", project_id=self.project_id,
              target_type="job", target_id=run_id, source=self.principal.source)
        self.conn.commit()
        self.pending_record = run_id
        return run_id

    @contextmanager
    def publishing(self, ledger):
        if self.conn is None:
            yield
        else:
            with _publish_lock(ledger.root, blocking=True):
                yield

    def enqueued(self):
        self.pending_record = None


def owner_project_slugs(conn, owner_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT slug FROM projects WHERE owner_id = %s AND state = 'active' AND archived_at IS NULL ORDER BY slug",
        (owner_id,),
    ).fetchall()
    return [row["slug"] for row in rows]


def verify_reuse_source(conn, principal: Principal, owner_id: str, source_project: str) -> None:
    """Lock the project that holds a cached part, and refuse if the member may no longer run its firmware."""
    row = conn.execute(
        "SELECT id, owner_id, state, archived_at FROM projects WHERE slug = %s FOR UPDATE", (source_project,)
    ).fetchone()
    is_reusable = (row is not None and row["owner_id"] == owner_id
                   and row["state"] == "active" and row["archived_at"] is None)
    if is_reusable:
        try:
            project_id, _ = project_access(conn, source_project, principal.user_id, "run")
            is_reusable = project_id == row["id"]
        except (FileNotFoundError, PermissionError):
            is_reusable = False
    if not is_reusable:
        raise Conflict("upload-source-gone", "Cached firmware source is no longer accessible; prepare a new upload.")


def _lock_firmware_project(conn, principal: Principal, name: str, capability: str) -> tuple[str, str]:
    """Lock the member, the owner and the project, in this order. Returns the ids of the project and its owner."""
    row = conn.execute("SELECT owner_id FROM projects WHERE slug = %s", (name,)).fetchone()
    if not row:
        raise FileNotFoundError(name)
    owner_id = row["owner_id"]
    for user_id in sorted({principal.user_id, owner_id}):
        lock_firmware(conn, user_id)
    conn.execute("SELECT id FROM users WHERE id = %s FOR KEY SHARE", (principal.user_id,))
    project_id, _ = project_access(conn, name, principal.user_id, capability, lock=True)
    if conn.execute("SELECT owner_id FROM projects WHERE id = %s", (project_id,)).fetchone()["owner_id"] != owner_id:
        raise RuntimeError("project owner changed; retry")
    return project_id, owner_id


def _editable_siblings(conn, principal: Principal, owner_id: str, name: str) -> list[str]:
    """The other active projects of this owner that the member may change."""
    rows = conn.execute(
        """SELECT p.slug, p.general_access, owner.status AS owner_status, m.role AS direct_role
           FROM projects p JOIN users owner ON owner.id = p.owner_id
           LEFT JOIN project_members m ON m.project_id = p.id AND m.user_id = %s
           WHERE p.owner_id = %s AND p.slug <> %s AND p.state = 'active' AND p.archived_at IS NULL""",
        (principal.user_id, owner_id, name),
    ).fetchall()
    return sorted(
        row["slug"] for row in rows
        if effective_role(owner_id, principal.user_id, row["direct_role"], row["general_access"],
                          owner_active=row["owner_status"] == "active") in {"owner", "editor"}
    )


def _inspect_head(store, name: str, expected: str) -> dict:
    project = store.inspect(name)
    if project["revision"] != expected:
        raise RevisionConflict("revision conflict")
    return project


@contextmanager
def firmware_prepare_context(store, name: str, expected: str):
    """The design, the account and the projects to reuse parts from, for an upload that is only announced."""
    from .scoped_store import ScopedStore

    if not isinstance(store, ScopedStore):
        yield _inspect_head(store, name, expected)["design"], _FirmwareAccount(), [name]
        return
    principal = require()
    with connect(principal.db, write=True) as conn:
        project_id, owner_id = _lock_firmware_project(conn, principal, name, "write")
        accessible_projects = [name, *_editable_siblings(conn, principal, owner_id, name)]
        project = _inspect_head(store._store, name, expected)
        account = _FirmwareAccount(conn, store._store, principal, project_id, owner_id, expected, name)
        yield project["design"], account, accessible_projects


@contextmanager
def firmware_admission(store, name, expected, capability):
    from .scoped_store import ScopedStore

    principal = current()
    if principal is None and isinstance(store, ScopedStore):
        require()
    if principal is None or not isinstance(store, ScopedStore):
        with store.firmware_write(name, expected, capability) as design:
            yield design, _FirmwareAccount()
        return
    if capability == "share" and (principal.source != "web" or not principal.session_id):
        raise PermissionError("Firmware exceptions require an interactive session")
    account = None
    finished = False
    try:
        with connect(principal.db, write=True) as conn:
            project_id, owner_id = _lock_firmware_project(conn, principal, name, capability)
            _write_owner_list(conn, store.root, owner_id)
            account = _FirmwareAccount(conn, store._store, principal, project_id, owner_id, expected, name)
            with store._store.firmware_write(name, expected, capability) as design:
                yield design, account
            finished = True
    except BaseException as error:
        if isinstance(error, psycopg.Error) and finished and account and account.committed:
            _LOG.warning("Firmware identity transaction after commit for %s (%s): %s",
                         name, account.commit_detail, type(error).__name__)
            return
        if account and account.pending_record:
            try:
                with connect(principal.db, write=True) as conn:
                    conn.execute("SELECT id FROM projects WHERE id = %s FOR UPDATE", (account.project_id,))
                    conn.execute(
                        """UPDATE job_usage SET status='failed', finished_at=%s
                           WHERE job_id=%s AND project_id=%s AND job_kind LIKE 'firmware:%%'
                             AND status IN ('queued', 'running')""",
                        (now(), account.pending_record, account.project_id),
                    )
            except Exception as cleanup_error:  # noqa: BLE001 - preserve the original failure
                error.add_note(f"Could not mark firmware usage as failed: {cleanup_error}")
        raise


@contextmanager
def submit_job(store, name, job):
    principal = current()
    if principal is None:
        yield
        return
    with connect(principal.db, write=True) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('jobs:' || %s, 0))", (principal.user_id,))
        project_id, _ = project_access(conn, name, principal.user_id, "run", lock=True)
        _reconcile(conn, getattr(store, "_store", store), principal.user_id)
        pending = conn.execute(
            """SELECT count(*) AS n FROM job_usage WHERE user_id = %s
               AND job_kind IN ('preview', 'checks', 'manufacturing', 'route_candidate')
               AND status IN ('queued', 'running')""", (principal.user_id,),
        ).fetchone()["n"]
        if pending >= PENDING_JOBS:
            raise RuntimeError(f"too many pending jobs: at most {PENDING_JOBS} per account; wait until one finishes")
        conn.execute(
            """INSERT INTO job_usage
               (id, job_kind, job_id, project_id, user_id, submitted_at, status)
               VALUES (%s, %s, %s, %s, %s, %s, 'queued')""",
            (uid(), job["kind"], job["id"], project_id, principal.user_id, now()),
        )
        audit(conn, principal.user_id, "job.submit", project_id=project_id,
              target_type="job", target_id=job["id"], source=principal.source)
        yield


@dataclass(frozen=True)
class Usage:
    """One simulation of a hosted member in the books. Nothing is held between its start and its end."""

    job_id: str
    kind: str
    project_id: str
    user_id: str
    source: str
    db: str = field(repr=False)


def open_usage(name: str, kind: str) -> Usage | None:
    """Check the right to run and note the start. None without accounts."""
    principal = current()
    if principal is None:
        return None
    with connect(principal.db, write=True) as conn:
        project_id, _ = project_access(conn, name, principal.user_id, "run", lock=True)
        usage = Usage(uid(), f"simulation:{kind}", project_id, principal.user_id, principal.source, principal.db)
        timestamp = now()
        conn.execute(
            """INSERT INTO job_usage
               (id, job_kind, job_id, project_id, user_id, submitted_at, started_at, status)
               VALUES (%s, %s, %s, %s, %s, %s, %s, 'running')""",
            (uid(), usage.kind, usage.job_id, project_id, principal.user_id, timestamp, timestamp),
        )
        audit(conn, principal.user_id, "simulation.start", project_id=project_id,
              target_type="job", target_id=usage.job_id, source=principal.source)
    return usage


def close_usage(usage: Usage, seconds: float, *, succeeded: bool) -> None:
    status, outcome = ("ready", "success") if succeeded else ("failed", "failure")
    with connect(usage.db, write=True) as conn:
        conn.execute("SELECT id FROM projects WHERE id = %s FOR UPDATE", (usage.project_id,))
        conn.execute("UPDATE job_usage SET status = %s, finished_at = %s, duration_ms = %s WHERE job_kind = %s AND job_id = %s",
                     (status, now(), int(seconds * 1000), usage.kind, usage.job_id))
        audit(conn, usage.user_id, "simulation.finish", project_id=usage.project_id,
              target_type="job", target_id=usage.job_id, source=usage.source, outcome=outcome)


def close_abandoned_usage(dsn: str, living: Collection[str]) -> None:
    """Close the simulations of servers that are gone: all that are open, except the job ids that still run."""
    timestamp = now()
    with connect(dsn, write=True) as conn:
        conn.execute(
            """UPDATE job_usage SET status = 'failed', finished_at = %s,
               duration_ms = GREATEST(0, (%s - started_at) * 1000)
               WHERE job_kind LIKE 'simulation:%%' AND status = 'running' AND NOT job_id = ANY(%s)""",
            (timestamp, timestamp, list(living)),
        )


def close_settled_usage(dsn: str, job_id: str, seconds: float, *, succeeded: bool) -> None:
    """Close the simulation of a run whose process is gone."""
    with connect(dsn, write=True) as conn:
        conn.execute("""UPDATE job_usage SET status = %s, finished_at = %s, duration_ms = %s
                        WHERE job_id = %s AND job_kind LIKE 'simulation:%%' AND status = 'running'""",
                     ("ready" if succeeded else "failed", now(), int(seconds * 1000), job_id))


def has_succeeded(report: dict) -> bool:
    return report.get("status") not in {"unavailable", "failed", "fail", "error"}


def run_simulation(name: str, kind: str, operation: Callable[[], dict]) -> dict:
    """A short calculation that needs no place in the queue of Lab runs."""
    usage = open_usage(name, kind)
    if usage is None:
        return operation()
    start, succeeded = time.monotonic(), False
    try:
        result = operation()
        succeeded = has_succeeded(result)
        return result
    finally:
        close_usage(usage, time.monotonic() - start, succeeded=succeeded)


def _admin(conn, principal):
    user = conn.execute("SELECT site_role, status FROM users WHERE id = %s", (principal.user_id,)).fetchone()
    if not user or user["site_role"] != "admin" or user["status"] != "active":
        raise HTTPException(status_code=403, detail="Admin required")


def install(app, store):
    @app.get("/api/admin/usage")
    def usage():
        principal = require()
        with connect(principal.db, write=True) as conn:
            _admin(conn, principal)
            _reconcile(conn, store)
            _reconcile_firmware(conn, store)
        with connect(principal.db, write=True) as conn:
            _admin(conn, principal)
            projects = conn.execute("SELECT id, slug FROM projects").fetchall()
            for project in projects:
                root = store.root / "projects" / project["slug"]
                total, _ = _files_size(root)
                revisions = root / "revisions"
                revision_count = sum(p.is_dir() and not p.is_symlink() for p in revisions.iterdir()) \
                    if not root.is_symlink() and revisions.is_dir() and not revisions.is_symlink() else 0
                _, artifact_count = _files_size(root / "jobs") if not root.is_symlink() else (0, 0)
                conn.execute(
                    """INSERT INTO storage_usage (project_id, measured_at, total_bytes, revision_count, artifact_count)
                       VALUES (%s, %s, %s, %s, %s) ON CONFLICT (project_id) DO UPDATE
                       SET measured_at = EXCLUDED.measured_at, total_bytes = EXCLUDED.total_bytes,
                           revision_count = EXCLUDED.revision_count, artifact_count = EXCLUDED.artifact_count""",
                    (project["id"], now(), total, revision_count, artifact_count),
                )
            return conn.execute(
                """SELECT u.id AS user_id, u.email,
                   (SELECT count(*) FROM projects p WHERE p.owner_id = u.id) AS projects,
                   COALESCE((SELECT sum(s.revision_count) FROM projects p JOIN storage_usage s
                     ON s.project_id = p.id WHERE p.owner_id = u.id), 0) AS revisions,
                   (SELECT count(*) FROM job_usage j WHERE j.user_id = u.id AND j.submitted_at >= %s) AS jobs,
                   COALESCE((SELECT sum(j.duration_ms) FROM job_usage j WHERE j.user_id = u.id
                     AND j.submitted_at >= %s), 0) AS duration_ms,
                   COALESCE((SELECT sum(s.total_bytes) FROM projects p JOIN storage_usage s
                     ON s.project_id = p.id WHERE p.owner_id = u.id), 0) AS total_bytes,
                   (SELECT count(*) FROM job_usage j WHERE j.user_id = u.id
                     AND j.submitted_at >= %s AND j.status = 'failed') AS failed_jobs,
                   GREATEST(u.last_login_at,
                     (SELECT max(j.submitted_at) FROM job_usage j WHERE j.user_id = u.id),
                     (SELECT max(a.created_at) FROM audit_events a WHERE a.actor_user_id = u.id))
                     AS last_active_at
                   FROM users u ORDER BY u.email""",
                (now() - MONTH_SECONDS,) * 3,
            ).fetchall()

    @app.get("/api/admin/audit")
    def audit_events(before: str | None = None, category: str | None = None, failures: bool = False):
        principal = require()
        with connect(principal.db) as conn:
            _admin(conn, principal)
            if category is not None and category not in AUDIT_CATEGORIES:
                raise HTTPException(status_code=422, detail="Unknown category")
            return conn.execute(
                """SELECT a.id, a.created_at, a.action, u.email, a.source, a.outcome,
                          t.email AS target_email, p.slug AS project FROM audit_events a
                   LEFT JOIN users u ON u.id = a.actor_user_id
                   LEFT JOIN users t ON a.target_type = 'user' AND t.id = a.target_id
                   LEFT JOIN projects p ON p.id = a.project_id
                   WHERE (%(actions)s::text[] IS NULL OR a.action = ANY(%(actions)s))
                     AND (NOT %(failures)s OR a.outcome <> 'success')
                     AND (%(before)s::text IS NULL OR (a.created_at, a.id) <
                          (SELECT created_at, id FROM audit_events WHERE id = %(before)s))
                   ORDER BY a.created_at DESC, a.id DESC LIMIT 100""",
                {"actions": AUDIT_CATEGORIES.get(category), "failures": failures, "before": before},
            ).fetchall()
