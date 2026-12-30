"""Compact MCP operations for background simulation batches."""

import re

from tracecad import lab_results

from . import batch_ledger, batch_spec


def batch(store, name: str, action: str, request_id: str | None = None, revision: str | None = None,
          cases: list[batch_spec.Case] | None = None, campaign_ids: list[str] | None = None,
          batch_id: str | None = None) -> dict:
    if action == "start":
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", request_id):
            raise ValueError("invalid request_id")
        if batch_id is not None:
            raise ValueError("batch_id is only for stop or resume")
        selected = batch_spec.selection(revision, cases, campaign_ids)
        from . import batch_runner

        id = batch_runner.start(store, name, request_id, selected)
    elif action in ("stop", "resume"):
        if (request_id is not None or revision is not None or cases is not None or campaign_ids is not None
                or not isinstance(batch_id, str) or not re.fullmatch(r"batch-[0-9a-f]{32}", batch_id)):
            raise ValueError("stop and resume require only batch_id")
        from . import batch_runner

        getattr(batch_runner, action)(store, name, batch_id)
        id = batch_id
    else:
        raise ValueError("invalid batch action")
    return _summary(batch_ledger.ledger(store, name).summary(id))


def _summary(value: dict) -> dict:
    next_steps = {
        "running": "Poll simulation_campaign_status for progress.",
        "stopping": "Poll simulation_campaign_status until stopping finishes.",
        "stopped": "Resume with simulation_campaign_batch, or inspect the saved cases.",
        "interrupted": "Resume explicitly with simulation_campaign_batch after checking the reason.",
        "stale": "Inspect the reason and start a new batch with a fresh request_id.",
        "done": "Inspect cases with simulation_campaign_status details=true.",
        "expired": "The batch details have expired; use a new request_id to run again.",
    }
    return {**{key: item for key, item in value.items() if key != "owner"},
            "next_step": next_steps[value["state"]]}


def status(store, name: str, id: str | None = None, details: bool = False,
           offset: int = 0, limit: int = 32, filter: str | None = None) -> dict:
    if type(details) is not bool or type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 32:
        raise ValueError("invalid status page")
    if filter not in (None, "fail", "unknown", "error"):
        raise ValueError("invalid filter")
    if id is not None and (not isinstance(id, str) or not (
            re.fullmatch(r"batch-[0-9a-f]{32}", id) or re.fullmatch(r"[0-9a-f]{64}", id))):
        raise ValueError("invalid campaign or batch id")
    if (id is None or not details) and (offset != 0 or limit != 32 or filter is not None):
        raise ValueError("pagination requires batch details")
    if id is None and details:
        raise ValueError("pagination requires a batch id")
    if id is not None and not id.startswith("batch-"):
        from .campaigns import status as campaign_status

        if details:
            raise ValueError("pagination applies only to batches")
        return campaign_status(store, name, id)
    from . import batch_runner

    batch_runner.reconcile(store, name)
    book = batch_ledger.ledger(store, name)
    if id is None:
        return {"campaigns": book.campaigns(), "batches": [_summary(item) for item in book.listed()]}
    result = _summary(book.summary(id))
    if details:
        if result["state"] == "expired":
            raise ValueError("batch details have expired")
        cases = book.cases(id, offset=offset, limit=limit, filter=filter)
        available = lab_results.waveform_ids(store, name, [case["result_id"] for case in cases if case["result_id"]])
        result["cases"] = [{**case, "waveform_available": case["result_id"] in available} for case in cases]
        result.update({"offset": offset, "limit": limit, "filter": filter})
    return result
