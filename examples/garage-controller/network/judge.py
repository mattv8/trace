"""Judge the garage firmware's observations from its trusted network driver."""

from itertools import pairwise

from tracecad.esp32.suite import Check

SECOND = 1_000_000_000
# The driver holds the broker down for this long (the driver's broker_hold); the judge requires the same outage.
BROKER_HOLD_S = 100
PRESS_TOPIC = "garage/controller/event/press"
DISCOVERY = frozenset({
    "homeassistant/button/garage_controller_door/config",
    "homeassistant/button/garage_controller_light/config",
    "homeassistant/button/garage_controller_lock/config",
    "homeassistant/sensor/garage_controller_rssi/config",
    "homeassistant/sensor/garage_controller_uptime/config",
    "homeassistant/sensor/garage_controller_firmware/config",
    "homeassistant/sensor/garage_controller_ip/config",
    "homeassistant/sensor/garage_controller_reset_reason/config",
    "homeassistant/update/garage_controller_firmware/config",
})
NEGATIVE_REQUESTS = (("invalid-envelope", "invalid"), ("unknown-command", "invalid"),
                     ("configure-no-ssid", "invalid"), ("oversize", "too_large"))
REFUSALS = {
    "wrong-token": ("upload-wrong-token", "upload-missing-headers", 401, "unauthorized"),
    "missing-headers": ("upload-missing-headers", "upload-foreign-signature", 400, "invalid-manifest"),
    "foreign-signature": ("upload-foreign-signature", "negatives-complete", 400, "invalid-manifest"),
}


def check(name, failed, missing, detail):
    if failed:
        return Check(name=name, status="fail", detail=failed)
    if missing:
        return Check(name=name, status="unknown", detail=missing)
    return Check(name=name, status="pass", detail=detail)


def step(rows, name):
    return next((i for i, row in enumerate(rows) if row["kind"] == "step" and row.get("name") == name), None)


def control(rows, action, phase):
    return next((i for i, row in enumerate(rows) if row["kind"] == "control"
                 and row.get("action") == action and row.get("phase") == phase), None)


def uart(row, cls):
    return row["kind"] == "uart" and row.get("class") == cls


def reset(row):
    return uart(row, "boot") and row.get("fields", {}).get("marker") == "reset-banner"


def statuses(rows, start, end):
    """Include every status after a status request in the given interval."""
    sent = False
    result = []
    for row in rows[start:end]:
        if row["kind"] == "uart-sent" and row.get("class") == "status":
            sent = True
        elif sent and uart(row, "status"):
            result.append(row)
    return result


def up(fields):
    return fields.get("connected") is True and fields.get("ip_assigned") is True


def broken_up(fields):
    return fields.get("connected") is False or fields.get("ip_assigned") is False


def provisioning(run):
    rows = run.rows
    resets = [i for i, row in enumerate(rows) if reset(row)]
    configure = next((i for i, row in enumerate(rows) if row["kind"] == "uart-sent"
                      and row.get("class") == "configure"), None)
    provisioned = step(rows, "provisioned")
    failed = missing = ""
    marks = [step(rows, f"negative-{case}") for case, _ in NEGATIVE_REQUESTS] + [configure]
    for pos, (case, code) in enumerate(NEGATIVE_REQUESTS):
        start, end = marks[pos], marks[pos + 1]
        if start is None:
            missing = "A negative request boundary is missing."
            continue
        if end is None:
            # The boundary after this request is missing: an ok reply before the next known boundary is still contrary.
            later = next((mark for mark in marks[pos + 2:] if mark is not None), len(rows))
            if any(uart(r, "reply-ok") for r in rows[start + 1:later]):
                failed = f"The {case} request received a contrary reply."
            missing = "A negative request boundary is missing."
            continue
        if end <= start:
            missing = "A negative request boundary is missing."
            continue
        replies = [r for r in rows[start + 1:end] if uart(r, "reply-ok") or uart(r, "reply-error")]
        request = any(r["kind"] == "uart-sent" and r.get("class") == case for r in rows[start + 1:end])
        if len(replies) > 1 or any(uart(r, "reply-ok") or r.get("fields", {}).get("error") != code for r in replies):
            failed = f"The {case} request received a contrary reply."
        elif not replies or not request:
            missing = f"The {case} request or reply is missing."
    invalid = check("invalid-replies", failed, missing, "The four invalid requests were refused once each.")
    after = rows[configure + 1:provisioned if provisioned is not None else len(rows)] if configure is not None else ()
    ok = next((i for i, r in enumerate(after) if uart(r, "reply-ok")), None)
    restart = next((i for i, r in enumerate(after) if reset(r) and ok is not None and i > ok), None)
    ready = provisioned is not None and restart is not None and bool(statuses(after, restart + 1, len(after)))
    too_many = len(resets) > 2
    configure_error = any(uart(r, "reply-error") for r in after)
    provision = check("provisioned", "An unexpected third reset occurred." if too_many else
                      "Configure received an error reply." if configure_error else "",
                      "" if ready else "Configure, its reply, restart, or answered status is missing.",
                      "Configure was answered, followed by a restart and answered status.")
    reboot = check("rebooted", "An unexpected third reset occurred." if too_many else
                   "The second reset preceded configure." if len(resets) >= 2 and configure is not None
                   and resets[1] < configure else "",
                   "" if len(resets) == 2 and configure is not None else "Two resets and configure are not shown.",
                   "Two resets are shown, the second after configure.")
    end = step(rows, "discovery-complete")
    before = rows[:end] if end is not None else ()
    joined = provisioned is not None and any(
        up(r.get("fields", {})) for r in statuses(before, provisioned + 1, len(before)))
    topics = {r.get("topic") for r in before if r["kind"] == "mqtt"}
    join = check("joined", "An unexpected third reset occurred." if too_many else "",
                 "" if end is not None and joined and DISCOVERY <= topics else
                 "The joined status, discovery boundary, or nine discovery topics are missing.",
                 "A joined status and all discovery topics were observed.")
    return [invalid, provision, reboot, join]


def broker_restart(run):
    rows = run.rows
    stop = control(rows, "stop-broker", "requested")
    stopped = control(rows, "stop-broker", "done")
    start = control(rows, "start-broker", "requested")
    new = next((i for i, r in enumerate(rows) if start is not None and i > start
                and r["kind"] == "mqtt-session" and r.get("event") == "connected"), None)
    sub = next((i for i, r in enumerate(rows) if new is not None and i > new
                and r["kind"] == "mqtt-session" and r.get("event") == "subscribed"), None)
    third = sum(reset(row) for row in rows) > 2
    reset_failure = "An unexpected third reset occurred." if third else ""
    dropped = stop is not None and start is not None and any(
        r["kind"] == "mqtt-session" and r.get("event") == "disconnected" for r in rows[stop + 1:start])
    connected = stop is not None and any(r["kind"] == "mqtt-session" and r.get("event") == "connected"
                                         for r in rows[:stop])
    disconnect = check("disconnect-seen", reset_failure, "" if dropped and connected else
                       "An observer connection and its outage disconnect are not shown.",
                       "The observer disconnected during the outage.")
    baseline = statuses(rows, 0, stop) if stop is not None else []
    baseline_ok = any(up(r.get("fields", {})) and r.get("fields", {}).get("mqtt") is True for r in baseline)
    samples = statuses(rows, stopped + 1, start) if stopped is not None and start is not None and start > stopped else []
    outage_from = stopped if stopped is not None else stop
    outage_rows = [r for r in rows[outage_from + 1:start] if uart(r, "status")] \
        if outage_from is not None and start is not None and start > outage_from else []
    contrary = any(broken_up(r.get("fields", {})) or r.get("fields", {}).get("mqtt") is True
                   for r in outage_rows)
    qualifying = [r for r in samples if up(r.get("fields", {})) and r.get("fields", {}).get("mqtt") is False]
    held = stopped is not None and start is not None and rows[start]["t_ns"] - rows[stopped]["t_ns"] >= BROKER_HOLD_S * SECOND
    outage_fail = reset_failure or ("A stopped-phase status contradicts the outage." if contrary else
                                    "The stopped phase lasted less than 100 seconds."
                                    if stopped is not None and start is not None and not held else "")
    all_qualify = all(up(r.get("fields", {})) and r.get("fields", {}).get("mqtt") is False for r in outage_rows)
    outage_missing = "" if baseline_ok and qualifying and held and all_qualify else \
        "The baseline, complete outage statuses, or 100-second hold is missing."
    outage = check("guest-mqtt-outage", outage_fail, outage_missing, "The guest showed an outage after a connected baseline.")
    lost_before_sub = new is not None and any(
        r["kind"] == "mqtt-session" and r.get("event") == "disconnected" for r in rows[new + 1:sub or len(rows)])
    reconnect = check("reconnect-after-start", reset_failure or
                      ("The new observer disconnected before subscribing." if lost_before_sub else ""),
                      "" if new is not None and sub is not None else
                      "The new subscribed observer connection is missing.", "The observer reconnected and subscribed.")
    recovery = statuses(rows, start + 1, len(rows)) if start is not None else []
    recovered = any(up(r.get("fields", {})) and r.get("fields", {}).get("mqtt") is True for r in recovery)
    recovered_check = check("guest-mqtt-recovered", outage_fail, "" if not outage_missing and recovered else
                            "The outage or recovered guest status is missing.", "The guest session recovered after the outage.")
    freshness = [Check(name=name, status="unknown",
                       detail="Not judged: the broker's clean-restart profile is not verified for this launch.")
                 for name in ("discovery-republished", "online-republished", "state-republished")]
    origin = new if new is not None else start
    tail = rows[origin + 1:] if origin is not None else ()
    press = any(r["kind"] == "mqtt" and r.get("topic") == PRESS_TOPIC for r in tail)
    lost = origin is not None and any(r["kind"] == "mqtt-session" and r.get("event") == "disconnected"
                                      for r in tail)
    covered = new is not None and sub is not None and rows[-1]["t_ns"] - rows[sub]["t_ns"] >= 10 * SECOND
    no_press = check("no-press-observed-after-reconnect", reset_failure or
                     ("A press or lost subscription was observed after reconnect." if press or lost else ""),
                     "" if covered else "Ten seconds of subscription to the end are not shown.",
                     "No press was observed during the subscribed interval.")
    return [disconnect, outage, reconnect, recovered_check, *freshness, no_press]


def silent_time_server(run):
    rows = run.rows
    ntp = check("ntp-silent", "The run was not silent or issued a control action." if
                run.ntp_silent is False or run.actions else "",
                "The time-server profile is missing." if run.ntp_silent is None else "",
                "The time server was silent and no controls were issued.")
    opened, closed = step(rows, "observing"), step(rows, "observation-ended")
    all_statuses = [r for r in rows if uart(r, "status")]
    session = any(r.get("fields", {}).get("mqtt") is True for r in all_statuses)
    message = any(r["kind"] == "mqtt" and (str(r.get("topic", "")).startswith("garage/controller/")
                  or str(r.get("topic", "")).startswith("homeassistant/")) for r in rows)
    failed = ("A session or firmware message was observed." if session or message else
              "An unexpected third reset occurred." if sum(reset(r) for r in rows) > 2 else "")
    before = statuses(rows, 0, opened) if opened is not None else []
    samples = statuses(rows, opened + 1, closed) if opened is not None and closed is not None and closed > opened else []
    window_end = closed if closed is not None else len(rows)
    window_rows = [r for r in rows[opened + 1:window_end] if uart(r, "status")] \
        if opened is not None and window_end > opened else []
    if any(broken_up(r.get("fields", {})) for r in window_rows):
        failed = "A status showed the link or address down during the window."
    times = [r["t_ns"] for r in samples if up(r.get("fields", {})) and r.get("fields", {}).get("mqtt") is False]
    covered = bool(times) and closed is not None and opened is not None and (
        rows[closed]["t_ns"] - rows[opened]["t_ns"] >= 240 * SECOND
        and times[0] - rows[opened]["t_ns"] <= 20 * SECOND
        and rows[closed]["t_ns"] - times[-1] <= 20 * SECOND
        and all(b - a <= 20 * SECOND for a, b in pairwise(times)))
    witness = any(up(r.get("fields", {})) for r in before)
    session_check = check("no-session-without-time", failed, "" if covered and witness else
                          "The pre-window link or window sample coverage is missing.",
                          "No session was observed across the covered window.")
    return [ntp, session_check]


def next_upload(rows, start):
    """The index of the next upload step after start, or the end of the rows."""
    for index in range(start + 1, len(rows)):
        name = rows[index].get("name", "") if rows[index]["kind"] == "step" else ""
        if name.startswith("upload-") or name == "negatives-complete":
            return index
    return len(rows)


def update_refusals(run):
    rows = run.rows
    third = sum(reset(r) for r in rows) > 2
    result = []
    for name, (first, last, status, body) in REFUSALS.items():
        start, end = step(rows, first), step(rows, last)
        known = start is not None and end is not None and end > start
        upper = end if known else next_upload(rows, start) if start is not None else len(rows)
        own = [r for r in rows[start + 1:upper] if r["kind"] == "http" and r.get("case") == name] \
            if start is not None else []
        wrong = len(own) > 1 or any(r.get("error") is not None or r.get("status") != status
                                    or r.get("body_class") not in (body, "incomplete") for r in own)
        missing = not known or len(own) != 1 or own[0].get("body_class") == "incomplete"
        result.append(check(name, "An unexpected third reset occurred." if third else
                            f"The {name} refusal was contrary." if wrong else "",
                            f"The {name} result or complete response is missing." if missing else "",
                            f"The {name} upload was refused."))
    first, final, provisioned = (step(rows, name) for name in
                                 ("upload-wrong-token", "no-reboot-check", "provisioned"))
    anchor = provisioned if provisioned is not None else first
    since = [r for r in rows[anchor + 1:] if uart(r, "status")] if anchor is not None else []
    before = statuses(rows, provisioned + 1, first) \
        if provisioned is not None and first is not None and first > provisioned else []
    after = [r for r in rows[first + 1:] if uart(r, "status")] if first is not None else []
    final_status = statuses(rows, final + 1, len(rows)) if final is not None else []
    version = run.firmware_version

    def health(row):
        fields = row.get("fields", {})
        if (version is not None and fields.get("version") not in (None, version)
                or fields.get("ota_pending") is True or fields.get("ota_healthy") is False):
            return "fail"
        return "pass" if version is not None and fields.get("version") == version and \
            fields.get("ota_pending") is False and fields.get("ota_healthy") is True else "unknown"

    rebooted = anchor is not None and any(reset(r) for r in rows[anchor + 1:])
    unhealthy = any(health(r) == "fail" for r in since)
    complete = bool(before and final_status) and provisioned is not None and all(
        health(r) == "pass" for r in [before[-1], *after])
    result.append(check("no-reboot", "A restart or unhealthy status was observed." if rebooted or unhealthy or third else "",
                        "" if complete else "The verified healthy baseline or final status is missing.",
                        "The firmware remained healthy without restarting."))
    return result


def judge(scenario_id, run):
    return {
        "provisioning": provisioning,
        "broker-restart": broker_restart,
        "silent-time-server": silent_time_server,
        "update-refusals": update_refusals,
    }[scenario_id](run)
