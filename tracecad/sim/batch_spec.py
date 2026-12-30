"""Validate and pin the inputs of a fresh batch of campaign cases."""

import re

from pydantic import BaseModel, ConfigDict

from .contract_base import Identifier

MAX_CAMPAIGNS = 8
MAX_CASES = 256


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    bench: Identifier
    corner: Identifier = "nominal"


def selection(revision: str | None, cases: list[Case] | None, campaign_ids: list[str] | None) -> dict:
    from .campaign_manifest import MAX_CASES as MAX_SOURCE_CASES

    if campaign_ids is not None:
        if (revision is not None or cases is not None or not isinstance(campaign_ids, list)
                or not 1 <= len(campaign_ids) <= MAX_CAMPAIGNS
                or any(not isinstance(item, str) or not re.fullmatch(r"[0-9a-f]{64}", item)
                       for item in campaign_ids) or len(set(campaign_ids)) != len(campaign_ids)):
            raise ValueError("invalid campaign selection")
        return {"campaign_ids": list(campaign_ids)}
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{32}", revision):
        raise ValueError("invalid revision")
    if cases is None:
        return {"revision": revision, "cases": None}
    if not isinstance(cases, list) or not 1 <= len(cases) <= MAX_SOURCE_CASES:
        raise ValueError("invalid case selection")
    selected = [Case.model_validate(case).model_dump(mode="json") for case in cases]
    if len({(case["bench"], case["corner"]) for case in selected}) != len(selected):
        raise ValueError("duplicate cases")
    selected.sort(key=lambda case: (case["bench"], case["corner"]))
    return {"revision": revision, "cases": selected}


def _design(store, name: str, revision: str) -> dict:
    from . import service

    inspect = getattr(store, "inspect_readonly", None) or store.inspect
    project = inspect(name, revision)
    if project["revision"] != revision:
        raise ValueError("campaign revision mismatch")
    design = project["design"]
    if service.inspect_design(design)["coverage"]["missing"]:
        raise ValueError("campaign requires all component bindings")
    return design


def _spec_digest(design: dict, manifest: dict) -> str:
    from . import campaign_manifest
    from .contracts import SimulationSpec

    spec = SimulationSpec.model_validate(design.get("simulation_spec")).model_dump(mode="json", exclude_none=True)
    return campaign_manifest._digest({"spec": spec, "extra_benches": manifest["extra_benches"]})


def _rerun(original: dict, design: dict, campaign_id: str) -> tuple[dict, list[str]]:
    from . import campaign_manifest

    if not isinstance(original, dict) or original.get("id") != campaign_id:
        raise ValueError("campaign identifier mismatch")
    body = {key: value for key, value in original.items() if key != "id"}
    if campaign_manifest._digest(body) != campaign_id:
        raise ValueError("campaign manifest altered")
    current = campaign_manifest.create(design, original["revision"], original["extra_benches"])
    for key in ("version", "revision", "extra_benches", "cases"):
        if original.get(key) != current[key]:
            raise ValueError("campaign manifest changed")
    identity = original.get("identity")
    if not isinstance(identity, dict) or set(identity) != set(current["identity"]):
        raise ValueError("invalid campaign identity")
    for key in ("design_sha256", "bindings"):
        if identity[key] != current["identity"][key]:
            raise ValueError("campaign design or bindings changed")
    changes = ["matrix"] if identity["matrix"] != current["identity"]["matrix"] else []
    return current, changes


def prepare(store, name: str, request: dict) -> list[dict]:
    from . import campaign_manifest, campaigns

    if not isinstance(request, dict):
        raise TypeError("invalid selection")
    normalized = selection(request.get("revision"), request.get("cases"), request.get("campaign_ids"))
    if normalized != request:
        raise ValueError("invalid selection")
    sources = []
    if "campaign_ids" in normalized:
        book = campaigns.ledger(store, name)
        for campaign_id in normalized["campaign_ids"]:
            original = book.manifest(campaign_id)
            design = _design(store, name, original["revision"])
            manifest, changes = _rerun(original, design, campaign_id)
            sources.append({"campaign_id": campaign_id, "manifest": manifest,
                            "ordinals": list(range(len(manifest["cases"]))), "changes": changes,
                            "spec_digest": _spec_digest(design, manifest)})
    else:
        revision = normalized["revision"]
        design = _design(store, name, revision)
        manifest = campaign_manifest.create(design, revision, [])
        cases = normalized["cases"]
        if cases is None:
            ordinals = list(range(len(manifest["cases"])))
        else:
            requested = {(case["bench"], case["corner"]) for case in cases}
            ordinals = [index for index, case in enumerate(manifest["cases"])
                        if (case["bench"], case["corner"]) in requested]
            if len(ordinals) != len(requested):
                raise ValueError("unknown case")
        sources.append({"campaign_id": None, "manifest": manifest, "ordinals": ordinals,
                        "changes": [], "spec_digest": _spec_digest(design, manifest)})
    if sum(len(source["ordinals"]) for source in sources) > MAX_CASES:
        raise ValueError("batch case limit exceeded")
    return sources


def verify(store, name: str, source: dict) -> dict:
    from . import campaign_manifest, campaigns

    if not isinstance(source, dict) or set(source) != {
        "campaign_id", "manifest", "ordinals", "changes", "spec_digest"
    }:
        raise ValueError("invalid batch source")
    manifest = source["manifest"]
    if not isinstance(manifest, dict):
        raise TypeError("invalid manifest")
    body = {key: value for key, value in manifest.items() if key != "id"}
    if campaign_manifest._digest(body) != manifest.get("id"):
        raise ValueError("campaign manifest altered")
    design = _design(store, name, manifest["revision"])
    campaign_id = source["campaign_id"]
    if campaign_id is not None:
        original = campaigns.ledger(store, name).manifest(campaign_id)
        current, changes = _rerun(original, design, campaign_id)
        if current != manifest or changes != source["changes"]:
            raise ValueError("campaign source changed")
    else:
        campaign_manifest.verify(manifest, design)
    ordinals = source["ordinals"]
    if (not isinstance(ordinals, list) or not ordinals
            or any(type(index) is not int or not 0 <= index < len(manifest["cases"]) for index in ordinals)
            or ordinals != sorted(set(ordinals))):
        raise ValueError("invalid selected cases")
    if source["spec_digest"] != _spec_digest(design, manifest):
        raise ValueError("simulation specification changed")
    if campaign_id is not None:
        if ordinals != list(range(len(manifest["cases"]))):
            raise ValueError("campaign source changed")
    elif source["changes"] != [] or manifest["extra_benches"]:
        raise ValueError("invalid revision source")
    return design
