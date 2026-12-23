"""Anonymous, rate-limited password recovery delivery."""

import logging
import secrets
import time
from contextlib import suppress
from threading import BoundedSemaphore, Lock, Thread

import psycopg

from . import mail
from .auth import RESET_LIFETIME, digest, normalize
from .db import audit, connect, now, uid
from .oauth import public_origin

WINDOW = 15 * 60
RECIPIENT_LIMIT = 3
GLOBAL_LIMIT = 100
REQUEST_LIMIT = 300
_delivery_slots = BoundedSemaphore(4)
_state_lock = Lock()
_request_count = 0
_window_start = 0.0
_invalid_config_logged = False
_logger = logging.getLogger(__name__)


def configuration():
    global _invalid_config_logged
    try:
        settings = mail.settings()
    except ValueError:
        with _state_lock:
            if not _invalid_config_logged:
                _logger.warning("Invalid password recovery mail configuration")
                _invalid_config_logged = True
        return None
    try:
        return (settings, public_origin()) if settings else None
    except RuntimeError:
        return None


def _deliver(db, settings, recipient, url, token_hash, expires_at):
    try:
        mail.send_reset(settings, recipient, url, expires_at)
    except Exception:  # noqa: BLE001 - SMTP errors must never expose credentials in logs
        _logger.warning("Password recovery email delivery failed")
        with suppress(psycopg.Error), connect(db, write=True) as conn:
            conn.execute(
                "UPDATE password_resets SET revoked_at=%s WHERE token_hash=%s AND used_at IS NULL",
                (now(), token_hash),
            )


def _admit_request():
    global _request_count, _window_start
    with _state_lock:
        timestamp = time.monotonic()
        if timestamp - _window_start >= WINDOW:
            _window_start = timestamp
            _request_count = 0
        if _request_count >= REQUEST_LIMIT:
            return False
        _request_count += 1
        return True


def _request_reset(db, email, configured):
    target = digest(email)
    token = None
    with connect(db, write=True) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('trace.identity.recovery'))")
        timestamp = now()
        user = conn.execute(
            """SELECT id,email FROM users WHERE email_normalized=%s AND status='active'
               AND password_hash IS NOT NULL FOR UPDATE""", (email,)
        ).fetchone()
        if not user:
            return
        counts = conn.execute(
            """SELECT count(*) AS total, count(*) FILTER (WHERE target_id=%s) AS recipient
               FROM audit_events WHERE action='recovery.request' AND created_at >= %s""",
            (target, timestamp - WINDOW),
        ).fetchone()
        if counts["total"] < GLOBAL_LIMIT and counts["recipient"] < RECIPIENT_LIMIT:
            token = secrets.token_urlsafe(32)
            token_hash = digest(token)
            expires_at = timestamp + RESET_LIFETIME
            conn.execute(
                """INSERT INTO password_resets (id,user_id,token_hash,issued_by,created_at,expires_at)
                   VALUES (%s,%s,%s,NULL,%s,%s)""",
                (uid(), user["id"], token_hash, timestamp, expires_at),
            )
            audit(conn, None, "recovery.request", target_type="email", target_id=target)
    if token:
        settings, origin = configured
        _deliver(db, settings, user["email"], f"{origin}/#/reset/{token}", token_hash, expires_at)


def _worker(db, email, configured):
    try:
        _request_reset(db, email, configured)
    except Exception:  # noqa: BLE001 - background errors must not expose credentials
        _logger.warning("Password recovery processing failed")
    finally:
        _delivery_slots.release()


def request_reset(db: str, email: str) -> None:
    configured = configuration()
    try:
        email = normalize(email)
    except ValueError:
        return
    if configured is None or not _admit_request() or not _delivery_slots.acquire(blocking=False):
        return
    try:
        Thread(target=_worker, args=(db, email, configured), daemon=True).start()
    except RuntimeError:
        _delivery_slots.release()
