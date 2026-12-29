"""Immutable descriptions of bounded collections of schematic simulations."""

import hashlib
import json
import re
from copy import deepcopy

from . import matrix, models, service
from .contracts import Bench, SimulationSpec

MAX_CASES = 128
MAX_MANIFEST_BYTES = 1024 * 1024


def _bytes(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _digest(value: object) -> str:
    return hashlib.sha256(_bytes(value)).hexdigest()


def _bindings(design: dict, spec: dict) -> dict[str, str]:
    components = {component["ref"]: component for component in design["components"]}
    bindings = spec.get("bindings", {})
    if len(components) != len(design["components"]) or not set(bindings) <= set(components):
        raise ValueError("invalid component bindings")
    result = {}
    for ref, binding in bindings.items():
        if binding.get("model", "").startswith("private-"):
            raise ValueError("private models are not permitted in campaigns")
        model = models.resolve(components[ref], binding)
        if model["private"]:
            raise ValueError("private models are not permitted in campaigns")
        result[ref] = model["digest"]
    return result


def _single_spec(spec: dict, bench: dict) -> dict:
    single = {key: deepcopy(value) for key, value in spec.items() if key not in {"studies", "couplings", "testbenches"}}
    single["testbenches"] = [deepcopy(bench)]
    corners = {corner["id"] for corner in bench.get("corners", [])}
    studies = [study for study in spec.get("studies", [])
               if study["bench"] == bench["id"] and (study.get("corner") is None or study["corner"] in corners)]
    couplings = [coupling for coupling in spec.get("couplings", [])
                 if coupling["bench"] == bench["id"] and set(coupling.get("corners", {})) <= corners]
    if studies:
        single["studies"] = deepcopy(studies)
    if couplings:
        single["couplings"] = deepcopy(couplings)
    return SimulationSpec.model_validate(single).model_dump(mode="json", exclude_none=True)


def create(design: dict, revision: str, extra_benches: list[dict]) -> dict:
    """Validate and identify saved and additional cases without changing the saved design."""
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{32}", revision):
        raise ValueError("invalid revision")
    if not isinstance(extra_benches, list) or len(extra_benches) > MAX_CASES:
        raise ValueError("invalid extra benches")
    spec = SimulationSpec.model_validate(design.get("simulation_spec")).model_dump(mode="json", exclude_none=True)
    digests = _bindings(design, spec)
    extras = [Bench.model_validate(bench).model_dump(mode="json", exclude_none=True) for bench in extra_benches]
    benches = spec["testbenches"] + extras
    if len({bench["id"] for bench in benches}) != len(benches):
        raise ValueError("duplicate bench identifier")
    cases = []
    for bench in benches:
        _single_spec(spec, bench)
        cases.extend({"bench": bench["id"], "corner": corner["id"]}
                     for corner in (bench["corners"] or [{"id": "nominal"}]))
    if not cases or len(cases) > MAX_CASES:
        raise ValueError("campaign must contain between 1 and 128 cases")
    body = {
        "version": 1,
        "revision": revision,
        "extra_benches": extras,
        "cases": cases,
        "identity": {
            "design_sha256": _digest(design),
            "bindings": digests,
            "matrix": matrix.matrix_identity(service.run, {"solver_build": matrix.solver_build()}),
        },
    }
    manifest = {"id": _digest(body), **body}
    if len(_bytes(manifest)) > MAX_MANIFEST_BYTES:
        raise ValueError("campaign manifest exceeds size limit")
    return manifest


def verify(manifest: dict, design: dict) -> None:
    """Refuse altered, stale, or incompatible manifests."""
    if not isinstance(manifest, dict) or len(_bytes(manifest)) > MAX_MANIFEST_BYTES:
        raise ValueError("invalid campaign manifest")
    try:
        expected = create(design, manifest["revision"], manifest["extra_benches"])
    except (KeyError, TypeError) as error:
        raise ValueError("invalid campaign manifest") from error
    if manifest != expected:
        raise ValueError("campaign manifest identity mismatch")


def case_design(manifest: dict, design: dict, ordinal: int) -> dict:
    """Make an isolated, pinned design for one case, leaving the saved design untouched."""
    verify(manifest, design)
    return _case_design(manifest, design, ordinal)


def _case_design(manifest: dict, design: dict, ordinal: int) -> dict:
    """Select one case after the caller has verified the manifest."""
    if type(ordinal) is not int or not 0 <= ordinal < len(manifest["cases"]):
        raise ValueError("invalid case ordinal")
    case = manifest["cases"][ordinal]
    spec = design["simulation_spec"]
    bench = next(item for item in spec["testbenches"] + manifest["extra_benches"] if item["id"] == case["bench"])
    bench = deepcopy(bench)
    if bench.get("corners"):
        bench["corners"] = [corner for corner in bench["corners"] if corner["id"] == case["corner"]]
    single = _single_spec(spec, bench)
    for ref, digest in manifest["identity"]["bindings"].items():
        single["bindings"][ref]["digest"] = digest
    result = deepcopy(design)
    result["simulation_spec"] = single
    service.prepare(result, case)
    return result
