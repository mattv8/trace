"""Hosted usage accounting, with offline job reconciliation."""

import json
import os
import time
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

from fastapi import HTTPException

from .context import current, require
from .db import audit, connect, now, uid
from .policy import project_access

OFFLINE_KINDS = ("preview", "checks", "manufacturing")
MONTH_SECONDS = 30 * 24 * 60 * 60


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
           WHERE j.job_kind IN ('preview', 'checks', 'manufacturing')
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


@contextmanager
def submit_job(store, name, job):
    principal = current()
    if principal is None:
        yield
        return
    with connect(principal.db, write=True) as conn:
        conn.execute("SELECT id FROM users WHERE id = %s FOR UPDATE", (principal.user_id,))
        project_id, _ = project_access(conn, name, principal.user_id, "run")
        _reconcile(conn, getattr(store, "_store", store), principal.user_id)
        pending = conn.execute(
            """SELECT count(*) AS n FROM job_usage WHERE user_id = %s
               AND job_kind IN ('preview', 'checks', 'manufacturing')
               AND status IN ('queued', 'running')""", (principal.user_id,),
        ).fetchone()["n"]
        if pending >= 2:
            raise RuntimeError("too many pending jobs")
        conn.execute(
            """INSERT INTO job_usage
               (id, job_kind, job_id, project_id, user_id, submitted_at, status)
               VALUES (%s, %s, %s, %s, %s, %s, 'queued')""",
            (uid(), job["kind"], job["id"], project_id, principal.user_id, now()),
        )
        audit(conn, principal.user_id, "job.submit", project_id=project_id,
              target_type="job", target_id=job["id"], source=principal.source)
        yield


@contextmanager
def simulation(name: str, kind: str, *, _outcome: dict | None = None):
    principal = current()
    if principal is None:
        yield
        return
    with connect(principal.db) as lock_conn:
        acquired = lock_conn.execute(
            "SELECT pg_try_advisory_lock(hashtextextended('simulation:' || %s, 0)) AS acquired",
            (principal.user_id,),
        ).fetchone()["acquired"]
        if not acquired:
            raise RuntimeError("simulation already running")
        try:
            job_id = uid()
            start = time.monotonic()
            with connect(principal.db, write=True) as conn:
                project_id, _ = project_access(conn, name, principal.user_id, "run")
                timestamp = now()
                conn.execute(
                    """UPDATE job_usage SET status = 'failed', finished_at = %s,
                       duration_ms = GREATEST(0, (%s - started_at) * 1000)
                       WHERE user_id = %s AND job_kind LIKE 'simulation:%%' AND status = 'running'""",
                    (timestamp, timestamp, principal.user_id),
                )
                conn.execute(
                    """INSERT INTO job_usage
                       (id, job_kind, job_id, project_id, user_id, submitted_at, started_at, status)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, 'running')""",
                    (uid(), f"simulation:{kind}", job_id, project_id, principal.user_id, timestamp, timestamp),
                )
                audit(conn, principal.user_id, "simulation.start", project_id=project_id,
                      target_type="job", target_id=job_id, source=principal.source)
            status = "ready"
            try:
                yield
                if _outcome is not None and _outcome.get("status") in {"unavailable", "failed", "fail", "error"}:
                    status = "failed"
            except BaseException:
                status = "failed"
                raise
            finally:
                with connect(principal.db, write=True) as conn:
                    conn.execute(
                        """UPDATE job_usage SET status = %s, finished_at = %s, duration_ms = %s
                           WHERE job_kind = %s AND job_id = %s""",
                        (status, now(), int((time.monotonic() - start) * 1000),
                         f"simulation:{kind}", job_id),
                    )
                    audit(conn, principal.user_id, "simulation.finish", project_id=project_id,
                          target_type="job", target_id=job_id, source=principal.source,
                          outcome="success" if status == "ready" else "failure")
        finally:
            lock_conn.execute(
                "SELECT pg_advisory_unlock(hashtextextended('simulation:' || %s, 0))",
                (principal.user_id,),
            )


def run_simulation(name: str, kind: str, operation: Callable[[], dict]) -> dict:
    outcome = {}
    with simulation(name, kind, _outcome=outcome):
        result = operation()
        outcome["status"] = result.get("status")
        return result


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
    def audit_events():
        principal = require()
        with connect(principal.db) as conn:
            _admin(conn, principal)
            return conn.execute(
                """SELECT a.id, a.created_at, a.action, u.email, a.source, a.outcome FROM audit_events a
                   LEFT JOIN users u ON u.id = a.actor_user_id ORDER BY a.created_at DESC, a.id DESC LIMIT 100"""
            ).fetchall()
