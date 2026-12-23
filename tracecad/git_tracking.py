"""Export a verified project revision for an agent-managed Git checkout."""

import base64
import hashlib
import json

from .firmware.service import assignment_digests
from .store import SOURCE_FILES


def _sources(store, name: str, revision: str) -> tuple[dict, dict[str, bytes]]:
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
    return {
        "version": 1, "project": name, "revision": revision,
        "files": digests, "chips": chips, "assignments": assignments,
    }, contents


def snapshot_manifest(store, name: str, revision: str) -> dict:
    return _sources(store, name, revision)[0]


def snapshot(store, name: str, revision: str) -> dict:
    manifest, contents = _sources(store, name, revision)
    return {
        "manifest": manifest,
        "files": {filename: base64.b64encode(data).decode("ascii") for filename, data in contents.items()},
    }


def install(app, store) -> None:
    @app.get("/api/projects/{name}/revisions/{revision}/snapshot")
    def project_snapshot(name: str, revision: str):
        return snapshot(store, name, revision)
