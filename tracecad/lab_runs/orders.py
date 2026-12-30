"""Bounded, revision-pinned identities for hosted work."""

import json
import re
from dataclasses import replace

from .run import Order

MAX_BYTES = 512 * 1024 + 4096
_ID = re.compile(r"[0-9a-f]{32}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def _invalid_number(value: str):
    raise ValueError(value)


def encode(order: Order) -> str:
    if order.hosted is None or order.is_private or order.source not in ("agent", "page"):
        raise ValueError("order cannot be hosted")
    if order.is_built_in and order.profile != "legacy-passive":
        from .. import lab
        from . import texts
        from .answers import InvalidSettings

        try:
            if model := lab.model_named(order.profile):
                model.settings.model_validate(order.settings)
            elif order.profile == "passive":
                _, defaults, _ = lab._profile(order.design)
                lab.PassiveSettings.model_validate({**defaults, **order.settings})
        except ValueError as error:
            raise InvalidSettings(texts.invalid_text(error)) from None
    payload = {"version": 1, "name": order.name, "revision": order.revision, "settings": order.settings,
               "source": order.source, "kind": order.kind, "id": order.id, "max_seconds": order.max_seconds,
               "profile": order.profile, "hosted": order.hosted}
    try:
        result = json.dumps(payload, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as error:
        raise ValueError("invalid hosted order") from error
    if len(result.encode()) > MAX_BYTES:
        raise ValueError("hosted order too large")
    return result


def decode(store, name: str, run_id: str, payload: str) -> Order:
    from .. import lab
    from ..sim import diagnostic_suite

    if not isinstance(payload, str) or len(payload.encode()) > MAX_BYTES:
        raise ValueError("invalid hosted order")
    try:
        data = json.loads(payload, parse_constant=_invalid_number)
    except (ValueError, RecursionError) as error:
        raise ValueError("invalid hosted order") from error
    keys = {"version", "name", "revision", "settings", "source", "kind", "id", "max_seconds", "profile", "hosted"}
    if (not isinstance(data, dict) or set(data) != keys or type(data["version"]) is not int or data["version"] != 1
            or data["name"] != name or not isinstance(run_id, str) or not _ID.fullmatch(run_id)
            or not isinstance(data["revision"], str) or not _ID.fullmatch(data["revision"])
            or data["id"] not in (None, run_id) or not isinstance(data["settings"], dict)
            or data["source"] not in ("agent", "page") or data["kind"] not in ("lab", "simulation", "submission")
            or not isinstance(data["profile"], str) or not isinstance(data["hosted"], dict)):
        raise ValueError("invalid hosted order")
    meta = data["hosted"]
    request = lab.Run(revision=data["revision"], settings=data["settings"], id=run_id, max_seconds=data["max_seconds"])
    if meta.get("type") == "campaign":
        return _campaign(store, name, run_id, data)
    if meta.get("type") == "batch":
        return _batch(store, name, run_id, data)
    if meta == {"type": "passive"}:
        if data["kind"] != "simulation" or data["profile"] != "legacy-passive":
            raise ValueError("invalid passive order")
        order = passive(store, name, data["revision"], data["settings"])
    elif meta.get("type") == "lab":
        if set(meta) == {"type"}:
            suite = None
        elif set(meta) == {"type", "diagnostic_digest"}:
            digest = meta["diagnostic_digest"]
            if digest is not None and (not isinstance(digest, str) or not _DIGEST.fullmatch(digest)):
                raise ValueError("invalid diagnostic digest")
            suite = diagnostic_suite.pinned(store, name, digest) if digest else {"digest": None, "spec": None}
            if digest and suite.get("revision") != data["revision"]:
                raise ValueError("diagnostic revision mismatch")
        else:
            raise ValueError("invalid hosted order")
        order = lab.order(store, name, request, source=data["source"], kind=data["kind"], pinned_suite=suite)
    else:
        raise ValueError("invalid hosted order")
    if (order.is_private or order.revision != data["revision"] or order.profile != data["profile"]
            or order.hosted != meta):
        raise ValueError("hosted order mismatch")
    if meta["type"] == "passive":
        order = replace(order, id=run_id, source=data["source"], kind=data["kind"], max_seconds=request.max_seconds)
    return order


def passive(store, name: str, revision: str, settings: dict) -> Order:
    from .. import lab, simulation

    project = store.inspect(name, revision)
    design = project["design"]
    if project["revision"] != revision or lab._has_private_models(design):
        raise ValueError("invalid passive order")
    return Order(name=name, revision=revision, settings=settings, design=design,
                 work=lambda: simulation.analyze(design, settings), kind="simulation", profile="legacy-passive",
                 hosted={"type": "passive"})


def _campaign(store, name: str, run_id: str, data: dict) -> Order:
    from ..sim import campaigns

    meta = data["hosted"]
    if (set(meta) != {"type", "campaign", "ordinal"} or not isinstance(meta["campaign"], str)
            or not _DIGEST.fullmatch(meta["campaign"]) or type(meta["ordinal"]) is not int
            or data["kind"] != "simulation" or data["profile"] != "general" or data["id"] != run_id):
        raise ValueError("invalid campaign order")
    book, manifest, design = campaigns._prepare(store, name, meta["campaign"], timeout=0.05)
    ordinal = meta["ordinal"]
    if (manifest["revision"] != data["revision"] or not 0 <= ordinal < len(manifest["cases"])
            or manifest["cases"][ordinal] != data["settings"]):
        raise ValueError("campaign order mismatch")
    case_status = book.status(meta["campaign"])["cases"][ordinal]
    if case_status["status"] != "running" or case_status.get("run_id") != run_id:
        raise ValueError("campaign claim is stale")
    book.timeout = campaigns.CampaignLedger.DEFAULT_TIMEOUT  # Finishing runs in its own thread.
    return campaigns._case_order(book, manifest, design, name, meta["campaign"], run_id, data["source"], ordinal,
                                 max_seconds=data["max_seconds"])


def _batch(store, name: str, run_id: str, data: dict) -> Order:
    from ..sim import batch_ledger, batch_orders, batch_spec

    meta = data["hosted"]
    if (set(meta) != {"type", "batch_id", "ordinal"} or not isinstance(meta["batch_id"], str)
            or not re.fullmatch(r"batch-[0-9a-f]{32}", meta["batch_id"])
            or type(meta["ordinal"]) is not int or not 0 <= meta["ordinal"] < batch_ledger.MAX_CASES
            or data["kind"] != "simulation" or data["source"] != "agent"
            or data["profile"] != "general" or data["id"] != run_id):
        raise ValueError("invalid batch order")
    book = batch_ledger.ledger(store, name, timeout=0.05)
    case = book.case(meta["batch_id"], meta["ordinal"])
    if case["status"] != "running" or case["run_id"] != run_id:
        raise ValueError("batch claim is stale")
    sources = book.sources(meta["batch_id"])
    if not 0 <= case["source_index"] < len(sources):
        raise ValueError("invalid batch source")
    source = sources[case["source_index"]]
    design = batch_spec.verify(store, name, source)
    manifest = source["manifest"]
    index = case["case_index"]
    if (index not in source["ordinals"] or not 0 <= index < len(manifest["cases"])
            or case["campaign_id"] != source["campaign_id"]
            or case["revision"] != manifest["revision"] or case["revision"] != data["revision"]
            or manifest["cases"][index] != {"bench": case["bench"], "corner": case["corner"]}
            or data["settings"] != manifest["cases"][index]):
        raise ValueError("batch order mismatch")
    book.timeout = batch_ledger.DEFAULT_TIMEOUT
    return replace(batch_orders.make(book, name, meta["batch_id"], case, source, design),
                   max_seconds=data["max_seconds"])
