"""Read and snapshot a network suite before executing its trusted judge."""

import hashlib
import os
import re
import stat
import sys
import types
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, NamedTuple

from pydantic import Field, StringConstraints, field_validator, model_validator

from tracecad import evidence
from tracecad.engine import Record
from tracecad.esp32 import tap

Identifier = Annotated[str, StringConstraints(pattern=rf"^[a-z0-9][a-z0-9-]{{0,{evidence.SCENARIO_ID_LIMIT - 1}}}$")]
Control = Literal["stop-broker", "start-broker"]
Need = Literal["firmware_version", "manifest_target"]
FAILURE = "The suite's judge did not return its declared checks."


class SuiteScenario(Record):
    id: Identifier
    title: str = Field(min_length=1, max_length=evidence.SCENARIO_TITLE_LIMIT)
    end_ns: int = Field(gt=0, le=900_000_000_000)
    ntp_silent: bool
    controls: list[Control] = Field(max_length=evidence.NETWORK_CONTROLS_LIMIT)
    boots: int = Field(ge=1)
    checks: list[Identifier] = Field(min_length=1, max_length=evidence.NETWORK_SUITE_CHECKS_LIMIT)
    limitation: str = Field(min_length=1, max_length=1024)
    needs: list[Need] = Field(default_factory=list)

    @field_validator("title", "limitation")
    @classmethod
    def printable(cls, value):
        if not value.isprintable():
            raise ValueError("not printable")
        return value

    @model_validator(mode="after")
    def unique_names(self):
        if len(set(self.checks)) != len(self.checks) or len(set(self.needs)) != len(self.needs):
            raise ValueError("duplicate name")
        if set(self.checks) & set(evidence.COMMON_CHECKS):
            raise ValueError("checks must not repeat the common check names")
        return self


class Manifest(Record):
    schema_: Literal["trace.network-suite/1"] = Field(alias="schema")
    id: Identifier
    title: str = Field(min_length=1, max_length=evidence.SCENARIO_TITLE_LIMIT)
    device_host: str = Field(min_length=1, max_length=253)
    pins: list[Annotated[int, Field(ge=0, le=39)]] = Field(min_length=1, max_length=40)
    scenarios: list[SuiteScenario] = Field(min_length=1, max_length=evidence.NETWORK_SCENARIOS_LIMIT)

    @model_validator(mode="after")
    def valid_entries(self):
        if (not self.title.isprintable() or
                not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?", self.device_host) or
                len(set(self.pins)) != len(self.pins) or
                len({item.id for item in self.scenarios}) != len(self.scenarios)):
            raise ValueError("invalid manifest")
        return self


class Check(NamedTuple):
    name: str
    status: str
    detail: str


def _freeze(value):
    if isinstance(value, Mapping):
        return types.MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return value


@dataclass(frozen=True)
class Run:
    scenario: str
    rows: tuple[Mapping, ...]
    trace: tap.Decoded | None
    end_ns: int
    ntp_silent: bool
    actions: tuple[tuple[str, int], ...]
    firmware_version: str | None

    def __post_init__(self):
        object.__setattr__(self, "rows", tuple(_freeze(row) for row in self.rows))


@dataclass(frozen=True)
class Suite:
    manifest: Manifest
    sha256: str
    directory: Path
    _judge: object

    def scenario(self, scenario_id: str) -> SuiteScenario:
        for item in self.manifest.scenarios:
            if item.id == scenario_id:
                return item
        raise ValueError("Unknown suite scenario")

    def judge(self, scenario_id: str, run: Run) -> list[Check]:
        names = self.scenario(scenario_id).checks
        try:
            result = self._judge(scenario_id, run)
            if (not isinstance(result, list) or len(result) != len(names) or
                    any(type(check) is not Check or check.name != name or
                        check.status not in ("pass", "fail", "unknown") or type(check.detail) is not str
                        for check, name in zip(result, names, strict=True))):
                raise ValueError
            return [Check(check.name, check.status,
                          check.detail[:300] if check.detail.isprintable() else FAILURE) for check in result]
        except Exception:  # noqa: BLE001 - suite judges are trusted plugins with an untrusted result
            return [Check(name, "unknown", FAILURE) for name in names]


def _read_tree(root: Path) -> dict[str, bytes]:
    files = {}
    total = 0
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK

    def visit(fd, prefix):
        nonlocal total
        for name in sorted(os.listdir(fd)):
            if name == "__pycache__":
                continue
            relative = f"{prefix}/{name}" if prefix else name
            try:
                child = os.open(name, flags, dir_fd=fd)
                try:
                    metadata = os.fstat(child)
                    mode = metadata.st_mode
                    if stat.S_ISDIR(mode):
                        visit(child, relative)
                    elif stat.S_ISREG(mode):
                        if len(files) >= 64:
                            raise ValueError(f"Invalid suite file: {relative}")
                        chunks = []
                        while chunk := os.read(child, min(65536, 1_048_577 - total)):
                            total += len(chunk)
                            if total > 1_048_576:
                                raise ValueError(f"Invalid suite file: {relative}")
                            chunks.append(chunk)
                        files[relative] = b"".join(chunks)
                    else:
                        raise ValueError(f"Invalid suite file: {relative}")
                finally:
                    os.close(child)
            except OSError as exc:
                raise ValueError(f"Invalid suite file: {relative}") from exc

    try:
        fd = os.open(root, flags | os.O_DIRECTORY)
        try:
            visit(fd, "")
        finally:
            os.close(fd)
    except OSError as exc:
        raise ValueError("Invalid suite file: .") from exc
    return files


def load(path: Path, private: Path) -> Suite:
    files = _read_tree(Path(path))
    for name in ("suite.json", "acl.conf", "judge.py", "driver/__init__.py", "driver/script.py"):
        if name not in files:
            raise ValueError(f"Invalid suite file: {name}")
    try:
        manifest = Manifest.model_validate(evidence._json_loads(files["suite.json"].decode("utf-8")))
    except Exception:  # noqa: BLE001 - manifest failures must not expose input
        raise ValueError("Invalid suite file: suite.json") from None
    digest = hashlib.sha256()
    for name, data in sorted(files.items()):
        for part in (name.encode("utf-8"), data):
            digest.update(len(part).to_bytes(8, "big"))
            digest.update(part)
    sha256 = digest.hexdigest()
    directory = Path(private) / "suite"
    try:
        directory.mkdir(parents=True, mode=0o755)
        directory.chmod(0o755)
        for name, data in files.items():
            target = directory / name
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
            parent = target.parent
            while parent != directory:
                parent.chmod(0o755)
                parent = parent.parent
            target.write_bytes(data)
            target.chmod(0o644)
    except OSError as exc:
        raise ValueError("Invalid suite file: copy") from exc
    module = types.ModuleType(f"_trace_suite_judge_{sha256[:16]}")
    try:
        module.__file__ = str(directory / "judge.py")
        sys.modules[module.__name__] = module
        exec(compile((directory / "judge.py").read_bytes(), module.__file__, "exec"), module.__dict__)  # noqa: S102
        judge = module.judge
        if not callable(judge):
            raise TypeError
    except Exception:  # noqa: BLE001 - plugin failures must not expose input
        sys.modules.pop(module.__name__, None)
        raise ValueError("Invalid suite file: judge.py") from None
    return Suite(manifest, sha256, directory, judge)
