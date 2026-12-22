import base64
import hashlib
import json
import threading
import time
from types import SimpleNamespace

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from netsim import pki, secrets
from netsim.driver import Fault, HomeAssistant, Message, OtaUploader, validate_discovery


@pytest.fixture
def configs():
    result = {}
    for kind, names in {
        "button": ["door", "light", "lock"],
        "sensor": ["rssi", "uptime", "firmware", "ip", "reset_reason"],
        "update": ["firmware"],
    }.items():
        for name in names:
            uid = "garage_controller_" + ("update" if kind == "update" else name)
            config = {
                "name": "Garage " + name,
                "unique_id": uid,
                "availability_topic": "garage/controller/availability",
                "device": {"identifiers": ["garage_controller"], "name": "Garage controller"},
            }
            if kind == "button":
                config.update(command_topic=f"garage/controller/command/{name}", payload_press="PRESS")
            elif kind == "sensor":
                config.update(state_topic=f"garage/controller/diagnostics/{name}", entity_category="diagnostic")
            else:
                config.update(device_class="firmware", state_topic="garage/controller/update/1.2.3/state",
                              command_topic="garage/controller/command/update", payload_install="INSTALL:1.2.3")
            result[f"homeassistant/{kind}/garage_controller_{name}/config"] = config
    return result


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


def test_discovery_collects_late_extra(tmp_path, configs):
    pki.generate(tmp_path, "TraceNet")
    state = secrets.load(tmp_path)
    ha = HomeAssistant("broker", 8883, state.ca, state.ha)
    ha._messages.extend(Message(topic, json.dumps(config).encode(), 0, True) for topic, config in configs.items())

    def later():
        time.sleep(0.05)
        with ha._condition:
            ha._messages.append(Message("homeassistant/button/extra/config", b"{}", 0, True))
            ha._condition.notify_all()

    thread = threading.Thread(target=later)
    thread.start()
    result = ha.discovery(0.15)
    thread.join()
    assert len(result) == 10
    assert any("extra" in problem for problem in validate_discovery(result))


def test_publish_callback_overlaps_paho_publish(tmp_path):
    pki.generate(tmp_path, "TraceNet")
    state = secrets.load(tmp_path)
    ha = HomeAssistant("broker", 8883, state.ca, state.ha, protocol="5")
    callback_finished = threading.Event()

    class FakeClient:
        def publish(self, topic, payload, qos, retain):
            def callback():
                ha._on_publish(None, None, 7, SimpleNamespace(value=135), None)
                callback_finished.set()

            thread = threading.Thread(target=callback, daemon=True)
            thread.start()
            if not callback_finished.wait(1):
                raise TimeoutError("callback blocked while publishing")
            return SimpleNamespace(rc=0, mid=7, wait_for_publish=lambda timeout: None, is_published=lambda: True)

    ha._client = FakeClient()
    assert ha.publish("test", b"x", qos=1) == 135


def test_publish_waits_for_current_message_after_recycled_mid(tmp_path):
    pki.generate(tmp_path, "TraceNet")
    state = secrets.load(tmp_path)
    ha = HomeAssistant("broker", 8883, state.ca, state.ha, protocol="5")

    class FakeInfo:
        rc = 0
        mid = 7

        def wait_for_publish(self, timeout):
            ha._on_publish(None, None, 7, SimpleNamespace(value=135), None)

        def is_published(self):
            return True

    class FakeClient:
        def publish(self, topic, payload, qos, retain):
            ha._on_publish(None, None, 7, SimpleNamespace(value=0), None)
            return FakeInfo()

    ha._client = FakeClient()
    assert ha.publish("test", b"x", qos=1) == 135


@pytest.fixture
def uploader(tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    path = tmp_path / "signing.pem"
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
    return OtaUploader("garage-controller.local", "127.0.0.1", tmp_path / "cert", "a" * 64, path), key


def test_manifest_and_signature(uploader):
    driver, key = uploader
    image = b"sample image"
    manifest = b"tinypico\n1.2.3\n12\n" + hashlib.sha256(image).hexdigest().encode() + b"\n"
    assert driver.manifest_text(image, "1.2.3") == manifest
    request = driver._prepare(image, "1.2.3", None)
    signature = base64.b64decode(request.headers["X-Signature"])
    key.public_key().verify(signature, manifest, ec.ECDSA(hashes.SHA256()))
    with pytest.raises(InvalidSignature):
        key.public_key().verify(signature, manifest + b"x", ec.ECDSA(hashes.SHA256()))


@pytest.mark.parametrize("fault", list(Fault))
def test_faults_change_one_semantic(uploader, fault):
    driver, key = uploader
    image = b"sample image"
    request = driver._prepare(image, "1.2.3", fault)
    headers = request.headers
    digest = hashlib.sha256(image).hexdigest()
    assert (headers["Authorization"] != "Bearer " + driver.token) == (fault == Fault.WRONG_TOKEN)
    assert (headers["X-SHA256"] != digest) == (fault == Fault.DIGEST_MISMATCH)
    assert request.body == image
    assert request.cut == (fault == Fault.CUT_UPLOAD)
    signature = base64.b64decode(headers["X-Signature"])
    signed = f"tinypico\n1.2.3\n{len(image) + (fault == Fault.SIZE_MISMATCH)}\n{headers['X-SHA256']}\n".encode()
    if fault == Fault.BAD_SIGNATURE:
        with pytest.raises(InvalidSignature):
            key.public_key().verify(signature, signed, ec.ECDSA(hashes.SHA256()))
    else:
        key.public_key().verify(signature, signed, ec.ECDSA(hashes.SHA256()))
