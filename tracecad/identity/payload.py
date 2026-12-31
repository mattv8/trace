"""Limit account form bodies and avoid reflecting credentials in validation errors."""

import json

from fastapi import HTTPException, Request

from tracecad.http_body import read_limited_body


async def payload(request: Request) -> dict:
    body = await read_limited_body(request, 16384)
    try:
        value = json.loads(body)
    except (ValueError, RecursionError):
        raise HTTPException(400, "Invalid request") from None
    if not isinstance(value, dict) or any(not isinstance(item, str) or "\0" in item for item in value.values()):
        raise HTTPException(400, "Invalid request")
    return value


def fields(*names: str):
    async def validated(request: Request) -> dict:
        value = await payload(request)
        if not all(name in value for name in names):
            raise HTTPException(400, "Invalid request")
        return value

    return validated
