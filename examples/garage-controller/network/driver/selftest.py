"""Socket checks of a stand-in, not firmware or evidence about firmware."""

import json
import socket
import ssl
import struct
import threading
import time

import paho.mqtt.client as mqtt
from netsim import secrets
from netsim.peer import BrokerPeer
from netsim.ports import broker_ports

from driver import standin
from driver.entities import (
    DISCOVERY,
    SUBSCRIPTIONS,
    birth,
    discovery,
    press,
    validate_discovery,
)
from driver.updater import OTA_SLOT_BYTES, Fault, OtaUploader

BROKER = "broker.netsim.test"
BROKER_PORT = 8883


def _session(state, *, protocol: str = "3.1.1") -> BrokerPeer:
    return BrokerPeer(BROKER, BROKER_PORT, state.ca, state.ha, topics=SUBSCRIPTIONS, protocol=protocol)


def _tls(state):
    context = ssl.create_default_context(cafile=str(state.ca))
    with context.wrap_socket(socket.create_connection((BROKER, BROKER_PORT), 5), server_hostname=BROKER):
        pass
    try:
        with context.wrap_socket(socket.create_connection((BROKER, BROKER_PORT), 5),
                                 server_hostname="wrong.netsim.test"):
            pass
    except ssl.SSLCertVerificationError:
        return
    raise AssertionError("wrong hostname accepted")


def _permissions(state):
    connected, acknowledged = threading.Event(), threading.Event()
    results = {}
    board = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="netsim_board_acl", protocol=mqtt.MQTTv5)
    board.username_pw_set(state.board.user, state.board.password)
    board.tls_set(ca_certs=str(state.ca))

    def on_connect(client, userdata, flags, reason, properties):
        if not reason.is_failure:
            connected.set()

    def on_publish(client, userdata, mid, reason, properties):
        results[mid] = reason.value
        acknowledged.set()

    board.on_connect, board.on_publish = on_connect, on_publish
    board.connect(BROKER, BROKER_PORT)
    board.loop_start()
    try:
        assert connected.wait(10)
        with _session(state, protocol="5") as peer:
            for name in ("door", "light", "lock", "update"):
                topic = f"garage/controller/command/{name}"
                for retain in (False, True):
                    code = peer.publish(topic, b"INERT_POLICY_CHECK", qos=1, retain=retain)
                    assert code == 135 if retain else code in (0, 16)
                    acknowledged.clear()
                    sent = board.publish(topic, b"INERT_POLICY_CHECK", qos=1, retain=retain)
                    assert acknowledged.wait(10) and results[sent.mid] == 135
            assert peer.publish("garage/controller/availability", b"invalid", qos=1) == 135
    finally:
        board.disconnect()
        board.loop_stop()


def _discovery(state):
    with _session(state) as peer:
        configs = discovery(peer, 2)
        _check_discovery(configs)
        before = len(peer.messages(DISCOVERY))
        birth(peer)
        time.sleep(2)
        fresh = peer.messages(DISCOVERY)[before:]
        assert len({message.topic for message in fresh}) == 9
        assert all(not message.retain for message in fresh)
        assert any("/update/" in message.topic and message.qos == 1 for message in fresh)
        _check_discovery({message.topic: json.loads(message.payload) for message in fresh})


def _check_discovery(configs):
    assert len(configs) == 9 and not validate_discovery(configs)


def _press(state):
    with _session(state, protocol="5") as peer:
        press(peer, "door")
        peer.wait_for("garage/controller/event/press", lambda message: message.payload == b"door", 10)
        previous = len(peer.messages("garage/controller/event/press"))
        assert press(peer, "door", qos=1, retain=True) == 135
        time.sleep(0.5)
        assert len(peer.messages("garage/controller/event/press")) == previous


def _ntp():
    request = bytearray(48)
    request[0] = 0x23
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        client.settimeout(1)
        client.sendto(request, ("ntp.netsim.test", 123))
        response, _ = client.recvfrom(512)
    seconds, fraction = struct.unpack("!II", response[40:48])
    assert response[0] & 7 == 4
    assert abs(seconds - 2_208_988_800 + fraction / 2**32 - time.time()) < 2


def _ota(state):
    uploader = OtaUploader("garage-controller.local", "garage-controller.local",
                           state.device_cert, state.ota_token, state.signing_key)
    image = b"netsim stand-in synthetic firmware image"

    def expect(result, status):
        assert result.status == status and result.error is None

    expect(uploader.upload(image, "2.0.0", target=standin.STANDIN_TARGET), 200)
    for fault in (Fault.WRONG_TOKEN, Fault.BAD_SIGNATURE, Fault.DIGEST_MISMATCH, Fault.SIZE_MISMATCH):
        expect(uploader.upload(image, "2.0.0", fault=fault, target=standin.STANDIN_TARGET), 401 if fault == Fault.WRONG_TOKEN else 400)
    expect(uploader.upload(_oversized_image(), "2.0.0", fault=Fault.OVERSIZE, target=standin.STANDIN_TARGET), 400)
    expect(uploader.upload(image, "0.0.1", target=standin.STANDIN_TARGET), 400)
    request = uploader._prepare(image, "2.0.0", None, standin.STANDIN_TARGET)
    assert standin._check_upload(request.headers, image[:-1], state) == 400
    cut = uploader.upload(image, "2.0.0", fault=Fault.CUT_UPLOAD, target=standin.STANDIN_TARGET)
    # The stand-in answers a cut upload with 400 when its own 3 s wait for the body ends; the client waits for that answer.
    expect(cut, 400)
    expect(uploader.upload(image, "2.0.0", target=standin.STANDIN_TARGET), 200)


def _oversized_image() -> bytes:
    return bytes(OTA_SLOT_BYTES + 1)


def _ports():
    ports = broker_ports()
    assert ports[8883] and not any(value for port, value in ports.items() if port != 8883)


def run() -> int:
    state = secrets.load()
    failures = 0
    for name, check in (("broker TLS", _tls), ("broker ACL", _permissions), ("discovery", _discovery),
                        ("press echo", _press), ("NTP", lambda _: _ntp()),
                        ("OTA", _ota), ("peer ports", lambda _: _ports())):
        try:
            check(state)
        except Exception:  # noqa: BLE001
            failures += 1
            print(f"FAIL {name} — stand-in, not firmware and not evidence about firmware", flush=True)
        else:
            print(f"PASS {name} — stand-in, not firmware and not evidence about firmware", flush=True)
    return int(bool(failures))
