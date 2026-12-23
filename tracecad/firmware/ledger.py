"""Persistent, transaction-bound firmware evidence."""

import hashlib
import json
import re
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from tracecad.firmware.refusals import Refusal

MAX_RUNS = 10000
MAX_EVENTS = 10000
MAX_TRACE_BYTES = 2 * 1024 * 1024
MAX_SERIAL_BYTES = 64 * 1024
MAX_COMMANDS = 1024
MAX_JSON_BYTES = 262144
MAX_PENDING = 8
MAX_SCENARIOS = 64
MAX_EXCEPTIONS = 1024
STALE_SECONDS = 900
QUEUED_LIMIT_SECONDS = 24 * 60 * 60
SESSION_KINDS = ("start", "live")
INTERACTIVE = ("experiment", "live")
MAX_SESSIONS = 50


def interactive(kind: str) -> bool:
    return kind in INTERACTIVE


class CapacityReached(ValueError):
    pass


def _json(value: object) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if len(text.encode()) > MAX_JSON_BYTES:
        raise ValueError("record too large")
    return text


def _hex(value: str, length: int) -> None:
    if not isinstance(value, str) or not re.fullmatch(rf"[0-9a-f]{{{length}}}", value):
        raise ValueError("invalid digest or revision")


class Ledger:
    @staticmethod
    def read_assignments(root: Path, revision: str) -> dict[str, str]:
        """Read assigned image digests without creating or migrating a ledger."""
        _hex(revision, 32)
        path = Path(root) / "ledger.sqlite3"
        if not path.exists():
            return {}
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute("SELECT ref, image FROM assignments WHERE revision=?", (revision,))
            assignments = dict(rows)
        for image in assignments.values():
            _hex(image, 64)
        return assignments

    def __init__(self, root: Path):
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        self.root = root
        self.path = root / "ledger.sqlite3"
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS assignments (
                    revision TEXT NOT NULL, ref TEXT NOT NULL, target TEXT NOT NULL,
                    image TEXT NOT NULL, PRIMARY KEY(revision, ref));
                CREATE TABLE IF NOT EXISTS uploads (
                    revision TEXT NOT NULL, ref TEXT NOT NULL, image TEXT NOT NULL,
                    uploaded REAL NOT NULL, from_revision TEXT, PRIMARY KEY(revision, ref));
                CREATE TABLE IF NOT EXISTS scenarios (
                    revision TEXT NOT NULL, ref TEXT NOT NULL, id TEXT NOT NULL,
                    digest TEXT NOT NULL, scenario TEXT NOT NULL,
                    PRIMARY KEY(revision, ref, id));
                CREATE TABLE IF NOT EXISTS runs (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
                    revision TEXT NOT NULL, design_sha256 TEXT NOT NULL, ref TEXT NOT NULL,
                    target TEXT NOT NULL, image TEXT NOT NULL, scenario TEXT NOT NULL,
                    digest TEXT NOT NULL, kind TEXT NOT NULL, origin TEXT NOT NULL,
                    status TEXT NOT NULL, checks TEXT NOT NULL, engine TEXT NOT NULL,
                    claimed REAL);
                CREATE TABLE IF NOT EXISTS events (
                    run_id TEXT NOT NULL, seq INTEGER NOT NULL, event TEXT NOT NULL,
                    PRIMARY KEY(run_id, seq));
                CREATE TABLE IF NOT EXISTS serial (
                    run_id TEXT PRIMARY KEY, content BLOB NOT NULL, bytes INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS commands (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                    command TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS exceptions (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, revision TEXT NOT NULL,
                    record TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS run_transitions (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                    transition TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS command_faults (
                    run_id TEXT PRIMARY KEY);
                CREATE INDEX IF NOT EXISTS commands_run_id ON commands(run_id);
                CREATE INDEX IF NOT EXISTS run_transitions_run_id ON run_transitions(run_id);
            """)
            # executescript commits the transaction, so the column checks need their own write lock.
            db.execute("BEGIN IMMEDIATE")
            if "circuit_sha256" not in {row["name"] for row in db.execute("PRAGMA table_info(runs)")}:
                db.execute("ALTER TABLE runs ADD COLUMN circuit_sha256 TEXT")
            if "finished" not in {row["name"] for row in db.execute("PRAGMA table_info(runs)")}:
                db.execute("ALTER TABLE runs ADD COLUMN finished REAL")
            if "trace_bytes" not in {row["name"] for row in db.execute("PRAGMA table_info(runs)")}:
                db.execute("ALTER TABLE runs ADD COLUMN trace_bytes INTEGER NOT NULL DEFAULT 0")
                db.execute(
                    """UPDATE runs SET trace_bytes = coalesce(
                       (SELECT sum(length(CAST(event AS BLOB))) FROM events WHERE run_id=runs.id), 0)"""
                )
            if "dispatched" not in {row["name"] for row in db.execute("PRAGMA table_info(commands)")}:
                db.execute("ALTER TABLE commands ADD COLUMN dispatched INTEGER NOT NULL DEFAULT 0")
            if "submitted" not in {row["name"] for row in db.execute("PRAGMA table_info(runs)")}:
                db.execute("ALTER TABLE runs ADD COLUMN submitted REAL")

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            if db.in_transaction:
                db.commit()
        except BaseException:
            if db.in_transaction:
                db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _run(row):
        if row is None:
            raise KeyError("run not found")
        run = dict(row)
        run.pop("claimed")
        run.pop("finished")
        run.pop("submitted")
        run.pop("trace_bytes")
        run["scenario"] = json.loads(run["scenario"])
        run["checks"] = json.loads(run["checks"])
        return run

    def assign(self, revision: str, ref: str, target: str, image: str, *,
               from_revision: str | None = None) -> None:
        with self._db() as db:
            self._assign(db, revision, ref, target, image, from_revision)

    @staticmethod
    def _assign(db, revision, ref, target, image, from_revision):
        _hex(revision, 32)
        _hex(image, 64)
        if from_revision is not None:
            _hex(from_revision, 32)
        if not ref or not target:
            raise ValueError("ref and target are required")
        db.execute("INSERT OR REPLACE INTO assignments VALUES (?, ?, ?, ?)", (revision, ref, target, image))
        db.execute("INSERT OR REPLACE INTO uploads VALUES (?, ?, ?, ?, ?)",
                   (revision, ref, image, time.time(), from_revision))

    def adopt(self, revision, ref, target, image, scenarios: list[dict], *, from_revision) -> None:
        with self._db() as db:
            self._assign(db, revision, ref, target, image, from_revision)
            for scenario in scenarios:
                self._save_scenario(db, revision, ref, scenario)

    def uploads_of(self, revision: str) -> dict[str, dict]:
        _hex(revision, 32)
        with self._db() as db:
            return {row["ref"]: {"image": row["image"], "uploaded": row["uploaded"],
                                 "from_revision": row["from_revision"]}
                    for row in db.execute("SELECT * FROM uploads WHERE revision=?", (revision,))}

    def assignments(self) -> list[dict]:
        with self._db() as db:
            return [dict(row) for row in db.execute("SELECT * FROM assignments")]

    def save_scenario(self, revision: str, ref: str, scenario: dict) -> str:
        with self._db() as db:
            return self._save_scenario(db, revision, ref, scenario)

    @staticmethod
    def _save_scenario(db, revision, ref, scenario):
        _hex(revision, 32)
        if not ref or not isinstance(scenario, dict) or not isinstance(scenario.get("id"), str) or not scenario["id"]:
            raise ValueError("scenario id and ref are required")
        text = _json(scenario)
        digest = hashlib.sha256(text.encode()).hexdigest()
        existing = db.execute("SELECT 1 FROM scenarios WHERE revision=? AND ref=? AND id=?",
                              (revision, ref, scenario["id"])).fetchone()
        count = db.execute("SELECT count(*) FROM scenarios WHERE revision=? AND ref=?", (revision, ref)).fetchone()[0]
        if existing is None and count >= MAX_SCENARIOS:
            raise ValueError("scenario capacity reached")
        db.execute("INSERT OR REPLACE INTO scenarios VALUES (?, ?, ?, ?, ?)",
                   (revision, ref, scenario["id"], digest, text))
        return digest

    def scenario_ids(self, revision: str) -> dict[str, list[str]]:
        _hex(revision, 32)
        with self._db() as db:
            rows = db.execute("SELECT ref,id FROM scenarios WHERE revision=? ORDER BY ref,id", (revision,))
            result = {}
            for row in rows:
                result.setdefault(row["ref"], []).append(row["id"])
            return result

    @staticmethod
    def _check_run_capacity(db) -> None:
        if db.execute("SELECT count(*) FROM runs").fetchone()[0] >= MAX_RUNS:
            raise Refusal("runs-full", "run capacity reached")
        if db.execute("SELECT count(*) FROM runs WHERE status IN ('queued','running')").fetchone()[0] >= MAX_PENDING:
            raise Refusal("queue-full", "pending run capacity reached")

    def check_run_capacity(self) -> None:
        """Refuse a run the queue cannot take, before anything is reclaimed for it."""
        with self._db() as db:
            self._check_run_capacity(db)

    def enqueue(self, revision: str, design_sha256: str, ref: str, scenario_id: str,
                kind: str, origin: str, *, source_run: str | None = None,
                circuit_sha256: str | None = None, run_id: str | None = None) -> dict:
        _hex(revision, 32)
        _hex(design_sha256, 64)
        if circuit_sha256 is not None:
            _hex(circuit_sha256, 64)
        if run_id is not None:
            _hex(run_id, 32)
        if kind not in ("qualification", "experiment") or origin not in ("hosted", "local"):
            raise ValueError("invalid run kind or origin")
        if source_run is not None and kind != "experiment":
            raise ValueError("source run requires an experiment")
        with self._db() as db:
            self._check_run_capacity(db)
            assignment = db.execute("SELECT * FROM assignments WHERE revision=? AND ref=?", (revision, ref)).fetchone()
            if assignment is None:
                raise ValueError("assignment missing")
            if source_run is not None:
                source_row = db.execute("SELECT * FROM runs WHERE id=?", (source_run,)).fetchone()
                source = self._run(source_row)
                if (source["revision"] != revision or source["ref"] != ref
                        or source["design_sha256"] != design_sha256
                        or source["scenario"].get("id") != scenario_id
                        or source["target"] != assignment["target"]):
                    raise ValueError("source run does not match current configuration")
                image = source["image"]
                scenario_text = source_row["scenario"]
                digest = source["digest"]
            else:
                scenario = db.execute("SELECT * FROM scenarios WHERE revision=? AND ref=? AND id=?",
                                      (revision, ref, scenario_id)).fetchone()
                if scenario is None:
                    raise ValueError("scenario missing")
                image = assignment["image"]
                scenario_text = scenario["scenario"]
                digest = scenario["digest"]
            run_id = run_id or uuid.uuid4().hex
            db.execute(
                """INSERT INTO runs (id,revision,design_sha256,ref,target,image,scenario,digest,
                   kind,origin,status,checks,engine,circuit_sha256,submitted)
                   VALUES (?,?,?,?,?,?,?,?,?,?,'queued','[]','',?,?)""",
                (run_id, revision, design_sha256, ref, assignment["target"], image,
                 scenario_text, digest, kind, origin, circuit_sha256, time.time()),
            )
            return self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())

    def enqueue_session(self, revision: str, design_sha256: str, ref: str, scenario: dict,
                        kind: str, origin: str, *, circuit_sha256: str | None = None,
                        run_id: str | None = None) -> dict:
        _hex(revision, 32)
        _hex(design_sha256, 64)
        if circuit_sha256 is not None:
            _hex(circuit_sha256, 64)
        if run_id is not None:
            _hex(run_id, 32)
        if kind not in SESSION_KINDS or origin not in ("hosted", "local"):
            raise ValueError("invalid run kind or origin")
        if not ref or not isinstance(scenario, dict) or not isinstance(scenario.get("id"), str) or not scenario["id"]:
            raise ValueError("scenario id and ref are required")
        text = _json(scenario)
        digest = hashlib.sha256(text.encode()).hexdigest()
        with self._db() as db:
            self._check_run_capacity(db)
            assignment = db.execute("SELECT * FROM assignments WHERE revision=? AND ref=?", (revision, ref)).fetchone()
            if assignment is None:
                raise ValueError("assignment missing")
            rows = db.execute(
                "SELECT id FROM runs WHERE kind IN ('start','live') AND status NOT IN ('queued','running') "
                "ORDER BY seq"
            ).fetchall()
            for row in rows[:max(0, len(rows) - MAX_SESSIONS + 1)]:
                self._delete_run(db, row["id"])
            run_id = run_id or uuid.uuid4().hex
            db.execute(
                """INSERT INTO runs (id,revision,design_sha256,ref,target,image,scenario,digest,
                   kind,origin,status,checks,engine,circuit_sha256,submitted)
                   VALUES (?,?,?,?,?,?,?,?,?,?,'queued','[]','',?,?)""",
                (run_id, revision, design_sha256, ref, assignment["target"], assignment["image"],
                 text, digest, kind, origin, circuit_sha256, time.time()),
            )
            return self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())

    def get(self, run_id: str) -> dict:
        with self._db() as db:
            return self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())

    def active(self, kind: str) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT * FROM runs WHERE kind=? AND status IN ('queued','running') ORDER BY seq", (kind,))
            return [self._run(row) for row in rows]

    def cancel_queued(self, run_id: str, checks: list[dict]) -> bool:
        with self._db() as db:
            result = db.execute(
                "UPDATE runs SET status='unknown', checks=?, finished=? "
                "WHERE id=? AND kind='live' AND status='queued'",
                (_json(checks), time.time(), run_id),
            )
            return bool(result.rowcount)

    def recent(self, revision: str) -> list[dict]:
        _hex(revision, 32)
        with self._db() as db:
            rows = db.execute("SELECT * FROM runs WHERE revision=? ORDER BY seq DESC LIMIT 100", (revision,))
            return [self._run(row) for row in rows]

    def older(self, revision: str, limit: int = 30) -> list[dict]:
        _hex(revision, 32)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("invalid limit")
        with self._db() as db:
            rows = db.execute("SELECT * FROM runs WHERE revision!=? ORDER BY seq DESC LIMIT ?", (revision, limit))
            return [self._run(row) for row in rows]

    def run_times(self, run_ids) -> dict[str, dict]:
        if len(run_ids) > 200:
            raise ValueError("too many run ids")
        if not run_ids:
            return {}
        placeholders = ",".join("?" for _ in run_ids)
        with self._db() as db:
            rows = db.execute(
                f"SELECT id,submitted,claimed,finished FROM runs WHERE id IN ({placeholders})", tuple(run_ids)
            )
            return {row["id"]: {"submitted": row["submitted"], "started": row["claimed"],
                                "finished": row["finished"]} for row in rows}

    def claim(self, origin: str) -> dict | None:
        if origin not in ("hosted", "local"):
            raise ValueError("invalid origin")
        with self._db() as db:
            row = db.execute(
                """SELECT candidate.* FROM runs candidate
                   WHERE candidate.origin=? AND candidate.status='queued'
                   AND (candidate.kind!='qualification' OR NOT EXISTS (
                       SELECT 1 FROM runs active WHERE active.kind='qualification'
                       AND active.status='running'
                       AND (active.design_sha256=candidate.design_sha256 OR
                           (active.circuit_sha256 IS NOT NULL
                            AND active.circuit_sha256=candidate.circuit_sha256))
                       AND active.ref=candidate.ref AND active.target=candidate.target
                       AND active.digest=candidate.digest))
                   ORDER BY candidate.seq LIMIT 1""", (origin,)
            ).fetchone()
            if row is None:
                return None
            db.execute("UPDATE runs SET status='running', claimed=? WHERE id=?", (time.time(), row["id"]))
            if row["kind"] not in SESSION_KINDS:
                db.execute("INSERT INTO run_transitions (run_id,transition) VALUES (?,'start')", (row["id"],))
            return self._run(db.execute("SELECT * FROM runs WHERE id=?", (row["id"],)).fetchone())

    def expire(self, live: set[str]) -> None:
        with self._db() as db:
            now = time.time()
            stale = db.execute(
                "SELECT id FROM runs WHERE status='running' AND claimed<?", (now - STALE_SECONDS,)
            ).fetchall()
            for row in stale:
                if row["id"] not in live:
                    self._abandon(db, row["id"], "worker lease expired", now)

    def append(self, run_id: str, events: list[dict]) -> None:
        if not isinstance(events, list) or any(not isinstance(event, dict) for event in events):
            raise ValueError("events must be a list of objects")
        texts = [_json(event) for event in events]
        with self._db() as db:
            row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            run = self._run(row)
            if run["status"] != "running":
                raise ValueError("run is not running")
            count = db.execute("SELECT count(*) FROM events WHERE run_id=?", (run_id,)).fetchone()[0]
            if count + len(texts) > MAX_EVENTS:
                raise CapacityReached("event capacity reached")
            size = sum(len(text.encode()) for text in texts)
            if row["trace_bytes"] + size > MAX_TRACE_BYTES:
                raise CapacityReached("trace capacity reached")
            db.executemany("INSERT INTO events VALUES (?, ?, ?)",
                           [(run_id, count + i + 1, text) for i, text in enumerate(texts)])
            db.execute("UPDATE runs SET trace_bytes=trace_bytes+? WHERE id=?", (size, run_id))

    def trace(self, run_id: str, after: int = 0, limit: int = 512) -> dict:
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 512:
            raise ValueError("invalid trace cursor or limit")
        with self._db() as db:
            self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
            rows = db.execute(
                "SELECT seq,event FROM events WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?",
                (run_id, after, limit + 1),
            ).fetchall()
            page = rows[:limit]
            return {"events": [json.loads(row["event"]) for row in page],
                    "next": page[-1]["seq"] if page else after, "more": len(rows) > limit}

    def serial(self, run_id: str) -> dict:
        with self._db() as db:
            self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
            row = db.execute("SELECT content,bytes FROM serial WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                return {"text": "", "bytes": 0, "truncated": False}
            content = row["content"]
            return {"text": content.decode("utf-8", errors="replace"), "bytes": row["bytes"],
                    "truncated": row["bytes"] > len(content)}

    def finish(self, run_id: str, status: str, checks: list[dict], engine: str,
               serial: bytes | None = None) -> None:
        if status not in ("pass", "fail", "unknown", "error") or not isinstance(checks, list) or not isinstance(engine, str):
            raise ValueError("invalid result")
        if serial is not None and not isinstance(serial, bytes):
            raise ValueError("invalid serial")
        with self._db() as db:
            run = self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
            if run["status"] != "running":
                raise ValueError("run is not running")
            if interactive(run["kind"]) and (
                (run["kind"] == "experiment"
                 and db.execute("SELECT 1 FROM commands WHERE run_id=? LIMIT 1", (run_id,)).fetchone())
                or db.execute("SELECT 1 FROM command_faults WHERE run_id=?", (run_id,)).fetchone()
            ):
                status = "error"
                checks = [{"status": "error", "detail": "Unobserved interactive commands"}]
            if run["kind"] == "live":
                db.execute("DELETE FROM commands WHERE run_id=?", (run_id,))
            text = _json(checks)
            db.execute("UPDATE runs SET status=?, checks=?, engine=?, finished=? WHERE id=?",
                       (status, text, engine, time.time(), run_id))
            if serial is not None and status != "error":
                db.execute("INSERT INTO serial VALUES (?, ?, ?)",
                           (run_id, serial[:MAX_SERIAL_BYTES], len(serial)))
            if run["kind"] not in SESSION_KINDS:
                db.execute("INSERT INTO run_transitions (run_id,transition) VALUES (?,'finish')", (run_id,))

    @staticmethod
    def _abandon(db, run_id: str, detail: str, now: float, status: str = "running") -> None:
        updated = db.execute(
            "UPDATE runs SET status='error', checks=?, engine=?, finished=? WHERE id=? AND status=?",
            (_json([{"status": "error", "detail": detail}]), detail, now, run_id, status),
        ).rowcount
        if updated and db.execute("SELECT kind FROM runs WHERE id=?", (run_id,)).fetchone()["kind"] not in SESSION_KINDS:
            db.execute("INSERT INTO run_transitions (run_id,transition) VALUES (?,'finish')", (run_id,))

    def abandon(self, run_id: str) -> None:
        with self._db() as db:
            self._abandon(db, run_id, "worker stopped before the run ended", time.time())

    def expire_queued(self, max_age_s: float, now: float | None = None) -> None:
        """End hosted queued runs that no worker took within max_age_s; without a submission time they count from now."""
        if not isinstance(max_age_s, (int, float)) or max_age_s <= 0:
            raise ValueError("invalid queue limit")
        moment = time.time() if now is None else now
        with self._db() as db:
            db.execute("UPDATE runs SET submitted=? WHERE status='queued' AND origin='hosted' AND submitted IS NULL",
                       (moment,))
            stale = db.execute(
                "SELECT id FROM runs WHERE status='queued' AND origin='hosted' AND submitted<=?",
                (moment - max_age_s,),
            ).fetchall()
            for row in stale:
                self._abandon(db, row["id"], "no firmware worker took this run", moment, status="queued")

    def usage(self, run_id: str) -> dict:
        with self._db() as db:
            row = db.execute("SELECT status,claimed,finished FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError("run not found")
            started, finished = row["claimed"], row["finished"]
            return {
                "status": row["status"],
                "started_at": int(started) if started is not None else None,
                "finished_at": int(finished) if finished is not None else None,
                "duration_ms": max(0, int((finished - started) * 1000))
                if started is not None and finished is not None else None,
            }

    @staticmethod
    def _database_bytes(db) -> int:
        pages = db.execute("PRAGMA page_count").fetchone()[0] - db.execute("PRAGMA freelist_count").fetchone()[0]
        return pages * db.execute("PRAGMA page_size").fetchone()[0]

    def _retained_bytes(self, db) -> int:
        size = self._database_bytes(db)
        images = self.root / "images"
        if images.is_dir():
            size += sum(path.stat().st_size for path in images.iterdir() if path.is_file() and not path.is_symlink())
        return size

    def retained_bytes(self) -> int:
        with self._db() as db:
            return self._retained_bytes(db)

    @staticmethod
    def _delete_run(db, run_id: str) -> None:
        for table in ("events", "commands", "command_faults", "run_transitions", "serial"):
            db.execute(f"DELETE FROM {table} WHERE run_id=?", (run_id,))
        db.execute("DELETE FROM runs WHERE id=?", (run_id,))

    def reclaim(self, revision: str, needed: int) -> int:
        """Remove only reclaimable data, so image errors leave a safe partial result without evidence loss."""
        _hex(revision, 32)
        with self._db() as db:
            if needed <= 0:
                return 0
            database_before = self._database_bytes(db)
            images = self.root / "images"
            files = []
            if images.is_dir():
                for path in images.iterdir():
                    if path.is_file() and not path.is_symlink():
                        stat = path.stat()
                        files.append((stat.st_mtime, path.name, stat.st_size, path))
            rows = db.execute(
                "SELECT id FROM runs WHERE kind IN ('experiment','start','live') AND status NOT IN ('queued','running') "
                "ORDER BY coalesce(finished, claimed, 0), seq"
            ).fetchall()

            runs = []
            freed = 0
            db.execute("SAVEPOINT reclaim")
            for row in rows:
                runs.append(row["id"])
                self._delete_run(db, row["id"])
                freed = database_before - self._database_bytes(db)
                if freed >= needed:
                    break
            protected = {row[0] for row in db.execute(
                "SELECT image FROM assignments WHERE revision=? UNION "
                "SELECT image FROM runs WHERE status IN ('queued','running') UNION "
                "SELECT image FROM runs WHERE kind='qualification' AND revision=?", (revision, revision)
            )}
            selected = []
            for _, name, size, path in sorted(files):
                if freed < needed and name not in protected:
                    selected.append((path, size))
                    freed += size
            db.execute("ROLLBACK TO reclaim")
            db.execute("RELEASE reclaim")
            if freed < needed:
                return 0
            for run_id in runs:
                self._delete_run(db, run_id)
            freed = database_before - self._database_bytes(db)
        for path, size in selected:
            try:
                path.unlink()
            except OSError:
                continue
            freed += size
        return freed

    def pending(self) -> int:
        with self._db() as db:
            return db.execute("SELECT count(*) FROM runs WHERE status IN ('queued', 'running')").fetchone()[0]

    def inject(self, run_id: str, gpio: int, level: int) -> None:
        if type(gpio) is not int or gpio < 0 or type(level) is not int or level not in (0, 1):
            raise ValueError("invalid GPIO command")
        with self._db() as db:
            run = self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
            if not interactive(run["kind"]) or run["status"] != "running":
                raise ValueError("run is not a running experiment")
            count = db.execute("SELECT count(*) FROM commands WHERE run_id=?", (run_id,)).fetchone()[0]
            if count >= MAX_COMMANDS:
                raise ValueError("command capacity reached")
            db.execute("INSERT INTO commands (run_id,command) VALUES (?,?)",
                       (run_id, _json({"gpio": gpio, "level": level})))

    def commands(self, run_id: str) -> list[dict]:
        with self._db() as db:
            run = self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
            if not interactive(run["kind"]) or run["status"] != "running":
                raise ValueError("run is not a running experiment")
            rows = db.execute("SELECT command FROM commands WHERE run_id=? AND dispatched=0 ORDER BY seq",
                              (run_id,)).fetchall()
            db.execute("UPDATE commands SET dispatched=1 WHERE run_id=? AND dispatched=0", (run_id,))
            return [json.loads(row["command"]) for row in rows]

    def acknowledge(self, run_id: str, gpio: int, level: int) -> None:
        """Acknowledge the next dispatched command after observing its live input."""
        matched = False
        with self._db() as db:
            run = self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
            if not interactive(run["kind"]) or run["status"] != "running":
                raise ValueError("run is not a running experiment")
            row = db.execute(
                "SELECT seq,command FROM commands WHERE run_id=? AND dispatched=1 ORDER BY seq LIMIT 1",
                (run_id,),
            ).fetchone()
            if row is not None and json.loads(row["command"]) == {"gpio": gpio, "level": level}:
                db.execute("DELETE FROM commands WHERE seq=?", (row["seq"],))
                matched = True
            else:
                db.execute("INSERT OR IGNORE INTO command_faults VALUES (?)", (run_id,))
        if not matched:
            raise ValueError("unexpected interactive input observation")

    def snapshot(self, revision: str) -> dict:
        _hex(revision, 32)
        with self._db() as db:
            return self._snapshot(db, revision)

    @contextmanager
    def frozen(self, revision: str):
        _hex(revision, 32)
        with self._db() as db:
            yield self._snapshot(db, revision)

    def _snapshot(self, db, revision: str) -> dict:
        assignments = {row["ref"]: {"target": row["target"], "image": row["image"]}
                       for row in db.execute("SELECT * FROM assignments WHERE revision=?", (revision,))}
        scenarios = {}
        for row in db.execute("SELECT * FROM scenarios WHERE revision=?", (revision,)):
            scenarios.setdefault(row["ref"], {})[row["id"]] = {
                "digest": row["digest"], "scenario": json.loads(row["scenario"])}
        runs = [self._run(row) for row in db.execute(
            "SELECT * FROM runs WHERE revision=? AND kind='qualification' ORDER BY seq", (revision,))]
        history = [self._run(row) for row in db.execute(
            "SELECT * FROM runs WHERE kind='qualification' ORDER BY seq")]
        transitions = {}
        for row in db.execute("SELECT run_id,transition,seq FROM run_transitions ORDER BY seq"):
            transitions.setdefault(row["run_id"], {})[row["transition"]] = row["seq"]
        for run in history:
            run["started_order"] = transitions.get(run["id"], {}).get("start")
            run["finished_order"] = transitions.get(run["id"], {}).get("finish")
        exceptions = [json.loads(row["record"]) for row in db.execute(
            "SELECT record FROM exceptions WHERE revision=? ORDER BY seq", (revision,))]
        return {"assignments": assignments, "scenarios": scenarios, "runs": runs,
                "history": history, "exceptions": exceptions}

    def decide_exception(self, revision: str, decision) -> dict:
        """Evaluate and insert a decision under the same write transaction."""
        _hex(revision, 32)
        with self._db() as db:
            record = decision(self._snapshot(db, revision))
            self._insert_exception(db, record)
            return self._snapshot(db, revision)

    def exception(self, record: dict) -> None:
        with self._db() as db:
            self._insert_exception(db, record)

    def _insert_exception(self, db, record: dict) -> None:
        if not isinstance(record, dict):
            raise TypeError("invalid exception")
        _hex(record.get("revision"), 32)
        count = db.execute(
            "SELECT count(*) FROM exceptions WHERE revision=?", (record["revision"],)
        ).fetchone()[0]
        if count >= MAX_EXCEPTIONS:
            raise ValueError("exception capacity reached")
        db.execute("INSERT INTO exceptions (revision,record) VALUES (?,?)", (record["revision"], _json(record)))


class Reader:
    def __init__(self, root: Path):
        self.path = Path(root) / "ledger.sqlite3"

    @contextmanager
    def _db(self):
        try:
            db = sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=rw", uri=True, timeout=5)
        except sqlite3.OperationalError:
            if not self.path.exists():
                raise KeyError("run not found") from None
            raise
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN")
            yield db
        finally:
            db.close()

    def run(self, run_id) -> dict:
        with self._db() as db:
            return Ledger._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())

    def events(self, run_id, after: int = 0, limit: int = 512) -> dict:
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 512:
            raise ValueError("invalid trace cursor or limit")
        with self._db() as db:
            Ledger._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
            rows = db.execute(
                "SELECT seq,event FROM events WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?",
                (run_id, after, limit + 1),
            ).fetchall()
            page = rows[:limit]
            return {"events": [json.loads(row["event"]) for row in page],
                    "next": page[-1]["seq"] if page else after, "more": len(rows) > limit}

    def levels(self, run_id) -> dict[int, object]:
        with self._db() as db:
            Ledger._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
            levels = {}
            for row in db.execute("SELECT event FROM events WHERE run_id=? ORDER BY seq", (run_id,)):
                event = json.loads(row["event"])
                if event.get("kind") == "gpio":
                    levels[event["gpio"]] = event["level"]
            return levels
