"""Persistent batch execution records, independent of campaign assessments."""

import fcntl
import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path

from .batch_spec import MAX_CASES
from .campaign_ledger import _checks_text, _json

MAX_CLOSED = 32
DEFAULT_TIMEOUT = 5
UNSPECIFIED_OWNER = object()


def _selection_digest(selection: str) -> str:
    return hashlib.sha256(selection.encode()).hexdigest()


def _source_metadata(sources):
    return [{"campaign_id": source["campaign_id"], "revision": source["manifest"]["revision"],
             "manifest_id": source["manifest"]["id"], "changes": source["changes"]} for source in sources]


def ledger(store, name: str, *, timeout: float = DEFAULT_TIMEOUT) -> "BatchLedger":
    return BatchLedger(store.evidence_dir(name).parent / "campaigns.sqlite3", timeout=timeout)


class BatchLedger:
    def __init__(self, path: Path, *, timeout: float = DEFAULT_TIMEOUT):
        self.path, self.timeout = path, timeout
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS batches (
                    id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, selection TEXT NOT NULL,
                    sources TEXT NOT NULL, state TEXT NOT NULL, owner TEXT, reason TEXT, closed_seq INTEGER,
                    source_metadata TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_active_batch ON batches ((1))
                    WHERE state IN ('running', 'stopping');
                CREATE TABLE IF NOT EXISTS batch_cases (
                    batch TEXT NOT NULL REFERENCES batches(id), ordinal INTEGER NOT NULL,
                    source_index INTEGER NOT NULL, case_index INTEGER NOT NULL,
                    campaign_id TEXT, revision TEXT NOT NULL, bench TEXT NOT NULL, corner TEXT NOT NULL,
                    status TEXT NOT NULL, run_id TEXT, result_id TEXT, checks TEXT, reason TEXT,
                    PRIMARY KEY(batch, ordinal)
                );
                CREATE TABLE IF NOT EXISTS batch_used_runs (
                    batch TEXT NOT NULL REFERENCES batches(id), run_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
                    PRIMARY KEY(batch, run_id)
                );
                CREATE TABLE IF NOT EXISTS batch_receipts (
                    request_id TEXT PRIMARY KEY, selection_digest TEXT NOT NULL, id TEXT UNIQUE NOT NULL
                );
            """)

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=self.timeout)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _batch(db, id):
        row = db.execute("SELECT id,state,owner,reason,source_metadata FROM batches WHERE id=?", (id,)).fetchone()
        if row is None:
            if db.execute("SELECT 1 FROM batch_receipts WHERE id=?", (id,)).fetchone():
                raise ValueError("batch history expired")
            raise ValueError("unknown batch")
        return row

    @staticmethod
    def _lookup(db, request_id, selection):
        row = db.execute("SELECT id, selection FROM batches WHERE request_id=?", (request_id,)).fetchone()
        if row and row["selection"] != _json(selection):
            raise ValueError("request id conflicts with previous selection")
        if row:
            return row["id"]
        receipt = db.execute("SELECT id,selection_digest FROM batch_receipts WHERE request_id=?", (request_id,)).fetchone()
        if receipt and receipt["selection_digest"] != _selection_digest(_json(selection)):
            raise ValueError("request id conflicts with previous selection")
        return receipt["id"] if receipt else None

    @staticmethod
    def _check_unsettled(db, except_id=None):
        row = db.execute(
            "SELECT id FROM batches WHERE state='interrupted' AND id IS NOT ? AND EXISTS "
            "(SELECT 1 FROM batch_cases WHERE batch=batches.id AND status='running') LIMIT 1", (except_id,),
        ).fetchone()
        if row:
            raise ValueError(f"batch {row['id']} has running claims; resume or stop it first")

    def lookup(self, request_id: str, selection: dict) -> str | None:
        with self._db() as db:
            db.execute("BEGIN")
            return self._lookup(db, request_id, selection)

    def create(self, request_id: str, selection: dict, sources: list[dict], owner: str) -> tuple[str, bool]:
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if existing := self._lookup(db, request_id, selection):
                return existing, False
            if not request_id or not owner or not sources:
                raise ValueError("invalid batch")
            if db.execute("SELECT 1 FROM batches WHERE state IN ('running','stopping')").fetchone():
                raise ValueError("another batch is active")
            self._check_unsettled(db)
            rows = []
            for source_index, source in enumerate(sources):
                manifest = source["manifest"]
                for index in source["ordinals"]:
                    case = manifest["cases"][index]
                    rows.append((source_index, index, source["campaign_id"], manifest["revision"],
                                 case["bench"], case["corner"]))
            if not 1 <= len(rows) <= MAX_CASES:
                raise ValueError("invalid batch case count")
            id = "batch-" + uuid.uuid4().hex
            db.execute("INSERT INTO batches (id,request_id,selection,sources,state,owner,source_metadata) "
                       "VALUES (?, ?, ?, ?, 'running', ?, ?)",
                       (id, request_id, _json(selection), _json(sources), owner, _json(_source_metadata(sources))))
            db.executemany(
                "INSERT INTO batch_cases (batch,ordinal,source_index,case_index,campaign_id,revision,bench,corner,status)"
                " VALUES (?,?,?,?,?,?,?,?,'pending')",
                [(id, ordinal, *row) for ordinal, row in enumerate(rows)],
            )
            return id, True

    @staticmethod
    def _case(row):
        result = dict(row)
        result.pop("batch")
        result["checks"] = json.loads(result["checks"]) if result["checks"] is not None else None
        return result

    def sources(self, id: str) -> list[dict]:
        with self._db() as db:
            db.execute("BEGIN")
            self._batch(db, id)
            row = db.execute("SELECT sources FROM batches WHERE id=?", (id,)).fetchone()
            return json.loads(row["sources"])

    def cases(self, id: str, *, offset: int = 0, limit: int = 32, filter: str | None = None) -> list[dict]:
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 32:
            raise ValueError("invalid page")
        if filter not in (None, "fail", "unknown", "error"):
            raise ValueError("invalid filter")
        with self._db() as db:
            db.execute("BEGIN")
            self._batch(db, id)
            if offset >= MAX_CASES:
                return []
            rows = db.execute("SELECT * FROM batch_cases WHERE batch=? AND (? IS NULL OR status=?) "
                              "ORDER BY ordinal LIMIT ? OFFSET ?", (id, filter, filter, limit, offset))
            return [self._case(row) for row in rows]

    def active(self, id: str) -> list[dict]:
        with self._db() as db:
            db.execute("BEGIN")
            self._batch(db, id)
            return [self._case(row) for row in db.execute(
                "SELECT * FROM batch_cases WHERE batch=? AND status='running' ORDER BY ordinal", (id,))]

    def owned_active(self, id: str, owner: str | None) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT batch_cases.* FROM batch_cases JOIN batches ON batches.id=batch_cases.batch "
                              "WHERE batches.id=? AND batches.owner IS ? AND batch_cases.status='running' "
                              "ORDER BY batch_cases.ordinal", (id, owner))
            return [self._case(row) for row in rows]

    def case(self, id: str, ordinal: int) -> dict:
        with self._db() as db:
            db.execute("BEGIN")
            self._batch(db, id)
            row = db.execute("SELECT * FROM batch_cases WHERE batch=? AND ordinal=?", (id, ordinal)).fetchone()
            if row is None:
                raise ValueError("unknown batch case")
            return self._case(row)

    @staticmethod
    def _summary(db, id):
        batch = BatchLedger._batch(db, id)
        rows = db.execute("SELECT source_index,status,count(*) AS count FROM batch_cases WHERE batch=? "
                          "GROUP BY source_index,status", (id,)).fetchall()
        sources = json.loads(batch["source_metadata"])

        def counts(index=None):
            statuses = {status: sum(row["count"] for row in rows if row["status"] == status
                                    and (index is None or row["source_index"] == index))
                        for status in ("pending", "running", "pass", "fail", "unknown", "error")}
            completed = sum(statuses[s] for s in ("pass", "fail", "unknown", "error"))
            return {"total": sum(statuses.values()), "completed": completed, "running": statuses["running"],
                    "remaining": statuses["pending"], "passed": statuses["pass"], "failed": statuses["fail"],
                    "unknown": statuses["unknown"], "errors": statuses["error"]}

        compact = [{**source, **counts(index)} for index, source in enumerate(sources)]
        return {"id": id, "state": batch["state"], "reason": batch["reason"], "owner": batch["owner"],
                "qualifying": False, "sources": compact, **counts()}

    def summary(self, id: str) -> dict:
        with self._db() as db:
            db.execute("BEGIN")
            if db.execute("SELECT 1 FROM batch_receipts WHERE id=?", (id,)).fetchone():
                return {"id": id, "state": "expired", "qualifying": False,
                        "owner": None, "reason": "Batch history expired"}
            return self._summary(db, id)

    def listed(self) -> list[dict]:
        with self._db() as db:
            db.execute("BEGIN")
            rows = db.execute("SELECT id FROM batches WHERE state IN ('running','stopping') OR id IN "
                              "(SELECT id FROM batches WHERE state NOT IN ('running','stopping') "
                              "ORDER BY closed_seq DESC LIMIT ?) "
                              "ORDER BY CASE WHEN state IN ('running','stopping') THEN 1 ELSE 0 END DESC, "
                              "closed_seq DESC", (MAX_CLOSED,)).fetchall()
            return [self._summary(db, row["id"]) for row in rows]

    def unsettled(self) -> list[dict]:
        with self._db() as db:
            rows = db.execute(
                "SELECT id,owner,state FROM batches WHERE state IN ('running','stopping') "
                "OR (state='interrupted' AND EXISTS "
                "(SELECT 1 FROM batch_cases WHERE batch=batches.id AND status='running')) ORDER BY rowid"
            ).fetchall()
            return [dict(row) for row in rows]

    def campaigns(self) -> list[dict]:
        with self._db() as db:
            db.execute("BEGIN")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaigns'").fetchone():
                return []
            rows = db.execute("SELECT campaigns.id,revision,status,count(cases.ordinal) AS count "
                              "FROM campaigns LEFT JOIN cases ON cases.campaign=campaigns.id "
                              "GROUP BY campaigns.id,status ORDER BY campaigns.rowid").fetchall()
            result = []
            for row in rows:
                if not result or result[-1]["id"] != row["id"]:
                    result.append({"id": row["id"], "revision": row["revision"],
                                   "total": 0, "completed": 0, "status": "pass"})
                item = result[-1]
                item["total"] += row["count"]
                if row["status"] in ("pass", "fail", "unknown"):
                    item["completed"] += row["count"]
                if row["status"] == "fail":
                    item["status"] = "fail"
                elif row["status"] == "unknown" and item["status"] != "fail":
                    item["status"] = "unknown"
            for item in result:
                if item["completed"] != item["total"]:
                    item["status"] = "incomplete"
            return result

    def claim(self, id: str, owner: str, run_id: str) -> dict | None:
        if not isinstance(run_id, str) or not run_id or len(run_id) > 256:
            raise ValueError("invalid run id")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            batch = self._batch(db, id)
            if batch["state"] != "running" or batch["owner"] != owner:
                return None
            if db.execute("SELECT 1 FROM batch_used_runs WHERE batch=? AND run_id=?", (id, run_id)).fetchone():
                raise ValueError("run id already used")
            row = db.execute("SELECT ordinal FROM batch_cases WHERE batch=? AND status='pending' "
                             "ORDER BY ordinal LIMIT 1", (id,)).fetchone()
            if row is None:
                return None
            db.execute("INSERT INTO batch_used_runs VALUES (?,?,?)", (id, run_id, row["ordinal"]))
            db.execute("UPDATE batch_cases SET status='running',run_id=? WHERE batch=? AND ordinal=?",
                       (run_id, id, row["ordinal"]))
            return self._case(db.execute("SELECT * FROM batch_cases WHERE batch=? AND ordinal=?",
                                         (id, row["ordinal"])).fetchone())

    def finish(self, id: str, run_id: str, status: str, checks: list | None = None,
               result_id: str | None = None, reason: str | None = None, *,
               owner: str | None | object = UNSPECIFIED_OWNER) -> None:
        if status not in ("pass", "fail", "unknown", "error", "pending"):
            raise ValueError("invalid case status")
        text = _checks_text(checks) if checks is not None else None
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            fence = "" if owner is UNSPECIFIED_OWNER else " AND EXISTS (SELECT 1 FROM batches WHERE id=? AND owner IS ?)"
            values = (status, None if status == "pending" else run_id, result_id, text, reason, id, run_id)
            changed = db.execute("UPDATE batch_cases SET status=?,run_id=?,result_id=?,checks=?,reason=? "
                                 "WHERE batch=? AND run_id=? AND status='running'" + fence,
                                 values if owner is UNSPECIFIED_OWNER else (*values, id, owner)).rowcount
            if changed:
                self._prune_if_interrupted(db, id)

    def release_unpublished(self, id: str, run_id: str) -> None:
        """Release a claim the caller knows was never published to the run queue."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute("UPDATE batch_cases SET status='pending',run_id=NULL,result_id=NULL,"
                                 "checks=NULL,reason=NULL WHERE batch=? AND run_id=? AND status='running'",
                                 (id, run_id)).rowcount
            if changed:
                db.execute("DELETE FROM batch_used_runs WHERE batch=? AND run_id=?", (id, run_id))
                self._prune_if_interrupted(db, id)

    @staticmethod
    def _prune_if_interrupted(db, id):
        if db.execute("SELECT 1 FROM batches WHERE id=? AND state='interrupted' AND NOT EXISTS "
                      "(SELECT 1 FROM batch_cases WHERE batch=? AND status='running')", (id, id)).fetchone():
            BatchLedger._prune(db)

    @staticmethod
    def _prune(db):
        expired = db.execute(
            "SELECT id FROM batches WHERE state NOT IN ('running','stopping') "
            "ORDER BY closed_seq DESC LIMIT -1 OFFSET ?", (MAX_CLOSED,),
        ).fetchall()
        for row in expired:
            id = row["id"]
            if db.execute("SELECT 1 FROM batch_cases WHERE batch=? AND status='running'", (id,)).fetchone():
                continue
            batch = db.execute("SELECT request_id,selection FROM batches WHERE id=?", (id,)).fetchone()
            db.execute("INSERT INTO batch_receipts VALUES (?,?,?)",
                       (batch["request_id"], _selection_digest(batch["selection"]), id))
            db.execute("DELETE FROM batch_used_runs WHERE batch=?", (id,))
            db.execute("DELETE FROM batch_cases WHERE batch=?", (id,))
            db.execute("DELETE FROM batches WHERE id=?", (id,))

    @contextmanager
    def admission(self):
        """Serialize Stop with queue publication without locking out solver callbacks that write this ledger."""
        with self.path.with_suffix(".admission.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def stop(self, id: str, *, owner: str | None | object = UNSPECIFIED_OWNER) -> None:
        with self.admission(), self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._batch(db, id)
            fence = "" if owner is UNSPECIFIED_OWNER else " AND owner IS ?"
            db.execute("UPDATE batches SET state='stopping' WHERE id=? AND state='running'" + fence,
                       (id,) if owner is UNSPECIFIED_OWNER else (id, owner))

    def close(self, id: str, owner: str, state: str, reason: str | None = None, *,
              expected_state: str | None = None) -> bool:
        if state not in ("done", "stopped", "interrupted", "stale"):
            raise ValueError("invalid batch state")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._batch(db, id)
            if row["owner"] != owner or row["state"] not in ("running", "stopping"):
                raise ValueError("batch owner is not active")
            if (expected_state is not None and row["state"] != expected_state) or (
                state != "stopped" and row["state"] == "stopping"
            ):
                return False
            unfinished = db.execute("SELECT status FROM batch_cases WHERE batch=? "
                                    "AND status IN ('pending','running')", (id,)).fetchall()
            if (state == "done" and unfinished) or (state != "interrupted"
                                                     and any(case["status"] == "running" for case in unfinished)):
                raise ValueError("batch has unfinished cases")
            db.execute("UPDATE batches SET state=?,owner=NULL,reason=?,"
                       "closed_seq=(SELECT coalesce(max(closed_seq),0)+1 FROM batches) WHERE id=?",
                       (state, reason, id))
            self._prune(db)
            return True

    def resume(self, id: str, owner: str) -> None:
        if not owner:
            raise ValueError("invalid owner")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._batch(db, id)
            if row["state"] not in ("interrupted", "stopped"):
                raise ValueError("batch cannot be resumed")
            if db.execute("SELECT 1 FROM batches WHERE state IN ('running','stopping')").fetchone():
                raise ValueError("another batch is active")
            self._check_unsettled(db, id)
            db.execute("UPDATE batches SET state='running',owner=?,reason=NULL WHERE id=?", (owner, id))
