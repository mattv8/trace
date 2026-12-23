"""What every part source returns, and the bounds on the catalog text it passes on."""

import re
import unicodedata
from dataclasses import dataclass, replace
from typing import Literal, Protocol
from urllib.parse import unquote, urlsplit

from tracecad.links import SOURCE_URL_LIMIT, source_url

Match = Literal["exact", "pattern", "base", "prefix", "text"]
FailureStatus = Literal["unavailable", "rate_limited", "rejected"]

NAME_LIMIT = 128
TEXT_LIMIT = 512
_ORDERING_SUFFIX_LIMIT = 4
_SHORTEST_BASE = 5
MATCH_ORDER = {"exact": 0, "pattern": 1, "base": 2, "prefix": 3, "text": 4}
_HOST_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z")
_HOST_LIMIT = 253
_PROGRAMMABLE_CATEGORY = re.compile(
    r"\b(?:mcus?|cpus?|dsps?|fpgas?|cplds?|plds?|socs?|system[ -]on[ -](?:a[ -])?chip"
    r"|microcontrollers?|microprocessors?|digital signal processors?"
    r"|programmable logic|logic programmable)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Processor:
    """A hint for the reader. It never says that a part has no processor."""

    indication: Literal["likely", "unknown"]
    because: str


@dataclass(frozen=True)
class Part:
    """One entry of one catalog. Entries of different catalogs are never merged."""

    source: str
    name: str
    match: Match
    processor: Processor
    version: str | None = None
    as_of: str | None = None
    mpn: str | None = None
    manufacturer: str | None = None
    category: str | None = None
    description: str | None = None
    datasheet: str | None = None
    package: str | None = None
    footprint: str | None = None
    source_url: str | None = None

    @property
    def citable(self) -> list[str]:
        """Links that a design's mcu or non_programmable statement accepts as its source."""
        return [link for link in dict.fromkeys((self.datasheet, self.source_url)) if link and _is_citable(link)]


class SourceError(Exception):
    """A source could not answer. The message is fixed text without request details."""

    def __init__(self, status: FailureStatus, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class Source(Protocol):
    id: str
    label: str
    online: bool

    def configured(self) -> bool: ...

    def search(self, part: str, limit: int) -> list[Part]: ...


def clean_text(value: object, limit: int = TEXT_LIMIT) -> str | None:
    """Reduce untrusted catalog text to one bounded line without control or invisible characters."""
    if not isinstance(value, str):
        return None
    visible = "".join(" " if c.isspace() else c for c in value[:limit * 4]
                      if c.isspace() or not unicodedata.category(c).startswith("C"))
    return " ".join(visible.split())[:limit].rstrip() or None


def clean_link(value: object) -> str | None:
    """Keep a well-formed http or https link; anything else is dropped, never repaired by guessing."""
    if not isinstance(value, str) or len(value) > SOURCE_URL_LIMIT:
        return None
    link = "https:" + value if value.startswith("//") else value
    try:
        source_url(re.sub(r"\Ahttp://", "https://", link))
        host = urlsplit(link).hostname
        if not host or len(host) > _HOST_LIMIT or not all(_HOST_LABEL.fullmatch(label) for label in host.split(".")):
            return None
    except ValueError:
        return None
    return link if len(link) <= SOURCE_URL_LIMIT else None


def sanitize_part(part: Part, secrets: tuple[str, ...], label: str) -> Part | None:
    """Drop fields containing credentials, including encoded or invisible-character variants."""
    def normalized(value: str) -> str:
        return "".join(c for c in value if not unicodedata.category(c).startswith("C")).casefold()

    needles = [normalized(secret) for secret in secrets if normalized(secret)]

    def unsafe(value: str | None) -> bool:
        if not value:
            return False
        for _ in range(5):
            if any(secret in normalized(value) for secret in needles):
                return True
            decoded = unquote(value)
            if decoded == value:
                break
            value = decoded
        return False

    if unsafe(part.name):
        return None
    fields = ("version", "as_of", "mpn", "manufacturer", "category", "description",
              "datasheet", "package", "footprint", "source_url")
    changes = {field: None for field in fields if unsafe(getattr(part, field))}
    if "category" in changes or unsafe(part.processor.because):
        changes["processor"] = processor_hint(None, label)
    return replace(part, **changes)


def rank_parts(parts: list[Part], limit: int) -> list[Part]:
    seen = set()
    unique = []
    for part in parts:
        identity = ((part.mpn or part.name).casefold(), (part.manufacturer or "").casefold())
        if identity not in seen:
            seen.add(identity)
            unique.append(part)
    return sorted(unique, key=lambda part: MATCH_ORDER[part.match])[:limit]


def processor_hint(category: str | None, label: str) -> Processor:
    """Read a catalog's own category. An unhelpful category leaves the question open."""
    if category and _PROGRAMMABLE_CATEGORY.search(category.replace("_", " ")):
        return Processor("likely", f"{label} files it under {category}")
    return Processor("unknown", f"The {label} category does not settle it; read the datasheet")


def compare_number(query: str, number: str) -> Match:
    """Say how a catalog's part number relates to the number that was asked for."""
    wanted, found = query.casefold(), number.casefold()
    if wanted == found:
        return "exact"
    if found.startswith(wanted):
        return "prefix"
    if (wanted.startswith(found) and len(found) >= _SHORTEST_BASE
            and len(wanted) - len(found) <= _ORDERING_SUFFIX_LIMIT):
        return "base"
    return "text"


def is_zero_count(value: object) -> bool:
    """JSON false equals 0 in Python, but it is not a count."""
    return type(value) is int and value == 0


def _is_citable(link: str) -> bool:
    try:
        source_url(link)
    except ValueError:
        return False
    return True
