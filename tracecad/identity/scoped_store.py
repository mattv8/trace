"""Fail-closed project store for authenticated hosted requests."""

import json
from contextlib import contextmanager
from pathlib import Path

from tracecad.store import _identifier, _slug

from .context import require
from .db import audit, connect, now, uid
from .policy import project_access


class ScopedStore:
    def __init__(self, store):
        self._store = store
        self.root = store.root

    def list(self) -> list[dict]:
        principal = require()
        with connect(principal.db) as conn:
            rows = conn.execute(
                """SELECT p.slug, p.owner_id, m.role
                   FROM projects p LEFT JOIN project_members m
                     ON m.project_id = p.id AND m.user_id = %s
                   WHERE p.state = 'active' AND (p.owner_id = %s OR m.user_id IS NOT NULL)""",
                (principal.user_id, principal.user_id),
            ).fetchall()
        roles = {row["slug"]: "owner" if row["owner_id"] == principal.user_id else row["role"] for row in rows}
        return [{**item, "role": roles[item["name"]]} for item in self._store.list() if item["name"] in roles]

    def inspect(self, name: str, revision: str | None = None) -> dict:
        principal = require()
        with connect(principal.db, write=True) as conn:
            self._activate_published(conn, name, principal)
            project_id, _ = project_access(conn, name, principal.user_id, "read", lock=True)
            result = self._store.inspect(name, revision)
            self._recover(conn, name, project_id, result["history"])
            return result

    def source(self, name: str, revision: str) -> Path:
        from .policy import authorize

        authorize(name, "read")
        return self._store.source(name, revision)

    def job_dir(self, name: str, id: str) -> Path:
        from .policy import authorize

        authorize(name, "read")
        return self._store.job_dir(name, id)

    @contextmanager
    def firmware_write(self, name: str, expected: str, capability: str):
        from .accounting import firmware_admission

        with firmware_admission(self, name, expected, capability) as (design, _):
            yield design

    @contextmanager
    def release_read(self, name: str, revision: str):
        principal = require()
        with connect(principal.db, write=True) as conn:
            project_access(conn, name, principal.user_id, "read", lock=True)
            with self._store.release_read(name, revision) as design:
                yield design

    def evidence_dir(self, name: str) -> Path:
        from .policy import authorize

        authorize(name, "read")
        return self._store.evidence_dir(name)

    def pin_trace_dir(self, name: str) -> Path:
        from .policy import authorize

        authorize(name, "read")
        return self._store.pin_trace_dir(name)

    def save(self, design: dict, expected: str | None) -> dict:
        principal = require()
        if not isinstance(design, dict):
            raise ValueError("design must be an object")  # noqa: TRY004 - invalid project input
        name = _slug(design.get("name"))
        if expected is None:
            from tracecad.engine import Design

            Design.model_validate(design)
            self._reserve(name, principal)
        try:
            with connect(principal.db, write=True) as conn:
                if expected is None:
                    project_id = self._prepare(conn, name, principal)
                else:
                    project_id, _ = project_access(conn, name, principal.user_id, "write", lock=True)
                if expected is None and (self._store._project(name) / "head.json").is_file():
                    result = self._store.inspect(name)
                else:
                    receipt = self._receipt(project_id, principal, "project.save")
                    result = self._store.save(design, expected, attribution=receipt)
                self._recover(conn, name, project_id, result["history"])
                if expected is None:
                    conn.execute("UPDATE projects SET state = 'active', updated_at = %s WHERE id = %s", (now(), project_id))
                return result
        except Exception as error:
            if expected is None:
                try:
                    self._release(name, principal)
                except Exception as cleanup_error:  # noqa: BLE001 - retain the publication failure
                    error.add_note(f"Could not release project reservation: {cleanup_error}")
            raise

    def restore(self, name: str, revision: str, expected: str) -> dict:
        principal = require()
        with connect(principal.db, write=True) as conn:
            project_id, _ = project_access(conn, name, principal.user_id, "write", lock=True)
            receipt = self._receipt(project_id, principal, "project.restore")
            result = self._store.restore(name, revision, expected, attribution=receipt)
            self._recover(conn, name, project_id, result["history"])
            return result

    def _reserve(self, name, principal):
        with connect(principal.db, write=True) as conn:
            timestamp = now()
            conn.execute(
                """INSERT INTO projects (id, slug, owner_id, state, created_at, updated_at)
                   VALUES (%s, %s, %s, 'provisioning', %s, %s) ON CONFLICT (slug) DO NOTHING""",
                (uid(), name, principal.user_id, timestamp, timestamp),
            )

    def _prepare(self, conn, name, principal):
        row = conn.execute("SELECT id, owner_id, state FROM projects WHERE slug = %s FOR UPDATE", (name,)).fetchone()
        if row["owner_id"] != principal.user_id or row["state"] != "provisioning":
            raise FileNotFoundError(name)
        directory = self._store._project(name)
        marker = directory / ".trace-provisioning"
        directory.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            if not marker.is_file() or marker.is_symlink() or marker.read_text() != row["id"]:
                raise FileNotFoundError(name) from None
        else:
            marker.write_text(row["id"])
        return row["id"]

    def _activate_published(self, conn, name, principal):
        row = conn.execute("SELECT id, owner_id, state FROM projects WHERE slug = %s FOR UPDATE", (name,)).fetchone()
        if not row or row["state"] != "provisioning" or row["owner_id"] != principal.user_id:
            return
        directory = self._store._project(name)
        marker = directory / ".trace-provisioning"
        if not marker.is_file() or marker.is_symlink() or marker.read_text() != row["id"]:
            return
        try:
            result = self._store.inspect(name)
            receipt = json.loads(
                (directory / "revisions" / result["revision"] / "attribution.json").read_text(encoding="utf-8")
            )
        except FileNotFoundError:
            return
        if (receipt.get("project_id"), receipt.get("user_id"), receipt.get("action")) != (
            row["id"], principal.user_id, "project.save"
        ):
            return
        self._recover(conn, name, row["id"], result["history"])
        conn.execute("UPDATE projects SET state = 'active', updated_at = %s WHERE id = %s", (now(), row["id"]))

    def _release(self, name, principal):
        with connect(principal.db, write=True) as conn:
            row = conn.execute("SELECT id, owner_id, state FROM projects WHERE slug = %s FOR UPDATE", (name,)).fetchone()
            if not row or row["owner_id"] != principal.user_id or row["state"] != "provisioning":
                return
            directory = self._store._project(name)
            if (directory / "head.json").exists():
                return
            marker = directory / ".trace-provisioning"
            if marker.is_file() and not marker.is_symlink() and marker.read_text() == row["id"]:
                revisions = directory / "revisions"
                try:
                    if revisions.is_dir() and not revisions.is_symlink():
                        revisions.rmdir()
                    if list(directory.iterdir()) == [marker]:
                        marker.unlink()
                        directory.rmdir()
                except OSError:
                    pass
            conn.execute("DELETE FROM projects WHERE id = %s", (row["id"],))

    @staticmethod
    def _receipt(project_id, principal, action):
        return {"project_id": project_id, "user_id": principal.user_id, "source": principal.source,
                "action": action, "created_at": now()}

    def _recover(self, conn, name, project_id, history):
        for revision in history:
            _identifier(revision)
            path = self._store._project(name) / "revisions" / revision / "attribution.json"
            if path.is_symlink():
                raise ValueError("invalid revision attribution")
            try:
                receipt = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                continue
            if (not isinstance(receipt, dict) or receipt.get("project_id") != project_id
                    or receipt.get("action") not in {"project.save", "project.restore"}
                    or not isinstance(receipt.get("user_id"), str)
                    or receipt.get("source") not in {"web", "mcp", "api", "cli"}
                    or not isinstance(receipt.get("created_at"), int)):
                raise ValueError("invalid revision attribution")
            self._record(conn, project_id, revision, receipt)

    @staticmethod
    def _record(conn, project_id, revision, receipt):
        inserted = conn.execute(
            """INSERT INTO revision_authors (project_id, revision_id, user_id, source, created_at)
               VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING revision_id""",
            (project_id, revision, receipt["user_id"], receipt["source"], receipt["created_at"]),
        ).fetchone()
        if inserted:
            audit(conn, receipt["user_id"], receipt["action"], project_id=project_id, target_type="revision",
                  target_id=revision, source=receipt["source"])
