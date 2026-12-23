"""Offline lookup in KiCad symbol libraries."""

import json
import os
import re
import threading
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from tracecad.parts.models import (
    MATCH_ORDER,
    NAME_LIMIT,
    Match,
    Part,
    SourceError,
    clean_link,
    clean_text,
    compare_number,
    processor_hint,
)

_SYMBOL = re.compile(r'^\t\(symbol "((?:[^"\\]|\\.)*)"', re.MULTILINE)
_PROPERTY = re.compile(r'\(property\s+"((?:[^"\\]|\\.)*)"\s+"((?:[^"\\]|\\.)*)"')
_SAFE_NAME = re.compile(r"[A-Za-z0-9_.+-]+\Z")
_VERSION = re.compile(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}\Z")
_FIELDS = {"Footprint", "Datasheet", "Description", "ki_keywords"}
_UNAVAILABLE = "KiCad symbol libraries are unavailable."
_MAX_ORDERING_SUFFIX = 4
_MIN_PATTERN_LITERALS = 5


@dataclass
class _RankedMatch:
    library: str
    name: str
    properties: dict[str, str]
    kind: Match


def _sort_key(match: _RankedMatch) -> tuple:
    detail = 0
    if match.kind == "pattern":
        detail = -sum(char != "x" for char in match.name)
    elif match.kind == "base":
        detail = -len(match.name)
    elif match.kind == "prefix":
        detail = len(match.name)
    return MATCH_ORDER[match.kind], detail, match.name.casefold(), match.name, match.library


def _rank(query: str, entries: list) -> list[_RankedMatch]:
    ranked = []
    words = query.casefold().split()
    for library, name, properties in entries:
        kind = compare_number(query, name)
        if kind != "exact" and _pattern(query, name):
            kind = "pattern"
        if kind == "text":
            text = " ".join((name, library, properties.get("Description", ""), properties.get("ki_keywords", "")))
            if not all(word in text.casefold() for word in words):
                continue
        ranked.append(_RankedMatch(library, name, properties, kind))
    ranked.sort(key=_sort_key)
    if ranked and ranked[0].kind == "exact":
        ranked = [match for match in ranked if match.kind != "base"]
    return ranked


def _make_part(match: _RankedMatch, version: str | None, as_of: str | None) -> Part:
    url = None
    if version and _SAFE_NAME.fullmatch(match.library) and _SAFE_NAME.fullmatch(match.name):
        url = clean_link(f"https://gitlab.com/kicad/libraries/kicad-symbols/-/blob/{version}/"
                         f"{match.library}.kicad_symdir/{match.name}.kicad_sym")
    category = clean_text(match.library)
    return Part(
        source="kicad", name=clean_text(match.name, NAME_LIMIT) or "", match=match.kind,
        processor=processor_hint(category, "KiCad"), version=version, as_of=as_of,
        category=category, description=clean_text(match.properties.get("Description")),
        datasheet=clean_link(match.properties.get("Datasheet")),
        footprint=clean_text(match.properties.get("Footprint")), source_url=url,
    )


def _unescape(value: str) -> str:
    return re.sub(r'\\(["\\])', r'\1', value)


def _stamp(directory: Path) -> tuple[str | None, str | None]:
    try:
        data = json.loads((directory / "trace-library.json").read_text(encoding="utf-8"))
        version, day = data["version"], data["date"]
        if not isinstance(version, str) or not _VERSION.fullmatch(version) or not isinstance(day, str):
            return None, None
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or date.fromisoformat(day).isoformat() != day:
            return None, None
        return version, day
    except (OSError, UnicodeError, ValueError, KeyError, TypeError):
        return None, None


def _pattern(query: str, name: str) -> bool:
    if len(name) > len(query) or len(query) - len(name) > _MAX_ORDERING_SUFFIX:
        return False
    if sum(char != "x" for char in name) < _MIN_PATTERN_LITERALS:
        return False
    used = False
    for wanted, found in zip(query.casefold(), name, strict=False):
        if found == "x":
            used |= wanted != "x"
        elif wanted != found.casefold():
            return False
    return used


class KiCad:
    id = "kicad"
    label = "KiCad"
    online = False

    def __init__(self):
        self._lock = threading.Lock()
        self._directory = None
        self._entries = None

    def configured(self) -> bool:
        return True

    def _load(self, directory: Path):
        try:
            files = [(path.stem, path) for path in directory.glob("*.kicad_sym")]
            files += [(path.parent.stem, path) for path in directory.glob("*.kicad_symdir/*.kicad_sym")]
            if not directory.is_dir() or not files:
                raise OSError
            version, as_of = _stamp(directory)
            entries = []
            for library, path in sorted(files):
                content = path.read_text(encoding="utf-8")
                symbols = list(_SYMBOL.finditer(content))
                for index, symbol in enumerate(symbols):
                    name = _unescape(symbol.group(1))
                    end = symbols[index + 1].start() if index + 1 < len(symbols) else len(content)
                    properties = {}
                    for prop in _PROPERTY.finditer(content, symbol.end(), end):
                        key = _unescape(prop.group(1))
                        if key in _FIELDS:
                            properties[key] = _unescape(prop.group(2))
                    entries.append((library, name, properties))
            return entries, version, as_of
        except (OSError, UnicodeError):
            raise SourceError("unavailable", _UNAVAILABLE) from None

    def search(self, part: str, limit: int) -> list[Part]:
        raw_directory = os.environ.get("KICAD10_SYMBOL_DIR", "").strip()
        if not raw_directory:
            raise SourceError("unavailable", _UNAVAILABLE)
        directory = Path(raw_directory)
        with self._lock:
            if self._entries is None or self._directory != directory:
                self._entries = self._load(directory)
                self._directory = directory
            entries, version, as_of = self._entries
        return [_make_part(match, version, as_of) for match in _rank(part, entries)[:limit]]
