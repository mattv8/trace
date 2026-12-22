"""Verify a signed production release manifest and print its immutable image."""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ISSUER = "https://token.actions.githubusercontent.com"
IDENTITY = "https://github.com/mattv8/trace/.github/workflows/release.yml@refs/tags/"


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate manifest field: {key}")
        result[key] = value
    return result


def validate_manifest(data, expected_sha):
    manifest = json.loads(data, object_pairs_hook=unique_fields)
    if not isinstance(manifest, dict) or set(manifest) != {
        "repository", "environment", "sha", "image", "tag"
    }:
        raise ValueError("invalid manifest fields")
    patterns = {
        "sha": r"[0-9a-f]{40}",
        "image": r"hub\.docker\.visnovsky\.us/library/trace@sha256:[0-9a-f]{64}",
        "tag": r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?",
    }
    if (
        manifest["repository"] != "mattv8/trace"
        or manifest["environment"] != "production"
        or any(
            not isinstance(manifest[key], str) or not re.fullmatch(pattern, manifest[key])
            for key, pattern in patterns.items()
        )
        or manifest["sha"] != expected_sha
    ):
        raise ValueError("invalid manifest")
    return manifest


def verify_manifest(path, bundle, expected_sha):
    data = path.read_bytes()
    manifest = validate_manifest(data, expected_sha)
    with tempfile.TemporaryDirectory() as directory:
        snapshot = Path(directory) / "release.json"
        snapshot.write_bytes(data)
        subprocess.run(
            [
                "cosign", "verify-blob", str(snapshot), "--bundle", str(bundle),
                "--certificate-identity", IDENTITY + manifest["tag"],
                "--certificate-oidc-issuer", ISSUER,
            ],
            check=True,
            stdout=sys.stderr,
        )
    return manifest["image"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, add_help=False)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("expected_sha", metavar="EXPECTED_SHA")
    args = parser.parse_args(argv)
    try:
        image = verify_manifest(args.manifest, args.bundle, args.expected_sha)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"release verification failed: {error}", file=sys.stderr)
        return 1
    print(image)
    return 0


if __name__ == "__main__":
    sys.exit(main())
