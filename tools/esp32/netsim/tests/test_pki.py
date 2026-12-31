import json
import os
import re

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from netsim import pki, secrets


def test_suite_acl_and_device_hostname_are_used(tmp_path):
    acl = tmp_path / "suite-acl.conf"
    acl.write_text("suite policy\n")
    output = tmp_path / "output"
    pki.generate(output, "TraceNet", acl_path=acl, device_host="sensor.example")
    assert (output / "emqx" / "acl.conf").read_text() == "suite policy\n"
    device = x509.load_pem_x509_certificate((output / "device.crt").read_bytes())
    assert device.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName) == ["sensor.example"]


def test_generated_identities_and_provision(tmp_path):
    pki.generate(tmp_path, "TraceNet")
    ca = x509.load_pem_x509_certificate((tmp_path / "ca.pem").read_bytes())
    broker = x509.load_pem_x509_certificate((tmp_path / "broker.crt").read_bytes())
    ca.public_key().verify(broker.signature, broker.tbs_certificate_bytes, ec.ECDSA(hashes.SHA256()))
    broker_key = serialization.load_pem_private_key((tmp_path / "broker.key").read_bytes(), None)
    assert broker.public_key().public_numbers() == broker_key.public_key().public_numbers()
    assert broker.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName) == ["broker.netsim.test"]
    device = x509.load_pem_x509_certificate((tmp_path / "device.crt").read_bytes())
    assert ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is True
    for leaf in (broker, device):
        assert leaf.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is False
    assert broker.issuer == ca.subject
    assert device.issuer == device.subject
    device.public_key().verify(device.signature, device.tbs_certificate_bytes, ec.ECDSA(hashes.SHA256()))
    key = serialization.load_pem_private_key((tmp_path / "device.key").read_bytes(), None)
    assert isinstance(key.curve, ec.SECP256R1)
    assert device.public_key().public_numbers() == key.public_key().public_numbers()
    assert device.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName) == ["widget.netsim.test"]
    if not re.fullmatch(r"[0-9a-f]{64}", (tmp_path / "ota.token").read_text()):
        pytest.fail("invalid OTA token format", pytrace=False)
    raw = (tmp_path / "provision.json").read_bytes()
    if len(raw) > 16384:
        pytest.fail("provisioning line exceeds maximum length", pytrace=False)
    config = json.loads(raw)
    assert config["command"] == "configure"
    assert config["wifi"]["ssid"] == "TraceNet"
    assert config["mqtt"]["host"] == "broker.netsim.test"
    assert config["mqtt"]["port"] == 8883
    assert config["ntp"] == "ntp.netsim.test"
    accounts = json.loads((tmp_path / "accounts.json").read_text())
    for actual, expected in (
        (config["mqtt"]["user"], accounts["board"]["user"]),
        (config["mqtt"]["password"], accounts["board"]["password"]),
        (config["mqtt"]["ca"], (tmp_path / "ca.pem").read_text()),
        (config["ota"]["token"], (tmp_path / "ota.token").read_text()),
        (config["ota"]["cert"], (tmp_path / "device.crt").read_text()),
        (config["ota"]["key"], (tmp_path / "device.key").read_text()),
    ):
        if actual != expected:
            pytest.fail("provisioning field differs from source", pytrace=False)
    assert 0 < len(config["wifi"]["ssid"].encode()) <= 32
    if not 16 <= len(config["wifi"]["password"].encode()) <= 63:
        pytest.fail("invalid Wi-Fi password length", pytrace=False)
    for key, limit in {"host": 253, "user": 128, "password": 256, "ca": 8192}.items():
        if not 0 < len(config["mqtt"][key].encode()) <= limit:
            pytest.fail("invalid MQTT field length", pytrace=False)
    for key, limit in {"token": 64, "cert": 4096, "key": 4096}.items():
        if not 0 < len(config["ota"][key].encode()) <= limit:
            pytest.fail("invalid OTA field length", pytrace=False)
    assert len(config["ntp"].encode()) <= 253
    assert (tmp_path / "ready").is_file()
    result = secrets.load(tmp_path)
    assert result.board.user == "device"
    assert result.ha.user == "observer"
    if result.provision["mqtt"]["password"] != result.board.password:
        pytest.fail("loaded password differs from provisioning", pytrace=False)
    if "password=" in repr(result.board):
        pytest.fail("account representation exposes password", pytrace=False)
    if "ota_token=" in repr(result) or "provision=" in repr(result):
        pytest.fail("secrets representation exposes credentials", pytrace=False)
    for path in (result.ca, result.broker_cert, result.broker_key, result.device_cert,
                 result.device_key, result.signing_key, result.signing_public_key):
        assert path.is_file()
    if result.ota_token != (tmp_path / "ota.token").read_text():
        pytest.fail("loaded OTA token differs from source", pytrace=False)


def test_generation_preserves_umask(tmp_path):
    original = os.umask(0o077)
    try:
        pki.generate(tmp_path, "TraceNet")
        assert os.umask(0o077) == 0o077
    finally:
        os.umask(original)


def test_failure_does_not_leave_ready(tmp_path, monkeypatch):
    write = pki._write

    def fail(root, name, data):
        if name == "acl.conf":
            raise RuntimeError("failure")
        write(root, name, data)

    monkeypatch.setattr(pki, "_write", fail)
    with pytest.raises(RuntimeError):
        pki.generate(tmp_path, "TraceNet")
    assert not (tmp_path / "ready").exists()
    assert (tmp_path / "emqx" / "users.csv").is_file()
    with pytest.raises(FileNotFoundError):
        secrets.load(tmp_path)


def test_invalid_ssid_removes_previous_ready(tmp_path):
    (tmp_path / "ready").touch()
    with pytest.raises(ValueError):
        pki.generate(tmp_path, "")
    assert not (tmp_path / "ready").exists()


def test_generated_file_permissions(tmp_path):
    pki.generate(tmp_path, "TraceNet")
    for name in ("broker.key", "device.key", "signing.pem", "ready"):
        assert (tmp_path / name).stat().st_mode & 0o777 == 0o640
    assert (tmp_path / "emqx").stat().st_mode & 0o777 == 0o750
