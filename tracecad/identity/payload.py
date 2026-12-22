"""Limit account form bodies and avoid reflecting credentials in validation errors."""

import json

from fastapi import HTTPException, Request


async def payload(request: Request) -> dict:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 16384:
            raise HTTPException(413, "Request too large")
        body.extend(chunk)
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
