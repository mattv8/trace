"""Immutable project revisions backed by the local filesystem."""

import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import uuid
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .engineering import (
    PAD_SPACING_CODE,
    PAD_SPACING_PREFIX,
    evidence_rules,
    settled_by,
)

SOURCE_FILES = ("design.json", "board.kicad_pro", "board.kicad_sch", "board.kicad_pcb")
NO_CONNECT_HISTORY_LIMIT = 32
HISTORY_LIMIT = 200
UNREVIEWED_KEYS = frozenset({"evidence", "notes"})
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
IDENTIFIER = re.compile(r"[0-9a-f]{32}\Z")


class RevisionConflict(RuntimeError):
    """The expected revision is not the project's head."""


def _slug(value):
    if not isinstance(value, str) or not SLUG.fullmatch(value):
        raise ValueError("invalid project name")
    return value


def _identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError("invalid identifier")
    return value


def _read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _is_regular_file(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _attribution_created_at(directory):
    attribution = directory / "attribution.json"
    if _is_regular_file(attribution):
        try:
            receipt = _read_json(attribution)
            seconds = receipt.get("created_at") if isinstance(receipt, dict) else None
            if isinstance(seconds, int) and not isinstance(seconds, bool):
                return datetime.fromtimestamp(seconds, UTC).isoformat()
        except (OSError, ValueError, OverflowError, RecursionError):
            pass
    return None


def _created_at(directory, manifest):
    created = manifest.get("created_at")
    if isinstance(created, str):
        try:
            timestamp = datetime.fromisoformat(created)
            if timestamp.tzinfo is not None:
                return timestamp.astimezone(UTC).isoformat()
        except ValueError:
            pass
    return _attribution_created_at(directory)


def _time_manifest(directory):
    manifest_path = directory / "manifest.json"
    if not _is_regular_file(manifest_path):
        return None
    try:
        manifest = _read_json(manifest_path)
        if (not isinstance(manifest, dict) or not isinstance(manifest.get("digests"), dict)
                or not isinstance(manifest.get("findings"), list)):
            return None
        return manifest
    except (OSError, ValueError, OverflowError, RecursionError):
        return None


def _revision_created_at(directory):
    try:
        if not stat.S_ISDIR(os.lstat(directory).st_mode):
            return None
    except OSError:
        return None
    manifest = _time_manifest(directory)
    if manifest is None:
        return None
    try:
        return _created_at(directory, manifest)
    except OverflowError:
        return _attribution_created_at(directory)


def _modified_at(directory):
    manifest = _time_manifest(directory)
    if manifest is None:
        return None
    try:
        return _created_at(directory, manifest) or datetime.fromtimestamp(
            (directory / "manifest.json").stat().st_mtime, UTC
        ).isoformat()
    except (OSError, ValueError, OverflowError):
        return None


FABRICATION_REOPEN_PREFIXES = ("overhang-", "assembly-mask-", "assembly-holes-", "assembly-export-",
                               PAD_SPACING_PREFIX)


def reopens(identifier: str, ruled: Collection[str]) -> bool:
    """Say whether a design change reopens this record."""
    from .fabrication import ALL_REQUIRED_EVIDENCE

    return (identifier in {"engineering-review", "pin-review", *ALL_REQUIRED_EVIDENCE} or identifier in ruled
            or identifier.startswith((*FABRICATION_REOPEN_PREFIXES, "footprint-")))


def _footprint_reviews(design: dict) -> set[str]:
    from .engineering import FOOTPRINT_PREFIX

    parts = design.get("components")
    if not isinstance(parts, list):
        return set()
    return {FOOTPRINT_PREFIX + footprint.removeprefix("Project:") for part in parts
            if isinstance(part, dict) and isinstance(footprint := part.get("footprint"), str)
            and footprint.startswith("Project:")}


def _retire_pad_spacing(current: dict, incoming: dict, previous: Path, earlier: list[dict], findings: list[dict]) -> dict:
    """Drop the decision about a pad spacing finding that this change removes. Left open, it would block a first article.

    A record that the change edits, that a rule names or that never had such a finding stays.
    """
    if not any(row["id"].startswith(PAD_SPACING_PREFIX) for row in current["evidence"]):
        return current
    from .engine import Evidence
    from .pad_spacing import pad_spacing_findings

    prior = _read_json(previous / "design.json")
    # Revisions from before this check have no stored finding, only that of a job.
    earlier = [*earlier, *pad_spacing_findings(prior, previous / "board.kicad_pcb")]
    before, after = ({settled_by(row) for row in rows if row.get("code") == PAD_SPACING_CODE}
                     for rows in (earlier, findings))
    ruled = {rule["id"] for state in (prior, current) for rule in evidence_rules(state)}
    old = {row["id"]: row for row in prior.get("evidence") or []}
    sent = {row["id"]: Evidence.model_validate(row).model_dump(mode="json", exclude_none=True)
            for row in incoming.get("evidence") or []}
    retired = {identifier for identifier in before - after - ruled
               if identifier in old and old[identifier]["category"] == "decision" and old[identifier] == sent.get(identifier)}
    return {**current, "evidence": [row for row in current["evidence"] if row["id"] not in retired]}


def _reopen_reviews(design: dict, previous: Path, *, source_changed=False) -> dict:
    from .engine import Design
    from .engineering import reopened_ids
    from .fabrication import ALL_REQUIRED_EVIDENCE

    current = Design.model_validate(design).model_dump(mode="json", exclude_none=True)
    prior = _read_json(previous / "design.json")
    if not isinstance(prior, dict):
        prior = {}
    retired = _footprint_reviews(prior) - _footprint_reviews(current)
    if retired and isinstance(prior.get("evidence"), list):
        retired.difference_update(rule["id"] for state in (prior, current) for rule in evidence_rules(state))
        current["evidence"] = [
            entry for entry in current["evidence"]
            if not (entry["id"] in retired and entry["category"] == "decision" and entry in prior["evidence"])
        ]
    changed_keys = {key for key in current.keys() | prior.keys()
                    if key not in UNREVIEWED_KEYS and current.get(key) != prior.get(key)}
    if source_changed or changed_keys:
        reopened = reopened_ids(current) | reopened_ids(prior)
        for entry in current["evidence"]:
            identifier = entry["id"]
            target_only = not source_changed and changed_keys == {"fabrication"}
            should_reopen = (identifier in ALL_REQUIRED_EVIDENCE or identifier.startswith(FABRICATION_REOPEN_PREFIXES)
                             if target_only else reopens(identifier, reopened))
            if should_reopen and entry.get("result") != "fail":
                entry["status"] = "open"
                entry.pop("result", None)
    return current


def _release_coverage(previous: Path, candidate: dict, findings: list, *, allow_settlement: bool):
    from . import engineering

    try:
        manifest = _read_json(previous / "manifest.json")
        if not isinstance(manifest, dict):
            manifest = {}
    except (OSError, ValueError, TypeError, RecursionError):
        manifest = {}
    try:
        data = (previous / "design.json").read_bytes()
        if hashlib.sha256(data).hexdigest() != manifest.get("digests", {}).get("design.json"):
            raise ValueError("previous design digest mismatch")
        previous_design = json.loads(data)
        if not isinstance(previous_design, dict):
            raise TypeError("previous design is not an object")
        reduced = engineering.reduced_release_coverage(previous_design, candidate)
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError):
        reduced = []

    prior = manifest.get("release_coverage")
    prior = prior if isinstance(prior, dict) else {}
    benches = prior.get("benches")
    if not isinstance(benches, list) or not benches or not all(isinstance(item, str) and item.strip() for item in benches):
        stored_findings = manifest.get("findings")
        benches = [
            item
            for finding in stored_findings
            if isinstance(finding, dict) and finding.get("code") == "release_coverage"
            and finding.get("severity") == "warning"
            for item in (finding.get("benches") if isinstance(finding.get("benches"), list) else [])
            if isinstance(item, str) and item.strip()
        ] if isinstance(stored_findings, list) else []
    benches = list(dict.fromkeys([*benches, *reduced]))
    fingerprint = engineering.release_coverage_fingerprint(candidate) if benches else None
    settled = (allow_settlement and not reduced and benches
               and engineering.RELEASE_COVERAGE_REVIEW_ID in engineering.accepted_records(candidate)
               and prior.get("release_fingerprint") == fingerprint)
    pending = None if not benches or settled else {"benches": benches, "release_fingerprint": fingerprint}
    reopened = False
    if pending and (reduced or not allow_settlement or prior.get("release_fingerprint") != fingerprint):
        for entry in candidate.get("evidence", []):
            if entry.get("id") == engineering.RELEASE_COVERAGE_REVIEW_ID and entry.get("status") != "open":
                entry["status"] = "open"
                reopened = True
    findings = [finding for finding in findings if finding.get("code") != "release_coverage"]
    if pending:
        findings.append(engineering.release_coverage_finding(benches))
    return pending, findings, reopened


def _write_json(path, value):
    path.write_text(json.dumps(value, sort_keys=True), encoding="utf-8")


def _sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class Store:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._created_at_cache: dict[str, tuple[tuple[int | None, int | None], str | None]] = {}

    def _project(self, name):
        return self.root / "projects" / _slug(name)

    @contextmanager
    def _lock(self, name):
        locks = self.root / "locks"
        locks.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (locks / _slug(name)).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def _head(self, name):
        return _read_json(self._project(name) / "head.json")

    def _revision(self, name, revision):
        path = self._project(name) / "revisions" / _identifier(revision)
        manifest = _read_json(path / "manifest.json")
        for filename in SOURCE_FILES:
            try:
                content = (path / filename).read_bytes()
            except FileNotFoundError as error:
                raise ValueError("revision source is missing") from error
            if hashlib.sha256(content).hexdigest() != manifest["digests"].get(filename):
                raise ValueError("revision source has changed")
        return path, manifest

    def list(self) -> list[dict]:
        projects = self.root / "projects"
        if not projects.exists():
            return []
        result = []
        for path in sorted(projects.iterdir(), key=lambda item: item.name):
            if path.is_dir() and SLUG.fullmatch(path.name) and (path / "head.json").is_file():
                revision = self._head(path.name)["revision"]
                try:
                    modified = _modified_at(path / "revisions" / _identifier(revision))
                except ValueError:
                    modified = None
                result.append({"name": path.name, "revision": revision, "modified_at": modified})
        return result

    def inspect(self, name: str, revision: str | None = None, *, include_revision_created_at: bool = False) -> dict:
        head = self._head(name)
        selected = head["revision"] if revision is None else _identifier(revision)
        if selected not in head["history"]:
            raise FileNotFoundError(selected)
        path, manifest = self._revision(name, selected)
        jobs = []
        job_root = self._project(name) / "jobs"
        if job_root.exists():
            for directory in job_root.iterdir():
                if not IDENTIFIER.fullmatch(directory.name):
                    continue
                try:
                    job = _read_json(directory / "job.json")
                except FileNotFoundError:
                    continue
                except OSError:
                    # Skipping unreadable metadata could hide the latest release gate.
                    raise ValueError("project job metadata is unavailable") from None
                # A candidate's files describe an unpublished edit, never its base revision.
                if job.get("kind") == "route_candidate":
                    continue
                if revision is None or job.get("revision") == selected:
                    jobs.append((job, directory.stat().st_mtime_ns))
        jobs.sort(key=lambda item: (item[0].get("created_at", ""), item[1]), reverse=True)
        result = {
            "name": name, "revision": selected, "design": _read_json(path / "design.json"),
            "findings": manifest["findings"], "history": head["history"],
            "jobs": [job for job, _ in jobs],
        }
        if include_revision_created_at:
            indexed = head.get("created_at")
            indexed = indexed if isinstance(indexed, dict) else {}
            times = {}
            legacy_count = 0
            for item in head["history"]:
                if not isinstance(item, str) or not IDENTIFIER.fullmatch(item):
                    continue
                value = indexed.get(item)
                if item in indexed and (value is None or isinstance(value, str)):
                    times[item] = value
                    continue
                legacy_count += 1
                if legacy_count > HISTORY_LIMIT and item != selected:
                    continue
                directory = self._project(name) / "revisions" / item
                try:
                    is_directory = stat.S_ISDIR(os.lstat(directory).st_mode)
                except OSError:
                    is_directory = False
                if not is_directory:
                    times[item] = None
                    self._created_at_cache.pop(str(directory), None)
                    continue
                stamps = []
                for filename in ("manifest.json", "attribution.json"):
                    try:
                        info = os.lstat(directory / filename)
                        stamps.append(info.st_mtime_ns if stat.S_ISREG(info.st_mode) else None)
                    except OSError:
                        stamps.append(None)
                fingerprint = (stamps[0], stamps[1])
                cached = self._created_at_cache.get(str(directory))
                if cached is None or cached[0] != fingerprint:
                    if (item == selected and _is_regular_file(directory / "manifest.json")
                            and isinstance(manifest, dict) and isinstance(manifest.get("digests"), dict)
                            and isinstance(manifest.get("findings"), list)):
                        try:
                            created = _created_at(directory, manifest)
                        except OverflowError:
                            created = _attribution_created_at(directory)
                    else:
                        created = _revision_created_at(directory)
                    cached = (fingerprint, created)
                    self._created_at_cache[str(directory)] = cached
                times[item] = cached[1]
            result["revision_created_at"] = times
        return result

    def source(self, name: str, revision: str) -> Path:
        return self._source_revision(name, revision)[0]

    def designs(self, name: str, revision: str, limit: int = HISTORY_LIMIT) -> Iterator[tuple[str, dict | None, dict[str, str]]]:
        """Walk verified designs newest first, marking unreadable or truncated revisions."""
        _identifier(revision)
        history = self._head(name)["history"]
        if revision not in history:
            raise FileNotFoundError(revision)
        revisions = history[history.index(revision):]

        def walk():
            for index, item in enumerate(revisions):
                if index >= limit:
                    yield item, None, {}
                    return
                try:
                    directory = self._project(name) / "revisions" / _identifier(item)
                    manifest = _read_json(directory / "manifest.json")
                    digests = manifest["digests"]
                    if not isinstance(digests, dict) or not all(
                        isinstance(digests.get(filename), str) for filename in SOURCE_FILES
                    ):
                        raise TypeError("invalid revision digests")
                    content = (directory / "design.json").read_bytes()
                    if hashlib.sha256(content).hexdigest() != digests["design.json"]:
                        raise ValueError("revision design has changed")
                    design = json.loads(content)
                    if not isinstance(design, dict):
                        raise TypeError("invalid revision")
                except (OSError, ValueError, KeyError, TypeError, RecursionError, UnicodeError):
                    yield item, None, {}
                    continue
                yield item, design, digests

        return walk()

    def _source_revision(self, name, revision):
        _identifier(revision)
        head = self._head(name)
        if revision not in head["history"]:
            raise FileNotFoundError(revision)
        return self._revision(name, revision)

    def job_dir(self, name: str, id: str) -> Path:
        _identifier(id)
        self._head(name)
        return self._project(name) / "jobs" / id

    @contextmanager
    def firmware_write(self, name: str, expected: str, capability: str):
        """Serialize a firmware mutation with changes to the project head."""
        if capability not in {"write", "run", "share"}:
            raise ValueError("invalid firmware capability")
        with self._lock(name):
            if self._head(name)["revision"] != expected:
                raise RevisionConflict("revision conflict")
            directory, _ = self._revision(name, expected)
            yield _read_json(directory / "design.json")

    @contextmanager
    def release_read(self, name: str, revision: str):
        with self._lock(name):
            if self._head(name)["revision"] != revision:
                raise RevisionConflict("revision conflict")
            directory, _ = self._revision(name, revision)
            yield _read_json(directory / "design.json")

    def evidence_dir(self, name: str) -> Path:
        self._head(name)
        return self._project(name) / "firmware-evidence"

    def system_notes_dir(self, owner: str | None = None) -> Path:
        return self.root / "system-notes" / ("workspace" if owner is None else _identifier(owner))

    def notes_dir(self, name: str) -> Path:
        self._head(name)
        return self._project(name) / "notes"

    @contextmanager
    def notes_write(self, name: str, *, removing: str | None = None):
        head = self._head(name)
        yield self._project(name) / "notes", head["revision"]

    def diagnostic_suites_dir(self, name: str) -> Path:
        self._head(name)
        return self._project(name) / "diagnostic-suites"

    @contextmanager
    def diagnostic_suite_write(self, name: str, revision: str):
        _slug(name)
        _identifier(revision)
        with self._lock(name):
            directory, _ = self._revision(name, revision)
            yield self._project(name) / "diagnostic-suites", _read_json(directory / "design.json")

    def pin_trace_dir(self, name: str) -> Path:
        self._head(name)
        return self._project(name) / "pin-traces"

    def observation_dir(self, name: str) -> Path:
        self._head(name)
        return self._project(name) / "firmware-observations"

    def _publish(self, name, expected, populate, *, validate_current=True, attribution=None,
                 allow_settlement=True, board_tests=None):
        with self._lock(name):
            try:
                head = self._head(name)
            except FileNotFoundError:
                if expected is not None:
                    raise
                head = None
            if head is not None:
                if expected != head["revision"]:
                    raise RevisionConflict("revision conflict")
                if validate_current:
                    self._revision(name, head["revision"])
            elif expected is not None:
                raise FileNotFoundError(name)

            revisions = self._project(name) / "revisions"
            revisions.mkdir(parents=True, exist_ok=True, mode=0o700)
            revision = uuid.uuid4().hex
            temporary = Path(tempfile.mkdtemp(prefix=".revision-", dir=revisions))
            try:
                findings = populate(temporary)
                pending = None
                if expected is not None:
                    candidate = _read_json(temporary / "design.json")
                    pending, findings, reopened = _release_coverage(
                        revisions / expected, candidate, findings, allow_settlement=allow_settlement,
                    )
                    if reopened:
                        (temporary / "design.json").write_text(json.dumps(candidate, indent=2) + "\n")
                digests = {
                    filename: hashlib.sha256((temporary / filename).read_bytes()).hexdigest()
                    for filename in SOURCE_FILES
                }
                manifest = {
                    "digests": digests, "findings": findings, "created_at": datetime.now(UTC).isoformat(),
                    **({"board_tests": board_tests} if board_tests else {}),
                }
                if pending is not None:
                    manifest["release_coverage"] = pending
                _write_json(temporary / "manifest.json", manifest)
                if attribution is not None:
                    with (temporary / "attribution.json").open("w", encoding="utf-8") as receipt:
                        json.dump(attribution, receipt, sort_keys=True)
                        receipt.flush()
                        os.fsync(receipt.fileno())
                    _sync_directory(temporary)
                temporary.rename(revisions / revision)
                if attribution is not None:
                    _sync_directory(revisions)
                history = [revision] + (head["history"] if head else [])
                created_at = head.get("created_at") if head else None
                created_at = dict(created_at) if isinstance(created_at, dict) else {}
                created_at[revision] = manifest["created_at"]
                fd, head_temp = tempfile.mkstemp(prefix=".head-", dir=self._project(name))
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as stream:
                        json.dump({"revision": revision, "history": history, "created_at": created_at}, stream)
                        if attribution is not None:
                            stream.flush()
                            os.fsync(stream.fileno())
                    os.replace(head_temp, self._project(name) / "head.json")
                    if attribution is not None:
                        _sync_directory(self._project(name))
                finally:
                    if os.path.exists(head_temp):
                        os.unlink(head_temp)
            finally:
                if temporary.exists():
                    shutil.rmtree(temporary)
            return self.inspect(name)

    def _earlier_no_connects(self, name, expected):
        """The pads earlier revisions listed as no-connects, newest first. Saved routing may have been stamped under one."""
        if expected is None:
            return
        history = self._head(name)["history"]
        revisions = [expected, *(revision for revision in history if revision != expected)]
        seen = set()
        for revision in revisions[:NO_CONNECT_HISTORY_LIMIT]:
            try:
                design = _read_json(self._project(name) / "revisions" / _identifier(revision) / "design.json")
                listing = frozenset((component["ref"], number) for component in design["components"]
                                    for number, net in component["pins"].items() if net == "")
            except (OSError, ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError):
                # History only proposes; a revision that cannot be read proposes nothing.
                continue
            if listing not in seen:
                seen.add(listing)
                yield listing

    def save(self, design: dict, expected: str | None, *, attribution: dict | None = None,
             checked_route: dict[str, str] | None = None) -> dict:
        if not isinstance(design, dict):
            raise ValueError("design must be an object")  # noqa: TRY004 - invalid project input
        name = _slug(design.get("name"))
        if expected is not None:
            _identifier(expected)

        tests = {}

        def generate(destination):
            from tracecad.engine import generate as generate_design
            from tracecad.engineering import keep_model_rules

            candidate = design
            if expected is not None:
                try:
                    previous_design = _read_json(destination.parent / expected / "design.json")
                except (OSError, ValueError, TypeError, RecursionError):
                    previous_design = None
                candidate = keep_model_rules(candidate, previous_design)
                if candidate.get("evidence"):
                    candidate = _reopen_reviews(candidate, destination.parent / expected)
            if checked_route is None or candidate.get("routing") is None:
                findings = generate_design(candidate, destination, self._earlier_no_connects(name, expected))
            else:
                from tracecad.engine import generate_route_candidate

                findings = generate_route_candidate(candidate, candidate["routing"], destination)
            # Review status can reopen in design.json; KiCad must see exactly the checked native files.
            if checked_route is not None and (
                any(item["severity"] == "error" for item in findings) or any(
                    hashlib.sha256((destination / filename).read_bytes()).hexdigest() != checked_route[filename]
                    for filename in SOURCE_FILES if filename != "design.json"
                )
            ):
                raise RevisionConflict("candidate sources changed; run pcb_route_check again")
            if expected is not None and previous_design and (previous_design.get("evidence") or candidate.get("evidence")):
                from . import first_article

                previous, manifest = self._revision(name, expected)
                tests.update(first_article.board_tests(self._project(name) / "jobs", expected, manifest))
                digests = {name: hashlib.sha256((destination / name).read_bytes()).hexdigest()
                           for name in SOURCE_FILES if name != "design.json"}
                source_changed = any(value != manifest["digests"][key] for key, value in digests.items())
                current = _read_json(destination / "design.json")
                reopened = (_reopen_reviews(current, previous, source_changed=True) if source_changed
                            else {**current, "evidence": [dict(item) for item in current["evidence"]]})
                reopened = _retire_pad_spacing(reopened, design, previous, manifest["findings"], findings)
                first_article.require_measurement_outcomes(
                    previous_design, reopened, tests,
                    previous_board=first_article.hardware_id(previous_design, manifest["digests"]),
                    current_board=first_article.hardware_id(current, digests),
                )
                if reopened != current:
                    from tracecad.engine import review_findings

                    for finding in review_findings(current):
                        findings.remove(finding)
                    findings.extend(review_findings(reopened))
                    (destination / "design.json").write_text(json.dumps(reopened, indent=2) + "\n")
            return findings

        return self._publish(name, expected, generate, attribution=attribution, board_tests=tests)

    def restore(self, name: str, revision: str, expected: str, *, attribution: dict | None = None) -> dict:
        _slug(name)
        _identifier(revision)
        _identifier(expected)

        tests = {}

        def copy_revision(destination):
            from . import first_article

            source, manifest = self._source_revision(name, revision)
            tests.update(manifest.get("board_tests", {}))
            try:
                previous = _read_json(destination.parent / expected / "design.json")
            except (OSError, ValueError, RecursionError):
                # Recovery from an unreadable head is itself a supported restore operation.
                previous = None
            if isinstance(previous, dict) and previous.get("evidence"):
                prior = _read_json(destination.parent / expected / "manifest.json")
                tests.update(first_article.board_tests(self._project(name) / "jobs", expected, prior))
                restored = _read_json(source / "design.json")
                first_article.require_measurement_outcomes(
                    previous, restored, tests, restoring=True,
                    previous_board=first_article.hardware_id(previous, prior["digests"]),
                    current_board=first_article.hardware_id(restored, manifest["digests"]),
                )
            for filename in SOURCE_FILES:
                shutil.copyfile(source / filename, destination / filename)
            return manifest["findings"]

        return self._publish(name, expected, copy_revision, validate_current=False, attribution=attribution,
                             allow_settlement=False, board_tests=tests)
