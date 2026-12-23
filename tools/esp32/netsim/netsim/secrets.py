import json
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path("/run/netsim")
EMULATOR_ROOT = Path("/run/netsim-emulator")


@dataclass(frozen=True)
class Account:
    user: str
    password: str = field(repr=False)


@dataclass(frozen=True)
class Secrets:
    ca: Path
    broker_cert: Path
    broker_key: Path
    device_cert: Path
    device_key: Path
    ota_token: str = field(repr=False)
    signing_key: Path
    signing_public_key: Path
    board: Account
    ha: Account
    provision: dict = field(repr=False)


def load(root: Path = ROOT) -> Secrets:
    (root / "ready").stat()
    accounts = json.loads((root / "accounts.json").read_text())
    return Secrets(
        ca=root / "ca.pem",
        broker_cert=root / "broker.crt",
        broker_key=root / "broker.key",
        device_cert=root / "device.crt",
        device_key=root / "device.key",
        ota_token=(root / "ota.token").read_text(),
        signing_key=root / "signing.pem",
        signing_public_key=root / "signing.pub.pem",
        board=Account(**accounts["board"]),
        ha=Account(**accounts["ha"]),
        provision=json.loads((root / "provision.json").read_text()),
    )
