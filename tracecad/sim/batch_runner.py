"""Coordinate batch admissions using the existing Lab run scheduler."""

import logging
import threading
import uuid
from contextlib import suppress

from ..identity import batch_access
from ..identity.context import bind, current
from ..lab_runs import answers, rows, runs_of
from ..lab_runs.run import OPEN_STATES
from . import batch_ledger, batch_orders, batch_spec

_LOG = logging.getLogger(__name__)
_WAIT = 0.25


def _settle(store, name, book, batch_id, owner, *, releasing_stopped=False):
    runs = runs_of(store)
    interrupted = False
    for case in book.owned_active(batch_id, owner):
        run_id = case["run_id"]
        row = runs.find(name, run_id)
        if row is None:
            if not batch_orders.recover_retained(store, name, book, batch_id, case, owner):
                book.finish(batch_id, run_id, "pending", owner=owner)
        elif row["state"] not in OPEN_STATES:
            report = None
            if row.get("state") == "done" and row.get("revision") == case["revision"]:
                with suppress(FileNotFoundError):
                    report = answers.report_of(store, name, row)
            if isinstance(report, dict):
                try:
                    batch_orders.record(book, batch_id, case, report, row.get("result"), owner=owner)
                    continue
                except (ValueError, TypeError):
                    pass
            if row["state"] == "interrupted" or (
                row["state"] == "stopped"
                and (releasing_stopped or book.summary(batch_id)["state"] == "stopping")
            ):
                book.finish(batch_id, run_id, "pending", owner=owner)
                interrupted = interrupted or row["state"] == "interrupted"
            else:
                reason = {
                    "stopped": "Run was stopped",
                    "limit": "Run reached its time limit",
                    "memory": "Run exceeded a resource limit",
                    "failed": "Run failed",
                }.get(row["state"], "Run ended without a valid batch report")
                book.finish(batch_id, run_id, "error", reason=reason, owner=owner)
    return interrupted


def reconcile(store, name: str) -> None:
    book = batch_ledger.ledger(store, name)
    for summary in book.unsettled():
        owner = summary["owner"]
        if owner and rows.is_alive(store, owner):
            continue
        stopping = summary["state"] == "stopping"
        if stopping:
            _cancel(store, name, book, summary["id"], owner)
        _settle(store, name, book, summary["id"], owner, releasing_stopped=stopping)
        if owner:
            with suppress(ValueError):
                if not stopping:
                    book.close(summary["id"], owner, "interrupted", "Coordinator exited", expected_state="running")
                elif not book.owned_active(summary["id"], owner):
                    book.close(summary["id"], owner, "stopped", expected_state="stopping")


def _cancel(store, name, book, batch_id, owner):
    runs = runs_of(store)
    for case in book.owned_active(batch_id, owner):
        runs.stop(name, case["run_id"])


def _coordinate(store, name, book, batch_id, owner, principal):
    try:
        runs = runs_of(store)
        sources = book.sources(batch_id)
        ending = None
        reason = None
        leave_running = False
        recovering = bool(book.owned_active(batch_id, owner.id))
        wait = threading.Event()
        with bind(principal):
            while True:
                summary = book.summary(batch_id)
                if summary["owner"] != owner.id:
                    return
                if _settle(store, name, book, batch_id, owner.id, releasing_stopped=ending is not None):
                    ending, reason = "interrupted", "Simulation worker was interrupted"
                    leave_running = True
                summary = book.summary(batch_id)
                active = book.owned_active(batch_id, owner.id)
                if recovering and not active:
                    recovering = False
                if summary["state"] == "stopping" or ending:
                    if leave_running and summary["state"] != "stopping":
                        if book.close(batch_id, owner.id, "interrupted", reason, expected_state="running"):
                            return
                        continue
                    _cancel(store, name, book, batch_id, owner.id)
                    if not active:
                        state = "stopped" if summary["state"] == "stopping" else ending
                        close_reason = None if state == "stopped" else reason
                        if book.close(batch_id, owner.id, state, close_reason, expected_state=summary["state"]):
                            return
                        continue
                elif summary["remaining"] == 0 and not active:
                    if book.close(batch_id, owner.id, "done", expected_state="running"):
                        return
                    continue
                elif summary["remaining"] and not recovering and len(active) < min(runs.places, 4):
                    run_id = uuid.uuid4().hex
                    case = book.claim(batch_id, owner.id, run_id)
                    if case is None:
                        wait.wait(_WAIT)
                        continue
                    try:
                        source = sources[case["source_index"]]
                        design = batch_spec.verify(store, name, source)
                    except FileNotFoundError:
                        book.release_unpublished(batch_id, run_id)
                        try:
                            batch_access.check(store, name)
                        except (PermissionError, FileNotFoundError):
                            ending, reason = "interrupted", "Permission to run simulations was lost"
                        else:
                            ending, reason = "stale", "Batch source changed or is unavailable"
                        continue
                    except (ValueError, TypeError, KeyError):
                        book.release_unpublished(batch_id, run_id)
                        ending, reason = "stale", "Batch source changed or is unavailable"
                        continue
                    try:
                        order = batch_orders.make(book, name, batch_id, case, source, design)
                        batch_access.check(store, name)
                        with book.admission():
                            current_batch = book.summary(batch_id)
                            if current_batch["owner"] != owner.id or current_batch["state"] != "running":
                                book.release_unpublished(batch_id, run_id)
                                continue
                            runs.start(order)
                    except rows.TooManyWaiting:
                        book.release_unpublished(batch_id, run_id)
                    except answers.WorkerUnavailable:
                        book.release_unpublished(batch_id, run_id)
                        ending, reason = "interrupted", "Simulation worker unavailable"
                        leave_running = True
                    except (PermissionError, FileNotFoundError):
                        book.release_unpublished(batch_id, run_id)
                        ending, reason = "interrupted", "Permission to run simulations was lost"
                    except Exception:  # noqa: BLE001 - isolate a failed admission
                        book.finish(batch_id, run_id, "error", reason="Simulation could not be admitted")
                    else:
                        if book.summary(batch_id)["state"] == "stopping":
                            _cancel(store, name, book, batch_id, owner.id)
                        continue
                wait.wait(_WAIT)
    except Exception:  # noqa: BLE001 - release ownership if the coordinator fails
        _LOG.exception("Batch coordinator failed")
        with suppress(Exception):
            _cancel(store, name, book, batch_id, owner.id)
            book.close(batch_id, owner.id, "interrupted", "Coordinator failed", expected_state="running")
    finally:
        owner.release()


def _launch(store, name, book, batch_id, owner, principal):
    thread = threading.Thread(target=_coordinate, args=(store, name, book, batch_id, owner, principal),
                              name=f"batch-{batch_id}", daemon=True)
    try:
        thread.start()
    except BaseException:
        try:
            book.close(batch_id, owner.id, "interrupted", "Coordinator could not start", expected_state="running")
        finally:
            owner.release()
        raise


def start(store, name: str, request_id: str, selection: dict) -> str:
    batch_access.check(store, name)
    book = batch_ledger.ledger(store, name)
    existing = book.lookup(request_id, selection)
    if existing:
        return existing
    reconcile(store, name)
    sources = batch_spec.prepare(store, name, selection)
    owner = rows.Owner(store)
    try:
        batch_id, created = book.create(request_id, selection, sources, owner.id)
    except BaseException:
        owner.release()
        raise
    if created:
        _launch(store, name, book, batch_id, owner, current())
    else:
        owner.release()
    return batch_id


def resume(store, name: str, batch_id: str) -> None:
    batch_access.check(store, name)
    reconcile(store, name)
    book = batch_ledger.ledger(store, name)
    owner = rows.Owner(store)
    try:
        book.resume(batch_id, owner.id)
    except BaseException:
        owner.release()
        raise
    _launch(store, name, book, batch_id, owner, current())


def stop(store, name: str, batch_id: str) -> None:
    reconcile(store, name)
    book = batch_ledger.ledger(store, name)
    summary = book.summary(batch_id)
    if summary["state"] == "interrupted":
        batch_access.check(store, name)
        owner = rows.Owner(store)
        try:
            book.resume(batch_id, owner.id)
            book.stop(batch_id, owner=owner.id)
        except BaseException:
            owner.release()
            raise
        _launch(store, name, book, batch_id, owner, current())
        return
    book.stop(batch_id, owner=summary["owner"])
