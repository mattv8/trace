"""What the garage controller's lines, topics and answers look like in the observation file.

The classifier allow-lists what it keeps from a UART line; the topic label and payload view allow-list the topics and
payloads; the HTTP and discovery rows are written through the observer's `record`, with the closed classes below.
Nothing here keeps free text.
"""

import ipaddress
import json
import re
from collections.abc import Iterable
from typing import Any

from driver.entities import (
    AVAILABILITY,
    ENTITIES,
    PRESS,
    UPDATE_STATE_PATTERN,
    VERSION_PATTERN,
)
from driver.updater import UploadResult

IDF_LOG = re.compile(rb"([EWIDV]) \((\d{1,12})\) ([a-z0-9_]{1,32}): ")
IDF_TAGS = frozenset({"wifi", "psram"})  # every other tag is written as "other"
STATUS_BOOLEANS = ("connected", "mqtt", "ota_pending", "relay_ready", "ota_healthy")
ERROR_CODES = frozenset({"invalid", "busy", "storage", "too_large"})
# The HTTP cases the refusals can write, and the transport errors they can record.
HTTP_CASES = ("wrong-token", "missing-headers", "foreign-signature")
HTTP_ERRORS = frozenset({"eof", "reset", "timeout", "refused", "tls", "other"})
SENTINEL_TOPIC = re.compile(r"netsim/sentinel/[0-9a-f]{16}")
FIRMWARE_TOPIC = re.compile(r"garage/controller/[a-z0-9_]{1,32}(?:/[a-z0-9_]{1,32}){0,2}")
DISCOVERY_TOPIC = re.compile(r"homeassistant/[a-z0-9_]{1,32}/[a-z0-9_]{1,64}/config")
KNOWN_FIRMWARE_TOPICS = frozenset({AVAILABILITY, PRESS}
                                  | {f"garage/controller/diagnostics/{name}"
                                     for name in ("rssi", "uptime", "firmware", "ip", "reset_reason")})
MAX_DISCOVERY_TOPICS = 32
# The firmware's fixed OTA diagnostics (src/ota/github.h:17-27), without the CRLF framing.
OTA_MESSAGES = {
    "OTA: worker creation failed; restart and check memory": "worker-failed",
    "OTA: manifest download failed; check network and TLS": "manifest-download-failed",
    "OTA: manifest incomplete or invalid; check release asset and signature": "manifest-invalid",
    "OTA: firmware download failed; check network and release asset": "image-download-failed",
    "OTA: firmware length mismatch; check release asset": "image-length-mismatch",
    "OTA: installer rejected manifest or partition": "installer-invalid",
    "OTA: installer busy; retry after relay or update completes": "installer-busy",
    "OTA: firmware transfer, verification or flash failed; retry": "installer-failed",
    "OTA: network unavailable; retry when connected": "offline",
}
# The HTTP bodies of src/ota/updater.cpp that the refusals can receive, mapped to closed classes.
BODY_CLASSES = {
    "Unauthorized": "unauthorized",
    "Invalid manifest": "invalid-manifest",
    "Firmware verification failed": "verification-failed",
}
class ObservationRefused(ValueError):
    """A row the closed vocabularies do not allow; nothing was written."""


def _json_object(text: bytes) -> dict | None:
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _version_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) and VERSION_PATTERN.fullmatch(value) else None


def _address_assigned(value: str) -> bool | None:
    """True for a dotted IPv4 address a station can hold; False for one it cannot (unspecified, loopback, link-local,
    multicast, reserved or broadcast); None for a malformed value."""
    try:
        address = ipaddress.IPv4Address(value)
    except ValueError:
        return None
    # the broadcast address lies in the reserved block 240.0.0.0/4, so is_reserved covers it
    return not (address.is_unspecified or address.is_loopback or address.is_link_local or address.is_multicast
                or address.is_reserved)


def _status_fields(obj: dict) -> dict[str, Any]:
    """Allow-listed status values; a key of the wrong type or a malformed address is dropped and named in `dropped`."""
    fields: dict[str, Any] = {}
    dropped = []
    for key in STATUS_BOOLEANS:
        if key not in obj:
            continue
        if isinstance(obj[key], bool):
            fields[key] = obj[key]
        else:
            dropped.append(key)
    if "version" in obj:
        version = _version_or_none(obj["version"])
        if version is None:
            dropped.append("version")
        else:
            fields["version"] = version
    if "ip" in obj:
        assigned = _address_assigned(obj["ip"]) if isinstance(obj["ip"], str) else None
        if assigned is None:
            dropped.append("ip")
        else:
            fields["ip_assigned"] = assigned
    if dropped:
        fields["dropped"] = sorted(dropped)
    return fields


def _classify_object(obj: dict) -> tuple[str, dict[str, Any]]:
    if set(obj) == {"ok"} and obj["ok"] is True:  # the boolean true only: 1 and 1.0 are not a success
        return "reply-ok", {}
    error = obj.get("error")
    if set(obj) == {"error"} and isinstance(error, str) and error in ERROR_CODES:
        return "reply-error", {"error": error}
    if "connected" in obj:
        return "status", _status_fields(obj)
    return "other", {}


def classify_uart(raw: bytes) -> tuple[str, dict[str, Any]]:
    """Class and allow-listed fields of one UART line; a whole-millisecond ESP-IDF time goes under virtual_ms. The text
    is not kept. Lines it does not recognise are class "other"; the core handles the ROM boot banners itself."""
    text = raw.strip()
    obj = _json_object(text) if text.startswith(b"{") else None
    message = text.decode("ascii", errors="replace")
    match = IDF_LOG.match(text)
    if obj is not None:
        return _classify_object(obj)
    if message in OTA_MESSAGES:
        return "ota-log", {"message": OTA_MESSAGES[message]}
    if match:
        tag = match.group(3).decode()
        return "idf-log", {
            "virtual_ms": int(match.group(2)), "level": match.group(1).decode(),
            "tag": tag if tag in IDF_TAGS else "other",
        }
    return "other", {}


def write_topic(topic: str) -> str:
    """The topic label as written: a known firmware topic of the allow-listed form, a discovery topic of that form, the
    update state of the version pattern, the run's sentinel, else "other"."""
    if SENTINEL_TOPIC.fullmatch(topic):
        return "sentinel"  # the run-private topic of the broker restart: its rows never carry a payload
    if topic in KNOWN_FIRMWARE_TOPICS and FIRMWARE_TOPIC.fullmatch(topic):
        return topic
    if UPDATE_STATE_PATTERN.fullmatch(topic):
        return topic
    if topic in ENTITIES and DISCOVERY_TOPIC.fullmatch(topic):
        return topic
    return "other"


def _payload_view(topic: str, payload: bytes) -> Any:
    """The payload kept in the record, for the allow-listed topics only."""
    try:
        text = payload.decode("ascii")
    except UnicodeDecodeError:
        return None
    if topic == AVAILABILITY:
        return text if text in ("online", "offline") else None
    if UPDATE_STATE_PATTERN.fullmatch(topic):
        return _update_view(text)
    return None


def _update_view(text: str) -> dict | None:
    obj = _json_object(text.encode("ascii"))
    if obj is None:
        return None
    in_progress = obj.get("in_progress")
    return {
        "in_progress": in_progress if isinstance(in_progress, bool) else None,
        "installed_version": _version_or_none(obj.get("installed_version")),
        "latest_version": _version_or_none(obj.get("latest_version")),
    }


def view_message(message) -> tuple[str, Any]:
    """The topic label and the payload value an mqtt row carries."""
    return write_topic(message.topic), _payload_view(message.topic, message.payload)


def body_class(body: str, body_incomplete: bool = False) -> str:
    """The class of an answer's body: incomplete when the body did not arrive in full, none when there is no body,
    else the firmware's body class, or other."""
    if body_incomplete:
        return "incomplete"
    if not body:
        return "none"
    return BODY_CLASSES.get(body, "other")


def error_class(error: str | None) -> str | None:
    if error is None:
        return None
    return error if error in HTTP_ERRORS else "other"


def problem_codes(problems: Iterable[str], not_retained: Iterable[str]) -> list[str]:
    """Closed codes for the discovery problems and the retained check."""
    codes = set()
    for problem in problems:
        if problem.endswith("missing entity"):
            codes.add("missing-entity")
        elif problem.endswith("extra entity"):
            codes.add("unexpected-entity")
        elif ": missing " in problem:
            codes.add("missing-field")
        elif "invalid configuration" in problem:
            codes.add("invalid-json")
        elif problem.startswith(("incorrect ", "inconsistent ")) or ": incorrect " in problem \
                or ": inconsistent " in problem:
            codes.add("wrong-value")
        else:
            codes.add("other")
    if list(not_retained):
        codes.add("not-retained")
    return sorted(codes)


def http_fields(case: str, result: UploadResult) -> dict[str, Any]:
    """The fields of one HTTP row. An answer with a status has no transport error; one without a status has a closed
    transport error and no body class. The status is 100 to 599."""
    status, body, error = result.status, result.body, result.error
    if case not in HTTP_CASES:
        raise ObservationRefused("HTTP case is not in the closed set")
    if status is not None and (isinstance(status, bool) or not isinstance(status, int) or not 100 <= status <= 599):
        raise ObservationRefused("HTTP status is not an integer from 100 to 599")
    if status is not None and error is not None:
        raise ObservationRefused("a status and a transport error are both present")
    if status is None and (error_class(error) is None or body or result.body_incomplete):
        raise ObservationRefused("no status requires a closed transport error and no body")
    return {"case": case, "status": status, "body_class": body_class(body, result.body_incomplete),
            "error": error_class(error)}


def discovery_fields(topics: Iterable[str], problems: list[str], not_retained: list[str]) -> dict[str, Any]:
    """Only the nine discovery topics the driver knows are written. Any other discovery topic the firmware published
    is counted in the problems as an unexpected entity."""
    kept = sorted(topic for topic in topics if topic in ENTITIES)
    if len(kept) > MAX_DISCOVERY_TOPICS:
        raise ObservationRefused("too many discovery topics")
    return {"topics": kept, "problem_count": len(problems) + len(not_retained),
            "problem_codes": problem_codes(problems, not_retained)}
