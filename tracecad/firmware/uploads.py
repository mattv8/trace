"""The body of a binary firmware upload: one flash image, or the files of a build one after another."""

import hashlib
import re
import shlex

from tracecad.esp32.flash import (
    BOOTLOADER_OFFSET,
    PARTITION_TABLE_LIMIT,
    PARTITIONS_OFFSET,
)
from tracecad.firmware.refusals import Refusal
from tracecad.identity.upload_tickets import (
    HEADER,
    LIFETIME_SECONDS,
    PreparedUpload,
    UploadPart,
    UploadPlan,
)

RAW, BUILD = "raw", "build"
_PARTS = {RAW: ("flash",), BUILD: ("bootloader", "partitions", "firmware")}
_SHA256 = re.compile(r"[0-9a-f]{64}")


def planned_parts(announced: dict[str, tuple[int | None, str | None]],
                  largest_flash: int) -> tuple[str, tuple[UploadPart, ...]]:
    """The mode and the files of an upload, from the size and the SHA-256 the caller announced for each file."""
    given = {name for name, values in announced.items() if values != (None, None)}
    mode = next((mode for mode, names in _PARTS.items() if given == set(names)), None)
    if mode is None:
        raise Refusal("upload-invalid", "Give the size and SHA-256 of either the flash image, or of the bootloader, "
                                        "partitions and firmware together.")
    limits = {"flash": largest_flash, "bootloader": PARTITIONS_OFFSET - BOOTLOADER_OFFSET - 1,
              "partitions": PARTITION_TABLE_LIMIT, "firmware": largest_flash}
    parts, offset = [], 0
    for name in _PARTS[mode]:
        size, sha256 = announced[name]
        if type(size) is not int or not 1 <= size <= limits[name]:
            raise Refusal("image-invalid", f"{name}_bytes must be a whole number from 1 to {limits[name]}.")
        if not isinstance(sha256, str) or not _SHA256.fullmatch(sha256):
            raise Refusal("upload-invalid", f"{name}_sha256 must be 64 lowercase hexadecimal digits.")
        parts.append(UploadPart(name, offset, size, sha256))
        offset += size
    return mode, tuple(parts)


def checked_parts(plan: UploadPlan, body: bytes | bytearray) -> list[bytes]:
    """The files in the body, in their order, each with the SHA-256 it was announced with."""
    if len(body) != plan.total_bytes:
        raise Refusal("image-invalid", f"The upload has {len(body)} bytes instead of the prepared {plan.total_bytes}.")
    files = []
    for part in plan.parts:
        content = bytes(body[part.offset:part.offset + part.bytes])
        if hashlib.sha256(content).hexdigest() != part.sha256:
            raise Refusal("digest-mismatch", "Uploaded binary digest does not match prepared SHA-256.")
        files.append(content)
    return files


def instructions(prepared: PreparedUpload, ticket: str, base_url: str) -> dict:
    """How to send a prepared upload."""
    plan = prepared.plan
    url = base_url.rstrip("/") + prepared.path
    send = f"curl -sS --fail-with-body -X PUT {shlex.quote(url)} -H {shlex.quote(f'{HEADER}: {ticket}')} --data-binary"
    files = " ".join(f"{part.name}.bin" for part in plan.parts)
    return {"upload_id": prepared.upload_id, "upload_url": url, "method": "PUT", "headers": {HEADER: ticket},
            "mode": plan.mode, "total_bytes": plan.total_bytes,
            "parts": [{"name": part.name, "offset": part.offset, "bytes": part.bytes, "sha256": part.sha256}
                      for part in plan.parts],
            "expires_in_seconds": LIFETIME_SECONDS, "flash_bytes": plan.flash_bytes,
            "curl_example": f"{send} @{files}" if plan.mode == RAW else f"cat {files} | {send} @-"}
