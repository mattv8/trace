"""Every label, class and row the judge looks for is what the real driver code writes.

The judge's expectations are read from its source, and each one is produced through the real view, classifier, writer
and HTTP and discovery builders. The end-to-end press case also runs the judge itself, with a stub for the host's
Check type, since the driver's environment has no host package."""

import ast
import json
import sys
import types
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace

import pytest
from driver import entities, observe, script
from driver.updater import UploadResult
from netsim.context import RESET_BANNER
from netsim.observations import Observer
from netsim.peer import Message
from netsim.uart import classify_line
from test_drift import judge_constants

SUITE = Path(__file__).resolve().parents[2] / "network"
DISCOVERY_PAYLOAD = b'{"name": "Garage door"}'


def judge_module(monkeypatch):
    """The suite's judge, with Check from the host's package (or a stand-in when that package is not installed)."""
    try:
        from tracecad.esp32.suite import Check
    except ImportError:
        Check = namedtuple("Check", "name status detail")
        stub = types.ModuleType("tracecad.esp32.suite")
        stub.Check = Check
        for name in ("tracecad", "tracecad.esp32"):
            monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
        monkeypatch.setitem(sys.modules, "tracecad.esp32.suite", stub)
    module = types.ModuleType("judge_under_test")
    source = (SUITE / "judge.py").read_bytes()
    exec(compile(source, str(SUITE / "judge.py"), "exec"), module.__dict__)  # noqa: S102 - the suite's own judge
    return module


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


def test_the_press_receipt_is_labelled_as_a_press(tmp_path):
    rows = written(tmp_path, lambda observer: observer.mqtt(receipt(judge_constants()["PRESS_TOPIC"], b"door")))
    assert rows[1]["topic"] == judge_constants()["PRESS_TOPIC"]
    assert rows[1]["payload"] is None


@pytest.mark.parametrize("topic", sorted(entities.ENTITIES))
def test_each_discovery_topic_keeps_its_label(tmp_path, topic):
    rows = written(tmp_path, lambda observer: observer.mqtt(receipt(topic, DISCOVERY_PAYLOAD)))
    assert rows[1]["topic"] == topic


@pytest.mark.parametrize(("raw", "expected"), [
    (b'{"ok":true}', "reply-ok"),
    (b'{"error":"invalid"}', "reply-error"),
    (b'{"connected":true,"ip":"10.0.0.5","mqtt":true,"version":"1.1.0"}', "status"),
])
def test_the_reply_and_status_classes_are_the_judge_classes(raw, expected):
    assert observe.classify_uart(raw)[0] == expected


def test_the_reset_banner_is_the_boot_class_the_judge_reads():
    cls, _, fields = classify_line(b"rst:0x1 (POWERON_RESET)", observe.classify_uart)
    assert (cls, fields) == ("boot", {"marker": RESET_BANNER})


def test_the_session_events_and_controls_are_written_as_the_judge_reads_them(tmp_path):
    def produce(observer):
        observer.control("stop-broker", "requested", 1, at=0.1)
        observer.control("stop-broker", "done", 1, at=0.2)
        observer.mqtt_session("connected", None, 0.3)
        observer.mqtt_session("subscribed", None, 0.4)
        observer.mqtt_session("disconnected", 7, 0.5)

    rows = written(tmp_path, produce)
    assert [(row["kind"], row.get("action", row.get("event")), row.get("phase")) for row in rows[1:6]] == [
        ("control", "stop-broker", "requested"), ("control", "stop-broker", "done"),
        ("mqtt-session", "connected", None), ("mqtt-session", "subscribed", None),
        ("mqtt-session", "disconnected", None)]


@pytest.mark.parametrize(("case", "body", "body_class"), [
    ("wrong-token", "Unauthorized", "unauthorized"),
    ("missing-headers", "Invalid manifest", "invalid-manifest"),
    ("foreign-signature", "Invalid manifest", "invalid-manifest"),
])
def test_the_refusal_rows_carry_the_judge_body_classes(tmp_path, case, body, body_class):
    fields = observe.http_fields(case, UploadResult(400 if body_class != "unauthorized" else 401, body, None))
    rows = written(tmp_path, lambda observer: observer.record("http", at=0.1, **fields))
    assert (rows[1]["case"], rows[1]["body_class"]) == (case, body_class)


def test_the_steps_the_judge_reads_are_written_by_the_driver_names(tmp_path):
    names = sorted(judge_steps())
    rows = written(tmp_path, lambda observer: [observer.step(name, at=0.1) for name in names])
    assert [row["name"] for row in rows[1:-1]] == names  # the first row is start, the last is end


def judge_steps():
    tree = ast.parse((SUITE / "judge.py").read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "step" and len(node.args) == 2 \
                and isinstance(node.args[1], ast.Constant):
            names.add(node.args[1].value)
    return names | {name for first, last, _, _ in judge_constants()["REFUSALS"].values() for name in (first, last)}


def test_a_real_press_after_the_reconnect_fails_no_press_observed(tmp_path, monkeypatch):
    def produce(observer):
        observer.control("start-broker", "requested", 1, at=0.1)
        observer.mqtt_session("connected", None, 0.2)
        observer.mqtt_session("subscribed", None, 0.3)
        observer.mqtt(receipt(entities.PRESS, b"door"))

    rows = written(tmp_path, produce)
    judge = judge_module(monkeypatch)
    run = SimpleNamespace(rows=rows, ntp_silent=False, actions=(), firmware_version="1.1.0")
    checks = {check.name: check.status for check in judge.judge("broker-restart", run)}
    assert checks["no-press-observed-after-reconnect"] == "fail"


def test_the_refusal_script_writes_the_http_case_names_the_judge_uses():
    assert set(judge_constants()["REFUSALS"]) == set(observe.HTTP_CASES)
    assert script.production_negatives("2.0.0")[0][0] == "wrong-token"


@pytest.mark.parametrize("cls", ["configure", "status", *[case for case, _, _, _ in script.NEGATIVE_PROVISION]])
def test_the_request_classes_the_judge_reads_are_the_driver_sent_classes(tmp_path, cls):
    rows = written(tmp_path, lambda observer: observer.uart_sent(cls, 4, at=0.1))
    assert (rows[1]["kind"], rows[1]["class"]) == ("uart-sent", cls)
