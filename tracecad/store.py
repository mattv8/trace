"""Immutable project revisions backed by the local filesystem."""

import fcntl
import hashlib
import json
import os
import re
import shutil
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

SOURCE_FILES = ("design.json", "board.kicad_pro", "board.kicad_sch", "board.kicad_pcb")
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
IDENTIFIER = re.compile(r"[0-9a-f]{32}\Z")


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


def _reopen_reviews(design: dict, previous: Path, *, source_changed=False) -> dict:
    from .engine import Design
    from .engineering import ASSUMPTION_EVIDENCE, CONTACTS_EVIDENCE_ID

    current = Design.model_validate(design).model_dump(mode="json", exclude_none=True)
    prior = _read_json(previous / "design.json")
    if source_changed or any(current.get(key) != prior.get(key) for key in current.keys() | prior.keys() if key != "evidence"):
        for entry in current["evidence"]:
            if (
                entry["id"] in {"engineering-review", "pin-review"}
                or (entry["id"] in ASSUMPTION_EVIDENCE and entry["id"] != CONTACTS_EVIDENCE_ID)
                or entry["id"].startswith(("pcbway-", "overhang-"))
            ):
                entry["status"] = "open"
    return current


def _write_json(path, value):
    path.write_text(json.dumps(value, sort_keys=True), encoding="utf-8")


class Store:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)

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
                result.append({"name": path.name, "revision": self._head(path.name)["revision"]})
        return result

    def inspect(self, name: str, revision: str | None = None) -> dict:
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
                if revision is None or job.get("revision") == selected:
                    jobs.append((job, directory.stat().st_mtime_ns))
        jobs.sort(key=lambda item: (item[0].get("created_at", ""), item[1]), reverse=True)
        return {
            "name": name, "revision": selected, "design": _read_json(path / "design.json"),
            "findings": manifest["findings"], "history": head["history"],
            "jobs": [job for job, _ in jobs],
        }

    def source(self, name: str, revision: str) -> Path:
        _identifier(revision)
        head = self._head(name)
        if revision not in head["history"]:
            raise FileNotFoundError(revision)
        return self._revision(name, revision)[0]

    def job_dir(self, name: str, id: str) -> Path:
        _identifier(id)
        self._head(name)
        return self._project(name) / "jobs" / id

    def evidence_dir(self, name: str) -> Path:
        self._head(name)
        return self._project(name) / "firmware-evidence"

    def pin_trace_dir(self, name: str) -> Path:
        self._head(name)
        return self._project(name) / "pin-traces"

    def _publish(self, name, expected, populate, *, validate_current=True):
        with self._lock(name):
            try:
                head = self._head(name)
            except FileNotFoundError:
                if expected is not None:
                    raise
                head = None
            if head is not None:
                if expected != head["revision"]:
                    raise RuntimeError("revision conflict")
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
                digests = {
                    filename: hashlib.sha256((temporary / filename).read_bytes()).hexdigest()
                    for filename in SOURCE_FILES
                }
                _write_json(temporary / "manifest.json", {"digests": digests, "findings": findings})
                temporary.rename(revisions / revision)
                history = [revision] + (head["history"] if head else [])
                fd, head_temp = tempfile.mkstemp(prefix=".head-", dir=self._project(name))
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as stream:
                        json.dump({"revision": revision, "history": history}, stream)
                    os.replace(head_temp, self._project(name) / "head.json")
                finally:
                    if os.path.exists(head_temp):
                        os.unlink(head_temp)
            finally:
                if temporary.exists():
                    shutil.rmtree(temporary)
            return self.inspect(name)

    def save(self, design: dict, expected: str | None) -> dict:
        if not isinstance(design, dict):
            raise ValueError("design must be an object")  # noqa: TRY004 - invalid project input
        name = _slug(design.get("name"))
        if expected is not None:
            _identifier(expected)

        def generate(destination):
            from tracecad.engine import generate as generate_design

            candidate = design
            if expected is not None and design.get("evidence"):
                candidate = _reopen_reviews(design, destination.parent / expected)
            findings = generate_design(candidate, destination)
            if expected is not None and candidate.get("evidence"):
                previous, manifest = self._revision(name, expected)
                source_changed = any(
                    hashlib.sha256((destination / filename).read_bytes()).hexdigest()
                    != manifest["digests"][filename]
                    for filename in SOURCE_FILES if filename != "design.json"
                )
                if source_changed:
                    current = _read_json(destination / "design.json")
                    reopened = _reopen_reviews(current, previous, source_changed=True)
                    if reopened != current:
                        from tracecad.engine import review_findings

                        for finding in review_findings(current):
                            findings.remove(finding)
                        findings.extend(review_findings(reopened))
                        (destination / "design.json").write_text(json.dumps(reopened, indent=2) + "\n")
            return findings

        return self._publish(name, expected, generate)

    def restore(self, name: str, revision: str, expected: str) -> dict:
        _slug(name)
        _identifier(revision)
        _identifier(expected)

        def copy_revision(destination):
            source = self.source(name, revision)
            _, manifest = self._revision(name, revision)
            for filename in SOURCE_FILES:
                shutil.copyfile(source / filename, destination / filename)
            return manifest["findings"]

        return self._publish(name, expected, copy_revision, validate_current=False)
