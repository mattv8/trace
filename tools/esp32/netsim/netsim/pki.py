import json
import os
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def _key():
    return ec.generate_private_key(ec.SECP256R1())


def _private(key) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def _certificate(name, key, issuer, issuer_key, *, ca=False):
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer or subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
    )
    if not ca:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False
        )
    return builder.sign(issuer_key or key, hashes.SHA256())


def _write(root: Path, name: str, data: bytes) -> None:
    path = root / name
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as stream:
        os.fchmod(stream.fileno(), 0o640)
        stream.write(data)


def generate(root: Path, wifi_ssid: str, emulator_root: Path | None = None, *,
             acl_path: Path, device_host: str) -> None:
    """Write the generated material into root (the shared secrets volume), and the Wi-Fi
    passphrase file into emulator_root (the emulator's own volume, when given)."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "ready").unlink(missing_ok=True)
    if not 0 < len(wifi_ssid.encode()) <= 32 or "\0" in wifi_ssid:
        raise ValueError("Wi-Fi SSID must be 1–32 bytes without NUL")
    ca_key = _key()
    ca = _certificate("netsim CA", ca_key, None, None, ca=True)
    broker_key = _key()
    broker = _certificate("broker.netsim.test", broker_key, ca.subject, ca_key)
    device_key = _key()
    device = _certificate(device_host, device_key, None, None)
    signing_key = _key()
    ca_pem = ca.public_bytes(serialization.Encoding.PEM)
    device_pem = device.public_bytes(serialization.Encoding.PEM)
    device_private = _private(device_key)
    accounts = {
        "board": {"user": "device", "password": secrets.token_hex(24)},
        "ha": {"user": "observer", "password": secrets.token_hex(24)},
    }
    token = secrets.token_hex(32)
    wifi_password = secrets.token_hex(16)
    provision = {
        "command": "configure",
        "wifi": {"ssid": wifi_ssid, "password": wifi_password},
        "mqtt": {
            "host": "broker.netsim.test",
            "port": 8883,
            **accounts["board"],
            "ca": ca_pem.decode(),
        },
        "ota": {"token": token, "cert": device_pem.decode(), "key": device_private.decode()},
        "ntp": "ntp.netsim.test",
    }
    files = {
        "ca.pem": ca_pem,
        "broker.crt": broker.public_bytes(serialization.Encoding.PEM),
        "broker.key": _private(broker_key),
        "device.crt": device_pem,
        "device.key": device_private,
        "ota.token": token.encode(),
        "accounts.json": json.dumps(accounts).encode(),
        "provision.json": (json.dumps(provision) + "\n").encode(),
    }
    files["signing.pem"] = _private(signing_key)
    files["signing.pub.pem"] = signing_key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    for name, data in files.items():
        _write(root, name, data)
    if emulator_root is not None:
        _write(emulator_root, "wifi.pass", f"{wifi_password}\n".encode("ascii"))
        os.chmod(emulator_root / "wifi.pass", 0o440)
    emqx = root / "emqx"
    emqx.mkdir(exist_ok=True, mode=0o750)
    emqx.chmod(0o750)
    users = "user_id,password,is_superuser\n" + "".join(
        f"{account['user']},{account['password']},false\n" for account in accounts.values()
    )
    _write(emqx, "users.csv", users.encode())
    _write(emqx, "acl.conf", acl_path.read_bytes())
    _write(root, ".ready", b"")
    os.replace(root / ".ready", root / "ready")
