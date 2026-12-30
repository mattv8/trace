"""Revision-keyed, immutable diagnostic suite snapshots."""

import hashlib
import json
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path

from ..store import RevisionConflict, _sync_directory
from .contracts import (
    MAX_DIAGNOSTIC_CASES,
    DiagnosticSuiteSpec,
    validate_diagnostic_suite,
)

_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_AUDIT_RECEIPT = ContextVar("diagnostic_suite_audit_receipt", default=None)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    digest TEXT PRIMARY KEY, revision TEXT NOT NULL, parent_digest TEXT,
    created_at TEXT NOT NULL, actor TEXT, bench_count INTEGER NOT NULL, note TEXT
);
CREATE TABLE IF NOT EXISTS heads (
    revision TEXT PRIMARY KEY, digest TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_receipts (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, user_id TEXT NOT NULL,
    revision TEXT NOT NULL, source TEXT NOT NULL, created_at INTEGER NOT NULL
);
"""


def _database(root: Path, *, write: bool) -> sqlite3.Connection:
    if write:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        index = root / "index.sqlite3"
        if not index.exists():
            fd, temporary = tempfile.mkstemp(dir=root, prefix=".index-", suffix=".sqlite3")
            os.close(fd)
            try:
                with closing(sqlite3.connect(temporary)) as initial:
                    initial.execute("PRAGMA journal_mode=DELETE")
                    initial.executescript(_SCHEMA)
                os.replace(temporary, index)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        db = sqlite3.connect(index)
        db.execute("PRAGMA journal_mode=DELETE")
        db.executescript(_SCHEMA)
    else:
        index = root / "index.sqlite3"
        with index.open("rb") as stream:
            header = stream.read(20)
        wal = root / "index.sqlite3-wal"
        legacy_wal = len(header) >= 20 and header[18] == 2
        if legacy_wal and wal.exists() and not (root / "index.sqlite3-shm").exists():
            raise ValueError("diagnostic suite index needs a write operation to recover")
        legacy_wal = legacy_wal and not wal.exists()
        db = sqlite3.connect(index.resolve().as_uri() + ("?mode=ro&immutable=1" if legacy_wal else "?mode=ro"), uri=True)
    db.row_factory = sqlite3.Row
    return db


def _audit_receipts(root: Path, ids: list[str]) -> dict[str, dict]:
    if not (root / "index.sqlite3").is_file():
        return {}
    with closing(_database(root, write=False)) as db:
        table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit_receipts'").fetchone()
        if table is None:
            return {}
        receipts = {}
        for receipt_id in ids:
            row = db.execute("SELECT * FROM audit_receipts WHERE id = ?", (receipt_id,)).fetchone()
            if row is not None:
                receipts[receipt_id] = dict(row)
        return receipts


def _acknowledge_audits(root: Path, ids: list[str]) -> None:
    with closing(_database(root, write=True)) as db, db:
        db.executemany("DELETE FROM audit_receipts WHERE id = ?", ((receipt_id,) for receipt_id in ids))


def _pending_receipt(root: Path, receipt: dict, revision: str) -> None:
    directory = root / "audit-pending"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    _sync_directory(root)
    descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=".receipt-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump({**receipt, "revision": revision}, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, directory / f'{receipt["id"]}.json')
        _sync_directory(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _blob(root: Path, digest: str) -> bytes:
    if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        raise ValueError("invalid diagnostic suite digest")
    body = (root / "snapshots" / f"{digest}.json").read_bytes()
    if hashlib.sha256(body).hexdigest() != digest:
        raise ValueError("diagnostic suite snapshot has changed")
    return body


def _head(db: sqlite3.Connection, revision: str) -> str | None:
    row = db.execute("SELECT digest FROM heads WHERE revision = ?", (revision,)).fetchone()
    return row["digest"] if row else None


def _suites_dir(store, name: str, *, recover: bool = True) -> Path:
    if not recover and hasattr(store, "diagnostic_suites_dir_readonly"):
        return store.diagnostic_suites_dir_readonly(name)
    return store.diagnostic_suites_dir(name)


def current(store, name: str, revision: str, *, recover: bool = True) -> dict:
    root = _suites_dir(store, name, recover=recover)
    empty = {"revision": revision, "digest": None, "parent_digest": None,
             "spec": {"testbenches": [], "requirements": {}}, "created_at": None, "actor": None, "note": None}
    if not (root / "index.sqlite3").is_file():
        return empty
    with closing(_database(root, write=False)) as db:
        digest = _head(db, revision)
        if digest is None:
            return empty
        return _record(root, db, digest)


def _record(root: Path, db: sqlite3.Connection, digest: str) -> dict:
    snapshot = json.loads(_blob(root, digest))
    row = db.execute("SELECT created_at, actor, note FROM snapshots WHERE digest = ?", (digest,)).fetchone()
    return {**snapshot, "digest": digest, "created_at": row["created_at"] if row else None,
            "actor": row["actor"] if row else None, "note": row["note"] if row else None}


def pinned(store, name: str, digest: str) -> dict:
    """Reopen an immutable snapshot for a queued solve without waiting for the mutable history index."""
    root = _suites_dir(store, name, recover=False)
    return {**json.loads(_blob(root, digest)), "digest": digest}


def get_snapshot(store, name: str, digest: str, *, recover: bool = True) -> dict:
    root = _suites_dir(store, name, recover=recover)
    if not (root / "index.sqlite3").is_file():
        snapshot = json.loads(_blob(root, digest))
        return {**snapshot, "digest": digest, "created_at": None, "actor": None, "note": None}
    with closing(_database(root, write=False)) as db:
        return _record(root, db, digest)


def history(store, name: str, revision: str) -> list[dict]:
    root = store.diagnostic_suites_dir(name)
    if not (root / "index.sqlite3").is_file():
        return []
    with closing(_database(root, write=False)) as db:
        digest = _head(db, revision)
        result = []
        seen = set()
        while digest is not None:
            if digest in seen:
                raise ValueError("diagnostic suite history has a cycle")
            seen.add(digest)
            row = db.execute("SELECT * FROM snapshots WHERE digest = ? AND revision = ?", (digest, revision)).fetchone()
            if row is None:
                raise ValueError("diagnostic suite history is incomplete")
            result.append(dict(row))
            digest = row["parent_digest"]
        for row in result:
            snapshot = json.loads(_blob(root, row["digest"]))
            if snapshot.get("revision") != revision or snapshot.get("parent_digest") != row["parent_digest"]:
                raise ValueError("diagnostic suite history does not match snapshot")
        return result


def _save(root: Path, db: sqlite3.Connection, revision: str, spec: DiagnosticSuiteSpec,
          parent: str | None, note: str | None) -> dict:
    snapshot = {"version": 1, "revision": revision, "parent_digest": parent,
                "spec": spec.model_dump(mode="json", exclude_none=True)}
    body = (json.dumps(snapshot, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()
    digest = hashlib.sha256(body).hexdigest()
    directory = root / "snapshots"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / f"{digest}.json"
    if path.exists():
        _blob(root, digest)
    else:
        fd, temporary = tempfile.mkstemp(dir=directory, prefix=".snapshot-")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(body)
            os.chmod(temporary, 0o444)
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
    created = datetime.now(UTC).isoformat()
    receipt = _AUDIT_RECEIPT.get()
    if receipt is not None:
        _pending_receipt(root, receipt, revision)
    with db:
        db.execute("INSERT OR IGNORE INTO snapshots VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (digest, revision, parent, created, None, len(spec.testbenches), note))
        db.execute("INSERT INTO heads VALUES (?, ?, ?) ON CONFLICT(revision) DO UPDATE SET "
                   "digest=excluded.digest, updated_at=excluded.updated_at", (revision, digest, created))
        if receipt is not None:
            db.execute("INSERT INTO audit_receipts VALUES (?, ?, ?, ?, ?, ?)",
                       (receipt["id"], receipt["project_id"], receipt["user_id"], revision,
                        receipt["source"], receipt["created_at"]))
    return _record(root, db, digest)


def _check_head(db: sqlite3.Connection, revision: str, expected: str | None) -> str | None:
    head = _head(db, revision)
    if head != expected:
        raise RevisionConflict("diagnostic suite conflict")
    return head


def apply(store, name: str, revision: str, spec: dict, expected_digest: str | None = None, *,
          note: str | None = None) -> dict:
    with (
        store.diagnostic_suite_write(name, revision) as (root, design),
        closing(_database(root, write=True)) as db,
    ):
        parent = _check_head(db, revision, expected_digest)
        checked = validate_diagnostic_suite(DiagnosticSuiteSpec.model_validate(spec), design)
        return _save(root, db, revision, checked, parent, note)


def copy_from(store, name: str, revision: str, from_revision: str, expected_digest: str | None = None, *,
              note: str | None = None) -> dict:
    source = current(store, name, from_revision)
    if source["digest"] is None or not source["spec"]["testbenches"]:
        raise ValueError("source diagnostic suite is empty")
    with (
        store.diagnostic_suite_write(name, revision) as (root, design),
        closing(_database(root, write=True)) as db,
    ):
        parent = _check_head(db, revision, expected_digest)
        benches, requirements, copied, skipped = [], {}, [], []
        cases = 0
        for bench in source["spec"]["testbenches"]:
            used = {assertion["requirement"] for assertion in bench.get("assertions", [])}
            candidate_requirements = {key: source["spec"]["requirements"][key] for key in used}
            try:
                checked = DiagnosticSuiteSpec.model_validate(
                    {"testbenches": [bench], "requirements": candidate_requirements})
                validate_diagnostic_suite(checked, design)
                count = max(1, len(checked.testbenches[0].corners))
                if cases + count > MAX_DIAGNOSTIC_CASES:
                    raise ValueError("diagnostic run budget exceeded")
            except ValueError as error:
                skipped.append({"id": bench["id"], "reason": str(error)})
            else:
                benches.append(bench)
                requirements.update(candidate_requirements)
                cases += count
                copied.append(bench["id"])
        checked = DiagnosticSuiteSpec.model_validate({"testbenches": benches, "requirements": requirements})
        saved = _save(root, db, revision, checked, parent, note)
        return {**saved, "from_revision": from_revision, "from_digest": source["digest"],
                "copied": copied, "skipped": skipped}


def restore(store, name: str, revision: str, target_digest: str, expected_digest: str | None = None, *,
            note: str | None = None) -> dict:
    target = get_snapshot(store, name, target_digest)
    if target["revision"] != revision:
        raise ValueError("diagnostic suite snapshot belongs to another revision")
    return apply(store, name, revision, target["spec"], expected_digest, note=note)
