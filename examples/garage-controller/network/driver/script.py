"""The garage controller's scenarios. Each script acts, observes and records; it never judges.

A timed-out step ends the run as incomplete. Replies that differ from the source are recorded as they are; evaluation
belongs to the suite's judge.
"""

import hashlib
import json
import os
from collections.abc import Callable

import paho.mqtt.client as mqtt
from netsim import timing as general_timing
from netsim.context import Context, PollWindowUnavailable, StepTimeout
from netsim.uart import UartReadError

from driver import timing
from driver.entities import (
    BIRTH,
    DISCOVERY,
    ENTITIES,
    SUBSCRIPTIONS,
    discovery_from,
    validate_discovery,
)
from driver.observe import classify_uart, discovery_fields, http_fields, view_message
from driver.updater import Fault, OtaUploader, UploadResult

__all__ = ["SCENARIOS", "SUBSCRIPTIONS", "classify_uart", "view_message"]

STATUS_REQUEST = b'{"command":"status"}\n'
REPLY_CLASSES = frozenset({"reply-ok", "reply-error"})
NEGATIVE_PROVISION = (
    ("invalid-envelope", b'{"command":"status"\n', "invalid", "invalid-envelope"),
    ("unknown-command", b'{"command":"bogus"}\n', "invalid", "unknown-command"),
    ("configure-no-ssid", b'{"command":"configure","wifi":{"password":"synthetic1"}}\n', "invalid", "configure-no-ssid"),
    # 16385 characters before the newline: the firmware flags overflow on the 16385th (device_config.cpp:243)
    ("oversize", b"a" * 16385 + b"\n", "too_large", "oversize"),
)
SMALL_IMAGE = 65536
SENTINEL_PREFIX = "netsim/sentinel/"


class EmulatorEndedEarly(RuntimeError):
    """The emulator's UART ended before the cutoff, so the rest of the observation cannot be made."""


class ObservationWindowExpired(RuntimeError):
    """The observation window cannot contain an answered poll."""


class NeededField(RuntimeError):
    """The scenario needs a value the launcher did not supply."""


class _WindowEnded(Exception):
    """The UART reached EOF at or after the observation cutoff."""


def random_token() -> str:
    """The run-private part of the sentinel topic. A test may replace this to fix it."""
    return os.urandom(8).hex()


def make_uploader(ctx: Context) -> OtaUploader:
    """The uploader of the update refusals. A test or the fixture producer may replace this."""
    return OtaUploader(ctx.device_host, ctx.device_host, ctx.secrets.device_cert, ctx.secrets.ota_token,
                       ctx.secrets.signing_key)


def production_negatives(newer: str) -> tuple[tuple[str, Fault | None, str], ...]:
    """The release image checks the manifest's version and then the signature under the release key, before the size,
    digest and body (image.cpp:69-118). These three are the refusals it can show."""
    return (
        ("wrong-token", Fault.WRONG_TOKEN, newer),
        ("missing-headers", Fault.MISSING_HEADERS, newer),
        ("foreign-signature", None, newer),  # signed with the simulator's key, not the release key
    )


def synthetic_image(size: int) -> bytes:
    """Deterministic bytes for the refusals. Every refusal is made before the image is used."""
    out = bytearray()
    counter = 0
    while len(out) < size:
        out += hashlib.sha256(b"trace-netsim-synthetic" + counter.to_bytes(8, "big")).digest()
        counter += 1
    return bytes(out[:size])


class NoNewerVersion(RuntimeError):
    """No version newer than this one fits the four-digit version shape, so the refusal cannot be made with one."""


def next_version(version: str) -> str:
    """The next version in the four-digit shape: the patch part carries into the minor part, and the minor part into
    the major part. 9999.9999.9999 has no successor."""
    parts = [int(part) for part in version.split(".")]
    for index in (2, 1, 0):
        if parts[index] < 9999:
            parts[index] += 1
            for lower in range(index + 1, 3):
                parts[lower] = 0
            return ".".join(str(part) for part in parts)
    raise NoNewerVersion("no version newer than 9999.9999.9999 fits the version shape")


def _need(ctx: Context, field: str) -> str:
    value = getattr(ctx.scenario, field)
    if value is None:
        raise NeededField(f"the scenario needs {field}")
    return value


def status(ctx: Context, timeout_s: float, deadline: float | None = None) -> dict | None:
    try:
        return ctx.ask(STATUS_REQUEST, sent_cls="status", answer_cls="status", window_s=timeout_s, what="status",
                       deadline=deadline).fields
    except StepTimeout:
        return None


def evidence_status(ctx: Context, check: Callable[[], None] | None = None, deadline: float | None = None,
                    outstanding_check: Callable[[], None] | None = None) -> dict:
    """An evidence poll must be answered within the evidence_poll window or aborts without retry."""
    return ctx.ask(STATUS_REQUEST, sent_cls="status", answer_cls="status",
                   window_s=timing.value("evidence_poll"), what="evidence-status", check=check, deadline=deadline,
                   outstanding_check=outstanding_check).fields


def wait_status(ctx: Context, predicate: Callable[[dict], bool], what: str, timeout_s: float) -> None:
    """Evidence polls until the predicate holds; each poll's entire reply window must fit before the limit."""
    limit = min(ctx.clock() + timeout_s, ctx.deadline)
    while True:
        try:
            answer = evidence_status(ctx, deadline=limit)
        except PollWindowUnavailable:
            raise StepTimeout(what) from None
        if predicate(answer):
            return
        ctx.sleep_until(min(ctx.clock() + timing.value("status_poll"), limit))


def wait_uart_ready(ctx: Context) -> None:
    """Wait until the firmware answers a status request: its UART loop is running. The firmware reads its UART only
    after boot, so a line sent before its first reply is not answered (measured in the real runs)."""
    ctx.wait_reset_banner(0, general_timing.value("uart_banner_wait"), "reset-banner")
    limit = ctx.clock() + general_timing.value("uart_connect_timeout")
    # The protocol has no request ID: a late earlier reply may answer a later probe, which still proves readiness.
    while True:
        if ctx.clock() >= limit:
            raise StepTimeout("uart-ready")
        try:
            answer = status(ctx, timeout_s=timing.value("uart_probe"), deadline=limit)
        except PollWindowUnavailable:
            raise StepTimeout("uart-ready") from None
        if answer is not None:
            ctx.step("uart-ready")
            return
        if ctx.clock() >= limit:
            raise StepTimeout("uart-ready")


def provision(ctx: Context, *, negatives: bool) -> None:
    wait_uart_ready(ctx)
    if negatives:
        for case, data, code, cls in NEGATIVE_PROVISION:
            ctx.step(f"negative-{case}")
            mark = ctx.send(data, cls)
            reply = ctx.expect(mark, REPLY_CLASSES, timing.value("reply_wait"), f"reply-{case}")
            ctx.sleep_until(ctx.clock() + timing.value("negative_spacing"))
            replies = [line for line in ctx.lines[mark:] if line.cls in REPLY_CLASSES]
            if len(replies) != 1:
                ctx.step("extra-reply")
            if reply.cls != "reply-error" or reply.fields.get("error") != code:
                ctx.step("reply-mismatch")
    line = json.dumps(ctx.secrets.provision).encode("ascii") + b"\n"
    mark = ctx.send(line, "configure")
    ctx.expect(mark, {"reply-ok"}, timing.value("configure_reply"), "reply-configure")
    ctx.wait_reset_banner(mark, timing.value("restart_banner"), "restart-after-configure")
    # readiness probes after the restart's reset banner: they may go unanswered; `provisioned`
    # is written after the first answered one. A late earlier answer still proves readiness, not evidence.
    limit = ctx.clock() + general_timing.value("uart_connect_timeout")
    while True:
        try:
            answer = status(ctx, timeout_s=timing.value("uart_probe"), deadline=limit)
        except PollWindowUnavailable:
            raise StepTimeout("readiness-after-configure") from None
        if answer is not None:
            break
        if ctx.clock() >= limit:
            raise StepTimeout("readiness-after-configure")
    ctx.step("provisioned")


def discovery_configs(ctx: Context, until: float | None = None) -> dict:
    return discovery_from([message for message in ctx.seen if until is None or message.received_at <= until])


def wait_discovery(ctx: Context, timeout_s: float = timing.value("discovery_wait")) -> None:
    entities = set(ENTITIES)
    ctx.wait_until(lambda limit: set(discovery_configs(ctx, limit)) >= entities, timeout_s, "discovery")


def record_discovery(ctx: Context) -> None:
    cutoff = ctx.pump()
    configs = discovery_configs(ctx)
    latest = {}
    for message in ctx.seen:
        if mqtt.topic_matches_sub(DISCOVERY, message.topic):
            latest[message.topic] = message
    not_retained = [topic for topic, message in latest.items() if not message.retain]
    fields = discovery_fields(sorted(configs), validate_discovery(configs), not_retained)
    ctx.observer.record("discovery", at=cutoff, **fields)


def record_http(ctx: Context, case: str, result: UploadResult) -> None:
    """Write the upload's result after draining all receipts through the post-upload cutoff."""
    cutoff = ctx.pump()
    ctx.observer.record("http", at=cutoff, **http_fields(case, result))


def saw_topics_after(ctx: Context, mark: int, topics: set[str], until: float) -> bool:
    configs = discovery_from([message for message in ctx.seen[mark:] if message.received_at <= until])
    return set(configs) >= topics


def begin(script: Callable[[Context], None]) -> Callable[[Context], None]:
    """Every scenario starts by announcing the controller's birth on the broker, as the firmware's Home Assistant
    integration expects."""
    def run(ctx: Context) -> None:
        ctx.publish(BIRTH, b"online")
        script(ctx)

    return run


def provisioning(ctx: Context) -> None:
    provision(ctx, negatives=True)
    wait_status(ctx, lambda fields: fields.get("connected") is True and fields.get("ip_assigned") is True,
                "wifi-connected", timing.value("wifi_wait"))
    wait_discovery(ctx)
    ctx.step("discovery-complete")
    ctx.await_end()


def broker_restart(ctx: Context) -> None:
    """Broker stop and recovery. The observer publishes its run-private sentinel, retained, QoS 1, and follows the
    topic: a retained delivery to its own subscription is the proof the broker stored it. Then the two controls, the
    stopped hold with evidence polls, the reconnect, the full subscription, and two seconds of observed subscription
    before `sentinel-checked`. Without the delivery the script goes on: the outcome is then unverified, not a failure
    of the script."""
    provision(ctx, negatives=False)
    wait_discovery(ctx)
    sentinel = SENTINEL_PREFIX + random_token()
    ctx.publish(sentinel, b"netsim", qos=1, retain=True)
    ctx.follow(sentinel)
    try:
        ctx.wait_until(lambda limit: any(m.topic == sentinel and m.payload == b"netsim" and m.retain
                                         and m.received_at <= limit for m in ctx.seen),
                       timing.value("sentinel_delivery"), "sentinel-delivered")
    except StepTimeout:
        pass
    ctx.step("before-stop")
    running = _need(ctx, "firmware_version")
    wait_status(ctx, lambda f: f.get("connected") is True and f.get("ip_assigned") is True
                and f.get("mqtt") is True and f.get("version") == running, "baseline", timing.value("baseline_wait"))
    ctx.wait_control(ctx.request_control("stop-broker"), "stop-broker")
    ctx.step("broker-stopped")
    hold_until = ctx.clock() + timing.value("broker_hold")
    hold_limit = min(hold_until, ctx.deadline)
    while ctx.clock() < hold_limit:
        try:
            evidence_status(ctx, deadline=hold_until)
        except PollWindowUnavailable:
            ctx.sleep_until(hold_limit)
            break
        ctx.sleep_until(min(ctx.clock() + timing.value("status_poll"), hold_limit))
    if ctx.deadline < hold_until and ctx.clock() >= ctx.deadline:
        raise StepTimeout("broker-stopped-hold")
    events_before_start = len(ctx.events)
    mark = len(ctx.seen)
    ctx.wait_control(ctx.request_control("start-broker"), "start-broker")
    ctx.step("broker-started")
    # the guest's recovery: evidence polls after the start request until one shows the broker session again
    recover_until = ctx.clock() + timing.value("broker_recovery")
    while ctx.clock() < recover_until:
        try:
            answer = evidence_status(ctx, deadline=recover_until)
        except PollWindowUnavailable:
            break
        if answer.get("mqtt") is True:
            break
        ctx.sleep_until(min(ctx.clock() + timing.value("status_poll"), recover_until))
    _await_subscription(ctx, events_before_start)
    ctx.wait_until(lambda limit: saw_topics_after(ctx, mark, set(ENTITIES), limit),
                   timing.value("discovery_republish_wait"), "discovery-republished")
    ctx.step("discovery-republished")
    ctx.await_end()


def _await_subscription(ctx: Context, events_before_start: int) -> None:
    """Hold until the subscription has been continuously covered for the subscription hold, then write the check."""
    limit = min(ctx.clock() + timing.value("resubscribe_wait"), ctx.deadline)
    hold_until = None
    generation = None
    while True:
        cutoff, (covered, current_generation) = ctx.pump_subscription()
        if covered and any(event == "subscribed" for event, _ in ctx.events[events_before_start:]):
            if hold_until is None or generation != current_generation:
                generation = current_generation
                hold_until = cutoff + timing.value("subscription_hold")
            if cutoff >= hold_until and hold_until <= limit and cutoff <= limit:
                ctx.observer.step("sentinel-checked", at=cutoff)
                return
        else:
            hold_until = None
        if cutoff >= limit:
            raise StepTimeout("resubscribed")
        wake = min(limit, hold_until) if hold_until is not None else limit
        ctx.sleep(min(general_timing.value("poll"), max(0.0, wake - ctx.clock())))


def _check_uart_window(ctx: Context, cutoff: float) -> None:
    if ctx.uart.ended:
        if ctx.uart.failed:
            raise UartReadError("the serial socket failed while observing")
        if ctx.uart.ended_at >= cutoff:
            raise _WindowEnded
        raise EmulatorEndedEarly("the emulator's UART ended before the observation's cutoff")


def silent_time_server(ctx: Context) -> None:
    """Silent NTP: Wi-Fi up before `observing` (preliminary setup is allowed; a fresh poll shows it); then fresh
    status polls, one every status_poll seconds, until the cutoff; then the end of the UART.

    The cutoff is the run's virtual end divided by the assumed fastest virtual-to-wall ratio (ratio_max), less a margin:
    the polls run as late as the fastest emulator allows before its end. The stretch between `observation-ended` and
    the end of the UART has no status sample; a receipt in it is still written."""
    start = ctx.clock()  # the run's virtual end is measured from about the driver's start, a few seconds after the emulator's
    provision(ctx, negatives=False)
    ctx.step("no-time-phase")
    wait_status(ctx, lambda f: f.get("connected") is True and f.get("ip_assigned") is True, "wifi-up",
                timing.value("wifi_wait"))
    ctx.step("observing")
    observation_end = (start + ctx.scenario.end_ns / 1e9 / timing.value("ratio_max")
                       - timing.value("observation_margin"))
    if ctx.clock() >= observation_end:
        raise ObservationWindowExpired("observation cutoff has passed")
    answered = False

    def check() -> None:
        _check_uart_window(ctx, observation_end)

    def check_outstanding() -> None:
        try:
            check()
        except _WindowEnded:
            raise ObservationWindowExpired("observation poll was not answered before UART end") from None

    try:
        while ctx.clock() < observation_end:
            check()
            try:
                evidence_status(ctx, check, deadline=observation_end, outstanding_check=check_outstanding)
            except PollWindowUnavailable:
                ctx.sleep_until(observation_end, check)
                break
            answered = True
            ctx.sleep_until(min(ctx.clock() + timing.value("status_poll"), observation_end), check)
    except _WindowEnded:
        pass
    if not answered:
        raise ObservationWindowExpired("no observation poll was answered")
    cutoff = ctx.pump()
    try:
        check()
    except _WindowEnded:
        pass
    ctx.observer.step("observation-ended", at=cutoff)
    record_discovery(ctx)
    ctx.await_end()


def update_refusals(ctx: Context) -> None:
    """OTA refusals on the production image: three uploads the release image must refuse, then no reboot. The accepted
    update is not covered by this suite."""
    newer = next_version(_need(ctx, "firmware_version"))  # before anything is sent: no newer version, no upload
    target = _need(ctx, "manifest_target")
    provision(ctx, negatives=False)
    wait_discovery(ctx)
    # the verified baseline before the first upload: the running version, not pending, healthy
    baseline = ctx.scenario.firmware_version
    wait_status(ctx, lambda f: _settled(f, baseline), "baseline", timing.value("baseline_wait"))
    uploader = make_uploader(ctx)
    for case, fault, version in production_negatives(newer):
        ctx.step(f"upload-{case}")
        result = uploader.upload(synthetic_image(SMALL_IMAGE), version, fault=fault, target=target)
        record_http(ctx, case, result)
        ctx.pump()
        ctx.sleep_until(ctx.clock() + timing.value("upload_pause"))
    ctx.step("negatives-complete")
    ctx.step("no-reboot-check")
    wait_status(ctx, lambda f: _settled(f, baseline), "final-status", timing.value("final_status_wait"))
    ctx.await_end()


def _settled(fields: dict, running: str) -> bool:
    """Joined to the broker and addressed, running the baseline version, with no update pending and the new one healthy."""
    return (fields.get("connected") is True and fields.get("ip_assigned") is True and fields.get("mqtt") is True
            and fields.get("version") == running and fields.get("ota_pending") is False
            and fields.get("ota_healthy") is True)


SCENARIOS: dict[str, Callable[[Context], None]] = {
    "provisioning": begin(provisioning),
    "broker-restart": begin(broker_restart),
    "silent-time-server": begin(silent_time_server),
    "update-refusals": begin(update_refusals),
}
