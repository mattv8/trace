"""Bounded HTTP interface to the firmware lab."""

import itertools
import json
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Literal

from anyio import CapacityLimiter, current_time, sleep, to_thread
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from starlette.concurrency import run_in_threadpool

from tracecad.esp32.flash import (
    BOOTLOADER_OFFSET,
    PARTITION_TABLE_LIMIT,
    PARTITIONS_OFFSET,
)
from tracecad.firmware.chips import MAX_REASON, MAX_STATEMENTS
from tracecad.firmware.ledger import MAX_JSON_BYTES, MAX_SERIAL_BYTES, MAX_SERIAL_PAGE
from tracecad.firmware.models import LONGEST_NS
from tracecad.firmware.refusals import Conflict, Refusal
from tracecad.firmware.service import (
    MAX_FLASH_BYTES,
    START_NS,
    UPLOAD_SLOTS,
    FirmwareUnavailable,
    Lab,
    _unwrapped,
)
from tracecad.firmware.uploads import (
    UPLOAD_TOKEN_HEADER,
    FirmwareUploadStore,
    InflightUploadGate,
    UploadAuthError,
    UploadTicket,
    invalid_upload_token,
    is_multipart_content_type,
    receive_multipart_upload,
    receive_raw_upload,
    staging_root,
)
from tracecad.identity.context import current
from tracecad.identity.policy import authorize
from tracecad.links import SOURCE_URL_LIMIT
from tracecad.store import RevisionConflict


def _encoded_limit(size: int) -> int:
    return 4 * ((size + 2) // 3)


Revision = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
MAX_IDENTIFIER = 128
Identifier = Annotated[str, Field(min_length=1, max_length=MAX_IDENTIFIER, pattern=r"^[A-Za-z0-9_.-]+$")]
Image = Annotated[str, Field(min_length=1, max_length=_encoded_limit(MAX_FLASH_BYTES))]
Bootloader = Annotated[str, Field(min_length=1, max_length=_encoded_limit(PARTITIONS_OFFSET - BOOTLOADER_OFFSET))]
Partitions = Annotated[str, Field(min_length=1, max_length=_encoded_limit(PARTITION_TABLE_LIMIT))]
MAX_IMAGE_BODY = (_encoded_limit(MAX_FLASH_BYTES) + _encoded_limit(PARTITIONS_OFFSET - BOOTLOADER_OFFSET)
                  + _encoded_limit(PARTITION_TABLE_LIMIT) + 4096)
_JSON_CHARACTER_BYTES = len(json.dumps("😀")) - 2
_DECLARE_ENTRY_OVERHEAD = len(json.dumps({"": {"reason": "", "source": ""}})) + 2
MAX_DECLARE_BODY = (len(json.dumps({"expected": "0" * 32, "statements": {}}))
                    + MAX_STATEMENTS * (_DECLARE_ENTRY_OVERHEAD
                    + _JSON_CHARACTER_BYTES * (MAX_IDENTIFIER + MAX_REASON + SOURCE_URL_LIMIT)))
_UPLOAD_WAITERS = CapacityLimiter(2)
_MAX_INFLIGHT_UPLOADS = 16
_MAX_INFLIGHT_UPLOADS_PER_USER = 4
_UPLOAD_GATE = InflightUploadGate(max_total=_MAX_INFLIGHT_UPLOADS, max_per_user=_MAX_INFLIGHT_UPLOADS_PER_USER)
_legacy_upload_counter = itertools.count()
_LIVE_READERS = CapacityLimiter(4)
_live_waiters = {}


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Target(Payload):
    expected: Revision
    ref: Identifier


class Register(Target):
    flash_b64: Image


class Build(Target):
    bootloader_b64: Bootloader
    partitions_b64: Partitions
    firmware_b64: Image


class ScenarioInput(Target):
    scenario: dict
    title: Annotated[str, Field(max_length=120)] | None = None
    summary: Annotated[str, Field(max_length=500)] | None = None


class Run(Target):
    scenario_id: Identifier
    kind: Literal["qualification", "experiment"] = "qualification"
    source_run: Revision | None = None


class Start(Target):
    end_ns: Annotated[int, Field(ge=1, le=LONGEST_NS)] = START_NS


class Live(Target):
    pass


class Reuse(Target):
    from_revision: Revision
    from_project: Identifier | None = None
    from_ref: Identifier | None = None
    image: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None


class Stop(Payload):
    run_id: Revision


class Inject(Payload):
    expected: Revision
    run_id: Revision
    gpio: Annotated[int, Field(ge=0, le=39)]
    level: Annotated[int, Field(strict=True, ge=0, le=1)] | None = None
    mv: Annotated[int, Field(strict=True, ge=0, le=3300)] | None = None

    @model_validator(mode="after")
    def valid_input(self):
        if (self.level is None) == (self.mv is None) or (self.mv is not None and not 32 <= self.gpio <= 39):
            raise ValueError("provide exactly one valid digital or analog input")
        return self


class ExceptionInput(Target):
    scenario: Identifier
    kind: Literal["hardware", "risk"]
    reason: Annotated[str, Field(min_length=1, max_length=4096)]
    fingerprint: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Declare(Payload):
    expected: Revision
    statements: dict[str, dict]


OPERATIONS = {"register": Register, "build": Build, "scenario": ScenarioInput,
              "run": Run, "start": Start, "live": Live, "stop": Stop, "reuse": Reuse,
              "inject": Inject, "exception": ExceptionInput, "declare": Declare}


def _reviewer(name: str, hosted_identity: bool):
    principal = current()
    if not hosted_identity or not principal or principal.source != "web" or not principal.session_id:
        return None
    try:
        authorize(name, "share")
    except (PermissionError, FileNotFoundError):
        return None
    return principal


async def _read_body(request: Request, maximum: int) -> bytearray:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > maximum:
            raise HTTPException(413, "Request too large")
        body.extend(chunk)
    return body


def _parse_payload(body: bytearray, model: type[Payload]) -> dict:
    try:
        try:
            data = json.loads(body)
        finally:
            body.clear()
        return model.model_validate(data).model_dump()
    except (ValueError, UnicodeDecodeError, ValidationError, RecursionError):
        raise HTTPException(400, "Invalid request") from None


def _cursor(value: str, minimum: int, maximum: int) -> int:
    if not re.fullmatch(r"0|[1-9][0-9]{0,18}", value):
        raise ValueError("invalid cursor")
    result = int(value)
    if not minimum <= result <= maximum:
        raise ValueError("invalid cursor")
    return result


@contextmanager
def _missing_run():
    try:
        yield
    except KeyError as error:
        if error.args != ("run not found",):
            raise
        raise HTTPException(404, "Not found") from None


def _upload(body: bytearray, model: type[Payload], method, name: str):
    with UPLOAD_SLOTS:
        payload = _parse_payload(body, model)
        with _missing_run():
            return method(name, **payload)


@contextmanager
def _upload_place(user_key: str):
    if not _UPLOAD_GATE.try_acquire(user_key):
        raise HTTPException(429, "Too many uploads; try again.")
    try:
        yield
    finally:
        _UPLOAD_GATE.release(user_key)


@contextmanager
def _unchanged_design():
    try:
        yield
    except RevisionConflict:
        raise Conflict("revision-conflict", "The design changed. Nothing was saved.") from None


def _check_upload_method(request: Request, ticket: UploadTicket) -> None:
    if request.method == "PUT" and ticket.mode != "raw":
        raise HTTPException(405, "Method Not Allowed", headers={"Allow": "POST"})
    is_multipart = is_multipart_content_type(request.headers.get("content-type"))
    if request.method == "POST" and ticket.mode == "raw" and ticket.upload_parts and not is_multipart:
        raise HTTPException(405, "Method Not Allowed", headers={"Allow": "PUT"})


def upload_refusal(_request: Request, error: UploadAuthError) -> JSONResponse:
    return JSONResponse({"detail": error.detail, "code": error.code}, status_code=error.status_code,
                        headers={"Cache-Control": "no-store"})


def install(app, store, origin: str, hosted_identity: bool, *, lookup=None,
            upload_store: FirmwareUploadStore | None = None) -> None:
    if lookup is None:
        from tracecad.parts import create_lookup

        lookup = create_lookup()
    lab = Lab(store, origin)
    base = "/api/projects/{name}/firmware"

    def unavailable(_request: Request, error: FirmwareUnavailable) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=503)

    def refusal(_request: Request, error: Refusal) -> JSONResponse:
        return JSONResponse({"detail": str(error), "code": error.code}, status_code=400)

    def conflict(_request: Request, error: Conflict) -> JSONResponse:
        detail = {"detail": str(error), "code": error.code}
        if hasattr(error, "additional_bytes"):
            detail["additional_bytes"] = error.additional_bytes
            if hasattr(error, "shortfall_bytes"):
                detail["shortfall_bytes"] = error.shortfall_bytes
        return JSONResponse(detail, status_code=409)

    app.add_exception_handler(FirmwareUnavailable, unavailable)
    app.add_exception_handler(Refusal, refusal)
    app.add_exception_handler(Conflict, conflict)
    app.add_exception_handler(UploadAuthError, upload_refusal)

    @app.get(base + "/capabilities")
    def capabilities(name: str, revision: str | None = None):
        return lab.capabilities(name, revision)

    @app.get(base + "/chips")
    def chips(name: str, revision: str | None = None):
        return {**lab.chips(name, revision), "suppliers": lookup.supplier_labels()}

    @app.post(base + "/chips/{ref}/suppliers")
    def suppliers(name: str, ref: str, revision: str | None = None):
        project = store.inspect(name, revision)
        component = next((item for item in project["design"].get("components", []) if item["ref"] == ref), None)
        if component is None:
            raise HTTPException(404, "Not found")
        mpn = component.get("mpn")
        if not mpn or not mpn.strip():
            raise ValueError("Component MPN is required")
        principal = current()
        result = lookup.suppliers(mpn, user=principal.user_id if principal else "local")
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.get(base + "/chips/{ref}/suppliers")
    def suppliers_method_not_allowed(name: str, ref: str):
        raise HTTPException(405, "Method Not Allowed", headers={"Allow": "POST"})

    @app.get(base + "/history")
    def history(name: str, revision: str | None = None):
        return lab.history(name, revision)

    @app.get(base + "/qualification")
    def qualification(name: str, revision: str | None = None):
        return {**lab.qualification(name, revision), "can_review": _reviewer(name, hosted_identity) is not None}

    @app.get(base + "/runs/{run_id}")
    def status(name: str, run_id: str):
        with _missing_run():
            return lab.status(name, run_id)

    @app.get(base + "/runs/{run_id}/trace")
    def trace(name: str, run_id: str, after: str = "0", limit: str = "512", from_ns: str | None = None):
        start = None if from_ns is None else _cursor(from_ns, 0, LONGEST_NS)
        with _missing_run():
            return lab.trace(name, run_id, _cursor(after, 0, LONGEST_NS), _cursor(limit, 1, 512), start)

    @app.get(base + "/runs/{run_id}/marks")
    def marks(name: str, run_id: str, from_ns: str = "0", to_ns: str = str(LONGEST_NS)):
        with _missing_run():
            return lab.marks(name, run_id, _cursor(from_ns, 0, LONGEST_NS), _cursor(to_ns, 0, LONGEST_NS))

    @app.get(base + "/runs/{run_id}/live")
    async def watch(name: str, run_id: str, events_after: str = "0", serial_after: str = "0",
                    phase: str = "", wait: str = "0"):
        from tracecad.firmware.live_view import PHASES

        events_cursor = _cursor(events_after, 0, 2**63 - 1)
        serial_cursor = _cursor(serial_after, 0, 2**63 - 1)
        seconds = _cursor(wait, 0, 10)
        if phase and phase not in PHASES:
            raise ValueError("invalid phase")
        with _missing_run():
            view = await to_thread.run_sync(lab.watch, name, run_id, limiter=_LIVE_READERS)
            deadline = current_time() + seconds
            reserved = False
            try:
                if seconds and _live_waiters.get(run_id, 0) < 4 and sum(_live_waiters.values()) < 16:
                    _live_waiters[run_id] = _live_waiters.get(run_id, 0) + 1
                    reserved = True
                    while not await to_thread.run_sync(view.changed, events_cursor, serial_cursor, phase,
                                                       limiter=_LIVE_READERS):
                        remaining = deadline - current_time()
                        if remaining <= 0:
                            break
                        await sleep(min(0.2, remaining))
                return await to_thread.run_sync(view.answer, events_cursor, serial_cursor, limiter=_LIVE_READERS)
            finally:
                if reserved:
                    _live_waiters[run_id] -= 1
                    if not _live_waiters[run_id]:
                        del _live_waiters[run_id]

    @app.get(base + "/runs/{run_id}/serial")
    def serial(name: str, run_id: str, after: str | None = None, limit: str = str(MAX_SERIAL_BYTES)):
        start = None if after is None else _cursor(after, 0, LONGEST_NS)
        with _missing_run():
            return lab.serial(name, run_id, start, _cursor(limit, 1, MAX_SERIAL_PAGE))

    async def receive_and_commit(request: Request, ticket: UploadTicket) -> dict:
        stage_dir = staging_root(_unwrapped(store).root)
        if stage_dir.is_symlink():
            raise RuntimeError("unsafe staging directory")
        stage_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="up-", dir=stage_dir) as temp_dir:
            scratch = Path(temp_dir)
            receive = receive_raw_upload if request.method == "PUT" else receive_multipart_upload
            staged_parts = await receive(request, ticket, scratch)

            def commit() -> dict:
                with UPLOAD_SLOTS:
                    return lab.commit_prepared_upload(ticket, staged_parts, scratch)

            with _unchanged_design():
                return await to_thread.run_sync(commit, limiter=_UPLOAD_WAITERS)

    @app.api_route(base + "/uploads/{upload_id}", methods=["POST", "PUT"])
    async def direct_upload(name: str, upload_id: str, request: Request):
        token = request.headers.get(UPLOAD_TOKEN_HEADER, "")
        if upload_store is None or not token:
            raise invalid_upload_token()
        # Asked first: a member who lost write access must not learn the state of the ticket.
        if hosted_identity and current() is not None:
            await run_in_threadpool(authorize, name, "write")
        ticket = upload_store.inspect_ticket(upload_id, token, name)
        _check_upload_method(request, ticket)
        with _upload_place(ticket.user_id):
            claimed = upload_store.claim(upload_id, token, name)
            succeeded = False
            try:
                result = await receive_and_commit(request, claimed)
                succeeded = True
            finally:
                upload_store.finish(upload_id, succeeded=succeeded)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    # Without this route, the web page's catch-all answers a GET with 404.
    @app.get(base + "/uploads/{upload_id}")
    def direct_upload_method_not_allowed(name: str, upload_id: str):
        raise HTTPException(405, "Method Not Allowed", headers={"Allow": "POST, PUT"})

    @app.post(base + "/{operation}")
    async def write(name: str, operation: str, request: Request):
        model = OPERATIONS.get(operation)
        if model is None:
            raise HTTPException(404, "Not found")
        principal = _reviewer(name, hosted_identity) if operation == "exception" else None
        if operation == "exception" and principal is None:
            raise HTTPException(403, "Forbidden")
        maximum = (MAX_IMAGE_BODY if operation in {"register", "build"}
                   else MAX_DECLARE_BODY if operation == "declare" else MAX_JSON_BYTES)
        upload = operation in {"register", "build"}
        if upload and hosted_identity and current() is not None:
            await run_in_threadpool(authorize, name, "write")
        if upload:
            # A key per request leaves these routes with only the shared limit.
            with _upload_place(f"legacy:{next(_legacy_upload_counter)}"), _unchanged_design():
                body = await _read_body(request, maximum)
                return await to_thread.run_sync(_upload, body, model, getattr(lab, operation), name,
                                                limiter=_UPLOAD_WAITERS)
        body = await _read_body(request, maximum)
        payload = _parse_payload(body, model)
        if principal is not None:
            payload["actor"] = principal.user_id
        with _missing_run(), _unchanged_design():
            return await run_in_threadpool(getattr(lab, operation), name, **payload)
