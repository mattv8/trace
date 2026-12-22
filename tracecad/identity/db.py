"""PostgreSQL transactions and explicit, serialized schema upgrades."""

import hashlib
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


def uid() -> str:
    return uuid.uuid4().hex


def now() -> int:
    return int(time.time())


@contextmanager
def connect(dsn: str, *, write: bool = False):
    with psycopg.connect(dsn, row_factory=dict_row, connect_timeout=5) as conn:
        conn.read_only = not write
        yield conn


def _scripts():
    directory = Path(__file__).with_name("migrations")
    return {
        int(path.name.split("_")[0]): path.read_bytes()
        for path in sorted(directory.glob("*.sql"))
    }


def _validate(conn, scripts, *, upgrading=False):
    applied = conn.execute("SELECT version, checksum FROM schema_migrations ORDER BY version")
    history = {row["version"]: row["checksum"] for row in applied}
    expected = {n: hashlib.sha256(script).hexdigest() for n, script in scripts.items()}
    if not expected or list(expected) != list(range(1, len(expected) + 1)):
        raise psycopg.OperationalError("Invalid migration bundle")
    if history != dict(list(expected.items())[:len(history)]) or (not upgrading and history != expected):
        raise psycopg.OperationalError("Identity schema mismatch")
    return {n: checksum for n, checksum in expected.items() if n not in history}


def migrate(dsn: str) -> None:
    scripts = _scripts()
    with connect(dsn, write=True) as conn:
        conn.execute("SET LOCAL lock_timeout = '10s'")
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('trace.identity.migrations'))")
        conn.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
                        version integer PRIMARY KEY, checksum text NOT NULL, applied_at bigint NOT NULL)""")
        for version, checksum in _validate(conn, scripts, upgrading=True).items():
            conn.execute(scripts[version].decode())
            conn.execute("INSERT INTO schema_migrations VALUES (%s,%s,%s)", (version, checksum, now()))


def check(dsn: str) -> None:
    with connect(dsn) as conn:
        _validate(conn, _scripts())
        conn.execute("SELECT id FROM users LIMIT 0")


def audit(conn, actor_id, action, *, project_id=None, target_type=None, target_id=None,
          source="web", outcome="success", metadata=None) -> None:
    conn.execute(
        """INSERT INTO audit_events
           (id,actor_user_id,project_id,action,target_type,target_id,source,outcome,created_at,metadata_json)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (uid(), actor_id, project_id, action, target_type, target_id, source, outcome,
         now(), Jsonb(metadata or {})),
    )
