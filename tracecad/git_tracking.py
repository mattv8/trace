"""Export a verified project revision for an agent-managed Git checkout."""

import base64
import hashlib
import json

from .firmware.service import assignment_digests
from .sim import diagnostic_suite
from .store import SOURCE_FILES


def _has_private_binding(design: dict) -> bool:
    return any(
        isinstance(binding, dict) and isinstance(binding.get("model"), str) and binding["model"].startswith("private-")
        for binding in (design.get("simulation_spec") or {}).get("bindings", {}).values()
    )


def _sources(store, name: str, revision: str, *, hosted: bool = False) -> tuple[dict, dict[str, bytes]]:
    """Return only revision sources and portable metadata."""
    directory = store.source(name, revision)
    stored_digests = json.loads((directory / "manifest.json").read_text())["digests"]
    contents = {filename: (directory / filename).read_bytes() for filename in SOURCE_FILES}
    digests = {filename: hashlib.sha256(data).hexdigest() for filename, data in contents.items()}
    if any(digests[filename] != stored_digests.get(filename) for filename in SOURCE_FILES):
        raise ValueError("revision source has changed")
    design = json.loads(contents["design.json"])
    chips = {
        component["ref"]: component.get("mpn") or component.get("value")
        for component in design.get("components", [])
        if component.get("ref") and (component.get("mpn") or component.get("value"))
    }
    assignments = assignment_digests(store, name, revision)
    manifest = {
        "version": 1, "project": name, "revision": revision,
        "files": digests, "chips": chips, "assignments": assignments,
    }
    is_hosted = hosted or hasattr(store, "diagnostic_suites_dir_readonly")
    if not (is_hosted and _has_private_binding(design)):
        suite = diagnostic_suite.current(store, name, revision, recover=False)
        if suite["digest"] is not None and suite["spec"]["testbenches"]:
            manifest["diagnostic_suite"] = suite["digest"]
            contents["diagnostic-suite.json"] = diagnostic_suite._blob(
                diagnostic_suite._suites_dir(store, name, recover=False), suite["digest"]
            )
    return manifest, contents


def snapshot_manifest(store, name: str, revision: str, *, hosted: bool = False) -> dict:
    return _sources(store, name, revision, hosted=hosted)[0]


def snapshot(store, name: str, revision: str, *, hosted: bool = False) -> dict:
    manifest, contents = _sources(store, name, revision, hosted=hosted)
    return {
        "manifest": manifest,
        "files": {filename: base64.b64encode(data).decode("ascii") for filename, data in contents.items()},
    }


def install(app, store, *, hosted: bool = False) -> None:
    @app.get("/api/projects/{name}/revisions/{revision}/snapshot")
    def project_snapshot(name: str, revision: str):
        return snapshot(store, name, revision, hosted=hosted)
