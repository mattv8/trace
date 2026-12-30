"""Tickets that let a shell upload one prepared firmware image, once, without a sign-in of its own."""

import hashlib
import hmac
import json
import re
import secrets
import threading
from dataclasses import asdict, dataclass

from starlette.requests import Request

from tracecad.firmware.refusals import Conflict

from .context import Principal
from .db import connect, now, uid

HEADER = "x-trace-upload-ticket"
LIFETIME_SECONDS = 300
MAX_PENDING = 64
MAX_PENDING_PER_USER = 16
LOCAL_USER = "local"  # Who uploads on a server without accounts.
METHODS = frozenset({"PUT", "POST"})
REFUSED = "The upload ticket is not valid, has expired or was already used. Prepare the upload again."
_KEY = secrets.token_bytes(32)  # Never stored, so a restart ends every ticket.
_FORMAT = re.compile(r"([0-9a-f]{32})\.([0-9]{1,12})\.([0-9a-f]{64})")
_PATH = re.compile(r"/api/projects/[^/]+/firmware/uploads/[0-9a-f]{32}")


@dataclass(frozen=True)
class UploadPart:
    """One file of the upload, by its place in the body."""

    name: str
    offset: int
    bytes: int
    sha256: str


@dataclass(frozen=True)
class UploadPlan:
    """What a ticket allows: these bytes, for this chip of this revision, from this user."""

    project: str
    user_id: str
    expected: str
    ref: str
    mode: str
    flash_bytes: int
    parts: tuple[UploadPart, ...]

    @property
    def total_bytes(self) -> int:
        return sum(part.bytes for part in self.parts)


@dataclass(frozen=True)
class PreparedUpload:
    upload_id: str
    expires: int
    plan: UploadPlan

    @property
    def path(self) -> str:
        return f"/api/projects/{self.plan.project}/firmware/uploads/{self.upload_id}"


_PENDING: dict[str, PreparedUpload] = {}
_LOCK = threading.Lock()


def _signature(prepared: PreparedUpload) -> str:
    return hmac.new(_KEY, json.dumps(asdict(prepared)).encode(), hashlib.sha256).hexdigest()


def _forget_expired() -> None:
    """The caller holds the lock."""
    timestamp = now()
    for upload_id in [key for key, prepared in _PENDING.items() if prepared.expires <= timestamp]:
        del _PENDING[upload_id]


def issue(plan: UploadPlan) -> tuple[PreparedUpload, str]:
    """Remember the upload and return it with its ticket."""
    prepared = PreparedUpload(uid(), now() + LIFETIME_SECONDS, plan)
    with _LOCK:
        _forget_expired()
        of_user = sum(waiting.plan.user_id == plan.user_id for waiting in _PENDING.values())
        if len(_PENDING) >= MAX_PENDING or of_user >= MAX_PENDING_PER_USER:
            raise Conflict("too-many-uploads", "Too many prepared uploads are waiting. Use one of them or try again in "
                                               f"{LIFETIME_SECONDS // 60} minutes.")
        _PENDING[prepared.upload_id] = prepared
    return prepared, f"{prepared.upload_id}.{prepared.expires}.{_signature(prepared)}"


def is_upload_request(request: Request) -> bool:
    """Whether the request asks to be let in by a ticket, and by nothing else."""
    return (request.method in METHODS and HEADER in request.headers
            and _PATH.fullmatch(request.scope["path"]) is not None)


def _verified(request: Request) -> PreparedUpload | None:
    ticket = _FORMAT.fullmatch(request.headers.get(HEADER, ""))
    if request.method not in METHODS or not ticket:
        return None
    with _LOCK:
        prepared = _PENDING.get(ticket[1])
    if (prepared is None or prepared.path != request.scope["path"]
            or int(ticket[2]) != prepared.expires or prepared.expires <= now()
            or not hmac.compare_digest(ticket[3], _signature(prepared))):
        return None
    return prepared


def authenticate_local(request: Request) -> bool:
    """Whether the ticket is good for this upload. On a server with accounts `authenticate` also checks the user."""
    return _verified(request) is not None


def authenticate(dsn: str, request: Request) -> Principal | None:
    """The active account a ticket was issued to, for the one upload that it names."""
    prepared = _verified(request)
    if prepared is None:
        return None
    user_id = prepared.plan.user_id
    with connect(dsn) as conn:
        user = conn.execute("SELECT site_role FROM users WHERE id=%s AND status='active'", (user_id,)).fetchone()
    return Principal(dsn, user_id, user["site_role"], "mcp") if user else None


def consume(upload_id: str, name: str, user_id: str) -> UploadPlan | None:
    """Take the upload out of the waiting ones. Whatever becomes of it, its ticket is used up."""
    with _LOCK:
        prepared = _PENDING.pop(upload_id, None)
    if (prepared is None or prepared.expires <= now()
            or (prepared.plan.project, prepared.plan.user_id) != (name, user_id)):
        return None
    return prepared.plan
