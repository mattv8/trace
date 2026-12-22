import base64
import hashlib
import http.client
import json
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Literal, Self

import paho.mqtt.client as mqtt
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from netsim.secrets import Account

AVAILABILITY = "garage/controller/availability"
OTA_SLOT_BYTES = 0x1E0000
COMMAND = "garage/controller/command"
DISCOVERY = "homeassistant/+/+/config"
ENTITIES = {
    **{f"homeassistant/button/garage_controller_{name}/config": f"garage_controller_{name}"
       for name in ("door", "light", "lock")},
    **{f"homeassistant/sensor/garage_controller_{name}/config": f"garage_controller_{name}"
       for name in ("rssi", "uptime", "firmware", "ip", "reset_reason")},
    "homeassistant/update/garage_controller_firmware/config": "garage_controller_update",
}
FIELDS = {
    "button": {"name", "unique_id", "command_topic", "payload_press", "availability_topic", "device"},
    "sensor": {"name", "unique_id", "state_topic", "availability_topic", "entity_category", "device"},
    "update": {"name", "unique_id", "device_class", "state_topic", "command_topic",
               "payload_install", "availability_topic", "device"},
}


@dataclass(frozen=True)
class Message:
    topic: str
    payload: bytes
    qos: int
    retain: bool


class HomeAssistant:
    def __init__(
        self, host: str, port: int, ca: Path, account: Account, *,
        client_id: str = "netsim_ha", protocol: Literal["3.1.1", "5"] = "3.1.1"
    ):
        if protocol not in ("3.1.1", "5"):
            raise ValueError("unsupported MQTT protocol")
        self.host, self.port, self.protocol = host, port, protocol
        self._client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2, client_id=client_id,
            protocol=mqtt.MQTTv5 if protocol == "5" else mqtt.MQTTv311,
        )
        self._client.username_pw_set(account.user, account.password)
        self._client.tls_set(ca_certs=str(ca))
        self._client.on_connect = self._on_connect
        self._client.on_subscribe = self._on_subscribe
        self._client.on_message = self._on_message
        self._client.on_publish = self._on_publish
        self._condition = threading.Condition()
        self._messages: list[Message] = []
        self._pubacks: dict[int, int] = {}
        self._pending: set[int] = set()
        self._publishing = False
        self._publish_lock = threading.Lock()
        self._subacks: set[int] = set()
        self._subscriptions: set[int] = set()
        self._connection_error = None
        self._connected = False

    def _on_connect(self, client, userdata, flags, reason, properties):
        with self._condition:
            if reason.is_failure:
                self._connection_error = str(reason)
            else:
                self._connected = True
                for topic in ("homeassistant/#", "garage/controller/diagnostics/+",
                              AVAILABILITY, "garage/controller/update/+/state",
                              "garage/controller/event/press"):
                    result, mid = client.subscribe(topic, qos=1)
                    if result != mqtt.MQTT_ERR_SUCCESS:
                        self._connection_error = f"subscribe failed: {result}"
                    self._subscriptions.add(mid)
            self._condition.notify_all()

    def _on_subscribe(self, client, userdata, mid, reasons, properties):
        with self._condition:
            if any(reason.is_failure for reason in reasons):
                self._connection_error = "subscription rejected"
            self._subacks.add(mid)
            self._condition.notify_all()

    def _on_message(self, client, userdata, message):
        with self._condition:
            self._messages.append(Message(message.topic, bytes(message.payload), message.qos, message.retain))
            self._condition.notify_all()

    def _on_publish(self, client, userdata, mid, reason, properties):
        with self._condition:
            if mid in self._pending or self._publishing:
                self._pubacks[mid] = reason.value
                self._condition.notify_all()

    def __enter__(self) -> Self:
        self._client.connect(self.host, self.port, keepalive=60)
        self._client.loop_start()
        try:
            with self._condition:
                ready = self._condition.wait_for(
                    lambda: self._connection_error is not None or
                    (self._connected and self._subscriptions <= self._subacks), timeout=10
                )
                if not ready:
                    raise TimeoutError("MQTT connection or subscription timed out")
                if self._connection_error:
                    raise ConnectionError(self._connection_error)
        except BaseException:
            self._client.disconnect()
            self._client.loop_stop()
            raise
        return self

    def __exit__(self, *exc) -> None:
        self._client.disconnect()
        self._client.loop_stop()

    def birth(self) -> None:
        self.publish("homeassistant/status", b"online")

    def press(self, name: str, *, payload: bytes = b"PRESS", qos: int = 0, retain: bool = False) -> int | None:
        return self.publish(f"{COMMAND}/{name}", payload, qos=qos, retain=retain)

    def install(self, version: str, *, qos: int = 0, retain: bool = False) -> int | None:
        return self.publish(f"{COMMAND}/update", f"INSTALL:{version}".encode(), qos=qos, retain=retain)

    def publish(self, topic: str, payload: bytes, *, qos: int = 0, retain: bool = False) -> int | None:
        with self._publish_lock:
            with self._condition:
                self._pubacks.clear()
                self._publishing = True
            try:
                info = self._client.publish(topic, payload, qos=qos, retain=retain)
            except BaseException:
                with self._condition:
                    self._publishing = False
                raise
            with self._condition:
                self._publishing = False
                if info.rc != mqtt.MQTT_ERR_SUCCESS:
                    raise ConnectionError(f"publish failed: {info.rc}")
                if self.protocol != "5" or qos != 1:
                    return None
                self._pending.add(info.mid)
            try:
                info.wait_for_publish(timeout=10)
                if not info.is_published():
                    raise TimeoutError("PUBACK timed out")
                with self._condition:
                    return self._pubacks.pop(info.mid)
            finally:
                with self._condition:
                    self._pending.discard(info.mid)

    def messages(self, topic_filter: str) -> list[Message]:
        with self._condition:
            return [message for message in self._messages if mqtt.topic_matches_sub(topic_filter, message.topic)]

    def wait_for(self, topic_filter: str, predicate: Callable[[Message], bool], timeout_s: float) -> Message:
        deadline = time.monotonic() + timeout_s
        with self._condition:
            while True:
                for message in self._messages:
                    if mqtt.topic_matches_sub(topic_filter, message.topic) and predicate(message):
                        return message
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"no matching message for {topic_filter}")
                self._condition.wait(remaining)

    def discovery(self, timeout_s: float) -> dict[str, dict]:
        deadline = time.monotonic() + timeout_s
        with self._condition:
            while True:
                configs = {}
                for message in self._messages:
                    if mqtt.topic_matches_sub(DISCOVERY, message.topic):
                        if message.payload:
                            configs[message.topic] = json.loads(message.payload)
                        else:
                            configs.pop(message.topic, None)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return configs
                self._condition.wait(remaining)


def validate_discovery(configs: dict[str, dict]) -> list[str]:
    problems = []
    for topic in sorted(ENTITIES.keys() - configs.keys()):
        problems.append(f"{topic}: missing entity")
    for topic in sorted(configs.keys() - ENTITIES.keys()):
        problems.append(f"{topic}: extra entity")
    for topic in sorted(ENTITIES.keys() & configs.keys()):
        config = configs[topic]
        if not isinstance(config, dict):
            problems.append(f"{topic}: invalid configuration")
            continue
        for field in sorted(FIELDS[topic.split("/")[1]] - config.keys()):
            problems.append(f"{topic}: missing {field}")
        if config.get("unique_id") != ENTITIES[topic]:
            problems.append(f"{topic}: incorrect unique_id")
        if config.get("availability_topic") != AVAILABILITY:
            problems.append(f"{topic}: incorrect availability_topic")
        device = config.get("device")
        if not isinstance(device, dict) or device.get("identifiers") != ["garage_controller"]:
            problems.append(f"{topic}: incorrect device identifiers")
        kind, entity = topic.split("/")[1:3]
        name = entity.removeprefix("garage_controller_")
        expected = {}
        if kind == "button":
            expected = {"command_topic": f"{COMMAND}/{name}", "payload_press": "PRESS"}
        elif kind == "sensor":
            expected = {"state_topic": f"garage/controller/diagnostics/{name}", "entity_category": "diagnostic"}
        else:
            expected = {"command_topic": f"{COMMAND}/update", "device_class": "firmware"}
            match = re.fullmatch(
                r"garage/controller/update/((?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2})/state",
                str(config.get("state_topic", "")),
            )
            if not match or config.get("payload_install") != f"INSTALL:{match.group(1)}":
                problems.append(f"{topic}: inconsistent update state_topic or payload_install")
        for field, value in expected.items():
            if config.get(field) != value:
                problems.append(f"{topic}: incorrect {field}")
    return problems


class Fault(Enum):
    """SIZE_MISMATCH signs a different size, so firmware rejects the signature."""

    WRONG_TOKEN = "wrong_token"
    BAD_SIGNATURE = "bad_signature"
    DIGEST_MISMATCH = "digest_mismatch"
    SIZE_MISMATCH = "size_mismatch"
    CUT_UPLOAD = "cut_upload"
    OVERSIZE = "oversize"


@dataclass(frozen=True)
class UploadResult:
    status: int | None
    body: str
    error: str | None


@dataclass(frozen=True)
class _Request:
    headers: dict[str, str]
    body: bytes
    cut: bool


def _manifest(version: str, size: int, digest: str) -> bytes:
    return f"tinypico\n{version}\n{size}\n{digest}\n".encode("ascii")


class OtaUploader:
    def __init__(self, host: str, address: str, device_cert: Path, token: str, signing_key: Path, *, port: int = 443):
        self.host, self.address, self.device_cert = host, address, device_cert
        self.token, self.signing_key, self.port = token, signing_key, port

    def manifest_text(self, image: bytes, version: str) -> bytes:
        return _manifest(version, len(image), hashlib.sha256(image).hexdigest())

    def _prepare(self, image: bytes, version: str, fault: Fault | None) -> _Request:
        digest = hashlib.sha256(image).hexdigest()
        if fault == Fault.DIGEST_MISMATCH:
            digest = ("0" if digest[0] != "0" else "1") + digest[1:]
        size = len(image) + (fault == Fault.SIZE_MISMATCH)
        manifest = _manifest(version, size, digest)
        key = serialization.load_pem_private_key(self.signing_key.read_bytes(), password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
            raise TypeError("signing key must be P-256")
        signature = key.sign(manifest + (b"x" if fault == Fault.BAD_SIGNATURE else b""), ec.ECDSA(hashes.SHA256()))
        token = self.token
        if fault == Fault.WRONG_TOKEN:
            token = ("0" if token[0] != "0" else "1") + token[1:]
        return _Request({
            "Authorization": f"Bearer {token}",
            "X-Version": version,
            "X-SHA256": digest,
            "X-Signature": base64.b64encode(signature).decode("ascii"),
            "Content-Type": "application/octet-stream",
            "Content-Length": str(len(image)),
        }, image, fault == Fault.CUT_UPLOAD)

    def upload(self, image: bytes, version: str, *, fault: Fault | None = None) -> UploadResult:
        request = self._prepare(image, version, fault)
        context = ssl.create_default_context(cafile=str(self.device_cert))
        connection = http.client.HTTPSConnection(self.host, self.port, context=context, timeout=60)
        connection._create_connection = lambda endpoint, timeout, source_address: socket.create_connection(
            (self.address, endpoint[1]), timeout, source_address
        )
        try:
            if request.cut:
                connection.putrequest("POST", "/update")
                for name, value in request.headers.items():
                    connection.putheader(name, value)
                connection.endheaders()
                connection.send(request.body[:len(request.body) // 2])
                return UploadResult(None, "", "upload deliberately interrupted")
            connection.request("POST", "/update", request.body, request.headers)
            response = connection.getresponse()
            return UploadResult(response.status, response.read().decode("utf-8", errors="replace"), None)
        except (OSError, http.client.HTTPException) as error:
            return UploadResult(None, "", str(error))
        finally:
            connection.close()
