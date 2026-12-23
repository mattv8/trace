import json
import socket
import threading
from http.server import HTTPServer
from types import SimpleNamespace

import pytest
from driver import selftest, standin
from driver.entities import validate_discovery
from driver.standin import STANDIN_TARGET
from driver.updater import OTA_SLOT_BYTES, Fault, OtaUploader, UploadResult
from netsim import pki, secrets
from netsim.peer import Message


def test_discovery_matches_driver_contract():
    configs = standin._discovery_configs("2.0.0")
    assert len(configs) == 9
    assert validate_discovery(configs) == []


def test_manifest_and_authentication(tmp_path):
    pki.generate(tmp_path, "TraceNet")
    state = secrets.load(tmp_path)
    uploader = OtaUploader("garage-controller.local", "127.0.0.1", state.device_cert,
                           state.ota_token, state.signing_key)
    image = b"synthetic image"
    valid = uploader._prepare(image, "2.0.0", None, STANDIN_TARGET)
    status = standin._check_upload(valid.headers, image, state)
    assert status == 200
    for fault in (Fault.WRONG_TOKEN, Fault.BAD_SIGNATURE, Fault.DIGEST_MISMATCH, Fault.SIZE_MISMATCH):
        request = uploader._prepare(image, "2.0.0", fault, STANDIN_TARGET)
        status = standin._check_upload(request.headers, image, state)
        assert status == (401 if fault == Fault.WRONG_TOKEN else 400)
    old = uploader._prepare(image, "0.0.1", None, STANDIN_TARGET)
    status = standin._check_upload(old.headers, image, state)
    assert status == 400
    status = standin._check_upload(valid.headers, image[:-1], state)
    assert status == 400


def test_oversize_signature_precedes_slot_check(tmp_path, monkeypatch):
    pki.generate(tmp_path, "TraceNet")
    state = secrets.load(tmp_path)
    uploader = OtaUploader("device", "device", state.device_cert, state.ota_token, state.signing_key)
    oversize = bytes(OTA_SLOT_BYTES + 1)
    request = uploader._prepare(oversize, "2.0.0", Fault.OVERSIZE, STANDIN_TARGET)
    assert int(request.headers["Content-Length"]) == OTA_SLOT_BYTES + 1
    real_load = standin.serialization.load_pem_public_key
    attempted, verified = [], []

    class Key:
        def __init__(self, pem):
            self.key = real_load(pem)

        def verify(self, *args):
            attempted.append(True)
            self.key.verify(*args)
            verified.append(True)

    monkeypatch.setattr(standin.serialization, "load_pem_public_key", Key)
    status = standin._check_headers(request.headers, state)
    assert status == 400
    assert attempted == [True]
    assert verified == [True]
    attempted.clear()
    verified.clear()
    mismatch = uploader._prepare(b"small", "2.0.0", Fault.SIZE_MISMATCH, STANDIN_TARGET)
    assert int(mismatch.headers["Content-Length"]) == 5
    status = standin._check_headers(mismatch.headers, state)
    assert status == 400
    assert attempted == [True]
    assert not verified


def test_selftest_ota_rejects_unresponsive_server(monkeypatch):
    class StopsAfterFirst:
        def __init__(self, *args):
            self.calls = 0

        def upload(self, *args, **kwargs):
            self.calls += 1
            return UploadResult(200 if self.calls == 1 else None, "", None if self.calls == 1 else "offline")

    monkeypatch.setattr(selftest, "OtaUploader", StopsAfterFirst)
    state = SimpleNamespace(device_cert=None, ota_token="", signing_key=None)
    with pytest.raises(AssertionError):
        selftest._ota(state)


def test_selftest_ota_rejects_wrong_cut_error(monkeypatch):
    class Uploader:
        def __init__(self, *args):
            pass

        def upload(self, image, version, *, fault=None, target):
            if fault == Fault.CUT_UPLOAD:
                return UploadResult(None, "", "connection failed")
            if version == "0.0.1" or fault:
                return UploadResult(401 if fault == Fault.WRONG_TOKEN else 400, "", None)
            return UploadResult(200, "", None)

        def _prepare(self, *args):
            return SimpleNamespace(headers={})

    monkeypatch.setattr(selftest, "OtaUploader", Uploader)
    monkeypatch.setattr(standin, "_check_upload", lambda *args: 400)
    with pytest.raises(AssertionError):
        selftest._ota(SimpleNamespace(device_cert=None, ota_token="", signing_key=None))


def test_http_handler_rejects_incomplete_body(tmp_path):
    pki.generate(tmp_path, "TraceNet")
    state = secrets.load(tmp_path)
    uploader = OtaUploader("device", "device", state.device_cert, state.ota_token, state.signing_key)
    image = b"synthetic image"
    prepared = uploader._prepare(image, "2.0.0", None, STANDIN_TARGET)
    with HTTPServer(("127.0.0.1", 0), standin._handler(state)) as server:
        thread = threading.Thread(target=server.handle_request)
        thread.start()
        try:
            with socket.create_connection(server.server_address, timeout=3) as client:
                headers = b"".join(f"{key}: {value}\r\n".encode() for key, value in prepared.headers.items())
                client.sendall(b"POST /update HTTP/1.0\r\n" + headers + b"\r\n" + image[:-1])
                client.shutdown(socket.SHUT_WR)
                response = client.recv(1024)
            assert response.startswith(b"HTTP/1.0 400 ")
        finally:
            thread.join(timeout=4)


@pytest.mark.parametrize("defect", ["wrong", "extra"])
def test_selftest_discovery_rejects_defects(defect):
    configs = standin._discovery_configs("2.0.0")
    if defect == "wrong":
        configs["homeassistant/button/garage_controller_door/config"]["command_topic"] = "wrong"
    else:
        configs["homeassistant/button/extra/config"] = {}
    with pytest.raises(AssertionError):
        selftest._check_discovery(configs)


def test_update_discovery_published_qos_one():
    messages = []
    client = SimpleNamespace(publish=lambda topic, payload, qos, retain: messages.append((topic, qos, retain)))
    standin._publish_discovery(client)
    update = [entry for entry in messages if "/update/" in entry[0]]
    assert len(update) == 1 and update[0][1:] == (1, True)


def test_birth_requires_fresh_discovery(monkeypatch):
    class RetainedOnly:
        """The retained configurations are there, but nothing is published again after the birth."""

        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def wait_messages(self, predicate, timeout):
            return [Message(topic, json.dumps(config).encode(), 0, True)
                    for topic, config in standin._discovery_configs("2.0.0").items()]

        def messages(self, topic):
            return []

        def publish(self, topic, payload, **kwargs):
            pass

    monkeypatch.setattr(selftest, "BrokerPeer", lambda *args, **kwargs: RetainedOnly())
    monkeypatch.setattr(selftest.time, "sleep", lambda _: None)
    with pytest.raises(AssertionError):
        selftest._discovery(SimpleNamespace(ca=None, ha=None))
