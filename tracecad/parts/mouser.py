"""Mouser keyword search, with bounded and sanitized catalog results."""

import os
import re
from datetime import UTC, datetime

from tracecad.parts.client import RateLimiter, SupplierClient
from tracecad.parts.models import (
    NAME_LIMIT,
    Part,
    SourceError,
    clean_link,
    clean_text,
    compare_number,
    is_zero_count,
    processor_hint,
    rank_parts,
    sanitize_part,
)

_ERROR_FIELDS = ("Code", "PropertyName", "ResourceKey", "Message")


def _key() -> str:
    return os.environ.get("TRACE_MOUSER_API_KEY", "").strip()


def _package(attributes: object) -> str | None:
    if not isinstance(attributes, list):
        return None
    for attribute in attributes:
        if not isinstance(attribute, dict):
            continue
        name = clean_text(attribute.get("AttributeName"))
        if name and name.casefold() in ("package / case", "package/case"):
            value = clean_text(attribute.get("AttributeValue"))
            if value:
                return value
    return None


def _part(entry: object, query: str, as_of: str) -> Part | None:
    if not isinstance(entry, dict):
        return None
    number = clean_text(entry.get("ManufacturerPartNumber"), NAME_LIMIT)
    if not number:
        return None
    category = clean_text(entry.get("Category"))
    return Part(
        source="mouser", name=number, mpn=number, match=compare_number(query, number),
        manufacturer=clean_text(entry.get("Manufacturer"), NAME_LIMIT),
        category=category, description=clean_text(entry.get("Description")),
        datasheet=clean_link(entry.get("DataSheetUrl")),
        source_url=clean_link(entry.get("ProductDetailUrl")),
        package=_package(entry.get("ProductAttributes")),
        processor=processor_hint(category, "Mouser"), as_of=as_of,
    )


def _key_error(errors: list) -> bool:
    for error in errors:
        if not isinstance(error, dict):
            continue
        for field in _ERROR_FIELDS:
            value = error.get(field)
            if isinstance(value, str) and "apikey" in re.sub(r"[^a-z0-9]", "", value.casefold()):
                return True
    return False


class Mouser:
    id = "mouser"
    label = "Mouser"
    online = True

    def __init__(self, transport=None):
        self._client = SupplierClient("api.mouser.com", self.label, RateLimiter(25, 900), transport=transport)

    def configured(self) -> bool:
        return bool(_key())

    def search(self, part: str, limit: int) -> list[Part]:
        key = _key()
        if not key:
            raise SourceError("rejected", "Mouser key is not configured")
        response = self._client.request(
            "POST", "/api/v1/search/keyword", params={"apiKey": key},
            json={"SearchByKeywordRequest": {"keyword": part, "records": min(50, max(10, limit * 2)),
                                             "startingRecord": 0, "searchOptions": "None"}},
        )
        as_of = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
        errors = response.get("Errors")
        if isinstance(errors, list) and errors:
            if _key_error(errors):
                raise SourceError("rejected", "Mouser rejected the configured key")
            raise SourceError("unavailable", "Mouser is unavailable")
        results = response.get("SearchResults")
        if not isinstance(results, dict):
            raise SourceError("unavailable", "Mouser is unavailable")
        entries = results.get("Parts")
        if not isinstance(entries, list):
            if entries is None and is_zero_count(results.get("NumberOfResult")):
                return []
            raise SourceError("unavailable", "Mouser is unavailable")
        found = []
        for entry in entries:
            match = _part(entry, part, as_of)
            if match is None:
                continue
            match = sanitize_part(match, (key,), self.label)
            if match is not None:
                found.append(match)
        return rank_parts(found, limit)
