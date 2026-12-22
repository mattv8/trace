"""Assemble evidence; caller-named directories are the trust boundary."""

import hashlib
import json
import os
import re
import stat
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path

from tracecad import evidence, lab_evidence, pintrace
from tracecad.evidence import Method, SubjectKind, Target


def _read_file(path: Path, *, allow_empty: bool = False) -> bytes:
    if path.is_symlink():
        raise ValueError("input is a symbolic link")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("input is not a regular file")
        data = stream.read()
    if not data and not allow_empty:
        raise ValueError("input is empty")
    return data


def _hash_file(path: Path) -> str:
    return hashlib.sha256(_read_file(path)).hexdigest()


def subject(
    kind: SubjectKind, target: Target, *, firmware: Path, elf: Path,
    bootloader: Path, partitions: Path, source_commit: str, source_commit_verified: bool,
    controller_sources: Mapping[str, Path] | None, toolchain: Mapping[str, str],
) -> evidence.Subject:
    sources = None
    if controller_sources is not None:
        if any(not name or Path(name).name != name or "/" in name or "\\" in name
               for name in controller_sources):
            raise ValueError("controller source names must be base names")
        sources = {name: _hash_file(path) for name, path in controller_sources.items()}
    hashes = [_hash_file(path) for path in (firmware, elf, bootloader, partitions)]
    try:
        return evidence.Subject(
            kind=kind, target=target, silicon_variant="emulated-esp32-dual-core",
            firmware_sha256=hashes[0], elf_sha256=hashes[1], bootloader_sha256=hashes[2],
            partitions_sha256=hashes[3], source_commit=source_commit,
            source_commit_verified=source_commit_verified,
            controller_sources_sha256=sources, toolchain=dict(toolchain),
        )
    except ValueError:
        pass
    raise ValueError("Invalid subject")


_DIR_FD_SUPPORTED = (
    all(function in os.supports_dir_fd for function in (os.open, os.stat, os.mkdir, os.link, os.unlink))
    and os.stat in os.supports_follow_symlinks
    and os.link in os.supports_follow_symlinks
)
_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)


def _require_dir_fd() -> None:
    if not _DIR_FD_SUPPORTED or not getattr(os, "O_DIRECTORY", 0) or not getattr(os, "O_NOFOLLOW", 0):
        raise OSError("Descriptor-relative operations are unavailable")


def _read_child(directory: int, name: str) -> bytes:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0), dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("input is not a regular file")
        return stream.read()


def patch_series_sha256(patches: Path) -> str:
    _require_dir_fd()
    directory = os.open(patches, _DIR_FLAGS)
    try:
        return _patch_series(directory)
    finally:
        os.close(directory)


def _patch_series(directory: int) -> str:
    series = _read_child(directory, "series")
    result = hashlib.sha256(series)
    for line in series.split(b"\n"):
        if line and line[-1] in b" \t\r\v\f":
            raise ValueError("Invalid patch series")
        if not line or line.startswith(b"#"):
            continue
        if not re.fullmatch(rb"[a-zA-Z0-9][a-zA-Z0-9._+-]*\.patch", line):
            raise ValueError("Invalid patch series")
        try:
            patch = _read_child(directory, line.decode("ascii"))
        except (OSError, ValueError):
            patch = None
        if patch is None:
            raise ValueError("Unreadable patch in series")
        result.update(patch)
    return result.hexdigest()


def emulator(qemu: Path, *, binary_sha256: str, options: Sequence[str], seed: int) -> evidence.Emulator:
    if not isinstance(binary_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", binary_sha256):
        raise ValueError("invalid emulator binary SHA-256")
    _require_dir_fd()
    directory = os.open(qemu, _DIR_FLAGS)
    try:
        raw = _read_child(directory, "source.lock")
        try:
            lock = evidence._json_loads(raw.decode("utf-8"))
            commit = lock["qemu"]["commit"]
        except (ValueError, KeyError, TypeError):
            commit = None
        if commit is None:
            raise ValueError("Invalid source lock")
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("invalid QEMU commit")
        patches = os.open("patches", _DIR_FLAGS, dir_fd=directory)
        try:
            patch_digest = _patch_series(patches)
        finally:
            os.close(patches)
    finally:
        os.close(directory)
    try:
        return evidence.Emulator(base_commit=commit, patch_series_sha256=patch_digest,
                                 binary_sha256=binary_sha256, options=list(options), seed=seed)
    except ValueError:
        pass
    raise ValueError("Invalid emulator")


def models(path: Path) -> list[evidence.Model]:
    raw = _read_file(path)
    try:
        data = evidence._json_loads(raw.decode("utf-8"))
        return _models(data)
    except (ValueError, TypeError):
        pass
    raise ValueError("Invalid models file")


def _models(data) -> list[evidence.Model]:
    if not isinstance(data, list):
        raise ValueError("models must be an array")  # noqa: TRY004
    result = []
    for model in data:
        if not isinstance(model, dict) or set(model) != {"name", "version", "validation", "rules"}:
            raise ValueError("invalid model shape")
        if not isinstance(model["rules"], list):
            raise ValueError("model rules must be an array")  # noqa: TRY004
        rules = []
        for rule in model["rules"]:
            if not isinstance(rule, dict) or set(rule) != {"id", "basis", "reference", "text"}:
                raise ValueError("invalid model rule shape")
            if any(not isinstance(rule[key], str) or not rule[key].strip() for key in ("reference", "text")):
                raise ValueError("model rule reference and text must be non-empty")
            rules.append(evidence.ModelRule(id=rule["id"], basis=rule["basis"]))
        result.append(evidence.Model(name=model["name"], version=model["version"],
                                     validation=model["validation"], rules=rules))
    return result


def assemble(
    *, method: Method, subject: evidence.Subject, emulator: evidence.Emulator,
    models: Sequence[evidence.Model], scenarios: Sequence[evidence.Scenario],
    interventions: Sequence[evidence.Intervention], limitations: Sequence[str] = (), created_at: str,
) -> evidence.FirmwareEvidence:
    try:
        timestamp = datetime.fromisoformat(created_at)
        if timestamp.utcoffset() is None:
            raise ValueError("created_at requires an offset")
    except (TypeError, ValueError):
        timestamp = None
    if timestamp is None:
        raise ValueError("invalid created_at")
    try:
        exclusions = list(dict.fromkeys((*evidence.FIXED_NOT_EVIDENCE_FOR, *limitations)))
        data = {
            "schema": "trace.firmware-evidence/1", "method": method,
            "subject": subject.model_dump(mode="json", warnings="error"),
            "emulator": emulator.model_dump(mode="json", warnings="error"),
            "models": [model.model_dump(mode="json", warnings="error") for model in models],
            "scenarios": [scenario.model_dump(mode="json", warnings="error") for scenario in scenarios],
            "interventions": [item.model_dump(mode="json", warnings="error") for item in interventions],
            "not_evidence_for": exclusions, "created_at": created_at,
        }
        return evidence.FirmwareEvidence.model_validate(data)
    except (ValueError, TypeError):
        pass
    raise ValueError("Invalid evidence")


def _serialize(model, parse, digest, limit: int):
    try:
        text = json.dumps(model.model_dump(mode="json", by_alias=True, warnings="error"), sort_keys=True,
                          separators=(",", ":"), allow_nan=False)
        content = text.encode("utf-8")
        parsed = parse(text)
        json.dumps(parsed.model_dump(mode="json", by_alias=True), ensure_ascii=False).encode("utf-8")
        name = digest(model)
        if len(content) > limit or digest(parsed) != name or hashlib.sha256(content).hexdigest() != name:
            raise ValueError("Invalid serialized content")
        return name, content, parsed
    except (ValueError, TypeError, UnicodeError):
        pass
    raise ValueError("Invalid serialized content")


class _Store:
    def __init__(self, path: Path):
        self.path = path
        self.parent = None
        self.directory = None

    def __enter__(self):
        self.parent = os.open(self.path.parent, _DIR_FLAGS)
        try:
            try:
                self.directory = os.open(self.path.name, _DIR_FLAGS, dir_fd=self.parent)
            except FileNotFoundError:
                pass
            except OSError:
                if stat.S_ISLNK(os.stat(self.path.name, dir_fd=self.parent, follow_symlinks=False).st_mode):
                    raise ValueError("Store directory is a symbolic link") from None
                raise
        except BaseException:
            os.close(self.parent)
            raise
        return self

    def __exit__(self, *exc):
        if self.directory is not None:
            os.close(self.directory)
        os.close(self.parent)

    def create(self):
        if self.directory is None:
            try:
                os.mkdir(self.path.name, mode=0o700, dir_fd=self.parent)
            except FileExistsError:
                pass
            self.directory = os.open(self.path.name, _DIR_FLAGS, dir_fd=self.parent)
        self.verify()

    def verify(self):
        current = os.stat(self.path.name, dir_fd=self.parent, follow_symlinks=False)
        opened = os.fstat(self.directory)
        if not stat.S_ISDIR(current.st_mode) or (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino):
            raise ValueError("Store directory changed")


def _check_existing(store: _Store, name: str, content: bytes) -> bool:
    if store.directory is None:
        return False
    store.verify()
    try:
        existing = _read_child(store.directory, name)
    except FileNotFoundError:
        return False
    if existing != content:
        raise ValueError("stored file content differs")
    return True


def _publish(store: _Store, name: str, content: bytes) -> None:
    store.verify()
    temporary = f".evidence-{uuid.uuid4().hex}"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o600, dir_fd=store.directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
        store.verify()
        try:
            os.link(temporary, name, src_dir_fd=store.directory, dst_dir_fd=store.directory,
                    follow_symlinks=False)
        except FileExistsError:
            if not _check_existing(store, name, content):
                raise ValueError("stored file disappeared")
        store.verify()
    finally:
        os.unlink(temporary, dir_fd=store.directory)


def write(
    record: evidence.FirmwareEvidence, traces: Sequence[pintrace.PinTrace], *,
    evidence_dir: Path, pin_trace_dir: Path,
) -> str:
    record_hash, record_bytes, parsed = _serialize(record, evidence.parse, evidence.digest,
                                                   lab_evidence.RECORD_WRITE_LIMIT)
    trace_files = [_serialize(trace, pintrace.parse, pintrace.digest, lab_evidence.TRACE_LIMIT) for trace in traces]
    try:
        lab_evidence.check_record_bounds(parsed)
    except ValueError:
        bounds_valid = False
    else:
        bounds_valid = True
    if not bounds_valid:
        raise ValueError("Invalid evidence bounds")
    if parsed.not_evidence_for[:len(evidence.FIXED_NOT_EVIDENCE_FOR)] != list(evidence.FIXED_NOT_EVIDENCE_FOR):
        raise ValueError("Missing fixed exclusions")
    referenced = {scenario.pin_trace_sha256 for scenario in parsed.scenarios if scenario.pin_trace_sha256 is not None}
    if referenced != {name for name, _, _ in trace_files}:
        raise ValueError("trace references do not match supplied traces")
    _require_dir_fd()
    with _Store(evidence_dir) as evidence_store, _Store(pin_trace_dir) as trace_store:
        files = [(trace_store, f"{name}.json", content) for name, content, _ in trace_files]
        files.append((evidence_store, f"{record_hash}.json", record_bytes))
        for store, name, content in files:
            _check_existing(store, name, content)
        evidence_store.create()
        trace_store.create()
        for store, name, content in files:
            if not _check_existing(store, name, content):
                _publish(store, name, content)
    return record_hash
