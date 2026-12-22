"""Create a synthetic P-256 test key pair in an empty directory. Never a release key.

The private key is written with mode 0600 and is never printed.
"""

import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pins
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec


def write_private(path: Path, data: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)


def main(directory: Path) -> int:
    if any(directory.iterdir()):
        raise SystemExit("key directory is not empty")
    key = ec.generate_private_key(ec.SECP256R1())
    write_private(
        directory / "test-ota-private.pem",
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    (directory / "test-ota-public.pem").write_bytes(public)
    (directory / "KIND").write_text(pins.kind_file(public), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1])))
