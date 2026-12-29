"""Fail-closed project store for authenticated hosted requests."""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg

from tracecad.store import HISTORY_LIMIT, _identifier, _slug

from .context import require
from .db import audit, connect, now, uid
from .policy import access_source, effective_role, project_access

_LOG = logging.getLogger(__name__)


def _project_rows(conn, user_id):
    return conn.execute(
        """SELECT p.slug, p.owner_id, owner.display_name AS owner_name,
                  owner.status AS owner_status, p.general_access, m.role AS direct_role,
                  (SELECT count(*) FROM project_members pm
                   JOIN users mu ON mu.id = pm.user_id
                   WHERE pm.project_id = p.id
                     AND (p.owner_id = %s OR mu.status = 'active')) AS member_count
           FROM projects p
           JOIN users owner ON owner.id = p.owner_id
           LEFT JOIN project_members m ON m.project_id = p.id AND m.user_id = %s
           WHERE p.state = 'active'
             AND (p.owner_id = %s OR m.user_id IS NOT NULL
                  OR (p.general_access <> 'private' AND owner.status = 'active'))""",
        (user_id, user_id, user_id),
    ).fetchall()


class ScopedStore:
    def __init__(self, store):
        self._store = store
        self.root = store.root

    def list(self) -> list[dict]:
        principal = require()
        with connect(principal.db) as conn:
            rows = _project_rows(conn, principal.user_id)
        roles = {
            row["slug"]: effective_role(
                row["owner_id"], principal.user_id, row["direct_role"], row["general_access"],
                owner_active=row["owner_status"] == "active",
            )
            for row in rows
        }
        return [
            {**item, "role": roles[item["name"]]}
            for item in self._store.list() if item["name"] in roles and roles[item["name"]] is not None
        ]

    def list_with_sharing(self) -> list[dict]:
        principal = require()
        with connect(principal.db) as conn:
            rows = _project_rows(conn, principal.user_id)
        rows_by_slug = {row["slug"]: row for row in rows}
        result = []
        for item in self._store.list():
            if item["name"] not in rows_by_slug:
                continue
            row = rows_by_slug[item["name"]]
            owner_active = row["owner_status"] == "active"
            role = effective_role(
                row["owner_id"], principal.user_id, row["direct_role"], row["general_access"],
                owner_active=owner_active,
            )
            if role is None:
                continue
            source = access_source(row["owner_id"], principal.user_id, row["direct_role"])
            result.append({
                **item, "role": role, "direct_role": row["direct_role"], "access_source": source,
                "general_access": row["general_access"] if owner_active else "private",
                "owner_name": row["owner_name"],
                "member_count": int(row["member_count"]) if source in {"owner", "direct"} else None,
            })
        return result

    def inspect(self, name: str, revision: str | None = None, *, include_revision_created_at: bool = False) -> dict:
        principal = require()
        with connect(principal.db, write=True) as conn:
            self._activate_published(conn, name, principal)
            project_id, _ = project_access(conn, name, principal.user_id, "read", lock=True)
            if include_revision_created_at:
                result = self._store.inspect(name, revision, include_revision_created_at=True)
            else:
                result = self._store.inspect(name, revision)
            self._recover(conn, name, project_id, result["history"])
            return result

    def source(self, name: str, revision: str) -> Path:
        from .policy import authorize

        authorize(name, "read")
        return self._store.source(name, revision)

    def inspect_readonly(self, name: str, revision: str | None = None) -> dict:
        from .policy import authorize

        authorize(name, "read")
        return self._store.inspect(name, revision)

    def designs(self, name: str, revision: str, limit: int = HISTORY_LIMIT) -> Iterator[tuple[str, dict | None, dict[str, str]]]:
        """Authorize immediately, then walk the project's revision designs."""
        from .policy import authorize

        authorize(name, "read")
        return self._store.designs(name, revision, limit)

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

    @contextmanager
    def first_article_review(self, name: str, revision: str, fingerprint: str):
        """Authorize and audit the owner before the caller publishes an approval."""
        principal = require()
        if principal.source != "web" or not principal.session_id:
            raise PermissionError("An interactive owner session is required")
        with connect(principal.db, write=True) as conn:
            project_id, _ = project_access(conn, name, principal.user_id, "share", lock=True)
            signer = conn.execute(
                """SELECT u.display_name FROM users u JOIN sessions s ON s.user_id = u.id
                   WHERE u.id = %s AND u.status = 'active' AND s.id = %s AND s.revoked_at IS NULL AND s.expires_at > %s""",
                (principal.user_id, principal.session_id, now()),
            ).fetchone()
            if not signer:
                raise PermissionError("The session has ended")
            with self._store.release_read(name, revision) as design:
                def record_approval():
                    audit(conn, principal.user_id, "first_article.approve", project_id=project_id,
                          target_type="revision", target_id=revision, metadata={"fingerprint": fingerprint})
                    # Keep the filesystem revision locked until the audited decision is published.
                    conn.commit()

                yield design, signer["display_name"], record_approval

    def evidence_dir(self, name: str) -> Path:
        from .policy import authorize

        authorize(name, "read")
        return self._store.evidence_dir(name)

    def system_notes_dir(self) -> Path:
        return self._store.system_notes_dir(require().user_id)

    def notes_dir(self, name: str) -> Path:
        from .policy import authorize

        authorize(name, "read")
        return self._store.notes_dir(name)

    def diagnostic_suites_dir_readonly(self, name: str) -> Path:
        from .policy import authorize

        authorize(name, "read")
        return self._store.diagnostic_suites_dir(name)

    def diagnostic_suites_dir(self, name: str) -> Path:
        from .policy import authorize

        authorize(name, "read")
        root = self._store.diagnostic_suites_dir(name)
        if self._pending_diagnostic(root):
            principal = require()
            with connect(principal.db, write=True) as conn:
                project_id, _ = project_access(conn, name, principal.user_id, "read", lock=True)
                acknowledged = self._recover_diagnostic(conn, root, project_id)
            self._remove_diagnostic_receipts(acknowledged)
        return root

    @staticmethod
    def _pending_diagnostic(root: Path) -> list[Path]:
        return sorted((root / "audit-pending").glob("*.json"))

    @staticmethod
    def _remove_diagnostic_receipts(paths: list[Path]) -> None:
        if not paths:
            return
        from tracecad.sim.diagnostic_suite import _acknowledge_audits

        try:
            _acknowledge_audits(paths[0].parent.parent, [path.stem for path in paths])
        except (OSError, sqlite3.Error) as error:
            _LOG.warning("Could not acknowledge diagnostic suite audit receipts: %s", type(error).__name__)
            return
        for path in paths:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as error:
                _LOG.warning("Could not remove diagnostic suite audit receipt %s: %s", path.name, type(error).__name__)

    @classmethod
    def _recover_diagnostic(cls, conn, root: Path, project_id, *, exclude=()) -> list[Path]:
        from tracecad.sim.diagnostic_suite import _audit_receipts

        paths = [path for path in cls._pending_diagnostic(root) if path not in exclude]
        for path in paths:
            _identifier(path.stem)
            if path.is_symlink():
                raise ValueError("invalid diagnostic suite attribution")
        receipts = _audit_receipts(root, [path.stem for path in paths])
        for path in paths:
            receipt = receipts.get(path.stem)
            if receipt is None:
                continue
            try:
                pending = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                continue
            if (receipt["project_id"] != project_id or not isinstance(receipt["user_id"], str)
                    or receipt["source"] not in {"web", "mcp", "api", "cli"}
                    or not isinstance(receipt["created_at"], int) or not isinstance(pending, dict)
                    or any(pending.get(key) != value for key, value in receipt.items())):
                raise ValueError("invalid diagnostic suite attribution")
            _identifier(receipt["id"])
            _identifier(receipt["revision"])
            conn.execute(
                """INSERT INTO audit_events
                   (id,actor_user_id,project_id,action,target_type,target_id,source,outcome,created_at,metadata_json)
                   VALUES (%s,%s,%s,'project.diagnostic_suite.save','revision',%s,%s,'success',%s,'{}'::jsonb)
                   ON CONFLICT (id) DO NOTHING""",
                (receipt["id"], receipt["user_id"], project_id, receipt["revision"],
                 receipt["source"], receipt["created_at"]),
            )
        return paths

    @contextmanager
    def diagnostic_suite_write(self, name: str, revision: str):
        from tracecad.sim.diagnostic_suite import _AUDIT_RECEIPT

        principal = require()
        finished = False
        acknowledged = []
        try:
            with connect(principal.db, write=True) as conn:
                project_id, _ = project_access(conn, name, principal.user_id, "write", lock=True)
                root = self._store.diagnostic_suites_dir(name)
                if self._pending_diagnostic(root):
                    acknowledged.extend(self._recover_diagnostic(conn, root, project_id))
                receipt = {**self._receipt(project_id, principal, "project.diagnostic_suite.save"), "id": uid()}
                token = _AUDIT_RECEIPT.set(receipt)
                try:
                    with self._store.diagnostic_suite_write(name, revision) as location:
                        yield location
                        finished = True
                        acknowledged.extend(self._recover_diagnostic(conn, location[0], project_id, exclude=acknowledged))
                finally:
                    _AUDIT_RECEIPT.reset(token)
            self._remove_diagnostic_receipts(acknowledged)
        except psycopg.Error as error:
            if not finished:
                raise
            _LOG.warning("Diagnostic suite identity transaction for %s user %s revision %s: %s",
                         name, principal.user_id, revision, type(error).__name__)

    @contextmanager
    def notes_write(self, name: str, *, removing: str | None = None):
        principal = require()
        finished = False
        try:
            with connect(principal.db, write=True) as conn:
                project_id, _ = project_access(conn, name, principal.user_id, "write", lock=True)
                if removing is not None:
                    audit(conn, principal.user_id, "project.note.remove", project_id=project_id,
                          target_type="note", target_id=removing, source=principal.source)
                with self._store.notes_write(name, removing=removing) as location:
                    yield location
                finished = True
        except psycopg.Error as error:
            if not finished or removing is not None:
                raise
            # The note is committed and this transaction only held the project lock.
            _LOG.warning("Project notes identity transaction for %s: %s", name, type(error).__name__)

    def pin_trace_dir(self, name: str) -> Path:
        from .policy import authorize

        authorize(name, "read")
        return self._store.pin_trace_dir(name)

    def save(self, design: dict, expected: str | None, *, checked_route: dict[str, str] | None = None) -> dict:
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
                    result = self._store.save(design, expected, attribution=receipt, checked_route=checked_route)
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
