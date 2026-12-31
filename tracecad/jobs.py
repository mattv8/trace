"""Persistent, locally locked queue for isolated KiCad jobs."""

import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from . import field_store, first_article, worker
from .fabrication import (
    CHECKLIST,
    FIRST_ARTICLE_SUBMISSION,
    REQUIRED_STEPS,
    REVIEW_ARCHIVE,
    SUBMISSION,
    target_of,
)
from .manufacturing import (
    _digest,
    step_cleared,
    verify_first_article,
)
from .worker import KICAD_LOCK, MAX_FILE_BYTES, run_job

logger = logging.getLogger(__name__)


def _contention_probe(probe, fallback):
    try:
        return probe()
    except Exception:  # noqa: BLE001 - diagnostics must never stop the job
        return fallback


KINDS = {"preview", "checks", "manufacturing"}
SUBMISSIONS = {SUBMISSION, FIRST_ARTICLE_SUBMISSION}
SOURCE_FILES = ("design.json", "board.kicad_pro", "board.kicad_sch", "board.kicad_pcb")
OUTPUT_FILES = {
    "simulation.json", "firmware-qualification.json", CHECKLIST, *SUBMISSIONS,
    "erc.json", "drc.json", "parity.json", "schematic.svg", "pcb.svg", "board.kicad_pcb",
    "top.png", "iso.png", "board.glb", "position.csv", "bom.csv", "assembly.pdf",
    "board.step", "manifest.json", REVIEW_ARCHIVE, "board.drl",
    "board-PTH.drl", "board-NPTH.drl",
} | {f"board-{layer}.gbr" for layer in (
    "F_Cu", "B_Cu", "F_Mask", "B_Mask", "F_Silkscreen", "B_Silkscreen",
    "F_Paste", "B_Paste", "Edge_Cuts", *(f"In{i}_Cu" for i in range(1, 31)),
)} | {f"board-{layer}.{extension}" for layer, extension in (
    ("F_Cu", "gtl"), ("B_Cu", "gbl"), ("F_Mask", "gts"), ("B_Mask", "gbs"),
    ("F_Silkscreen", "gto"), ("B_Silkscreen", "gbo"), ("F_Paste", "gtp"),
    ("B_Paste", "gbp"), ("Edge_Cuts", "gm1"),
    *((f"In{i}_Cu", f"g{i}") for i in range(1, 31)),
)} | {f"pcb-{layer}.svg" for layer in (
    "F_Cu", "B_Cu", "F_Silkscreen", "B_Silkscreen", "F_Mask", "B_Mask", "F_Paste", "B_Paste",
    "F_Courtyard", "B_Courtyard", "F_Fab", "B_Fab", "Edge_Cuts", *(f"In{i}_Cu" for i in range(1, 31)),
)} | {f"pcb-{layer}-nofill.svg" for layer in ("F_Cu", "B_Cu", *(f"In{i}_Cu" for i in range(1, 31)))}
SERVABLE_FILES = frozenset(OUTPUT_FILES | set(SOURCE_FILES))
JOB_ID = re.compile(r"^[0-9a-f]{32}$")
PENDING_LIMIT = 8


def _complete_steps(gate: dict, revision: str) -> bool:
    steps = gate.get("steps")
    return (isinstance(steps, list) and len(steps) == len(REQUIRED_STEPS)
            and all(isinstance(step, dict) and step.get("revision") == revision
                    and step_cleared(step) and isinstance(step.get("id"), str) for step in steps)
            and {step["id"] for step in steps} == set(REQUIRED_STEPS))


@contextmanager
def _lock(path: Path, blocking: bool = True):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _write_job(path: Path, job: dict | list[dict]) -> None:
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(job, handle)
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _regular_file(path: Path) -> bool:
    try:
        return not path.is_symlink() and path.is_file() and path.stat().st_size <= MAX_FILE_BYTES
    except OSError:
        return False


def _hash_handle(handle) -> str:
    digest = hashlib.sha256()
    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def _firmware_binding(design: dict, revision: str, snapshot: dict) -> dict:
    from .firmware.qualification import digest, evaluate

    return {"revision": revision, "design_sha256": digest(design),
            "evaluation": evaluate(design, revision, snapshot), "snapshot": {"runs": snapshot["runs"]}}


def _requires_first_article(design: dict, proposed: dict) -> bool:
    """Whether only a first article can release this design; without operator approval it cannot be released at all."""
    from .sim.qualification import has_operator_approval

    if proposed["deferred"]:
        return True
    is_uncharacterized = any(item.endswith(": missing characterization") for item in proposed["exploratory"])
    return is_uncharacterized and has_operator_approval(design)


def _judged_today(project: dict) -> list[dict]:
    """Older sign-off revisions may have omitted checks now required for release."""
    from .engine import review_findings

    findings = project.get("findings", [])
    design = project.get("design")
    if not design:
        return findings
    review_codes = {"wiring_rule", "physical_only_evidence", "unverified_assumptions",
                    "no_validation_profile", "footprint_review", "failed_measurement"}
    native = [row for row in findings if row.get("code") not in review_codes
              and not str(row.get("code", "")).startswith("open_")]
    return native + review_findings({**design, "evidence": design.get("evidence") or []})


def _stamp_routed(routed: dict, revision: str) -> dict:
    """Name the revision of the job at each level where a reader may look at a routed-path measurement."""
    return {**routed, "revision": revision,
            "rules": [{**rule, "revision": revision} for rule in routed.get("rules", [])]}


def _stamp_findings(findings: list[dict], revision: str) -> list[dict]:
    return [{**finding, "routed_path": {**finding["routed_path"], "revision": revision}}
            if finding.get("code") == "routed_path" and isinstance(finding.get("routed_path"), dict) else finding
            for finding in findings]


def _advertised(job: dict) -> dict:
    """Name only files this release can serve; stored jobs may list archive names it no longer writes."""
    files = job.get("files")
    if not isinstance(files, list):
        return job
    return {**job, "files": [filename for filename in files if filename in SERVABLE_FILES]}


def _withdraw(job: dict, message: str) -> dict:
    job = _advertised(job)
    return {**job, "gate": {**job["gate"], "status": "blocked", "submission_files": [], "blockers": [{
        "step": "submission_package", "code": "stale", "message": message,
    }]}, "files": [filename for filename in job.get("files", []) if filename not in SUBMISSIONS]}


def _historical_sign_off(job: dict) -> dict:
    """Retain the owner's record, but never translate a blanket sign-off into a release."""
    job = _advertised(job)
    gate = job.get("gate")
    if not isinstance(gate, dict) or gate.get("status") not in ("needs_sign_off", "signed_off"):
        return job
    result = _withdraw(job, "Earlier owner sign-off. Run the package checks again for this release.")
    result["gate"]["steps"] = [{**step, "status": "unverified"} if step.get("status") == "open" else step
                               for step in gate.get("steps", [])]
    return result


def _identified(job: dict) -> bool:
    """Only complete string identities can participate in package ordering."""
    return all(isinstance(job.get(key), str) for key in ("id", "revision", "created_at"))


class Jobs:
    def __init__(self, store):
        self.store = store

    def _directory(self, name: str, job_id: str) -> Path:
        if not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id):
            raise ValueError("invalid job id")
        return self.store.job_dir(name, job_id)

    def _project_jobs(self, name: str) -> Path:
        return self._directory(name, "0" * 32).parent

    def preview_summary(self, name: str, revision: str) -> dict:
        root = self._project_jobs(name)
        pending, finished = ("queued", "running"), ("ready", "partial", "failed")
        try:
            previews = [job for job in self._jobs(root)
                        if job.get("kind") == "preview" and job.get("status") in pending + finished]
        except OSError:
            previews = []
        self._project_jobs(name)  # Raises if the project disappeared during the scan.
        previews.sort(key=lambda job: job.get("created_at") if isinstance(job.get("created_at"), str) else "",
                      reverse=True)
        head, older = [], []
        for job in previews:
            (head if job.get("revision") == revision else older).append(job)
        latest = head[0] if head else None
        if latest and latest["status"] in pending:
            state = "rendering"
        elif latest:
            files = latest.get("files")
            usable = isinstance(files, list) and any(
                filename in files and _regular_file(root / latest["id"] / "files" / filename)
                for filename in ("schematic.svg", "pcb.svg", "board.glb", "top.png")
            )
            findings = latest.get("findings")
            state = ("failed" if not usable or (latest.get("status") == "failed"
                     and (not isinstance(findings, list) or not findings)) else "current")
        else:
            state = "outdated" if previews else "missing"
        result = {"job_id": None, "revision": None, "file": None, "state": state}
        candidates = [latest] if state == "current" else head + older
        for job in candidates:
            if job["status"] not in finished or not isinstance(job.get("revision"), str):
                continue
            files = job.get("files")
            if not isinstance(files, list):
                continue
            for filename in ("iso.png", "schematic.svg"):
                if filename in files and _regular_file(root / job["id"] / "files" / filename):
                    return {**result, "job_id": job["id"], "revision": job["revision"], "file": filename}
        return result

    def _revision(self, name: str, revision: str) -> Path:
        if not isinstance(revision, str) or not JOB_ID.fullmatch(revision):
            raise ValueError("invalid revision")
        if self.store.inspect(name, revision).get("revision") != revision:
            raise ValueError("revision mismatch")
        return self.store.source(name, revision)

    def first_article_review(self, name: str, revision: str | None = None) -> dict:
        from .identity.context import current
        from .identity.policy import authorize

        project = self.store.inspect(name, revision)
        selected = project["revision"]
        proposed = first_article.proposal(project["design"], selected, self._firmware(name, selected))
        approval = first_article.approved(self._project_jobs(name), proposed)
        principal = current()
        can_approve = False
        if (principal and principal.source == "web" and principal.session_id
                and selected == project["history"][0] and hasattr(self.store, "first_article_review")):
            can_approve = authorize(name, "read") == "owner"
        return {"approved_by": None, "approved_at": None, **(approval or proposed), "can_approve": can_approve,
                "requires_first_article": _requires_first_article(project["design"], proposed)}

    def approve_first_article(self, name: str, expected: str, fingerprint: str) -> dict:
        from .firmware.service import ledger_for
        from .identity.scoped_store import ScopedStore

        if not isinstance(self.store, ScopedStore):
            raise PermissionError("An authenticated owner session is required")
        root = self._project_jobs(name)
        ledger = ledger_for(self.store, name)
        with (
            _lock(root / ".queue.lock"),
            self.store.first_article_review(name, expected, fingerprint) as (design, signer, record_approval),
            ledger.frozen(expected) as snapshot,
        ):
            proposed = first_article.proposal(design, expected, _firmware_binding(design, expected, snapshot))
            if proposed["fingerprint"] != fingerprint:
                raise RuntimeError("First-article evidence changed")
            existing = first_article.approved(root, proposed)
            if existing:
                return {**existing, "can_approve": True}
            record = {**proposed, "approved_by": signer, "approved_at": datetime.now(UTC).isoformat()}
            record_approval()
            _write_job(root / ".first-article.json", record)
        return {**record, "can_approve": True}

    def submit(self, name: str, revision: str, kind: str, *, release: str = "production") -> dict:
        if not isinstance(kind, str) or kind not in KINDS:
            raise ValueError("invalid job kind")
        if release not in ("production", "first_article") or (release == "first_article" and kind != "manufacturing"):
            raise ValueError("invalid release")
        return self._submit(name, revision, kind, release=release)

    def retry_transient(self, name: str, job_id: str) -> dict:
        try:
            try:
                job = self.get(name, job_id)
            except FileNotFoundError:
                raise ValueError("job does not exist") from None
            termination = job.get("termination")
            if job.get("status") != "failed" or not isinstance(termination, dict) or termination.get("transient") is not True:
                raise ValueError("job is not a transient failure")
            if job["kind"] == "route_candidate":
                return self._submit(name, job["revision"], "route_candidate", self._directory(name, job_id) / "candidate",
                                    changes=job.get("changes"), generation_findings=job.get("generation_findings"),
                                    expected_digests=job.get("source_digests") or {})
            return self.submit(name, job["revision"], job["kind"], release=job.get("release", "production"))
        except OSError as exc:
            logger.debug("retry_transient %s %s", job_id, type(exc).__name__)
            raise ValueError("Retry failed due to a storage error") from None

    def candidates(self, name: str, revision: str) -> list[dict]:
        """Unpublished proposals are never included with the revision's own checks."""
        self._revision(name, revision)
        proposals = [job for job in self._jobs(self._project_jobs(name))
                     if job.get("kind") == "route_candidate" and job.get("revision") == revision and "changes" in job]
        result = []
        for job in sorted(proposals, key=lambda job: job["created_at"], reverse=True)[:8]:
            row = {key: job[key] for key in ("id", "revision", "status", "changes")}
            if "termination" in job:
                row["termination"] = job["termination"]
            row["findings"] = [*job.get("generation_findings", []), *job["findings"]]
            result.append(row)
        return result

    def submit_route_candidate(self, name: str, revision: str, source: Path, *, changes: dict | None = None,
                               generation_findings: list[dict] | None = None) -> dict:
        return self._submit(name, revision, "route_candidate", source, changes=changes, generation_findings=generation_findings)

    def _submit(self, name: str, revision: str, kind: str, source: Path | None = None, *,
                release: str = "production", changes: dict | None = None,
                generation_findings: list[dict] | None = None, expected_digests: dict | None = None) -> dict:
        from .identity.accounting import submit_job
        from .release_decisions import cancel_reservation, pending_bypass, reserve

        self._revision(name, revision)
        root = self._project_jobs(name)
        with _lock(root / ".queue.lock"):
            pending = sum(job.get("status") in {"queued", "running"} for job in self._jobs(root))
            if pending >= PENDING_LIMIT:
                raise RuntimeError(f"too many pending jobs: at most {PENDING_LIMIT} per project; wait until one finishes")
            job_id = uuid.uuid4().hex
            directory = self._directory(name, job_id)
            job = {"id": job_id, "revision": revision, "kind": kind,
                   "status": "queued", "findings": [], "files": [],
                   "created_at": datetime.now(UTC).isoformat()}
            if changes is not None:
                job["changes"] = changes
                job["generation_findings"] = generation_findings or []
            if release == "first_article":
                project = self.store.inspect(name)
                proposed = first_article.proposal(project["design"], revision, self._firmware(name, revision))
                approval = first_article.approved(root, proposed)
                if revision != project["revision"] or not approval:
                    raise RuntimeError("First-article approval is missing or stale")
                job.update(release=release, first_article=approval)
            claim = None
            if kind == "manufacturing" and release == "production" and pending_bypass(root, revision):
                claim = (self.store.inspect(name, revision)["design"], self._firmware(name, revision))
            created = False
            try:
                with submit_job(self.store, name, job):
                    directory.mkdir(mode=0o700, parents=True)
                    created = True
                    if source is not None:
                        candidate = directory / "candidate"
                        candidate.mkdir(mode=0o700)
                        for filename in SOURCE_FILES:
                            original = source / filename
                            if not _regular_file(original):
                                raise ValueError(f"invalid source file: {filename}")
                            shutil.copyfile(original, candidate / filename)
                        job["source_digests"] = {
                            filename: _digest(candidate / filename) for filename in SOURCE_FILES
                        }
                        if expected_digests is not None and job["source_digests"] != expected_digests:
                            raise ValueError("route candidate inputs changed")
                    if claim:
                        reserve(root, claim[0], revision, claim[1], job_id)
                    _write_job(directory / "job.json", job)
            except BaseException:
                if created:
                    shutil.rmtree(directory)
                    if claim:
                        cancel_reservation(root, revision, job_id)
                raise
            return job

    def checked_route(self, name: str, revision: str, job_id: str) -> tuple[dict, dict]:
        try:
            job = self.get(name, job_id)
            if (job.get("kind") != "route_candidate" or job.get("revision") != revision
                    or job.get("status") != "ready" or not isinstance(job.get("findings"), list)
                    or any(not isinstance(f, dict) or f.get("severity") == "error" for f in job["findings"])):
                raise ValueError("route candidate is not checked")
            self._revision(name, revision)
            source = self._directory(name, job_id) / "candidate"
            digests = job.get("source_digests")
            if not isinstance(digests, dict) or set(digests) != set(SOURCE_FILES):
                raise ValueError("route candidate inputs changed")
            contents = {}
            for filename in SOURCE_FILES:
                path = source / filename
                if not _regular_file(path):
                    raise ValueError("route candidate inputs changed")
                contents[filename] = path.read_bytes()
                if hashlib.sha256(contents[filename]).hexdigest() != digests[filename]:
                    raise ValueError("route candidate inputs changed")
            design = json.loads(contents["design.json"])
            if not isinstance(design, dict):
                raise TypeError("invalid candidate design")
            return design, digests
        except (OSError, TypeError, KeyError) as exc:
            raise ValueError("route candidate is unavailable") from exc

    def _jobs(self, root: Path):
        if not root.exists():
            return
        for directory in sorted(root.iterdir()):
            if not JOB_ID.fullmatch(directory.name) or not directory.is_dir() or directory.is_symlink():
                continue
            path = directory / "job.json"
            if path.is_symlink():
                continue
            try:
                job = json.loads(path.read_text())
                if isinstance(job, dict) and job.get("id") == directory.name:
                    yield job
            except (OSError, ValueError, RecursionError):
                continue

    def refreshed(self, project: dict) -> dict:
        """Inspect returns stored jobs; get detects packages superseded or invalidated by changed evidence.

        Refresh eligible packages and leave all other jobs as they are.
        """
        if "jobs" not in project:
            return dict(project)
        latest = {}
        for job in project["jobs"]:
            if job.get("kind") == "manufacturing" and _identified(job):
                revision, created = job["revision"], job["created_at"]
                if revision not in latest or created > latest[revision][0]:
                    latest[revision] = (created, {job["id"]})
                elif created == latest[revision][0]:
                    latest[revision][1].add(job["id"])
        history = project.get("history") or []
        result = []
        for job in project["jobs"]:
            if not isinstance(job.get("gate"), dict) or job["gate"].get("status") != "eligible":
                result.append(_historical_sign_off(job))
                continue
            if not _identified(job):
                result.append(_withdraw(job, "Qualification evidence changed or is unavailable."))
                continue
            newest = latest.get(job["revision"])
            if (history and job["revision"] != history[0]) or (newest is not None and newest[1] != {job["id"]}):
                result.append(_withdraw(job, "A newer revision or manufacturing attempt supersedes this package."))
            else:
                result.append(self.get(project["name"], job["id"]))
        return {**project, "jobs": result}

    def get(self, name: str, job_id: str) -> dict:
        directory = self._directory(name, job_id)
        job = json.loads((directory / "job.json").read_text())
        if not isinstance(job, dict) or job.get("id") != job_id:
            raise ValueError("invalid job metadata")
        gate = job.get("gate")
        if isinstance(gate, dict) and gate.get("status") == "eligible":
            newer = any(other.get("kind") == "manufacturing" and other.get("revision") == job["revision"]
                        and other["id"] != job_id and isinstance(other.get("created_at"), str)
                        and other["created_at"] >= job["created_at"]
                        for other in self._jobs(directory.parent))
            try:
                from .fabrication import _simulation_reasons
                from .manufacturing import _has_native_reports, _native_checks

                current = self._firmware(name, job["revision"])
                design = self.store.inspect(name, job["revision"])["design"]
                evidence_stale = (not _complete_steps(gate, job["revision"])
                                  or gate.get("fabrication") != target_of(design)
                                  or not self._current_evidence(directory, job, design, current))
                files_dir = directory / "files"
                if _has_native_reports(files_dir) and _native_checks(files_dir, [])["state"] == "unknown":
                    raise FileNotFoundError(FIRST_ARTICLE_SUBMISSION if job.get("release") == "first_article" else SUBMISSION)
                if job.get("release") == "first_article":
                    self._verify_approval(directory, job, design, current)
                    if design.get("simulation_spec") is not None:
                        report = self._read_general_report(directory, gate, FIRST_ARTICLE_SUBMISSION)
                        if _simulation_reasons(directory / "files", design, job["revision"], report,
                                               first_article=True):
                            raise FileNotFoundError(FIRST_ARTICLE_SUBMISSION)
                    else:
                        self._verify_model_gate(directory, design, job["revision"], gate)
                elif gate.get("release", "production") != "production":
                    raise FileNotFoundError(SUBMISSION)
                elif design.get("simulation_spec") is not None:
                    report = self._read_general_report(directory, gate, SUBMISSION)
                    if _simulation_reasons(directory / "files", design, job["revision"], report):
                        raise FileNotFoundError(SUBMISSION)
                else:
                    self._verify_model_gate(directory, design, job["revision"], gate)
            except Exception:  # noqa: BLE001 - unavailable evidence must invalidate the package
                evidence_stale = True
            if newer or self.store.inspect(name)["revision"] != job["revision"] or evidence_stale:
                return _withdraw(job, "Qualification evidence changed or is unavailable." if evidence_stale else
                                 "A newer revision or manufacturing attempt supersedes this package.")
        return _historical_sign_off(job)

    def is_pending(self) -> bool:
        """Whether a preview, check or manufacturing job of any project waits or runs."""
        return any(job.get("status") in {"queued", "running"}
                   for project in self.store.list() for job in self._jobs(self._project_jobs(project["name"])))

    def filled_board(self, name: str, revision: str) -> Path | None:
        """The board that a finished job of this revision published with its zones filled."""
        source = self.store.source(name, revision) / "board.kicad_pcb"
        for job in self._jobs(self._project_jobs(name)):
            path = self._directory(name, job["id"]) / "files" / source.name
            if (job.get("kind") == "route_candidate" or job.get("revision") != revision
                    or job.get("status") not in {"ready", "partial", "failed"}
                    or source.name not in job.get("files", []) or not _regular_file(path)):
                continue
            # A job whose zones were not filled publishes its copy of the source.
            if path.read_bytes() != source.read_bytes():
                return path
        return None

    def _firmware(self, name: str, revision: str) -> dict:
        from .firmware.service import Lab, ledger_for

        design = self.store.inspect(name, revision)["design"]
        evaluation = Lab(self.store, "local").qualification(name, revision)
        snapshot = ledger_for(self.store, name).snapshot(revision)
        binding = _firmware_binding(design, revision, snapshot)
        if binding["evaluation"] != evaluation:
            raise ValueError("firmware qualification changed during evaluation")
        return binding

    @staticmethod
    def _current_evidence(directory: Path, job: dict, design: dict, firmware: dict) -> bool:
        """Recompute the live decision set, including any bypass reserved for this job alone."""
        from .fabrication import _firmware_reasons
        from .manufacturing import _native_checks, decision_reasons
        from .release_decisions import view

        gate = job["gate"]
        if gate.get("firmware_binding") != firmware or gate.get("firmware") != firmware.get("evaluation"):
            return False
        revision = job["revision"]
        if job.get("release") == "first_article":
            return not _firmware_reasons(design, revision, firmware)
        decisions = view(directory.parent, design, revision, firmware, job_id=job["id"])
        if "release_decisions" in gate:
            if gate["release_decisions"] != decisions or _native_checks(directory / "files", [])["state"] != "clean":
                return False
        elif decisions["items"] or decisions["history"]:
            return False
        return not (decision_reasons(decisions) or _firmware_reasons(design, revision, firmware, decisions=decisions))

    def file(self, name: str, job_id: str, filename: str) -> Path:
        """Return an artifact path; serving the submission must use open_submission."""
        if filename in SUBMISSIONS:
            with self.open_submission(name, job_id, filename):
                return self._directory(name, job_id) / "files" / filename
        if not isinstance(filename, str) or filename not in SERVABLE_FILES:
            raise ValueError("invalid filename")
        job = self.get(name, job_id)
        if filename not in job.get("files", []):
            raise FileNotFoundError(filename)
        path = self._directory(name, job_id) / "files" / filename
        if not _regular_file(path):
            raise FileNotFoundError(filename)
        return path

    def open_submission(self, name: str, job_id: str, filename: str = SUBMISSION):
        """Open an authorized submission; published job files are never written in place."""
        from .firmware.service import ledger_for

        if filename not in SUBMISSIONS:
            raise FileNotFoundError(filename)
        prototype = filename == FIRST_ARTICLE_SUBMISSION
        release = "first_article" if prototype else "production"
        directory = self._directory(name, job_id)
        try:
            job = json.loads((directory / "job.json").read_text())
        except (OSError, ValueError):
            raise FileNotFoundError(filename) from None
        if not isinstance(job, dict) or not isinstance(job.get("gate"), dict):
            raise FileNotFoundError(filename)
        gate = job["gate"]
        revision = job.get("revision")
        if (not isinstance(revision, str) or not JOB_ID.fullmatch(revision)
                or job.get("release", "production") != release or gate.get("release", "production") != release
                or job.get("id") != job_id or filename not in job.get("files", [])
                or job.get("kind") != "manufacturing" or job.get("status") != "ready"
                or gate.get("job_id") != job_id or gate.get("status") != "eligible"
                or gate.get("revision") != revision or not _complete_steps(gate, revision)
                or gate.get("blockers") != [] or gate.get("submission_files") != [filename]):
            raise FileNotFoundError(filename)
        path = directory / "files" / filename
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            raise FileNotFoundError(filename) from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
                raise OSError("invalid archive")
            handle = os.fdopen(fd, "rb")
        except OSError:
            os.close(fd)
            raise FileNotFoundError(filename) from None
        except BaseException:
            os.close(fd)
            raise
        try:
            archive_digest = _hash_handle(handle)
            if gate.get("submission_sha256") != archive_digest:
                raise FileNotFoundError(filename)
            design = self.store.inspect(name, revision).get("design", {})
            if prototype and design.get("simulation_spec") is not None:
                from .sim.qualification import recheck_first_article
                if recheck_first_article(design):
                    raise FileNotFoundError(filename)
            elif design.get("simulation_spec") is not None:
                self._verify_general_gate(name, job_id, job, design, gate, filename)
            ledger = ledger_for(self.store, name)
            with (_lock(directory.parent / ".queue.lock"),
                  self.store.release_read(name, revision) as design,
                  ledger.frozen(revision) as snapshot):
                from .manufacturing import _has_native_reports, _native_checks

                files_dir = directory / "files"
                if _has_native_reports(files_dir) and _native_checks(files_dir, [])["state"] == "unknown":
                    raise FileNotFoundError(filename)
                if gate.get("fabrication") != target_of(design):
                    raise FileNotFoundError(filename)
                if not prototype:
                    self._verify_model_gate(directory, design, revision, gate)
                newer = any(other.get("kind") == "manufacturing" and other.get("revision") == revision
                            and other["id"] != job_id and other["created_at"] >= job["created_at"]
                            for other in self._jobs(directory.parent))
                current = _firmware_binding(design, revision, snapshot)
                if prototype:
                    self._verify_approval(directory, job, design, current)
                    try:
                        verify_first_article(directory / "files", design, revision, gate, archive_digest=archive_digest)
                    except ValueError:
                        raise FileNotFoundError(filename) from None
                if newer or not self._current_evidence(directory, job, design, current):
                    raise FileNotFoundError(filename)
            handle.seek(0)
            return handle
        except (OSError, sqlite3.DatabaseError, json.JSONDecodeError):
            handle.close()
            raise FileNotFoundError(filename) from None
        except RuntimeError as error:
            handle.close()
            if str(error) == "revision conflict":
                raise FileNotFoundError(filename) from None
            raise
        except ValueError as error:
            handle.close()
            if str(error) in {"revision source is missing", "revision source has changed"}:
                raise FileNotFoundError(filename) from None
            raise
        except BaseException:
            handle.close()
            raise

    def _verify_approval(self, directory: Path, job: dict, design: dict, firmware: dict) -> None:
        revision, gate = job["revision"], job["gate"]
        proposed = first_article.proposal(design, revision, firmware)
        approval = first_article.approved(directory.parent, proposed)
        if (not approval or job.get("first_article") != approval or gate.get("first_article") != approval
                or gate.get("release") != "first_article" or gate.get("exploratory") != proposed["exploratory"]):
            raise FileNotFoundError(FIRST_ARTICLE_SUBMISSION)

    def _verify_model_gate(self, directory: Path, design: dict, revision: str, gate: dict) -> None:
        from . import lab
        from .fabrication import _read_json, _simulation_reasons

        if design.get("simulation_spec") is not None:
            return
        report_path = directory / "files" / "simulation.json"
        report = _read_json(report_path, reject_duplicates=True)
        try:
            model = lab.model_for(design)
        except (KeyError, TypeError, ValueError):
            model = None
        profile = (report or {}).get("profile")
        report_model = lab.model_named(profile) if isinstance(profile, str) else None
        if ((model is None or model.export is None)
                and (report_model is None or report_model.export is None)):
            return
        if (not _regular_file(report_path) or gate.get("simulation_sha256") != _digest(report_path)
                or _simulation_reasons(report_path.parent, design, revision)):
            raise FileNotFoundError(SUBMISSION)

    def _verify_general_gate(self, name: str, job_id: str, job: dict, design: dict, gate: dict,
                             filename: str) -> None:
        """Download-time check of a general design against the current policy and archived report."""
        from .fabrication import _simulation_reasons
        from .sim.qualification import recheck

        directory = self._directory(name, job_id)
        report = self._read_general_report(directory, gate, filename)
        # Recompile before locking the latest design, firmware and decisions for the final check.
        if recheck(design) or _simulation_reasons(directory / "files", design, job["revision"], report):
            raise FileNotFoundError(filename)

    def _read_general_report(self, directory: Path, gate: dict, filename: str) -> dict:
        report_path = directory / "files" / "simulation.json"
        if not _regular_file(report_path) or gate.get("simulation_sha256") != _digest(report_path):
            raise FileNotFoundError(filename)
        try:
            return json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise FileNotFoundError(filename) from None

    def run_once(self) -> bool:
        for project in self.store.list():
            name = project["name"]
            root = self._project_jobs(name)
            for candidate in self._jobs(root):
                if candidate.get("status") not in {"queued", "running"}:
                    continue
                directory = self._directory(name, candidate["id"])
                with _lock(directory / ".worker.lock", blocking=False) as acquired:
                    if not acquired:
                        continue
                    job = self.get(name, candidate["id"])
                    if job.get("status") not in {"queued", "running"}:
                        continue
                    self._run(name, directory, job)
                    return True
        return False

    def _publish(self, name: str, directory: Path, job: dict) -> None:
        """No withdrawal may slip between the final evidence check and publication."""
        from .firmware.service import ledger_for

        if job.get("gate", {}).get("status") != "eligible" or job.get("release") == "first_article":
            _write_job(directory / "job.json", job)
            return
        revision = job["revision"]
        try:
            ledger = ledger_for(self.store, name)
            with (_lock(directory.parent / ".queue.lock"),
                  self.store.release_read(name, revision) as design,
                  ledger.frozen(revision) as snapshot):
                current = _firmware_binding(design, revision, snapshot)
                if self._current_evidence(directory, job, design, current):
                    _write_job(directory / "job.json", job)
                    return
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            logger.warning("Release inputs unavailable for job %s", job["id"], exc_info=True)
        (directory / "files" / SUBMISSION).unlink(missing_ok=True)
        job.update(_withdraw(job, "Release inputs changed during the build. Recheck the package."))
        job["status"] = "partial"
        _write_job(directory / "job.json", job)

    def _run(self, name: str, directory: Path, job: dict) -> None:
        started = time.monotonic()
        logger.info("Job %s started: project=%s kind=%s", job["id"], name, job["kind"])
        error_type = None
        job.update(status="running", findings=[], files=[], started_at=int(time.time()))
        job.pop("finished_at", None)
        job.pop("duration_ms", None)
        job.pop("gate", None)
        job.pop("routed_paths", None)
        job.pop("termination", None)
        _write_job(directory / "job.json", job)
        try:
            if job["kind"] not in KINDS | {"route_candidate"}:
                raise ValueError("invalid job kind")
            source = self._revision(name, job["revision"])
            if job["kind"] == "route_candidate":
                source = directory / "candidate"
            with tempfile.TemporaryDirectory(prefix=".work-", dir=directory) as temporary:
                work = Path(temporary)
                source_copy, output = work / "source", work / "output"
                source_copy.mkdir(mode=0o700)
                output.mkdir(mode=0o700)
                for filename in SOURCE_FILES:
                    original = source / filename
                    if not _regular_file(original):
                        raise ValueError(f"invalid source file: {filename}")
                    shutil.copyfile(original, source_copy / filename)
                if job["kind"] == "route_candidate":
                    digests = {filename: _digest(source_copy / filename) for filename in SOURCE_FILES}
                    if digests != job.get("source_digests"):
                        raise ValueError("route candidate inputs changed")
                self._revision(name, job["revision"])
                options = {}
                if job["kind"] == "manufacturing":
                    project = self.store.inspect(name, job["revision"])
                    findings = _judged_today(project)
                    firmware = self._firmware(name, job["revision"])
                    if job.get("release") == "first_article":
                        project = self.store.inspect(name)
                        proposed = first_article.proposal(project["design"], job["revision"], firmware)
                        approval = first_article.approved(directory.parent, proposed)
                        if (project["revision"] != job["revision"] or not approval
                                or approval != job.get("first_article")):
                            raise ValueError("First-article approval is missing or stale")
                        options["first_article"] = approval
                    elif job.get("release", "production") != "production" or "first_article" in job:
                        raise ValueError("Invalid manufacturing release")
                    else:
                        from .release_decisions import view
                        options["decisions"] = view(directory.parent, project["design"], job["revision"],
                                                    firmware, job_id=job["id"])
                    options.update(generation_findings=findings, revision=job["revision"], firmware=firmware)

                with _lock(Path(self.store.root) / "locks" / KICAD_LOCK):
                    field_busy_before = _contention_probe(
                        lambda: bool(getattr(self.store, "root", None) and field_store.held(self.store, field_store.FIELD_LOCK)), False)
                    cpu_before = _contention_probe(worker._cgroup_cpu_throttled, None)
                    result = run_job(source_copy, output, job["kind"], **options)
                    field_busy_after = _contention_probe(
                        lambda: bool(getattr(self.store, "root", None) and field_store.held(self.store, field_store.FIELD_LOCK)), False)
                    cpu_after = _contention_probe(worker._cgroup_cpu_throttled, None)
                if isinstance(result.get("termination"), dict) and result["termination"].get("kind") == "timeout":
                    throttled = (cpu_before and cpu_after
                                 and any(cpu_after.get(path, 0) > value for path, value in cpu_before.items()))
                    contended = bool(field_busy_before or field_busy_after or throttled)
                    result["termination"] = {**result["termination"], "contended": contended,
                                             "retry_advised": contended}
                if job["kind"] == "route_candidate" and any(
                    not _regular_file(source_copy / filename) or _digest(source_copy / filename) != digests[filename]
                    for filename in SOURCE_FILES
                ):
                    raise ValueError("checked inputs changed")
                if result.get("status") not in {"ready", "partial", "failed"} or not isinstance(result.get("findings"), list):
                    raise ValueError("invalid worker result")
                files = directory / "files"
                if files.exists():
                    shutil.rmtree(files)
                files.mkdir(mode=0o700)
                for filename in SOURCE_FILES:
                    shutil.copyfile(source_copy / filename, files / filename)
                for path in output.iterdir():
                    if path.name in OUTPUT_FILES and _regular_file(path):
                        # board.kicad_pcb intentionally replaces the job copy with the
                        # filled export; the immutable revision remains in the store.
                        shutil.copyfile(path, files / path.name)
                job.update(status=result["status"], findings=_stamp_findings(result["findings"], job["revision"]),
                           files=sorted(path.name for path in files.iterdir()))
                if isinstance(result.get("termination"), dict):
                    job["termination"] = result["termination"]
                if "gate" in result:
                    job["gate"] = {**result["gate"], "job_id": job["id"]}
                if result.get("pad_spacing_checked"):
                    job["pad_spacing_checked"] = True
                if "routed_paths" in result:
                    job["routed_paths"] = _stamp_routed(result["routed_paths"], job["revision"])
        except Exception as exc:  # noqa: BLE001 - a failed job must not stop the worker
            error_type = type(exc).__name__
            job.update(status="failed", findings=[{"severity": "error", "code": "job_failed",
                                                    "message": str(exc)}], files=[])
        except (KeyboardInterrupt, SystemExit) as exc:
            cancellation = getattr(exc, "kicad_cancellation", None)
            cancellation = cancellation or {"findings": [], "termination": {
                "kind": "cancelled", "step": "queue", "transient": True}}
            job.update(status="failed", findings=_stamp_findings(cancellation["findings"], job["revision"]),
                       termination=cancellation["termination"], files=[])
            job.update(finished_at=int(time.time()), duration_ms=int((time.monotonic() - started) * 1000))
            _write_job(directory / "job.json", job)
            raise
        duration_ms = int((time.monotonic() - started) * 1000)
        if isinstance(job.get("termination"), dict) and job["termination"].get("kind") == "timeout":
            job["termination"] = {**job["termination"], "elapsed_ms": duration_ms}
        job.update(finished_at=int(time.time()), duration_ms=duration_ms)
        self._publish(name, directory, job)
        level = {"ready": logging.INFO, "partial": logging.WARNING, "failed": logging.ERROR}[job["status"]]
        if error_type:
            logger.log(level, "Job %s finished: status=%s duration_ms=%s error=%s",
                       job["id"], job["status"], job["duration_ms"], error_type)
        else:
            logger.log(level, "Job %s finished: status=%s duration_ms=%s",
                       job["id"], job["status"], job["duration_ms"])

    def work(self, tick=None) -> None:
        while True:
            if tick is not None:
                tick()
            if not self.run_once():
                time.sleep(1)
