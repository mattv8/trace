"""Bounded streaming reads for HTTP request bodies."""

from fastapi import HTTPException, Request


async def read_limited_body(request: Request, limit: int) -> bytearray:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(status_code=413, detail="Request too large")
        body.extend(chunk)
    return body
