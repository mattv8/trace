"""Conservative offline acceptance of clear KiCad symbol families."""

import re
from dataclasses import dataclass
from functools import lru_cache

from tracecad.parts.kicad import FIXED_FUNCTION_LIBRARIES, Library
from tracecad.parts.models import processor_hint

_QUANTITY = re.compile(r"\d{1,3}(?:[.,v]\d+)?[a-z]{0,3}")


@dataclass(frozen=True)
class FixedFunction:
    mpn: str
    entry: str
    category: str
    version: str | None
    description: str | None
    source: str


def _unsafe(match) -> bool:
    return match.symbol.library not in FIXED_FUNCTION_LIBRARIES or match.symbol.marked


def _supports(mpn: str, name: str) -> bool:
    """A digit behind the entry's name, or for an x right behind a digit, makes it another device number."""
    return (not mpn[len(name):][:1].isdigit()
            and not any(mpn[match.start()].isdigit() for match in re.finditer(r"(?<=[0-9])x", name)))


@lru_cache(maxsize=4096)
def _fixed_function(library: Library, mpn: str) -> FixedFunction | None:
    matches = library.matches(mpn)
    if not matches or any(_unsafe(match) for match in matches):
        return None
    if any(match.kind == "exact" and "x" in match.symbol.name for match in matches):
        return None
    for match in matches:
        part = library.part(match)
        if part.match != "exact" and not _supports(mpn, part.name):
            continue
        if not part.citable:
            return None
        return FixedFunction(mpn, part.name, part.category, part.version, part.description, part.citable[0])
    return None


def fixed_function(library: Library, mpn: str) -> FixedFunction | None:
    """Return catalog evidence for a clear part, or None when not established."""
    if any(char.isspace() for char in mpn):
        return None
    return _fixed_function(library, mpn)


@lru_cache(maxsize=4096)
def _names_other_part(library: Library, value: str) -> bool:
    return any(_unsafe(match) for match in (*library.matches(value), *library.prefixes(value)))


def names_other_part(library: Library, value: str, part: FixedFunction) -> bool:
    """Whether a component value contradicts a clear part identity."""
    if processor_hint(value, "value").indication == "likely":
        return True
    mpn = part.mpn.casefold()
    for word in value.split():
        word = word.strip("()[]{},;:\"'").casefold()
        if not word or mpn.startswith(word) or word == part.entry.casefold():
            continue
        if any(char.isdigit() for char in word) and not _QUANTITY.fullmatch(word):
            return True
        if len(word) >= 3 and _names_other_part(library, word):
            return True
    return False
