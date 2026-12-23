"""Bounded HTTP interface to the firmware lab."""

import json
import re
from contextlib import contextmanager
from typing import Annotated, Literal

from anyio import CapacityLimiter, to_thread
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from tracecad.esp32.flash import (
    BOOTLOADER_OFFSET,
    PARTITION_TABLE_LIMIT,
    PARTITIONS_OFFSET,
)
from tracecad.firmware.chips import MAX_REASON, MAX_STATEMENTS
from tracecad.firmware.ledger import MAX_JSON_BYTES
from tracecad.firmware.service import (
    MAX_FLASH_BYTES,
    UPLOAD_SLOTS,
    FirmwareUnavailable,
    Lab,
)
from tracecad.identity.context import current
from tracecad.identity.policy import authorize
from tracecad.links import SOURCE_URL_LIMIT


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
_inflight_uploads = 0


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


class Run(Target):
    scenario_id: Identifier
    kind: Literal["qualification", "experiment"] = "qualification"
    source_run: Revision | None = None


class Inject(Payload):
    expected: Revision
    run_id: Revision
    gpio: Annotated[int, Field(ge=0, le=39)]
    level: Annotated[int, Field(ge=0, le=1)]


class ExceptionInput(Target):
    scenario: Identifier
    kind: Literal["hardware", "risk"]
    reason: Annotated[str, Field(min_length=1, max_length=4096)]
    fingerprint: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Declare(Payload):
    expected: Revision
    statements: dict[str, dict]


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


def install(app, store, origin: str, hosted_identity: bool, *, lookup=None) -> None:
    if lookup is None:
        from tracecad.parts import create_lookup

        lookup = create_lookup()
    lab = Lab(store, origin)
    base = "/api/projects/{name}/firmware"

    def unavailable(_request: Request, error: FirmwareUnavailable) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=503)

    app.add_exception_handler(FirmwareUnavailable, unavailable)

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

    @app.get(base + "/qualification")
    def qualification(name: str, revision: str | None = None):
        return {**lab.qualification(name, revision), "can_review": _reviewer(name, hosted_identity) is not None}

    @app.get(base + "/runs/{run_id}")
    def status(name: str, run_id: str):
        with _missing_run():
            return lab.status(name, run_id)

    @app.get(base + "/runs/{run_id}/trace")
    def trace(name: str, run_id: str, after: str = "0", limit: str = "512"):
        with _missing_run():
            return lab.trace(name, run_id, _cursor(after, 0, 2**63 - 1), _cursor(limit, 1, 512))

    @app.get(base + "/runs/{run_id}/serial")
    def serial(name: str, run_id: str):
        with _missing_run():
            return lab.serial(name, run_id)

    @app.post(base + "/{operation}")
    async def write(name: str, operation: str, request: Request):
        global _inflight_uploads

        models = {"register": Register, "build": Build, "scenario": ScenarioInput,
                  "run": Run, "inject": Inject, "exception": ExceptionInput, "declare": Declare}
        model = models.get(operation)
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
            if _inflight_uploads >= _MAX_INFLIGHT_UPLOADS:
                raise HTTPException(429, "Too many uploads; try again.")
            _inflight_uploads += 1
            try:
                body = await _read_body(request, maximum)
                return await to_thread.run_sync(_upload, body, model, getattr(lab, operation), name,
                                                limiter=_UPLOAD_WAITERS)
            finally:
                _inflight_uploads -= 1
        body = await _read_body(request, maximum)
        payload = _parse_payload(body, model)
        if principal is not None:
            payload["actor"] = principal.user_id
        with _missing_run():
            return await run_in_threadpool(getattr(lab, operation), name, **payload)
