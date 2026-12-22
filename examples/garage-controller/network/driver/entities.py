"""The garage controller's topics, Home Assistant entities and versions, and the helpers that use them."""

import json
import re

import paho.mqtt.client as mqtt

AVAILABILITY = "garage/controller/availability"
COMMAND = "garage/controller/command"
DISCOVERY = "homeassistant/+/+/config"
PRESS = "garage/controller/event/press"
BIRTH = "homeassistant/status"
DIAGNOSTICS = "garage/controller/diagnostics/+"
UPDATE_STATE = "garage/controller/update/+/state"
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
# The topics the simulator subscribes to for this firmware: Home Assistant's, the diagnostics, availability, the
# update state and the press events.
SUBSCRIPTIONS = ("homeassistant/#", DIAGNOSTICS, AVAILABILITY, UPDATE_STATE, PRESS)
# The one version rule of the component: three parts, each 0 or a number of at most four digits with no leading zero.
VERSION_PART = r"(?:0|[1-9][0-9]{0,3})"
VERSION_PATTERN = re.compile(rf"{VERSION_PART}\.{VERSION_PART}\.{VERSION_PART}")
# The update state topic of a version that has the version pattern.
UPDATE_STATE_PATTERN = re.compile(rf"garage/controller/update/{VERSION_PART}\.{VERSION_PART}\.{VERSION_PART}/state")


def discovery_from(messages) -> dict[str, dict]:
    """Latest discovery configuration per topic; an empty retained payload removes the topic.

    A payload that is not JSON is kept as None so that validate_discovery reports it.
    """
    configs: dict[str, dict | None] = {}
    for message in messages:
        if not mqtt.topic_matches_sub(DISCOVERY, message.topic):
            continue
        if not message.payload:
            configs.pop(message.topic, None)
            continue
        try:
            configs[message.topic] = json.loads(message.payload)
        except ValueError:
            configs[message.topic] = None
    return configs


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
                rf"garage/controller/update/({VERSION_PART}\.{VERSION_PART}\.{VERSION_PART})/state",
                str(config.get("state_topic", "")),
            )
            if not match or config.get("payload_install") != f"INSTALL:{match.group(1)}":
                problems.append(f"{topic}: inconsistent update state_topic or payload_install")
        for field, value in expected.items():
            if config.get(field) != value:
                problems.append(f"{topic}: incorrect {field}")
    return problems


def birth(peer) -> None:
    peer.publish(BIRTH, b"online")


def press(peer, name: str, *, payload: bytes = b"PRESS", qos: int = 0, retain: bool = False) -> int | None:
    return peer.publish(f"{COMMAND}/{name}", payload, qos=qos, retain=retain)


def discovery(peer, timeout_s: float) -> dict[str, dict]:
    """The discovery configurations the peer has received after the timeout, as they stand then."""
    return discovery_from(peer.wait_messages(lambda _: False, timeout_s))
