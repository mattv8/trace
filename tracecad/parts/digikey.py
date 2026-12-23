"""DigiKey product search with an in-memory OAuth token."""

import math
import os
import threading
import time
from datetime import UTC, datetime

from tracecad.parts.client import RateLimiter, SupplierClient
from tracecad.parts.models import (
    NAME_LIMIT,
    Part,
    Processor,
    SourceError,
    clean_link,
    clean_text,
    compare_number,
    is_zero_count,
    processor_hint,
    rank_parts,
    sanitize_part,
)

_TOKEN_PATH = "/v1/oauth2/token"
_SEARCH_PATH = "/products/v4/search/keyword"


def _credentials() -> tuple[str, str, str]:
    return tuple(os.environ.get(name, "").strip() for name in (
        "TRACE_DIGIKEY_CLIENT_ID", "TRACE_DIGIKEY_CLIENT_SECRET", "TRACE_DIGIKEY_ACCOUNT_ID"
    ))


def _header_safe(value: str) -> bool:
    return all(32 <= ord(char) <= 126 for char in value)


def _category(value: object) -> str | None:
    names = []
    for _ in range(16):
        if not isinstance(value, dict):
            break
        name = clean_text(value.get("Name"), NAME_LIMIT)
        if name:
            names.append(name)
        children = value.get("ChildCategories")
        if not isinstance(children, list) or len(children) != 1:
            break
        value = children[0]
    return clean_text(" > ".join(names))


def _parameters(value: object) -> dict[str, str]:
    result = {}
    if not isinstance(value, list):
        return result
    for item in value:
        if not isinstance(item, dict):
            continue
        name = clean_text(item.get("ParameterText"), NAME_LIMIT)
        text = clean_text(item.get("ValueText"))
        if name and text and text != "-":
            result.setdefault(name.casefold(), text)
    return result


def _part(item: object, query: str, as_of: str) -> Part | None:
    if not isinstance(item, dict):
        return None
    number = clean_text(item.get("ManufacturerProductNumber"), NAME_LIMIT)
    if not number:
        return None
    manufacturer = item.get("Manufacturer")
    description = item.get("Description")
    manufacturer = manufacturer if isinstance(manufacturer, dict) else {}
    description = description if isinstance(description, dict) else {}
    category = _category(item.get("Category"))
    parameters = _parameters(item.get("Parameters"))
    core = parameters.get("core processor")
    processor = (Processor("likely", f"DigiKey lists a core processor: {core}") if core
                 else processor_hint(category, "DigiKey"))
    return Part(
        source="digikey", name=number, mpn=number, match=compare_number(query, number),
        manufacturer=clean_text(manufacturer.get("Name"), NAME_LIMIT),
        description=clean_text(description.get("DetailedDescription")) or clean_text(description.get("ProductDescription")),
        category=category, datasheet=clean_link(item.get("DatasheetUrl")), source_url=clean_link(item.get("ProductUrl")),
        package=parameters.get("supplier device package") or parameters.get("package / case"),
        processor=processor, as_of=as_of,
    )


class DigiKey:
    id = "digikey"
    label = "DigiKey"
    online = True

    def __init__(self, transport=None):
        self._client = SupplierClient("api.digikey.com", self.label, RateLimiter(100, 900), transport=transport)
        self._lock = threading.Lock()
        self._token = None
        self._token_credentials = None
        self._expires_at = 0.0

    def configured(self) -> bool:
        client_id, secret, _ = _credentials()
        return bool(client_id and secret)

    def _get_token(self, credentials: tuple[str, str], rejected: str | None = None) -> tuple[str, bool]:
        with self._lock:
            if (self._token and self._token_credentials == credentials and self._token != rejected
                    and time.monotonic() < self._expires_at):
                return self._token, True
            self._token = None
            self._token_credentials = None
            result = self._client.request("POST", _TOKEN_PATH, data={
                "client_id": credentials[0], "client_secret": credentials[1], "grant_type": "client_credentials",
            })
            token = result.get("access_token")
            expires = result.get("expires_in")
            if (not isinstance(token, str) or not token or " " in token or not isinstance(expires, (int, float))
                    or isinstance(expires, bool) or expires <= 0
                    or (isinstance(expires, float) and not math.isfinite(expires))):
                raise SourceError("unavailable", "DigiKey is unavailable")
            if not _header_safe(token):
                raise SourceError("rejected", "DigiKey rejected the configured credentials")
            self._token = token
            self._token_credentials = credentials
            lifetime = min(expires, 31_536_000)
            self._expires_at = time.monotonic() + max(0, lifetime - min(30, lifetime * 0.1))
            return token, False

    def search(self, part: str, limit: int) -> list[Part]:
        client_id, secret, account = _credentials()
        if not client_id or not secret or not all(_header_safe(value) for value in (client_id, secret, account)):
            raise SourceError("rejected", "DigiKey rejected the configured credentials")
        credentials = (client_id, secret)
        token, reused = self._get_token(credentials)
        previous_token = token
        error = None
        try:
            response = self._search(part, limit, client_id, account, token)
        except SourceError as exc:
            error = exc
        if error:
            if error.status != "rejected" or not reused:
                raise error
            token, _ = self._get_token(credentials, rejected=token)
            response = self._search(part, limit, client_id, account, token)
        entries_by_key = [response.get(key) for key in ("ExactMatches", "Products")]
        if not any(isinstance(entries, list) for entries in entries_by_key) and not (
                all(entries is None for entries in entries_by_key) and is_zero_count(response.get("ProductsCount"))):
            raise SourceError("unavailable", "DigiKey is unavailable")
        as_of = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
        matches = []
        for entries in entries_by_key:
            if not isinstance(entries, list):
                continue
            for entry in entries:
                match = _part(entry, part, as_of)
                if match:
                    match = sanitize_part(match, (client_id, secret, token, previous_token), self.label)
                    if match:
                        matches.append(match)
        if not matches and any(entries is not None and not isinstance(entries, list) for entries in entries_by_key):
            raise SourceError("unavailable", "DigiKey is unavailable")
        return rank_parts(matches, limit)

    def _search(self, part: str, limit: int, client_id: str, account: str, token: str) -> dict:
        headers = {
            "Authorization": f"Bearer {token}", "X-DIGIKEY-Client-Id": client_id,
            "X-DIGIKEY-Locale-Site": "US", "X-DIGIKEY-Locale-Language": "en",
            "X-DIGIKEY-Locale-Currency": "USD",
        }
        if account:
            headers["X-DIGIKEY-Account-Id"] = account
        return self._client.request("POST", _SEARCH_PATH, headers=headers,
                                    json={"Keywords": part, "Limit": min(50, max(10, limit * 2)), "Offset": 0})
