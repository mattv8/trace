import threading
from types import SimpleNamespace

import paho.mqtt.client as mqtt
import pytest
from netsim import pki, secrets
from netsim.peer import BrokerPeer, Message
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.reasoncodes import ReasonCode


class FakeClient:
    def __init__(self):
        self.subscribed = []

    def subscribe(self, topic, qos=0):
        self.subscribed.append(topic)
        return mqtt.MQTT_ERR_SUCCESS, len(self.subscribed)


def _reason(failure=False):
    return SimpleNamespace(is_failure=failure, value=0)


@pytest.fixture
def peer(tmp_path):
    pki.generate(tmp_path, "TraceNet")
    creds = secrets.load(tmp_path)
    session = BrokerPeer("broker.test", 8883, creds.ca, creds.ha, topics=("acme/#", "acme/state"))
    session._client = FakeClient()
    return session


def _connect(peer):
    peer._on_connect(peer._client, None, None, _reason(), None)


def test_subscribes_to_the_topics_it_was_given(peer):
    _connect(peer)
    assert peer._client.subscribed == ["acme/#", "acme/state"]


def test_a_topic_followed_before_connection_joins_that_connection(peer):
    assert peer.follow("netsim/extra/1") is None
    _connect(peer)
    assert peer._client.subscribed == ["acme/#", "acme/state", "netsim/extra/1"]


def test_a_topic_followed_later_joins_the_next_connection_only(peer):
    _connect(peer)
    assert peer.follow("netsim/extra/1") == 3
    peer._on_connect(peer._client, None, None, _reason(), None)
    assert peer._client.subscribed[-3:] == ["acme/#", "acme/state", "netsim/extra/1"]


def test_subscribed_is_written_once_every_planned_topic_is_acknowledged(peer):
    _connect(peer)
    peer._on_subscribe(peer._client, None, 1, [_reason()], None)
    assert [event for event, *_ in peer._events] == ["connected"]
    peer._on_subscribe(peer._client, None, 2, [_reason()], None)
    assert [event for event, *_ in peer._events] == ["connected", "subscribed"]
    assert peer.subscription_state() == (True, peer._coverage_generation)


def test_a_refused_subscription_writes_no_subscribed_event(peer):
    _connect(peer)
    peer._on_subscribe(peer._client, None, 1, [_reason(failure=True)], None)
    peer._on_subscribe(peer._client, None, 2, [_reason()], None)
    assert [event for event, *_ in peer._events] == ["connected"]
    assert peer.subscription_state()[0] is False


def test_real_paho_reason_codes_drive_connection_and_subscription(peer):
    accepted = ReasonCode(PacketTypes.CONNACK, "Success")
    granted = ReasonCode(PacketTypes.SUBACK, "Granted QoS 1")
    refused = ReasonCode(PacketTypes.SUBACK, "Not authorized")
    assert accepted.is_failure is False and accepted.value == 0
    assert granted.is_failure is False and granted.value == 1
    assert refused.is_failure is True and refused.value == 135
    peer._on_connect(peer._client, None, None, accepted, None)
    peer._on_subscribe(peer._client, None, 1, [granted], None)
    peer._on_subscribe(peer._client, None, 2, [refused], None)
    assert peer.subscription_state()[0] is False
    assert [event for event, *_ in peer._events] == ["connected"]


def test_real_granted_qos_one_codes_reach_subscribed(peer):
    peer._on_connect(peer._client, None, None, ReasonCode(PacketTypes.CONNACK, "Success"), None)
    granted = ReasonCode(PacketTypes.SUBACK, "Granted QoS 1")
    peer._on_subscribe(peer._client, None, 1, [granted], None)
    peer._on_subscribe(peer._client, None, 2, [granted], None)
    assert peer.subscription_state()[0] is True
    assert [event for event, *_ in peer._events] == ["connected", "subscribed"]


def test_a_disconnect_after_a_session_is_an_event(peer):
    _connect(peer)
    peer._on_disconnect(peer._client, None, None, SimpleNamespace(value=7), None)
    assert [event for event, *_ in peer._events] == ["connected", "disconnected"]
    assert peer._events[-1][1] == 7


def test_wait_messages_returns_when_the_predicate_holds(peer):
    peer._messages.append(Message("acme/state", b"up", 0, False, received_at=1.0))
    received = peer.wait_messages(lambda messages: len(messages) >= 1, 5)
    assert [message.topic for message in received] == ["acme/state"]


def test_wait_messages_returns_the_receipts_at_the_timeout(peer):
    received = peer.wait_messages(lambda messages: False, 0.01)
    assert received == []


def test_publish_callback_overlaps_paho_publish(tmp_path):
    pki.generate(tmp_path, "TraceNet")
    creds = secrets.load(tmp_path)
    session = BrokerPeer("broker", 8883, creds.ca, creds.ha, topics=("acme/#",), protocol="5")
    callback_finished = threading.Event()

    class OverlappingClient:
        def publish(self, topic, payload, qos, retain):
            def callback():
                session._on_publish(None, None, 7, SimpleNamespace(value=135), None)
                callback_finished.set()

            thread = threading.Thread(target=callback, daemon=True)
            thread.start()
            if not callback_finished.wait(1):
                raise TimeoutError("callback blocked while publishing")
            return SimpleNamespace(rc=0, mid=7, wait_for_publish=lambda timeout: None, is_published=lambda: True)

    session._client = OverlappingClient()
    assert session.publish("test", b"x", qos=1) == 135


def test_publish_waits_for_current_message_after_recycled_mid(tmp_path):
    pki.generate(tmp_path, "TraceNet")
    creds = secrets.load(tmp_path)
    session = BrokerPeer("broker", 8883, creds.ca, creds.ha, topics=("acme/#",), protocol="5")

    class RecycledInfo:
        rc = 0
        mid = 7

        def wait_for_publish(self, timeout):
            session._on_publish(None, None, 7, SimpleNamespace(value=135), None)

        def is_published(self):
            return True

    class RecycledClient:
        def publish(self, topic, payload, qos, retain):
            session._on_publish(None, None, 7, SimpleNamespace(value=0), None)
            return RecycledInfo()

    session._client = RecycledClient()
    assert session.publish("test", b"x", qos=1) == 135
