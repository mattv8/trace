"""Single-use tickets and streaming receivers for direct firmware uploads."""

import hashlib
import hmac
import os
import re
import secrets
import shlex
import shutil
import threading
import time
from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Literal

from anyio import fail_after, to_thread
from pydantic import BaseModel, ConfigDict, Field
from python_multipart.exceptions import FormParserError
from python_multipart.multipart import MultipartParser, parse_options_header
from starlette.requests import ClientDisconnect, Request

from tracecad.firmware.inventory import EMULATOR_PARTS
from tracecad.firmware.refusals import Conflict
from tracecad.identity.context import Principal
from tracecad.identity.db import connect

UPLOAD_TOKEN_HEADER = "x-trace-upload-token"
TTL_SECONDS = 300
UPLOAD_TRANSFER_TIMEOUT_SECONDS = 120
UPLOAD_CHUNK_IDLE_SECONDS = 30
MAX_PENDING_PER_USER = 8
MAX_PENDING_TOTAL = 256
MAX_RETAINED_REPLAY_STUBS = 1024
MAX_MULTIPART_OVERHEAD = 64 * 1024
MAX_HEADER_COUNT = 16
MAX_HEADER_SIZE = 4096
MAX_DRAIN_BYTES = 64 * 1024
# The service imports this module, so the limit is derived here instead of imported from it.
MAX_FLASH_BYTES = max(part["flash_bytes"] for part in EMULATOR_PARTS.values())

_PART_ORDER = ("flash", "bootloader", "partitions", "firmware")
_UPLOAD_PATH = re.compile(r"/api/projects/([a-z0-9]+(?:-[a-z0-9]+)*)/firmware/uploads/([0-9a-f]{32})")
_NO_TOKEN_HASH = "0" * 64


class UploadPartSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    size: Annotated[int, Field(ge=1, le=MAX_FLASH_BYTES)]
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


@dataclass(frozen=True)
class CachedPartSource:
    project: str
    image: str
    offset: int
    size: int
    sha256: str


@dataclass
class UploadTicket:
    upload_id: str
    token_hash: str = field(repr=False)
    created_at: float
    expires_at: float
    user_id: str
    grant_id: str | None
    owner_id: str | None
    project: str
    expected: str
    ref: str
    target: str
    flash_bytes: int
    mode: Literal["raw", "build"]
    parts: dict[str, UploadPartSpec]
    reused_sources: dict[str, CachedPartSource]
    dedup_image_source: tuple[str, str] | None
    state: Literal["pending", "uploading", "consumed", "failed"] = "pending"

    @property
    def upload_parts(self) -> list[str]:
        """Parts the client must send; none when the whole image is already stored."""
        if self.dedup_image_source is not None:
            return []
        return [name for name in _PART_ORDER if name in self.parts and name not in self.reused_sources]


class UploadAuthError(Exception):
    """An upload request refused with a fixed HTTP status, stable code, and sentence."""

    def __init__(self, status_code: int, code: str, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.detail = detail


def invalid_upload_token() -> UploadAuthError:
    return UploadAuthError(401, "upload-invalid",
                           "Upload token is invalid or expired. Prepare a new upload with firmware_upload_prepare.")


def _malformed(detail: str) -> UploadAuthError:
    return UploadAuthError(400, "upload-invalid", detail)


def _too_large() -> UploadAuthError:
    return UploadAuthError(413, "upload-too-large", "Upload is larger than the prepared size.")


def _unexpected_body() -> UploadAuthError:
    return UploadAuthError(400, "upload-unexpected-body",
                           "Every part is already stored. Send no body, or send the parts as multipart/form-data.")


class InflightUploadGate:
    """Bounds concurrent transfers across the process and for each user."""

    def __init__(self, max_total: int = 16, max_per_user: int = 4):
        self._max_total = max_total
        self._max_per_user = max_per_user
        self._held = Counter()
        self._lock = threading.Lock()

    def try_acquire(self, user_key: str) -> bool:
        with self._lock:
            if self._held.total() >= self._max_total or self._held[user_key] >= self._max_per_user:
                return False
            self._held[user_key] += 1
            return True

    def release(self, user_key: str) -> None:
        with self._lock:
            if self._held[user_key] > 1:
                self._held[user_key] -= 1
            else:
                del self._held[user_key]


def is_upload_path(path: str) -> tuple[str, str] | None:
    """Return the project name and upload ID when the path is an upload URL."""
    match = _UPLOAD_PATH.fullmatch(path)
    return None if match is None else (match[1], match[2])


def verify_upload_actor(conn, user_id: str, grant_id: str | None) -> str:
    """Return the user's site role if the user and the grant are still active; a write transaction locks both."""
    # PostgreSQL refuses row locks in a read-only transaction.
    lock = "" if getattr(conn, "read_only", False) else " FOR SHARE"
    user = conn.execute(
        f"SELECT site_role FROM users WHERE id = %s AND status = 'active'{lock}", (user_id,),
    ).fetchone()
    if user is None:
        raise invalid_upload_token()
    if grant_id is not None:
        grant = conn.execute(
            f"SELECT 1 FROM oauth_grants WHERE id = %s AND user_id = %s AND revoked_at IS NULL{lock}",
            (grant_id, user_id),
        ).fetchone()
        if grant is None:
            raise invalid_upload_token()
    return user["site_role"]


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class FirmwareUploadStore:
    """In-memory upload tickets; only token hashes are kept."""

    def __init__(self, clock: Callable[[], float] = time.time):
        self._clock = clock
        self._tickets: dict[str, UploadTicket] = {}
        self._lock = threading.Lock()

    def create(
        self,
        *,
        user_id: str,
        grant_id: str | None,
        owner_id: str | None,
        project: str,
        expected: str,
        ref: str,
        target: str,
        flash_bytes: int,
        mode: Literal["raw", "build"],
        parts: dict[str, UploadPartSpec],
        reused_sources: dict[str, CachedPartSource],
        dedup_image_source: tuple[str, str] | None = None,
    ) -> tuple[UploadTicket, str]:
        """Issue a ticket and its token, replacing the caller's pending ticket for the same chip."""
        token = secrets.token_urlsafe(32)
        with self._lock:
            now = self._clock()
            self._prune_expired(now)
            self._supersede(user_id, project, ref)
            self._evict_oldest_stubs()
            self._check_pending_limits(user_id)
            ticket = UploadTicket(
                upload_id=secrets.token_hex(16),
                token_hash=_hash_token(token),
                created_at=now,
                expires_at=now + TTL_SECONDS,
                user_id=user_id,
                grant_id=grant_id,
                owner_id=owner_id,
                project=project,
                expected=expected,
                ref=ref,
                target=target,
                flash_bytes=flash_bytes,
                mode=mode,
                parts=dict(parts),
                reused_sources=dict(reused_sources),
                dedup_image_source=dedup_image_source,
            )
            self._tickets[ticket.upload_id] = ticket
        return ticket, token

    def authenticate_middleware(self, dsn: str, request: Request) -> Principal:
        """Return the ticket's principal; blocks on PostgreSQL, so call it off the event loop.

        The ticket's state stays unchecked: the route must authorize the project before it reveals that state.
        """
        ticket = self._identify_request(request)
        with connect(dsn) as conn:
            site_role = verify_upload_actor(conn, ticket.user_id, ticket.grant_id)
        return Principal(dsn, ticket.user_id, site_role, "mcp", grant_id=ticket.grant_id)

    def verify_token_mode(self, request: Request) -> None:
        """Check the ticket for a server that has no identity database."""
        ticket = self._identify_request(request)
        with self._lock:
            self._check_claimable(ticket)

    def inspect_ticket(self, upload_id: str, token: str, project: str) -> UploadTicket:
        """Return a claimable ticket without claiming it."""
        with self._lock:
            ticket = self._identify(upload_id, token, project)
            self._check_claimable(ticket)
            return ticket

    def claim(self, upload_id: str, token: str, project: str) -> UploadTicket:
        """Take the ticket's only use; the caller must call finish afterwards."""
        with self._lock:
            ticket = self._identify(upload_id, token, project)
            self._check_claimable(ticket)
            ticket.state = "uploading"
            return ticket

    def finish(self, upload_id: str, *, succeeded: bool) -> None:
        """Turn a claimed ticket into a stub that answers replays until it expires."""
        with self._lock:
            ticket = self._tickets.get(upload_id)
            if ticket is None or ticket.state != "uploading":
                return
            self._retire(ticket, "consumed" if succeeded else "failed")
            self._evict_oldest_stubs()

    def _identify_request(self, request: Request) -> UploadTicket:
        # The router matches the scope's path; request.url is rebuilt from the Host header.
        location = is_upload_path(request.scope["path"])
        if location is None:
            raise invalid_upload_token()
        project, upload_id = location
        with self._lock:
            return self._identify(upload_id, request.headers.get(UPLOAD_TOKEN_HEADER, ""), project)

    def _identify(self, upload_id: str, token: str, project: str) -> UploadTicket:
        ticket = self._tickets.get(upload_id)
        known_hash = ticket.token_hash if ticket else _NO_TOKEN_HASH
        token_matches = hmac.compare_digest(known_hash, _hash_token(token))
        if ticket is None or not token_matches or ticket.project != project:
            raise invalid_upload_token()
        return ticket

    def _check_claimable(self, ticket: UploadTicket) -> None:
        if self._clock() >= ticket.expires_at:
            raise UploadAuthError(410, "upload-expired",
                                  "Upload link expired. Prepare a new upload with firmware_upload_prepare.")
        if ticket.state == "uploading":
            raise UploadAuthError(409, "upload-in-progress", "Upload is already in progress.")
        if ticket.state != "pending":
            raise UploadAuthError(
                409, "upload-used",
                "Upload link has already been used. Prepare a new upload with firmware_upload_prepare.",
            )

    def _prune_expired(self, now: float) -> None:
        # A claimed ticket can outlive its deadline while its transfer finishes.
        self._tickets = {
            upload_id: ticket for upload_id, ticket in self._tickets.items()
            if now < ticket.expires_at or ticket.state == "uploading"
        }

    def _supersede(self, user_id: str, project: str, ref: str) -> None:
        for ticket in self._tickets.values():
            if ticket.state == "pending" and (ticket.user_id, ticket.project, ticket.ref) == (user_id, project, ref):
                self._retire(ticket, "failed")

    def _check_pending_limits(self, user_id: str) -> None:
        pending_users = [ticket.user_id for ticket in self._tickets.values() if ticket.state == "pending"]
        if pending_users.count(user_id) >= MAX_PENDING_PER_USER or len(pending_users) >= MAX_PENDING_TOTAL:
            raise Conflict("too-many-uploads",
                           "Too many firmware uploads are waiting. Finish one or wait for it to expire.")

    def _evict_oldest_stubs(self) -> None:
        # Tickets are stored in creation order.
        stubs = [ticket.upload_id for ticket in self._tickets.values() if ticket.state in ("consumed", "failed")]
        for upload_id in stubs[:max(0, len(stubs) - MAX_RETAINED_REPLAY_STUBS)]:
            del self._tickets[upload_id]

    @staticmethod
    def _retire(ticket: UploadTicket, state: Literal["consumed", "failed"]) -> None:
        ticket.state = state
        ticket.parts = {}
        ticket.reused_sources = {}
        ticket.dedup_image_source = None


def staging_root(store_root: Path) -> Path:
    return Path(store_root) / ".firmware-uploads"


def sweep_staging(store_root: Path) -> None:
    """Remove what interrupted uploads left behind, without following symlinks."""
    root = staging_root(store_root)
    if root.is_symlink():
        return
    try:
        with os.scandir(root) as entries:
            leftovers = list(entries)
    except OSError:
        return
    for entry in leftovers:
        with suppress(OSError):
            if entry.is_dir(follow_symlinks=False):
                shutil.rmtree(entry.path, ignore_errors=True)
            else:
                os.unlink(entry.path)


class _RequestBody:
    """A request body read with an idle timeout, which can be drained after a refusal."""

    def __init__(self, request: Request):
        self._chunks = request.stream()
        self._drained = 0

    def __aiter__(self):
        return self

    async def __anext__(self) -> bytes:
        with fail_after(UPLOAD_CHUNK_IDLE_SECONDS):
            return await anext(self._chunks)

    async def drain(self) -> None:
        """Discard a bounded amount so the client can read the refusal."""
        with suppress(StopAsyncIteration, TimeoutError, ClientDisconnect):
            while self._drained < MAX_DRAIN_BYTES:
                self._drained += len(await anext(self))


@contextmanager
def _transfer_deadline():
    try:
        with fail_after(UPLOAD_TRANSFER_TIMEOUT_SECONDS):
            yield
    except TimeoutError:
        raise UploadAuthError(408, "upload-timeout",
                              "Upload took too long. Prepare a new upload with firmware_upload_prepare.") from None


def _declared_length(request: Request) -> int | None:
    header = request.headers.get("content-length")
    if header is None:
        return None
    try:
        if not (header.isascii() and header.isdigit()):
            raise ValueError(header)
        return int(header)
    except ValueError:
        raise _malformed("Content-Length is invalid.") from None


def _check_declared_length(request: Request, maximum: int) -> None:
    if (_declared_length(request) or 0) > maximum:
        raise _too_large()


class _StagedPart:
    """One part on its way to disk; only flush touches the file, so it runs in a worker thread."""

    def __init__(self, name: str, spec: UploadPartSpec, scratch_dir: Path):
        self.path = scratch_dir / f"{name}.bin"
        self._name = name
        self._spec = spec
        self._size = 0
        self._digest = hashlib.sha256()
        self._buffered: list[bytes] = []
        self._mode = "xb"

    def buffer(self, data: bytes) -> None:
        self._size += len(data)
        if self._size > self._spec.size:
            raise _too_large()
        self._buffered.append(data)

    def flush(self) -> None:
        if not self._buffered:
            return
        # Opening per flush leaves no handle to close when the request is cancelled.
        with self.path.open(self._mode) as target:
            for data in self._buffered:
                target.write(data)
                self._digest.update(data)
        self._mode = "ab"
        self._buffered.clear()

    @property
    def is_empty(self) -> bool:
        return self._size == 0

    def check_size(self) -> None:
        if self._size != self._spec.size:
            raise UploadAuthError(400, "upload-size-mismatch",
                                  f"The {self._name} upload is shorter than the prepared size.")

    def check_digest(self) -> None:
        if self._digest.hexdigest() != self._spec.sha256:
            raise UploadAuthError(400, "upload-digest-mismatch",
                                  f"The {self._name} upload does not match the prepared SHA-256.")


async def receive_raw_upload(request: Request, ticket: UploadTicket, scratch_dir: Path) -> dict[str, Path]:
    """Stage and verify a flash image; an image that is already stored may be sent again or left out."""
    body = _RequestBody(request)
    with _transfer_deadline():
        try:
            spec = ticket.parts["flash"]
            _check_declared_length(request, spec.size)
            part = _StagedPart("flash", spec, scratch_dir)
            await _stage_raw(body, part)
            if part.is_empty and not ticket.upload_parts:
                return {}
            part.check_size()
            part.check_digest()
            return {"flash": part.path}
        except UploadAuthError:
            await body.drain()
            raise


async def _stage_raw(body: _RequestBody, part: _StagedPart) -> None:
    async for chunk in body:
        part.buffer(chunk)
        await to_thread.run_sync(part.flush)


class _MultipartStaging:
    """Collects parser callbacks in memory; flush writes them out from a worker thread."""

    def __init__(self, ticket: UploadTicket, scratch_dir: Path):
        self._ticket = ticket
        self._scratch_dir = scratch_dir
        self._parts: dict[str, _StagedPart] = {}
        self._current: _StagedPart | None = None
        self._disposition: bytes | None = None
        self._header_name = bytearray()
        self._header_value = bytearray()
        self._ended = False

    def callbacks(self) -> dict[str, Callable[..., None]]:
        return {
            "on_part_begin": self._begin_part,
            "on_header_begin": self._begin_header,
            "on_header_field": self._extend_header_name,
            "on_header_value": self._extend_header_value,
            "on_header_end": self._end_header,
            "on_headers_finished": self._open_part,
            "on_part_data": self._buffer_data,
            "on_part_end": self._end_part,
            "on_end": self._end_body,
        }

    def flush(self) -> None:
        for part in self._parts.values():
            part.flush()

    def verified_paths(self) -> dict[str, Path]:
        missing = [name for name in self._ticket.upload_parts if name not in self._parts]
        if missing:
            raise UploadAuthError(400, "upload-missing-part", f"Upload is missing: {', '.join(missing)}.")
        # The parser's finalize accepts a body cut off before its closing boundary.
        if not self._ended:
            raise _malformed("Multipart body ended before its closing boundary.")
        for part in self._parts.values():
            part.check_digest()
        return {name: part.path for name, part in self._parts.items()}

    def _begin_part(self) -> None:
        self._current = None
        self._disposition = None

    def _begin_header(self) -> None:
        self._header_name.clear()
        self._header_value.clear()

    def _extend_header_name(self, data: bytes, start: int, end: int) -> None:
        self._header_name += data[start:end]

    def _extend_header_value(self, data: bytes, start: int, end: int) -> None:
        self._header_value += data[start:end]

    def _end_header(self) -> None:
        if self._header_name.lower() != b"content-disposition":
            return
        if self._disposition is not None:
            raise _malformed("A multipart part repeats its Content-Disposition header.")
        self._disposition = bytes(self._header_value)

    def _open_part(self) -> None:
        kind, options = parse_options_header(self._disposition)
        if kind != b"form-data" or not options.get(b"name"):
            raise _malformed("Each multipart part needs a form-data Content-Disposition with a name.")
        name = options[b"name"].decode("latin-1")
        if name not in self._ticket.parts:
            raise _malformed("Upload contains a part that was not prepared.")
        if name in self._parts:
            raise _malformed(f"Upload repeats the {name} part.")
        self._current = _StagedPart(name, self._ticket.parts[name], self._scratch_dir)
        self._parts[name] = self._current

    def _buffer_data(self, data: bytes, start: int, end: int) -> None:
        self._current.buffer(data[start:end])

    def _end_part(self) -> None:
        self._current.check_size()

    def _end_body(self) -> None:
        self._ended = True


def is_multipart_content_type(content_type: str | None) -> bool:
    media_type, _ = parse_options_header(content_type)
    return media_type == b"multipart/form-data"


def _multipart_boundary(request: Request) -> bytes:
    content_type = request.headers.get("content-type")
    _, options = parse_options_header(content_type)
    boundary = options.get(b"boundary")
    if not is_multipart_content_type(content_type) or not boundary:
        raise _malformed("Send the parts as multipart/form-data with a boundary.")
    return boundary


async def receive_multipart_upload(request: Request, ticket: UploadTicket, scratch_dir: Path) -> dict[str, Path]:
    """Stage and verify build parts; a part that is already stored may be sent again."""
    body = _RequestBody(request)
    with _transfer_deadline():
        try:
            if not ticket.upload_parts and not is_multipart_content_type(request.headers.get("content-type")):
                await _require_empty(request, body)
                return {}
            return await _stage_multipart(request, body, ticket, scratch_dir)
        except FormParserError:
            await body.drain()
            raise _malformed("Multipart body is malformed.") from None
        except UploadAuthError:
            await body.drain()
            raise


async def _require_empty(request: Request, body: _RequestBody) -> None:
    if _declared_length(request):
        raise _unexpected_body()
    async for chunk in body:
        if chunk:
            raise _unexpected_body()


async def _stage_multipart(
    request: Request, body: _RequestBody, ticket: UploadTicket, scratch_dir: Path,
) -> dict[str, Path]:
    boundary = _multipart_boundary(request)
    max_wire_bytes = sum(spec.size for spec in ticket.parts.values()) + MAX_MULTIPART_OVERHEAD
    _check_declared_length(request, max_wire_bytes)
    staging = _MultipartStaging(ticket, scratch_dir)
    parser = MultipartParser(boundary, staging.callbacks(), max_size=max_wire_bytes,
                             max_header_count=MAX_HEADER_COUNT, max_header_size=MAX_HEADER_SIZE)
    wire_bytes = 0
    async for chunk in body:
        wire_bytes += len(chunk)
        # The parser truncates at max_size without raising.
        if wire_bytes > max_wire_bytes:
            raise _too_large()
        parser.write(chunk)
        await to_thread.run_sync(staging.flush)
    if wire_bytes == 0 and not ticket.upload_parts:
        return {}
    parser.finalize()
    return staging.verified_paths()


def build_curl_command(url: str, token: str, method: str, upload_parts: list[str]) -> str:
    """Return a shell-safe command that sends the named parts from the working directory."""
    token_header = shlex.quote(f"X-Trace-Upload-Token: {token}")
    command = ["curl", "--fail-with-body", "-sS", "-X", method, "-H", token_header]
    if upload_parts == ["flash"] and method == "PUT":
        command += ["-H", shlex.quote("Content-Type: application/octet-stream"), "--data-binary", "@flash.bin"]
    else:
        for part in upload_parts:
            command += ["-F", shlex.quote(f"{part}=@{part}.bin")]
    command.append(shlex.quote(url))
    return " ".join(command)
