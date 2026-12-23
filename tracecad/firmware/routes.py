"""Bounded HTTP interface to the firmware lab."""

import json
import re
from contextlib import contextmanager
from typing import Annotated, Literal

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from tracecad.esp32.flash import FLASH_BYTES
from tracecad.firmware.ledger import MAX_JSON_BYTES
from tracecad.firmware.service import FirmwareUnavailable, Lab
from tracecad.identity.context import current
from tracecad.identity.policy import authorize

Revision = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Identifier = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$")]
Image = Annotated[str, Field(min_length=1, max_length=4 * ((FLASH_BYTES + 2) // 3))]
MAX_IMAGE_BODY = 3 * (4 * ((FLASH_BYTES + 2) // 3)) + 4096


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Target(Payload):
    expected: Revision
    ref: Identifier


class Register(Target):
    flash_b64: Image


class Build(Target):
    bootloader_b64: Image
    partitions_b64: Image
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


def _reviewer(name: str, hosted_identity: bool):
    principal = current()
    if not hosted_identity or not principal or principal.source != "web" or not principal.session_id:
        return None
    try:
        authorize(name, "share")
    except (PermissionError, FileNotFoundError):
        return None
    return principal


async def _payload(request: Request, model: type[Payload], maximum: int) -> dict:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > maximum:
            raise HTTPException(413, "Request too large")
        body.extend(chunk)
    try:
        data = json.loads(body)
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


def install(app, store, origin: str, hosted_identity: bool) -> None:
    lab = Lab(store, origin)
    base = "/api/projects/{name}/firmware"

    def unavailable(_request: Request, error: FirmwareUnavailable) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=503)

    app.add_exception_handler(FirmwareUnavailable, unavailable)

    @app.get(base + "/capabilities")
    def capabilities(name: str, revision: str | None = None):
        return lab.capabilities(name, revision)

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

    @app.post(base + "/{operation}")
    async def write(name: str, operation: str, request: Request):
        models = {"register": Register, "build": Build, "scenario": ScenarioInput,
                  "run": Run, "inject": Inject, "exception": ExceptionInput}
        model = models.get(operation)
        if model is None:
            raise HTTPException(404, "Not found")
        principal = _reviewer(name, hosted_identity) if operation == "exception" else None
        if operation == "exception" and principal is None:
            raise HTTPException(403, "Forbidden")
        maximum = MAX_IMAGE_BODY if operation in {"register", "build"} else MAX_JSON_BYTES
        payload = await _payload(request, model, maximum)
        if principal is not None:
            payload["actor"] = principal.user_id
        with _missing_run():
            return await run_in_threadpool(getattr(lab, operation), name, **payload)
