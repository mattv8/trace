"""MQTT peer of the simulator: one TLS session to the broker, with its receipts, acknowledgements and session events.

The peer knows no topic of any firmware. The topics it subscribes to come from the caller.
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Self

import paho.mqtt.client as mqtt

from netsim.secrets import Account


@dataclass(frozen=True)
class Message:
    topic: str
    payload: bytes
    qos: int
    retain: bool
    received_at: float = 0.0  # time.monotonic() when the client's callback received it


class BrokerPeer:
    def __init__(
        self, host: str, port: int, ca: Path, account: Account, *,
        topics: tuple[str, ...], client_id: str = "netsim_peer",
        protocol: Literal["3.1.1", "5"] = "3.1.1", arrival_lock=None,
    ):
        if protocol not in ("3.1.1", "5"):
            raise ValueError("unsupported MQTT protocol")
        self.host, self.port, self.protocol = host, port, protocol
        self._topics = tuple(topics)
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
        self._client.on_disconnect = self._on_disconnect
        self._condition = threading.Condition(arrival_lock if arrival_lock is not None else threading.RLock())
        self._messages: list[Message] = []
        self._pubacks: dict[int, int] = {}
        self._pending: set[int] = set()
        self._publishing = False
        self._publish_lock = threading.Lock()
        self._subacks: set[int] = set()
        self._subscriptions: set[int] = set()
        # The connection's planned subscriptions and their acknowledgements. One `subscribed` event is written per
        # connection, once every planned topic is acknowledged successfully; a refusal writes none.
        self._planned: set[int] = set()
        self._followed: list[str] = []  # topics added while running: planned on every later connection
        self._acknowledged: set[int] = set()
        self._refused = False
        self._covered = False
        self._coverage_generation = 0
        self._connection_error = None
        self._connected = False
        self._planning = False
        self._events: list[tuple[str, int | None, float]] = []
        self._arrival_order: list[tuple[str, int]] = []
        self._drained_arrivals = 0

    def _on_disconnect(self, client, userdata, flags, reason, properties):
        with self._condition:
            if self._connected:  # only a session that was connected drops
                self._append_event("disconnected", reason.value)
            self._connected = False
            self._covered = False
            self._coverage_generation += 1
            self._condition.notify_all()

    def _on_connect(self, client, userdata, flags, reason, properties):
        with self._condition:
            if reason.is_failure:
                self._connection_error = str(reason)
            else:
                self._connected = True
                self._planning = True
                self._coverage_generation += 1
                self._append_event("connected", None)
                self._planned, self._acknowledged = set(), set()
                self._refused, self._covered = False, False
                topics = (*self._topics, *self._followed)
            self._condition.notify_all()
        if not reason.is_failure:
            for topic in topics:
                result, mid = client.subscribe(topic, qos=1)
                with self._condition:
                    if result != mqtt.MQTT_ERR_SUCCESS:
                        self._connection_error = f"subscribe failed: {result}"
                    self._subscriptions.add(mid)
                    self._planned.add(mid)
                    self._condition.notify_all()
            with self._condition:
                self._planning = False
                self._condition.notify_all()

    def follow(self, topic: str) -> int | None:
        """Subscribe to one more topic on the live connection. It joins the planned set of the next connections,
        not this one's: no session row is written for it."""
        with self._condition:
            if topic not in self._followed:
                self._followed.append(topic)
            if not self._connected:
                return None
        result, mid = self._client.subscribe(topic, qos=1)
        if result != mqtt.MQTT_ERR_SUCCESS:
            raise ConnectionError(f"subscribe failed: {result}")
        return mid

    def _on_subscribe(self, client, userdata, mid, reasons, properties):
        with self._condition:
            if mid not in self._planned:
                if any(reason.is_failure for reason in reasons):
                    self._refused = True
                    self._covered = False
                    self._coverage_generation += 1
                self._condition.notify_all()  # a followed topic has no session row
                return
            if any(reason.is_failure for reason in reasons):
                self._connection_error = "subscription rejected"
                self._refused = True  # the topics are not covered on this connection: no subscribed row
                self._covered = False
                self._coverage_generation += 1
            else:
                self._acknowledged.add(mid)
            self._subacks.add(mid)
            if (not self._refused and not self._covered and self._planned
                    and self._acknowledged == self._planned):
                self._covered = True
                self._append_event("subscribed", None)
            self._condition.notify_all()

    def _on_message(self, client, userdata, message):
        with self._condition:
            self._messages.append(Message(message.topic, bytes(message.payload), message.qos, message.retain,
                                          received_at=time.monotonic()))
            self._arrival_order.append(("message", len(self._messages) - 1))
            self._condition.notify_all()

    def _append_event(self, event: str, code: int | None) -> None:
        self._events.append((event, code, time.monotonic()))
        self._arrival_order.append(("event", len(self._events) - 1))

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
                    (self._connected and not self._planning and self._subscriptions <= self._subacks), timeout=10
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

    def wait_messages(self, predicate: Callable[[list[Message]], bool], timeout_s: float) -> list[Message]:
        """Wait until predicate holds for the receipts so far, or the timeout passes. Returns the receipts at that
        moment; the caller decides whether the predicate held."""
        deadline = time.monotonic() + timeout_s
        with self._condition:
            while True:
                received = list(self._messages)
                remaining = deadline - time.monotonic()
                if predicate(received) or remaining <= 0:
                    return received
                self._condition.wait(remaining)

    def drain_arrivals(self) -> list[tuple[str, object]]:
        """Take new messages and session events in their shared callback order."""
        with self._condition:
            arrivals = [(kind, self._messages[index] if kind == "message" else self._events[index])
                        for kind, index in self._arrival_order[self._drained_arrivals:]]
            self._drained_arrivals = len(self._arrival_order)
            return arrivals

    def subscription_state(self) -> tuple[bool, int]:
        """Current subscription coverage and its connection or refusal generation."""
        with self._condition:
            return self._connected and self._covered and not self._refused, self._coverage_generation
