import json
import socket
import ssl
import threading
from http.server import HTTPServer
from types import SimpleNamespace

import pytest
from driver import selftest, standin
from driver.entities import validate_discovery
from driver.standin import STANDIN_TARGET
from driver.updater import Fault, OtaUploader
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


def test_uploader_against_loopback_stand_in(tmp_path):
    pki.generate(tmp_path, "TraceNet")
    state = secrets.load(tmp_path)
    with HTTPServer(("127.0.0.1", 0), standin._handler(state)) as server:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(state.broker_cert, state.broker_key)
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            uploader = OtaUploader("broker.netsim.test", "127.0.0.1", state.ca,
                                   state.ota_token, state.signing_key, port=server.server_port)
            uploader.answer_wait_s = 0.05
            image = b"synthetic image"
            for fault, status in ((None, 200), (Fault.WRONG_TOKEN, 401), (Fault.DIGEST_MISMATCH, 400),
                                  (Fault.CUT_UPLOAD, 400)):
                result = uploader.upload(image, "2.0.0", fault=fault, target=STANDIN_TARGET)
                assert result.status == status, (fault, result)
                assert result.error is None
        finally:
            server.shutdown()
            thread.join(timeout=5)
            assert not thread.is_alive()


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
    with pytest.raises(AssertionError):
        selftest._discovery(SimpleNamespace(ca=None, ha=None))
