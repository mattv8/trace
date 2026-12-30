"""Run immutable campaign cases through the shared Lab scheduler."""

import asyncio
import json
import secrets
import time
from contextlib import suppress

from ..lab_runs import answers, runs_of
from ..lab_runs.rows import TooManyWaiting
from ..lab_runs.run import OPEN_STATES, Order
from ..lab_runs.running import IdTaken
from . import campaign_manifest, service, tools
from .campaign_ledger import MAX_CHECK_BYTES, MAX_CHECKS, CampaignLedger

LEASE_SECONDS = 60


def ledger(store, name: str, *, timeout: float = CampaignLedger.DEFAULT_TIMEOUT) -> CampaignLedger:
    return CampaignLedger(store.evidence_dir(name).parent / "campaigns.sqlite3", timeout=timeout)


def status(store, name: str, campaign_id: str) -> dict:
    book = ledger(store, name)
    _recover(store, name, book, campaign_id)
    return book.status(campaign_id)


def listed(store, name: str, revision: str) -> list[dict]:
    store.inspect(name, revision)
    if not (store.evidence_dir(name).parent / "campaigns.sqlite3").is_file():
        return []
    book = ledger(store, name)
    return [status(store, name, item["id"]) if any(case["status"] == "running" for case in item["cases"]) else item
            for item in book.list(revision)]


def verdict(report: dict) -> tuple[str, list[dict]]:
    checks = report.get("checks")
    compact = []
    valid = isinstance(checks, list) and bool(checks) and all(isinstance(check, dict) for check in checks)
    if report.get("status") != "simulated" or not valid:
        outcome = "unknown"
    elif any(check.get("status") == "fail" for check in checks):
        outcome = "fail"
    elif all(check.get("status") == "pass" for check in checks):
        outcome = "pass"
    else:
        outcome = "unknown"
    if valid and len(checks) <= MAX_CHECKS:
        for check in checks:
            compact.append({key: value for key, value in check.items()
                            if isinstance(key, str) and key.lower() not in {"waveform", "samples", "trace"}
                            and (value is None or isinstance(value, (str, int, float, bool)))})
        try:
            if len(json.dumps(compact, allow_nan=False).encode()) > MAX_CHECK_BYTES:
                compact = []
        except (ValueError, TypeError):
            compact = []
    if valid and not compact:
        ordered = sorted(checks, key=lambda check: check.get("status") != "fail")
        for check in ordered[:MAX_CHECKS]:
            item = {key: check[key][:200] for key in ("name", "status") if isinstance(check.get(key), str)}
            if len(json.dumps([*compact, item]).encode()) > MAX_CHECK_BYTES:
                break
            compact.append(item)
    return outcome, compact


def _finish(book: CampaignLedger, campaign_id: str, run_id: str, report: dict, result_id: str | None, *,
            revision: str | None = None, settings: dict | None = None, design: dict | None = None) -> None:
    outcome, compact = verdict(report)
    summary, summary_digest = None, None
    if revision is not None and settings is not None and design is not None:
        try:
            summary, summary_digest = tools.build_campaign_summary(
                design, revision, settings, report, lab_result=result_id, campaign_id=campaign_id)
        except ValueError:
            summary, summary_digest = None, None
    # The digest names a case whose result is not stored, so its summary stays findable.
    effective_result_id = result_id if result_id is not None else summary_digest
    try:
        book.finish(campaign_id, run_id, outcome, compact, effective_result_id,
                    *((summary,) if summary is not None else ()))
    except ValueError:
        if summary is None:
            return
        # A summary the ledger refuses must not keep the case from finishing.
        with suppress(ValueError):
            book.finish(campaign_id, run_id, outcome, compact, effective_result_id)


def _recover(store, name: str, book: CampaignLedger, campaign_id: str) -> bool:
    running = book.running(campaign_id)
    if running is None:
        return False
    run_id, claimed = running
    try:
        row = answers.found(store, name, run_id)
    except FileNotFoundError:
        if time.time() - claimed < LEASE_SECONDS:
            return True
    else:
        if row["state"] in OPEN_STATES:
            return True
        manifest = book.manifest(campaign_id)
        status = book.status(campaign_id)
        ordinal = next((i for i, case in enumerate(status["cases"])
                        if case.get("run_id") == run_id and case["status"] == "running"), None)
        if (ordinal is not None and row.get("state") == "done" and "private" in row and not row["private"]
                and row.get("revision") == manifest["revision"]):
            report = None
            if row.get("result"):
                try:
                    report = answers.report_of(store, name, row)
                except FileNotFoundError:
                    report = None
            if report is None:
                # The Lab result may be evicted from retention; the run's own report may still be offered.
                report = runs_of(store).report(name, row)
            if report is None:
                # Staged while the run was live, so it survives both eviction and an interrupted hand-off.
                report = book.staged_summary(campaign_id, run_id)
            expected = {"campaign": campaign_id, "ordinal": ordinal, "run": run_id,
                        "case": manifest["cases"][ordinal]}
            if isinstance(report, dict) and report.get("campaign_case") == expected:
                design = campaign_manifest._case_design(
                    manifest, store.inspect(name, manifest["revision"])["design"], ordinal)
                _finish(book, campaign_id, run_id, report, row["result"],
                        revision=manifest["revision"], settings=manifest["cases"][ordinal], design=design)
                return False
    with suppress(ValueError):
        book.finish(campaign_id, run_id, "missing", [])
    return False


async def _active(store, name: str, book: CampaignLedger, campaign_id: str, *, until: float | None = None) -> bool:
    return await _look(_recover, store, name, book, campaign_id, until=until)


async def _look(step, *args, until: float | None = None):
    if until is None:
        return await answers.look(step, *args)
    remaining = until - time.monotonic()
    if remaining <= 0:
        raise answers.Unavailable()
    return await answers.look(step, *args, within=remaining)


def _prepare(store, name: str, campaign_id: str, *, timeout: float = CampaignLedger.DEFAULT_TIMEOUT):
    book = ledger(store, name, timeout=timeout)
    manifest = book.manifest(campaign_id)
    project = store.inspect(name, manifest["revision"])
    if project["revision"] != manifest["revision"]:
        raise ValueError("campaign revision mismatch")
    design = project["design"]
    campaign_manifest.verify(manifest, design)
    if service.inspect_design(design)["coverage"]["missing"]:
        raise ValueError("campaign requires all component bindings")
    return book, manifest, design


def _work(design: dict, case: dict, identity: dict, allowance) -> dict:
    return {**service.run(design, case, allowance), "campaign_case": identity}


def _run_case(book, campaign_id: str, run_id: str, revision: str,
              design: dict, case: dict, identity: dict, allowance) -> dict:
    report = _work(design, case, identity, allowance)
    if isinstance(report, dict) and hasattr(book, "stage_summary"):
        _stage_summary(book, campaign_id, run_id, revision, design, case, report, identity)
    return report


def _stage_summary(book: CampaignLedger, campaign_id: str, run_id: str, revision: str,
                   design: dict, case: dict, report: dict, identity: dict) -> None:
    """Keep the bounded summary durable as soon as the run has its report, not only at completion."""
    try:
        provisional, _ = tools.build_campaign_summary(design, revision, case, report,
                                                      lab_result=None, campaign_id=campaign_id)
    except ValueError:
        return
    if provisional is None:
        return
    # Oversized summaries are refused by the ledger; the case then falls back to the retained report.
    with suppress(ValueError, OSError):
        book.stage_summary(campaign_id, run_id, {**provisional, "campaign_case": identity})


def _case_order(book, manifest, design, name, campaign_id, run_id, source, ordinal, *, max_seconds=None):
    case = manifest["cases"][ordinal]
    selected = campaign_manifest._case_design(manifest, design, ordinal)
    analysis = selected["simulation_spec"]["testbenches"]
    identity = {"campaign": campaign_id, "ordinal": ordinal, "run": run_id, "case": case}
    return Order(
        name=name, revision=manifest["revision"], settings=case, design=selected,
        work=lambda allowance: _run_case(book, campaign_id, run_id, manifest["revision"],
                                         selected, case, identity, allowance),
        source=source, kind="simulation", id=run_id, max_seconds=max_seconds,
        is_digital=bool(analysis and analysis[0].get("analysis") == "digital"),
        hosted={"type": "campaign", "campaign": campaign_id, "ordinal": ordinal},
        on_result=lambda report, result_id: _finish(
            book, campaign_id, run_id, report, result_id,
            revision=manifest["revision"], settings=case, design=selected),
    )


def _order(book, manifest, design, name, campaign_id, run_id, source, until):
    if time.monotonic() >= until:
        return None
    ordinal = book.claim(campaign_id, run_id)
    if ordinal is None:
        return None
    try:
        order = _case_order(book, manifest, design, name, campaign_id, run_id, source, ordinal)
        if time.monotonic() >= until:
            book.finish(campaign_id, run_id, "missing", [])
            return None
        return order
    except BaseException:
        with suppress(ValueError):
            book.finish(campaign_id, run_id, "missing", [])
        raise


async def run_batch(store, name: str, id: str, limit: int = 32, *, source: str = "agent") -> dict:
    respond_by = answers.deadline(answers.MAX_WAIT_SECONDS)
    until = respond_by - min(answers.LAST_LOOK_SECONDS, answers.MAX_WAIT_SECONDS / 4)
    if type(limit) is not int or not 1 <= limit <= 32:
        raise ValueError("limit must be between 1 and 32")
    book, manifest, design = await _look(_prepare, store, name, id, until=until)
    for _ in range(limit):
        if time.monotonic() >= until:
            break
        if await _active(store, name, book, id, until=respond_by):
            break
        run_id = secrets.token_hex(16)
        order = await _look(_order, book, manifest, design, name, id, run_id, source, until, until=respond_by)
        if order is None:
            break
        try:
            run, _ = await asyncio.wait_for(
                answers.start(store, lambda wanted=order: wanted, until), max(0, until - time.monotonic()))
        except TimeoutError:
            break
        except (PermissionError, TooManyWaiting, IdTaken, answers.WorkerUnavailable):
            await _look(book.finish, id, run_id, "missing", [])
            raise
        if run is None or run.state not in OPEN_STATES:
            if await _active(store, name, book, id, until=respond_by):
                break
            status = await _look(book.status, id, until=respond_by)
            if time.monotonic() >= until:
                return status
            if not any(case.get("run_id") == run_id and case["status"] in ("pass", "fail", "unknown")
                       for case in status["cases"]):
                break
        else:
            break
    return await _look(book.status, id, until=respond_by)
