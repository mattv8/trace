import json
import threading
from types import SimpleNamespace

import pytest
from netsim.context import Context, PollWindowUnavailable, StepTimeout
from netsim.observations import Observer
from netsim.peer import Message
from netsim.uart import UartLine, classify_line


class VirtualClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def _classifier(raw):
    text = raw.strip()
    if text == b"A":
        return "a", {}
    if text == b"B":
        return "b", {}
    return "other", {}


class ScriptedUart:
    """Answers each sent byte with a line after a delay; `answers` maps the sent byte to (delay, raw)."""

    def __init__(self, clock, answers):
        self._clock = clock
        self._answers = answers
        self._pending = []
        self._lines = []
        self.ended = False
        self.failed = False
        self.ended_at = None

    def send(self, data):
        delay, raw = self._answers.get(data, (None, None))
        if delay is not None:
            self._pending.append((self._clock.now + delay, raw))

    def drain(self):
        due = sorted((item for item in self._pending if item[0] <= self._clock.now), key=lambda item: item[0])
        self._pending = [item for item in self._pending if item[0] > self._clock.now]
        for at, raw in due:
            cls, virtual_ms, fields = classify_line(raw, _classifier)
            self._lines.append(UartLine(cls, virtual_ms, fields, len(raw), at))
        new, self._lines = self._lines, []
        return new


class QuietPeer:
    def __init__(self):
        self.published = []

    def drain_arrivals(self):
        return []

    def subscription_state(self):
        return True, 0

    def publish(self, topic, payload, *, qos=0, retain=False):
        self.published.append((topic, payload))

    def follow(self, topic):
        return None


def _context(tmp_path, answers, *, deadline=1000.0, view=None):
    clock = VirtualClock()
    observer = Observer(tmp_path / "observations.jsonl", clock=clock,
                        view_message=view or (lambda message: ("other", None)))
    observer.start("hello", "a" * 64, "b" * 64)
    uart = ScriptedUart(clock, answers)
    return Context(observer=observer, uart=uart, peer=QuietPeer(), control=None, clock=clock, sleep=clock.sleep,
                   deadline=deadline, scenario=SimpleNamespace(), secrets=None, device_host="widget.netsim.test",
                   arrival_lock=threading.RLock()), observer


def _rows(tmp_path):
    return [json.loads(line) for line in (tmp_path / "observations.jsonl").read_text().splitlines()]


def test_ask_returns_the_answer_inside_its_window(tmp_path):
    context, _ = _context(tmp_path, {b"?": (0.5, b"A")})
    line = context.ask(b"?", sent_cls="question", answer_cls="a", window_s=2.0, what="question")
    assert line.cls == "a"


def test_ask_refuses_an_answer_after_its_window(tmp_path):
    context, _ = _context(tmp_path, {b"?": (3.0, b"A")})
    with pytest.raises(StepTimeout):
        context.ask(b"?", sent_cls="question", answer_cls="a", window_s=2.0, what="question")


@pytest.mark.parametrize("arrival,accepted", [(2.0, True), (2.01, False)])
def test_ask_checks_arrival_timestamp_after_poll_overshoots(tmp_path, arrival, accepted):
    context, _ = _context(tmp_path, {b"?": (arrival, b"A")})
    context.sleep = lambda _: context.clock.sleep(2.1)
    if accepted:
        line = context.ask(b"?", sent_cls="question", answer_cls="a", window_s=2.0, what="question")
        assert line.received_at == arrival
    else:
        with pytest.raises(StepTimeout):
            context.ask(b"?", sent_cls="question", answer_cls="a", window_s=2.0, what="question")
        assert context.lines[-1].received_at == arrival


def test_ask_times_out_without_an_answer(tmp_path):
    context, _ = _context(tmp_path, {})
    with pytest.raises(StepTimeout):
        context.ask(b"?", sent_cls="question", answer_cls="a", window_s=2.0, what="question")


def test_ask_is_not_sent_when_its_window_would_pass_the_deadline(tmp_path):
    context, _ = _context(tmp_path, {b"?": (0.5, b"A")}, deadline=1.0)
    with pytest.raises(PollWindowUnavailable):
        context.ask(b"?", sent_cls="question", answer_cls="a", window_s=2.0, what="question")
    assert context.uart._pending == []
    assert all(row["kind"] != "uart-sent" for row in _rows(tmp_path))


def test_a_send_is_written_with_its_class_and_length(tmp_path):
    context, observer = _context(tmp_path, {b"?": (0.5, b"A")})
    context.ask(b"?", sent_cls="question", answer_cls="a", window_s=2.0, what="question")
    observer.close()
    sent = [row for row in _rows(tmp_path) if row["kind"] == "uart-sent"]
    assert sent == [{"t_ns": 0, "kind": "uart-sent", "class": "question", "len": 1}]


def test_wait_reset_banner_finds_the_banner(tmp_path):
    context, _ = _context(tmp_path, {b"x": (1.0, b"rst:0x1 (POWERON_RESET)")})
    context.send(b"x", "poke")
    context.wait_reset_banner(0, 5.0, "reset-banner")
    assert any(line.cls == "boot" and line.fields == {"marker": "reset-banner"} for line in context.lines)


def test_wait_reset_banner_times_out_without_a_banner(tmp_path):
    context, _ = _context(tmp_path, {})
    with pytest.raises(StepTimeout):
        context.wait_reset_banner(0, 1.0, "reset-banner")


def test_publish_is_written_with_its_topic_label(tmp_path):
    def view(message):
        return "acme/state", "up"

    context, observer = _context(tmp_path, {}, view=view)
    context.publish("acme/state", b"up", retain=True)
    observer.close()
    sent = [row for row in _rows(tmp_path) if row["kind"] == "mqtt-sent"]
    assert sent == [{"t_ns": 0, "kind": "mqtt-sent", "topic": "acme/state", "retained": True, "qos": 0,
                     "payload_len": 2, "reason_code": None}]


def test_pump_writes_received_lines_in_order(tmp_path):
    context, observer = _context(tmp_path, {b"?": (0.5, b"B"), b"!": (0.25, b"A")})
    context.send(b"?", "question")
    context.send(b"!", "question")
    context.peer.drain_arrivals = lambda: [
        ("message", Message("state", b"up", 0, False, received_at=0.75))
    ]
    context.sleep(1.0)
    context.pump()
    observer.close()
    rows = [row for row in _rows(tmp_path) if row["kind"] in ("uart", "mqtt")]
    assert [row["kind"] for row in rows] == ["uart", "uart", "mqtt"]
    assert [row["t_ns"] for row in rows] == [250_000_000, 500_000_000, 750_000_000]
    assert [row["class"] for row in rows[:2]] == ["a", "b"]
