"""Construct and settle an individual claimed batch case."""

from .. import lab_results
from ..lab_runs.run import Order
from . import campaign_manifest, campaigns
from .allowance import Ended
from .batch_ledger import UNSPECIFIED_OWNER

_DIAGNOSTIC_CODES = frozenset({"SIMULATION_ERROR", "NO_BENCH", "INVALID_BINDING", "MISSING_BINDING",
                               "GENERATOR_UNMODELED_DRIVER"})


def identity(batch_id: str, case: dict) -> dict:
    return {"batch_id": batch_id, "ordinal": case["ordinal"], "run_id": case["run_id"],
            "revision": case["revision"], "bench": case["bench"], "corner": case["corner"],
            "campaign_id": case["campaign_id"]}


def record(book, batch_id: str, case: dict, report: dict, result_id: str | None, *,
           owner: str | None | object = UNSPECIFIED_OWNER) -> None:
    if not isinstance(report, dict) or report.get("campaign_case") != identity(batch_id, case):
        raise ValueError("batch result identity mismatch")
    outcome, checks = campaigns.verdict(report)
    reason = None
    if outcome == "unknown":
        if report.get("status") != "simulated":
            reason = "Simulation unavailable or blocked"
            diagnostics = report.get("diagnostics")
            if isinstance(diagnostics, list):
                codes = [item.get("code") for item in diagnostics if isinstance(item, dict)]
                code = next((item for item in codes if isinstance(item, str) and item in _DIAGNOSTIC_CODES), None)
                if code:
                    reason += f": {code}"
        elif not isinstance(report.get("checks"), list) or not report["checks"]:
            reason = "Simulation returned no checks"
        else:
            reason = "Simulation checks did not produce a conclusive verdict"
    options = {} if owner is UNSPECIFIED_OWNER else {"owner": owner}
    book.finish(batch_id, case["run_id"], outcome, checks, result_id, reason=reason, **options)


def recover_retained(store, name: str, book, batch_id: str, case: dict, owner: str | None) -> bool:
    retained = lab_results.for_batch_run(store, name, case["run_id"])
    if retained is None:
        return False
    if retained["revision"] != case["revision"]:
        raise ValueError("batch result revision mismatch")
    record(book, batch_id, case, retained["report"], retained["id"], owner=owner)
    return True


def make(book, name: str, batch_id: str, case: dict, source: dict, design: dict) -> Order:
    current = book.case(batch_id, case["ordinal"])
    if current != case or current["status"] != "running":
        raise ValueError("batch claim or source mismatch")
    manifest = source["manifest"]
    ordinal = case["case_index"]
    if (ordinal not in source["ordinals"] or not 0 <= ordinal < len(manifest["cases"])
            or case["revision"] != manifest["revision"] or case["campaign_id"] != source["campaign_id"]
            or manifest["cases"][ordinal] != {"bench": case["bench"], "corner": case["corner"]}):
        raise ValueError("batch case mismatch")
    settings = manifest["cases"][ordinal]
    selected = campaign_manifest._case_design(manifest, design, ordinal)
    analysis = selected["simulation_spec"]["testbenches"]

    def work(allowance):
        if book.summary(batch_id)["state"] in ("stopping", "stopped"):
            raise Ended("STOPPED")
        return campaigns._work(selected, settings, identity(batch_id, case), allowance)

    return Order(name=name, revision=case["revision"], settings=settings, design=selected,
                 work=work,
                 source="agent", kind="simulation", id=case["run_id"], bulk=True,
                 is_digital=bool(analysis and analysis[0].get("analysis") == "digital"),
                 hosted={"type": "batch", "batch_id": batch_id, "ordinal": case["ordinal"]},
                 on_result=lambda report, result_id: record(book, batch_id, case, report, result_id))
