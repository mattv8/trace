"""Offline lookup in KiCad symbol libraries."""

import hashlib
import json
import os
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from functools import lru_cache, partial
from pathlib import Path
from types import MappingProxyType

from tracecad.links import source_url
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
from tracecad.pin_roles import VALID_ROLES

_QUOTED = r'((?:[^"\\]|\\.)*)'
_SYMBOL = re.compile(r'^\t\(symbol "' + _QUOTED + r'"', re.MULTILINE)
_PROPERTY = re.compile(r'\(property\s+"' + _QUOTED + r'"\s+"' + _QUOTED + r'"')
_SAFE_NAME = re.compile(r"[A-Za-z0-9_.+-]+\Z")
_VERSION = re.compile(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}\Z")
_FIELDS = {"Footprint", "Datasheet", "Description", "ki_keywords"}
_UNAVAILABLE = "KiCad symbol libraries are unavailable."
_MAX_ORDERING_SUFFIX = 4
_MIN_PATTERN_LITERALS = 5
FIXED_FUNCTION_LIBRARIES: frozenset[str] = frozenset((
    "4xxx", "4xxx_IEEE", "74xGxx", "74xx", "74xx_IEEE", "Amplifier_Buffer", "Amplifier_Current",
    "Amplifier_Difference", "Amplifier_Instrumentation", "Amplifier_Operational", "Amplifier_Video",
    "Analog_Switch", "Buffer", "Comparator", "Converter_ACDC", "Converter_DCDC", "Converter_DCDC_Isolated",
    "Diode", "Diode_Bridge", "Driver_FET", "Isolator", "Isolator_Analog", "Logic_LevelTranslator",
    "Power_Protection", "Power_Supervisor", "Reference_Current", "Reference_Voltage", "Regulator_Current",
    "Regulator_Linear", "Regulator_SwitchedCapacitor", "Regulator_Switching", "Relay", "Relay_SolidState",
    "Transistor_Array", "Transistor_BJT", "Transistor_FET", "Transistor_FET_Other", "Transistor_IGBT",
    "Triac_Thyristor",
))
_PIN = re.compile(r'\(name\s+"' + _QUOTED + r'"')
_PIN_NUMBER = re.compile(r'\(number\s+"' + _QUOTED + r'"')
_PIN_OPEN = re.compile(r"\(pin\s")
_EXTENDS = re.compile(r'\(extends\s+"' + _QUOTED + r'"')
_BUS = frozenset((
    "SDA", "SCL", "SCLK", "SCK", "MOSI", "MISO", "SDI", "SDO", "SDIO", "SMBCLK", "SMBDAT", "SMBALERT",
    "TXD", "RXD", "SWDIO", "SWCLK", "SWIM", "TCK", "TMS", "TDI", "TDO", "UPDI", "DIO",
    "COPI", "CIPO", "PICO", "POCI", "UART", "SPI", "I2C", "I²C",
))
_STORED = re.compile(r'\b(?:firmware|eeprom|non-?volatile|one-time programmable)\b', re.IGNORECASE)
_CACHE_LOCK = threading.Lock()


@dataclass(frozen=True)
class Symbol:
    library: str
    name: str
    properties: Mapping[str, str]
    marked: bool = False
    path: Path | None = None


@dataclass(frozen=True)
class _RankedMatch:
    symbol: Symbol
    kind: Match


def _sort_key(match: _RankedMatch) -> tuple:
    name = match.symbol.name
    detail = 0
    if match.kind == "pattern":
        detail = -sum(char != "x" for char in name)
    elif match.kind == "base":
        detail = -len(name)
    elif match.kind == "prefix":
        detail = len(name)
    return MATCH_ORDER[match.kind], detail, name.casefold(), name, match.symbol.library


def _number_kind(query: str, name: str) -> Match:
    kind = compare_number(query, name)
    return "pattern" if kind != "exact" and _pattern(query, name) else kind


def _rank(query: str, entries: list, suppress_base: bool = True) -> list[_RankedMatch]:
    ranked = []
    words = query.casefold().split()
    for symbol in entries:
        library, name, properties = symbol.library, symbol.name, symbol.properties
        kind = _number_kind(query, name)
        if kind == "text":
            text = " ".join((name, library, properties.get("Description", ""), properties.get("ki_keywords", "")))
            if not all(word in text.casefold() for word in words):
                continue
        ranked.append(_RankedMatch(symbol, kind))
    ranked.sort(key=_sort_key)
    if suppress_base and ranked and ranked[0].kind == "exact":
        ranked = [match for match in ranked if match.kind != "base"]
    return ranked


def _make_part(match: _RankedMatch, version: str | None, as_of: str | None) -> Part:
    library, name, properties = match.symbol.library, match.symbol.name, match.symbol.properties
    url = None
    if version and _SAFE_NAME.fullmatch(library) and _SAFE_NAME.fullmatch(name):
        url = clean_link(f"https://gitlab.com/kicad/libraries/kicad-symbols/-/blob/{version}/"
                         f"{library}.kicad_symdir/{name}.kicad_sym")
    category = clean_text(library)
    return Part(
        source="kicad", name=clean_text(name, NAME_LIMIT) or "", match=match.kind,
        processor=processor_hint(category, "KiCad"), version=version, as_of=as_of,
        category=category, description=clean_text(properties.get("Description")),
        datasheet=clean_link(properties.get("Datasheet")),
        footprint=clean_text(properties.get("Footprint")), source_url=url,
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


@dataclass(frozen=True, eq=False)
class Library:
    symbols: tuple[Symbol, ...]
    version: str | None
    as_of: str | None
    index: Mapping[str, tuple[Symbol, ...]]
    wild: tuple[Symbol, ...]
    digests: Mapping[Path, bytes] = field(default_factory=lambda: MappingProxyType({}))
    _fixed_function_caches: dict = field(default_factory=dict, init=False, repr=False)

    def _cached_fixed_function(self, calculate, value: str):
        """Cache immutable fixed-function results for the lifetime of this snapshot."""
        with _CACHE_LOCK:
            cached = self._fixed_function_caches.get(calculate)
            if cached is None:
                cached = lru_cache(maxsize=4096)(partial(calculate, self))
                self._fixed_function_caches[calculate] = cached
        return cached(value)

    def candidates(self, number: str) -> tuple[Symbol, ...]:
        if len(number) < 3:
            return self.index.get(number.casefold(), ())
        entries = (*self.index.get(number[:3].casefold(), ()), *self.wild)
        return tuple({id(entry): entry for entry in entries}.values())

    def matches(self, number: str) -> list[_RankedMatch]:
        matches = (_RankedMatch(symbol, _number_kind(number, symbol.name))
                   for symbol in self.candidates(number))
        return sorted((match for match in matches if match.kind in ("exact", "pattern", "base")), key=_sort_key)

    def covering(self, number: str) -> list[Part]:
        """Return all catalog entries that cover the exact number."""
        return [self.part(match) for match in self.matches(number)]

    def prefixes(self, number: str) -> list[_RankedMatch]:
        return [match for match in _rank(number, self.candidates(number), suppress_base=False)
                if match.kind in ("exact", "prefix")]

    def part(self, match: _RankedMatch) -> Part:
        return _make_part(match, self.version, self.as_of)

    def extract_pin_roles(self, mpn: str, footprint: str) -> dict | None:
        matches = [match for match in self.matches(mpn)
                   if match.kind == "exact"
                   and match.symbol.properties.get("Footprint") == footprint]
        if len(matches) != 1:
            return None
        match = matches[0]
        part = self.part(match)
        source = part.source_url or part.datasheet
        if not source:
            return None
        try:
            source_url(source)
        except ValueError:
            return None
        symbol = match.symbol
        library_symbol = f"{symbol.library}:{symbol.name}"
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}:[A-Za-z0-9_.+-]{1,128}", library_symbol):
            return None
        pins = self._pin_roles(symbol)
        if not pins or len(pins) > 256:
            return None
        return {"source": source, "library_symbol": library_symbol, "library_version": self.version, "pins": pins}

    def _pin_roles(self, symbol: Symbol) -> dict | None:
        pins = {}
        seen = set()
        bodies: dict[Path, dict[str, str | None] | None] = {}
        while True:
            if symbol.name in seen:
                return None
            seen.add(symbol.name)
            if symbol.path is None:
                return None
            expected = self.digests.get(symbol.path)
            if expected is None:
                return None
            if symbol.path not in bodies:
                bodies[symbol.path] = _read_symbol_bodies(symbol.path, expected)
            file_bodies = bodies[symbol.path]
            body = file_bodies.get(symbol.name) if file_bodies is not None else None
            if body is None:
                return None
            if not _add_pin_roles(body, pins):
                return None
            parent = _EXTENDS.search(body)
            if not parent:
                break
            name = _unescape(parent.group(1))
            parents = [entry for entry in self.symbols if entry.library == symbol.library and entry.name == name]
            if len(parents) != 1:
                return None
            symbol = parents[0]
        return pins


def _add_pin_roles(body: str, pins: dict) -> bool:
    for pin in _pin_expressions(body):
        header = re.match(r'\(pin\s+(\S+)\s+\S+', pin)
        name = _PIN.search(pin)
        number = _PIN_NUMBER.search(pin)
        if not header or not number:
            return False
        role, num = header.group(1), _unescape(number.group(1))
        if role not in VALID_ROLES or not re.fullmatch(r"[A-Za-z0-9_.-]{1,12}", num):
            return False
        item = {"role": role}
        if name:
            value = _unescape(name.group(1)).strip()
            if value and len(value) <= 64:
                item["name"] = value
        if num in pins and pins[num] != item:
            return False
        pins[num] = item
    return True


def _pin_expressions(body: str):
    """Yield balanced pin expressions without treating quoted parentheses as syntax."""
    pos = 0
    quoted = escaped = False
    while pos < len(body):
        char = body[pos]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            pos += 1
            continue
        if char == '"':
            quoted = True
            pos += 1
            continue
        if not _PIN_OPEN.match(body, pos):
            pos += 1
            continue
        start = pos
        depth, quoted, escaped = 0, False, False
        while pos < len(body):
            char = body[pos]
            if quoted:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    quoted = False
            elif char == '"':
                quoted = True
            elif char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if not depth:
                    yield body[start:pos + 1]
                    pos += 1
                    break
            pos += 1


def _properties(body: str) -> Mapping[str, str]:
    return MappingProxyType({_unescape(prop.group(1)): _unescape(prop.group(2))
                             for prop in _PROPERTY.finditer(body) if _unescape(prop.group(1)) in _FIELDS})


def _interface_pins(body: str) -> bool:
    pins = (_unescape(pin.group(1)) for pin in _PIN.finditer(body))
    return any(_BUS.intersection(re.split(r"[\W_]+", pin.upper())) for pin in pins)


@dataclass(frozen=True)
class _ParsedSymbol:
    symbol: Symbol
    parent: str | None
    has_pins: bool
    interface: bool
    complete: bool


def _unknown_or_interface(entry: _ParsedSymbol, entries: dict[str, _ParsedSymbol]) -> bool:
    seen = set()
    while True:
        name = entry.symbol.name
        if name in seen or not entry.complete or entry.interface:
            return True
        seen.add(name)
        if not entry.parent:
            return not entry.has_pins
        if entry.parent not in entries:
            return True
        entry = entries[entry.parent]


def _decode_symbol_text(raw: bytes) -> str:
    return raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def _symbol_slices(content: str):
    found = list(_SYMBOL.finditer(content))
    for index, match in enumerate(found):
        end = found[index + 1].start() if index + 1 < len(found) else len(content)
        yield _unescape(match.group(1)), content[match.end():end]


def _read_symbol_bodies(path: Path, expected_digest: bytes) -> dict[str, str | None] | None:
    try:
        raw = path.read_bytes()
        if hashlib.sha256(raw).digest() != expected_digest:
            return None
        content = _decode_symbol_text(raw)
    except (OSError, UnicodeError):
        return None
    bodies: dict[str, str | None] = {}
    for name, body in _symbol_slices(content):
        bodies[name] = None if name in bodies else body
    return bodies


def _read_file(library: str, path: Path) -> tuple[list[_ParsedSymbol], bytes]:
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).digest()
    content = _decode_symbol_text(raw)
    entries = []
    complete = content.rstrip()[-2:] == "\n)"
    for name, body in _symbol_slices(content):
        properties = _properties(body)
        marked = False
        parent = None
        pins = False
        interface = False
        if library in FIXED_FUNCTION_LIBRARIES:
            match_parent = _EXTENDS.search(body)
            parent = _unescape(match_parent.group(1)) if match_parent else None
            pins = bool(_PIN.search(body))
            interface = _interface_pins(body)
            marked = bool(_STORED.search(" ".join((name, properties.get("Description", ""),
                                                   properties.get("ki_keywords", "")))))
        entries.append(_ParsedSymbol(Symbol(library, name, properties, marked, path), parent, pins, interface, complete))
    return entries, digest


def _mark_symbols(entries: list[_ParsedSymbol]) -> tuple[Symbol, ...]:
    by_library = {}
    for entry in entries:
        named = by_library.setdefault(entry.symbol.library, {})
        # Which of two symbols with one name a derived symbol means is unknown, so neither can vouch for its pins.
        named[entry.symbol.name] = replace(entry, complete=False) if entry.symbol.name in named else entry
    return tuple(replace(entry.symbol, marked=entry.symbol.marked or (
        entry.symbol.library in FIXED_FUNCTION_LIBRARIES
        and _unknown_or_interface(entry, by_library[entry.symbol.library]))) for entry in entries)


def _load(directory: Path) -> Library:
    try:
        files = [(path.stem, path) for path in directory.glob("*.kicad_sym")]
        files += [(path.parent.stem, path) for path in directory.glob("*.kicad_symdir/*.kicad_sym")]
        if not directory.is_dir() or not files:
            raise OSError
        entries = []
        digests = {}
        for library, path in sorted(files):
            file_entries, digest = _read_file(library, path)
            entries.extend(file_entries)
            digests[path] = digest
        symbols = _mark_symbols(entries)
        index = {}
        for entry in symbols:
            index.setdefault(entry.name[:3].casefold(), []).append(entry)
        version, as_of = _stamp(directory)
        return Library(symbols, version, as_of, MappingProxyType({k: tuple(v) for k, v in index.items()}),
                       tuple(entry for entry in symbols if "x" in entry.name[:3]), MappingProxyType(digests))
    except (OSError, UnicodeError):
        raise SourceError("unavailable", _UNAVAILABLE) from None


class KiCad:
    id = "kicad"
    label = "KiCad"
    online = False

    def __init__(self):
        self._lock = threading.Lock()
        self._directory = None
        self._library = None

    def configured(self) -> bool:
        return True

    def library(self) -> Library:
        """Return one immutable snapshot of the configured symbol library."""
        raw_directory = os.environ.get("KICAD10_SYMBOL_DIR", "").strip()
        if not raw_directory:
            raise SourceError("unavailable", _UNAVAILABLE)
        directory = Path(raw_directory)
        with self._lock:
            if self._library is None or self._directory != directory:
                self._library = _load(directory)
                self._directory = directory
            return self._library

    def search(self, part: str, limit: int) -> list[Part]:
        library = self.library()
        return [library.part(match) for match in _rank(part, library.symbols)[:limit]]

    def extract_pin_roles(self, mpn: str, footprint: str) -> dict | None:
        return self.library().extract_pin_roles(mpn, footprint)


KICAD = KiCad()
