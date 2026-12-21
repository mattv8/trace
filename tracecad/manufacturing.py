"""Build a review package from actual KiCad exports, never an order."""

import hashlib
import json
import zipfile
from pathlib import Path


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def package_review(directory: Path, findings: list[dict]) -> None:
    files = sorted(
        path for path in directory.iterdir()
        if path.is_file() and path.name not in {"manifest.json", "pcbway-review.zip"}
    )
    manifest = {
        "review_only": True,
        "notice": "Not manufacturing-ready or verified for fabrication or assembly. Review all files and checks.",
        "findings": findings,
        "files": [
            {"name": path.name, "bytes": path.stat().st_size,
             "sha256": _digest(path)}
            for path in files
        ],
    }
    manifest_path = directory / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    with zipfile.ZipFile(directory / "pcbway-review.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        for path in [*files, manifest_path]:
            archive.write(path, path.name)
