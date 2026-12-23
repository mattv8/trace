"""Rate-limited, asynchronous project notification delivery."""

import logging
from threading import BoundedSemaphore, Event, Lock, Thread
from typing import Literal
from urllib.parse import quote

import psycopg

from . import mail
from .db import audit, connect, now
from .oauth import public_origin

WINDOW = 15 * 60
RECIPIENT_LIMIT = 10
ACTOR_LIMIT = 30
_delivery_slots = BoundedSemaphore(4)
_state_lock = Lock()
_invalid_config_logged = False
_logger = logging.getLogger(__name__)


def configuration() -> tuple[mail.Settings, str] | None:
    global _invalid_config_logged
    try:
        settings = mail.settings()
    except ValueError:
        with _state_lock:
            if not _invalid_config_logged:
                _logger.warning("Invalid project notification mail configuration")
                _invalid_config_logged = True
        return None
    try:
        return (settings, public_origin()) if settings else None
    except RuntimeError:
        return None


def is_configured() -> bool:
    return configuration() is not None


def _deliver(gate, proceed, send, args):
    try:
        gate.wait()
        if proceed[0]:
            send(*args)
    except Exception:  # noqa: BLE001 - delivery failures must not expose credentials or PII
        _logger.warning("Project notification email delivery failed")
    finally:
        _delivery_slots.release()


def _queue(db, actor_id, project_id, recipient_id, recipient_email, project_name, actor_name, role):
    configured = configuration()
    if configured is None:
        return "skipped"
    try:
        recipient = mail.validate_recipient(recipient_email)
    except ValueError:
        return "skipped"
    if role is not None and role not in {"viewer", "editor"}:
        return "skipped"
    settings, origin = configured
    url = f"{origin}/#/projects/{quote(project_name, safe='')}"
    if role:
        send = mail.send_project_shared
        args = (settings, recipient, project_name, role, actor_name, url)
    else:
        send = mail.send_project_transferred
        args = (settings, recipient, project_name, actor_name, url)
    if not _delivery_slots.acquire(blocking=False):
        return "skipped"
    try:
        gate = Event()
        proceed = [False]
        Thread(target=_deliver, args=(gate, proceed, send, args), daemon=True).start()
    except RuntimeError:
        _delivery_slots.release()
        return "skipped"
    except BaseException:
        _delivery_slots.release()
        raise
    try:
        try:
            with connect(db, write=True) as conn:
                conn.execute("SET LOCAL lock_timeout = '2s'")
                conn.execute("SELECT pg_advisory_xact_lock(hashtext('trace.identity.notifications'))")
                counts = conn.execute(
                    """SELECT count(*) FILTER (WHERE actor_user_id=%s) AS actor,
                              count(*) FILTER (WHERE target_id=%s) AS recipient
                       FROM audit_events
                       WHERE action='project.notification.queue' AND created_at >= %s""",
                    (actor_id, recipient_id, now() - WINDOW),
                ).fetchone()
                if counts["actor"] >= ACTOR_LIMIT or counts["recipient"] >= RECIPIENT_LIMIT:
                    return "skipped"
                metadata = {"kind": "shared", "role": role} if role else {"kind": "transferred"}
                audit(conn, actor_id, "project.notification.queue", project_id=project_id,
                      target_type="user", target_id=recipient_id, source="web", metadata=metadata)
        except psycopg.Error:
            _logger.warning("Project notification bookkeeping failed")
            return "skipped"
        proceed[0] = True
        return "queued"
    finally:
        gate.set()


def queue_project_shared(
    db: str, *, actor_id: str, actor_name: str, project_id: str, project_name: str,
    recipient_id: str, recipient_email: str, role: str,
) -> Literal["queued", "skipped"]:
    if role not in {"viewer", "editor"}:
        return "skipped"
    return _queue(db, actor_id, project_id, recipient_id, recipient_email, project_name, actor_name, role)


def queue_project_transferred(
    db: str, *, actor_id: str, actor_name: str, project_id: str, project_name: str,
    recipient_id: str, recipient_email: str,
) -> Literal["queued", "skipped"]:
    return _queue(db, actor_id, project_id, recipient_id, recipient_email, project_name, actor_name, None)
