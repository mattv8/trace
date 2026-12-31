import base64
import hashlib
import json
import threading

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from driver.entities import SUBSCRIPTIONS, discovery, validate_discovery
from driver.standin import STANDIN_TARGET
from driver.updater import OTA_SLOT_BYTES, Fault, OtaUploader, manifest
from fakes import discovery_configs
from netsim import pki, secrets
from netsim.peer import BrokerPeer, Message


@pytest.fixture
def configs():
    return discovery_configs()


def test_discovery_validation(configs):
    assert validate_discovery(configs) == []
    topic = "homeassistant/button/garage_controller_door/config"
    removed = configs.pop(topic)
    assert any(topic in problem for problem in validate_discovery(configs))
    configs[topic] = removed
    del removed["command_topic"]
    assert any("command_topic" in problem and topic in problem for problem in validate_discovery(configs))
    removed["command_topic"] = "garage/controller/command/door"
    removed["unique_id"] = "wrong"
    assert any("unique_id" in problem and topic in problem for problem in validate_discovery(configs))
    removed["availability_topic"] = "wrong"
    assert any("availability_topic" in problem for problem in validate_discovery(configs))
    configs["homeassistant/button/extra/config"] = {}
    assert any("extra" in problem for problem in validate_discovery(configs))


@pytest.mark.parametrize(("topic", "field", "value"), [
    ("homeassistant/button/garage_controller_door/config", "command_topic", "garage/controller/command/light"),
    ("homeassistant/button/garage_controller_door/config", "payload_press", "OPEN"),
    ("homeassistant/sensor/garage_controller_ip/config", "state_topic", "garage/controller/diagnostics/rssi"),
    ("homeassistant/update/garage_controller_firmware/config", "payload_install", "INSTALL:9.9.9"),
    ("homeassistant/button/garage_controller_door/config", "device", {"identifiers": ["other"]}),
])
def test_discovery_rejects_wrong_present_value(configs, topic, field, value):
    configs[topic][field] = value
    assert any(topic in problem for problem in validate_discovery(configs))


@pytest.mark.parametrize("version", ["latest", "01.2.3", "1.2", "1000000000.2.3"])
def test_discovery_rejects_matching_invalid_update_version(configs, version):
    topic = "homeassistant/update/garage_controller_firmware/config"
    configs[topic]["state_topic"] = f"garage/controller/update/{version}/state"
    configs[topic]["payload_install"] = f"INSTALL:{version}"
    assert any(topic in problem for problem in validate_discovery(configs))





@pytest.fixture
def uploader(tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    path = tmp_path / "signing.pem"
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
    return OtaUploader("garage-controller.local", "127.0.0.1", tmp_path / "cert", "a" * 64, path), key


def test_manifest_and_signature(uploader):
    sender, key = uploader
    image = b"sample image"
    expected = b"standin\n1.2.3\n12\n" + hashlib.sha256(image).hexdigest().encode() + b"\n"
    assert manifest("1.2.3", len(image), hashlib.sha256(image).hexdigest(), STANDIN_TARGET) == expected
    request = sender._prepare(image, "1.2.3", None, STANDIN_TARGET)
    signature = base64.b64decode(request.headers["X-Signature"])
    key.public_key().verify(signature, expected, ec.ECDSA(hashes.SHA256()))
    with pytest.raises(InvalidSignature):
        key.public_key().verify(signature, expected + b"x", ec.ECDSA(hashes.SHA256()))


@pytest.mark.parametrize(("fault", "expected"), [
    (Fault.WRONG_TOKEN, {"token"}),
    (Fault.BAD_SIGNATURE, {"signature"}),
    (Fault.DIGEST_MISMATCH, {"digest"}),
    (Fault.SIZE_MISMATCH, {"signed-size"}),
    (Fault.CUT_UPLOAD, {"cut"}),
    (Fault.OVERSIZE, {"oversize"}),
    (Fault.MISSING_HEADERS, {"missing-headers"}),
])
def test_faults_change_one_semantic(uploader, fault, expected):
    sender, key = uploader
    image = bytes(OTA_SLOT_BYTES + 1) if fault == Fault.OVERSIZE else b"sample image"
    request = sender._prepare(image, "1.2.3", fault, STANDIN_TARGET)
    baseline = sender._prepare(image, "1.2.3", None, STANDIN_TARGET)
    headers = request.headers
    delta = set()
    if headers["Authorization"] != baseline.headers["Authorization"]:
        delta.add("token")
    if request.cut != baseline.cut:
        delta.add("cut")
    assert request.body == baseline.body == image
    assert headers["Content-Length"] == str(len(image))
    if len(request.body) > OTA_SLOT_BYTES:
        delta.add("oversize")
    if set(headers) != set(baseline.headers):
        assert set(baseline.headers) - set(headers) == {"X-Version", "X-SHA256", "X-Signature"}
        delta.add("missing-headers")
    else:
        assert headers["X-Version"] == baseline.headers["X-Version"]
        assert headers["Content-Type"] == baseline.headers["Content-Type"]
        if headers["X-SHA256"] != baseline.headers["X-SHA256"]:
            delta.add("digest")
        signature = base64.b64decode(headers["X-Signature"])
        signed = manifest("1.2.3", len(image), headers["X-SHA256"], STANDIN_TARGET)
        try:
            key.public_key().verify(signature, signed, ec.ECDSA(hashes.SHA256()))
        except InvalidSignature:
            larger = manifest("1.2.3", len(image) + 1, headers["X-SHA256"], STANDIN_TARGET)
            try:
                key.public_key().verify(signature, larger, ec.ECDSA(hashes.SHA256()))
                delta.add("signed-size")
            except InvalidSignature:
                delta.add("signature")
    assert delta == expected


def test_discovery_collects_late_extra(tmp_path, configs, monkeypatch):
    pki.generate(tmp_path, "TraceNet")
    state = secrets.load(tmp_path)
    ha = BrokerPeer("broker", 8883, state.ca, state.ha, topics=SUBSCRIPTIONS)
    ha._messages.extend(Message(topic, json.dumps(config).encode(), 0, True) for topic, config in configs.items())

    waiting = threading.Event()
    wait = ha._condition.wait

    def observe_wait(timeout=None):
        waiting.set()
        return wait(timeout)

    monkeypatch.setattr(ha._condition, "wait", observe_wait)

    def later():
        if not waiting.wait(5):
            return
        with ha._condition:
            ha._messages.append(Message("homeassistant/button/extra/config", b"{}", 0, True))
            ha._condition.notify_all()

    thread = threading.Thread(target=later)
    thread.start()
    try:
        result = discovery(ha, 0.15)
    finally:
        waiting.set()
        thread.join(timeout=5)
    assert not thread.is_alive()
    assert len(result) == 10
    assert any("extra" in problem for problem in validate_discovery(result))
