"""A stand-in for this firmware's network behaviour: a test double, not firmware and not evidence about firmware."""

import base64
import hashlib
import hmac
import json
import re
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import paho.mqtt.client as mqtt
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from netsim import secrets

from driver.entities import AVAILABILITY, COMMAND, VERSION_PATTERN
from driver.updater import OTA_SLOT_BYTES

INSTALLED = (1, 0, 0)
VERSION = "2.0.0"


def _discovery_configs(version: str) -> dict[str, dict]:
    configs = {}
    for kind, names in (("button", ("door", "light", "lock")),
                        ("sensor", ("rssi", "uptime", "firmware", "ip", "reset_reason"))):
        for name in names:
            config = {
                "name": f"Garage {name}", "unique_id": f"garage_controller_{name}",
                "availability_topic": AVAILABILITY,
                "device": {"identifiers": ["garage_controller"], "name": "Garage controller"},
            }
            if kind == "button":
                config.update(command_topic=f"{COMMAND}/{name}", payload_press="PRESS")
            else:
                config.update(state_topic=f"garage/controller/diagnostics/{name}", entity_category="diagnostic")
            configs[f"homeassistant/{kind}/garage_controller_{name}/config"] = config
    configs["homeassistant/update/garage_controller_firmware/config"] = {
        "name": "Garage firmware update", "unique_id": "garage_controller_update",
        "device_class": "firmware", "state_topic": f"garage/controller/update/{version}/state",
        "command_topic": f"{COMMAND}/update", "payload_install": f"INSTALL:{version}",
        "availability_topic": AVAILABILITY,
        "device": {"identifiers": ["garage_controller"], "name": "Garage controller"},
    }
    return configs


# The name this stand-in's update check expects in a manifest's first line. The stand-in is a test double; this
# is its name, and it is test data, not a name of any board.
STANDIN_TARGET = "standin"


def _check_headers(headers, state: secrets.Secrets) -> int:
    if not hmac.compare_digest(headers.get("Authorization", ""), f"Bearer {state.ota_token}"):
        return 401
    version = headers.get("X-Version", "")
    digest = headers.get("X-SHA256", "")
    signature = headers.get("X-Signature", "")
    try:
        size = int(headers.get("Content-Length", "0"))
        if (size <= 0 or not VERSION_PATTERN.fullmatch(version)
                or tuple(map(int, version.split("."))) <= INSTALLED
                or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            return 400
        manifest = f"{STANDIN_TARGET}\n{version}\n{size}\n{digest}\n".encode("ascii")
        key = serialization.load_pem_public_key(state.signing_public_key.read_bytes())
        key.verify(base64.b64decode(signature, validate=True), manifest, ec.ECDSA(hashes.SHA256()))
    except (ValueError, TypeError, InvalidSignature):
        return 400
    if size > OTA_SLOT_BYTES:
        return 400
    return 200


def _check_upload(headers, body: bytes, state: secrets.Secrets) -> int:
    status = _check_headers(headers, state)
    if status != 200:
        return status
    if len(body) != int(headers["Content-Length"]) or hashlib.sha256(body).hexdigest() != headers["X-SHA256"]:
        return 400
    return 200


def _publish_discovery(client) -> None:
    for topic, config in _discovery_configs(VERSION).items():
        client.publish(topic, json.dumps(config), qos=1 if "/update/" in topic else 0, retain=True)


def _handler(state: secrets.Secrets):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path != "/update":
                self.send_error(404)
                return
            status = _check_headers(self.headers, state)
            if status == 200:
                self.connection.settimeout(3)
                try:
                    body = self.rfile.read(int(self.headers["Content-Length"]))
                    status = _check_upload(self.headers, body, state)
                except (TimeoutError, OSError):
                    status = 400
            elif status == 400:
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if OTA_SLOT_BYTES < size <= OTA_SLOT_BYTES * 2:
                        self.connection.settimeout(3)
                        self.rfile.read(size)
                except (TimeoutError, OSError, ValueError):
                    pass
            try:
                self.send_response(status)
                self.send_header("Content-Length", "0")
                self.end_headers()
            except OSError:
                pass

        def log_message(self, format, *args):
            pass

    return Handler


def serve() -> None:
    state = secrets.load()
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="garage_controller", protocol=mqtt.MQTTv311)
    client.username_pw_set(state.board.user, state.board.password)
    client.tls_set(ca_certs=str(state.ca))
    client.will_set(AVAILABILITY, b"offline", qos=0, retain=True)
    ready = threading.Event()
    subscriptions = set()

    def connected(client, userdata, flags, reason, properties):
        if reason.is_failure:
            return
        for topic in (f"{COMMAND}/+", "homeassistant/status"):
            result, mid = client.subscribe(topic, qos=0)
            if result == mqtt.MQTT_ERR_SUCCESS:
                subscriptions.add(mid)

    def subscribed(client, userdata, mid, reasons, properties):
        if any(reason.is_failure for reason in reasons):
            return
        subscriptions.discard(mid)
        if not subscriptions:
            _publish_discovery(client)
            client.publish(AVAILABILITY, b"online", qos=0, retain=True)
            ready.set()

    def message(client, userdata, msg):
        if msg.topic == "homeassistant/status" and msg.payload == b"online":
            _publish_discovery(client)
        elif (msg.topic in {f"{COMMAND}/{name}" for name in ("door", "light", "lock")}
              and msg.payload == b"PRESS" and not msg.retain and msg.qos == 0):
            client.publish("garage/controller/event/press", msg.topic.rsplit("/", 1)[1], qos=0)

    client.on_connect, client.on_subscribe, client.on_message = connected, subscribed, message
    client.connect("broker.netsim.test", 8883)
    client.loop_start()
    if not ready.wait(20):
        raise TimeoutError("stand-in MQTT subscriptions not ready")

    server = ThreadingHTTPServer(("0.0.0.0", 443), _handler(state))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(state.device_cert, state.device_key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        client.disconnect()
        client.loop_stop()
