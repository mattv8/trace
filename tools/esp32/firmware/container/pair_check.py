"""Check a synthetic test-key pair inside the build container.

The target comes from the two build records, which must agree. For each image: the
version marker appears once; the one public key block compiled in is the test public
key; and, when the target came from the image's own marker, the target marker names
that target. The 1.1.1 manifest is signed with the test private key over the target
and verified against the key compiled into its image. Writes the manifest and a
results file; exits 1 when any check fails.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

PUBLIC_BLOCK = re.compile(rb"-----BEGIN PUBLIC KEY-----.*?-----END PUBLIC KEY-----\n", re.DOTALL)
TARGET_MARKER = b"garage-door-opener:firmware-target:"
SIGNED_VERSION = "1.1.1"


class PairError(Exception):
    """The two records cannot describe one pair."""


def pair_target(records: dict[str, dict]) -> tuple[str, str]:
    """(target, origin) shared by every record of the pair."""
    targets = {version: record.get("manifest_target") for version, record in records.items()}
    origins = {record.get("manifest_target_from") for record in records.values()}
    if any(target is None for target in targets.values()):
        raise PairError("a build record has no manifest target")
    if len(set(targets.values())) != 1:
        raise PairError(f"the two images' targets differ: {targets}")
    if len(origins) != 1:
        raise PairError(f"the two records disagree about where the target came from: {sorted(origins)}")
    return next(iter(targets.values())), origins.pop()


def manifest_text(image: bytes, version: str, target: str) -> bytes:
    digest = hashlib.sha256(image).hexdigest()
    return f"{target}\n{version}\n{len(image)}\n{digest}\n".encode()


def image_checks(image: bytes, version: str, public_pem: bytes, target: str, check_marker: bool) -> dict[str, bool]:
    marker = b"garage-door-opener:firmware-version:" + version.encode() + b"\0"
    blocks = PUBLIC_BLOCK.findall(image)
    checks = {
        f"{version} marker appears once": image.count(marker) == 1,
        f"{version} carries one public key block": len(blocks) == 1,
        f"{version} key block is the test public key": blocks[:1] == [public_pem],
    }
    if check_marker:
        checks[f"{version} target marker names {target}"] = (
            image.count(TARGET_MARKER + target.encode() + b"\0") == 1
        )
    return checks


def sign_and_verify(image: bytes, private_pem: bytes, public_in_image: bytes, target: str) -> tuple[dict, bytes, bytes]:
    private = serialization.load_pem_private_key(private_pem, password=None)
    data = manifest_text(image, SIGNED_VERSION, target)
    signature = private.sign(data, ec.ECDSA(hashes.SHA256()))
    embedded = serialization.load_pem_public_key(public_in_image)
    try:
        embedded.verify(signature, data, ec.ECDSA(hashes.SHA256()))
        verified = True
    except Exception:  # noqa: BLE001 - any verification failure is a failed check
        verified = False
    return {f"{SIGNED_VERSION} manifest verifies against the compiled-in key": verified}, data, signature


def parse_pairs(items: list[str]) -> dict[str, str]:
    return dict(item.split("=", 1) for item in items)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", action="append", required=True, help="VERSION=PATH, twice")
    parser.add_argument("--record", action="append", required=True, help="VERSION=PATH, twice")
    parser.add_argument("--keys", type=Path, required=True)
    parser.add_argument("--manifest-out", type=Path, required=True)
    parser.add_argument("--results-out", type=Path, required=True)
    args = parser.parse_args()

    images = parse_pairs(args.image)
    records = {version: json.loads(Path(path).read_text(encoding="utf-8"))
               for version, path in parse_pairs(args.record).items()}
    try:
        target, origin = pair_target(records)
    except PairError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    public_pem = (args.keys / "test-ota-public.pem").read_bytes()
    private_pem = (args.keys / "test-ota-private.pem").read_bytes()
    results: dict[str, bool] = {}
    for version, path in sorted(images.items()):
        image = Path(path).read_bytes()
        results.update(image_checks(image, version, public_pem, target, origin == "image-marker"))
        if version == SIGNED_VERSION:
            blocks = PUBLIC_BLOCK.findall(image)
            signed, data, signature = sign_and_verify(image, private_pem, blocks[0] if blocks else public_pem, target)
            results.update(signed)
            manifest = {
                "target": target,
                "version": SIGNED_VERSION,
                "size": len(image),
                "sha256": data.splitlines()[-1].decode(),
                "signature": base64.b64encode(signature).decode(),
            }
            args.manifest_out.write_text(json.dumps(manifest) + "\n", encoding="utf-8")
    args.results_out.write_text(json.dumps(results, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(results, indent=2, sort_keys=True))
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
