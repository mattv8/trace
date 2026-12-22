"""Shared state and waiting helpers for the scripts of a network suite.

Received records carry their arrival stamps. Main-thread rows carry the immediately preceding pump's cutoff. The
shared arrival lock makes that cutoff cover both sources; the observer refuses a decreasing stamp rather than
rewriting it. The firmware's own protocol (what a request says and what answers it) is the suite's business; this
module only sends bytes, waits for a line of a class, and writes the rows.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from netsim import timing
from netsim.control import ControlChannel
from netsim.observations import Observer
from netsim.peer import Message
from netsim.uart import UartLine, UartReadError

UART, EVENT, MQTT = 0, 1, 2
RESET_BANNER = "reset-banner"


class StepTimeout(RuntimeError):
    """A step did not complete within its bound. The run is incomplete."""


class PollWindowUnavailable(RuntimeError):
    """There is not enough time to send a request and wait for its answer."""


@dataclass
class Context:
    observer: Observer
    uart: Any
    peer: Any
    control: ControlChannel
    clock: Callable[[], float]
    sleep: Callable[[float], None]
    deadline: float
    scenario: Any
    secrets: Any
    device_host: str
    lines: list[UartLine] = field(default_factory=list)
    seen: list[Message] = field(default_factory=list)
    events: list[tuple[str, int | None]] = field(default_factory=list)
    arrival_lock: Any = None

    def pump(self) -> float:
        """Atomically take the arrival cutoff and queued receipts, then write them in stamp order."""
        return self._pump()[0]

    def pump_subscription(self) -> tuple[float, tuple[bool, int]]:
        cutoff, state = self._pump(subscription=True)
        return cutoff, state

    def _pump(self, *, subscription: bool = False) -> tuple[float, Any]:
        # The main thread holds this lock only for the clock and queue takes, never blocking operations.
        # Sources hold it only for stamping and appending, never I/O.
        with self.arrival_lock:
            cutoff = self.clock()
            lines = self.uart.drain()
            arrivals = self.peer.drain_arrivals()
            state = self.peer.subscription_state() if subscription else None
        ready = [(line.received_at, UART, line) for line in lines]
        for kind, item in arrivals:
            if kind == "message":
                ready.append((item.received_at, MQTT, item))
            else:
                event, code, at = item
                ready.append((at, EVENT, (event, code)))
        # Equal clock readings cannot order real arrivals; the source sequence does, with UART first across sources.
        ready.sort(key=lambda item: (item[0], item[1] != UART))
        for _stamp, source, item in ready:
            if source == UART:
                self.lines.append(item)
                self.observer.uart(item)
            elif source == MQTT:
                self.seen.append(item)
                self.observer.mqtt(item)
            else:
                event, code = item
                self.events.append((event, code))
                self.observer.mqtt_session(event, code, _stamp)
        return cutoff, state

    def wait_until(self, predicate: Callable[[float], bool], timeout_s: float, what: str) -> float:
        limit = min(self.clock() + timeout_s, self.deadline)
        while True:
            self.pump()
            if predicate(limit):
                return limit
            if self.clock() >= limit:
                raise StepTimeout(what)
            self.sleep(timing.value("poll"))

    def sleep_until(self, moment: float, check: Callable[[], None] | None = None) -> None:
        while self.clock() < moment:
            self.pump()
            if check is not None:
                check()
            self.sleep(min(timing.value("poll"), max(0.0, moment - self.clock())))
        self.pump()
        if check is not None:
            check()

    def step(self, name: str) -> None:
        cutoff = self.pump()
        self.observer.step(name, at=cutoff)

    def follow(self, topic: str) -> None:
        """Subscribe this observer to one more topic on its live connection."""
        self.pump()
        self.peer.follow(topic)

    def send(self, data: bytes, cls: str) -> int:
        """Send a UART line and record it only after the send succeeds."""
        return self._send(data, cls)[0]

    def _send(self, data: bytes, cls: str, deadline: float | None = None, window: float | None = None,
              check: Callable[[], None] | None = None) -> tuple[int, float]:
        self.pump()
        # A pause after this cutoff or a blocking send can still delay bytes beyond the bound.
        cutoff = self.pump()
        mark = len(self.lines)
        if check is not None:
            check()
        if window is not None and cutoff + window > min(self.deadline, deadline if deadline is not None else self.deadline):
            raise PollWindowUnavailable
        self.uart.send(data)
        self.observer.uart_sent(cls, len(data), at=cutoff)
        return mark, cutoff

    def expect(self, mark: int, classes: frozenset[str] | set[str], timeout_s: float, what: str) -> UartLine:
        def found(limit: float) -> bool:
            return any(line.cls in classes and line.received_at <= limit for line in self.lines[mark:])

        limit = self.wait_until(found, timeout_s, what)
        return next(line for line in self.lines[mark:] if line.cls in classes and line.received_at <= limit)

    def ask(self, data: bytes, *, sent_cls: str, answer_cls: str, window_s: float, what: str,
            check: Callable[[], None] | None = None, deadline: float | None = None,
            outstanding_check: Callable[[], None] | None = None) -> UartLine:
        """Send one request and return the answer that counts for it: a line of answer_cls stamped within window_s
        of the request. A line stamped later is written as a row and satisfies nothing; the wait then times out."""
        self.pump()
        if check is not None:
            check()
        try:
            mark, sent_at = self._send(data, sent_cls, deadline, window_s, check)
        except OSError:
            if check is not None:
                check()
            raise
        limit = sent_at + window_s
        while True:
            self.pump()
            for line in self.lines[mark:]:
                if line.cls == answer_cls and line.received_at <= limit:
                    return line
            if outstanding_check is not None:
                outstanding_check()
            elif check is not None:
                check()
            if self.clock() >= limit:
                raise StepTimeout(what)
            self.sleep(timing.value("poll"))

    def wait_reset_banner(self, mark: int, timeout_s: float, what: str) -> None:
        """Wait for a ROM reset banner after `mark`: the marker that starts a boot episode. A boot-banner line does not
        satisfy it. Nothing may be sent on the UART before it."""
        def found(limit: float) -> bool:
            return any(line.cls == "boot" and line.fields.get("marker") == RESET_BANNER and line.received_at <= limit
                       for line in self.lines[mark:])

        self.wait_until(found, timeout_s, what)

    def publish(self, topic: str, payload: bytes, *, qos: int = 0, retain: bool = False) -> None:
        """A plain publish. Receipts that arrived before the call are written first; the send's time is taken before
        the publish, and the row carries it. Receipts that arrive while the acknowledgement is awaited are stamped
        later and are written by the next pump."""
        submit = self.pump()
        self.peer.publish(topic, payload, qos=qos, retain=retain)
        self.observer.mqtt_sent(Message(topic, payload, qos, retain), at=submit)

    def request_control(self, action: str) -> int:
        cutoff = self.pump()

        def check() -> None:
            if self.clock() >= self.deadline:
                raise StepTimeout(f"control-{action}")

        check()
        return self.control.request(action, at=cutoff, check=check)

    def wait_control(self, n: int, action: str, timeout_s: float = timing.value("control_wait")) -> None:
        def replied(_limit: float) -> bool:
            return self.control.reply(n) is not None

        self.wait_until(replied, timeout_s, f"control-{action}")
        cutoff = self.pump()
        exit_code = self.control.reply(n)
        self.control.complete(n, action, exit_code if exit_code is not None else 1, at=cutoff)

    def await_end(self) -> None:
        """Observe until the emulator's serial socket closes. The record `emulator-ended` means the UART reached its end
        of file. It does not mean that the emulator reached its virtual bound: the runner establishes that from the
        emulator's own record. A read error on the socket is a failure of the run, not an end, and writes no step."""
        self.wait_until(lambda limit: self.uart.ended and self.uart.ended_at <= limit,
                        max(0.0, self.deadline - self.clock()), "emulator-end")
        if self.uart.failed:
            raise UartReadError("the serial socket failed before its end of file")
        self.step("emulator-ended")
