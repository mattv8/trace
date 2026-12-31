"""Every label, class and row the judge looks for is what the real driver code writes.

The judge's expectations are read from the loaded module, and each one is produced through the real view, classifier, writer
and HTTP and discovery builders. The end-to-end press case also runs the judge itself, with a stub for the host's
Check type, since the driver's environment has no host package."""

import json
from types import SimpleNamespace

import pytest
from driver import entities, observe
from netsim.context import RESET_BANNER
from netsim.observations import Observer
from netsim.peer import Message
from netsim.uart import classify_line
from test_drift import load_judge

DISCOVERY_PAYLOAD = b'{"name": "Garage door"}'


def written(tmp_path, produce):
    """Run `produce(observer)` against a real writer and return the rows the file holds, as the host would read them."""
    observer = Observer(tmp_path / "observations.jsonl", view_message=observe.view_message,
                        clock=lambda: 0.0)
    observer.start("broker-restart", "a" * 64, "b" * 64)
    produce(observer)
    observer.end_complete(at=1.0)
    observer.close()
    return [json.loads(line) for line in (tmp_path / "observations.jsonl").read_text().splitlines()]


def receipt(topic, payload):
    return Message(topic, payload, 0, False, received_at=0.5)


def test_the_press_receipt_is_labelled_as_a_press(tmp_path, monkeypatch):
    topic = load_judge(monkeypatch).PRESS_TOPIC
    rows = written(tmp_path, lambda observer: observer.mqtt(receipt(topic, b"door")))
    assert rows[1]["topic"] == topic
    assert rows[1]["payload"] is None


@pytest.mark.parametrize("topic", sorted(entities.ENTITIES))
def test_each_discovery_topic_keeps_its_label(tmp_path, topic):
    rows = written(tmp_path, lambda observer: observer.mqtt(receipt(topic, DISCOVERY_PAYLOAD)))
    assert rows[1]["topic"] == topic


def test_the_reset_banner_is_the_boot_class_the_judge_reads():
    cls, _, fields = classify_line(b"rst:0x1 (POWERON_RESET)", observe.classify_uart)
    assert (cls, fields) == ("boot", {"marker": RESET_BANNER})


def test_a_real_press_after_the_reconnect_fails_no_press_observed(tmp_path, monkeypatch):
    def produce(observer):
        observer.control("start-broker", "requested", 1, at=0.1)
        observer.mqtt_session("connected", None, 0.2)
        observer.mqtt_session("subscribed", None, 0.3)
        observer.mqtt(receipt(entities.PRESS, b"door"))

    rows = written(tmp_path, produce)
    judge = load_judge(monkeypatch)
    run = SimpleNamespace(rows=rows, ntp_silent=False, actions=(), firmware_version="1.1.0")
    checks = {check.name: check.status for check in judge.judge("broker-restart", run)}
    assert checks["no-press-observed-after-reconnect"] == "fail"
