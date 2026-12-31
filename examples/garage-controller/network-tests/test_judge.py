import json
import types
from pathlib import Path
from types import SimpleNamespace

import pytest


def load_judge():
    """The judge as the host runs it: compiled from its source, with no bytecode written beside the suite."""
    path = Path(__file__).resolve().parents[1] / "network" / "judge.py"
    module = types.ModuleType("garage_judge")
    exec(compile(path.read_bytes(), str(path), "exec"), module.__dict__)  # noqa: S102 - the suite's own judge
    return module


def test_silent_profile_reports_missing_window():
    judge = load_judge()
    run = SimpleNamespace(rows=(), ntp_silent=True, actions=(), firmware_version=None)
    checks = {check.name: check.status for check in judge.judge("silent-time-server", run)}
    assert checks == {"ntp-silent": "pass", "no-session-without-time": "unknown"}


def row(kind, time, **fields):
    return {"kind": kind, "t_ns": time * 1_000_000_000, **fields}


def status(time, **fields):
    return row("uart", time, **{"class": "status", "fields": fields})


def sent(time):
    return row("uart-sent", time, **{"class": "status"})


def run(rows, **overrides):
    return SimpleNamespace(rows=rows, ntp_silent=True, actions=(), firmware_version="1.0",
                           **overrides)


def results(scenario, rows):
    return {item.name: item.status for item in load_judge().judge(scenario, run(rows))}


def silent_rows():
    fields = {"connected": True, "ip_assigned": True, "mqtt": False}
    rows = [sent(0), status(0, **fields), row("step", 1, name="observing")]
    for time in range(1, 242, 20):
        rows.extend((sent(time), status(time, **fields)))
    rows.append(row("step", 241, name="observation-ended"))
    return rows


def test_silent_window_passes_with_coverage():
    assert results("silent-time-server", silent_rows())["no-session-without-time"] == "pass"


@pytest.mark.parametrize(("duration", "expected"), [(239.999, "unknown"), (240, "pass"), (240.001, "pass")])
def test_silent_window_duration_boundary(duration, expected):
    rows = silent_rows()
    rows[-1]["t_ns"] = int((1 + duration) * 1_000_000_000)
    assert results("silent-time-server", rows)["no-session-without-time"] == expected


@pytest.mark.parametrize(("duration", "expected"), [(9.999, "unknown"), (10, "pass"), (10.001, "pass")])
def test_subscription_duration_boundary(duration, expected):
    rows = [
        row("control", 0, action="start-broker", phase="requested"),
        row("mqtt-session", 1, event="connected"),
        row("mqtt-session", 2, event="subscribed"),
        row("end", 2 + duration),
    ]
    assert results("broker-restart", rows)["no-press-observed-after-reconnect"] == expected


@pytest.mark.parametrize(("duration", "expected"), [(99.999, "fail"), (100, "pass"), (100.001, "pass")])
def test_broker_outage_duration_boundary(duration, expected):
    rows = [
        sent(0),
        status(0, connected=True, ip_assigned=True, mqtt=True),
        row("control", 1, action="stop-broker", phase="requested"),
        row("control", 2, action="stop-broker", phase="done"),
        sent(3),
        status(3, connected=True, ip_assigned=True, mqtt=False),
        row("control", 2 + duration, action="start-broker", phase="requested"),
    ]
    assert results("broker-restart", rows)["guest-mqtt-outage"] == expected


@pytest.mark.parametrize(("gap", "expected"), [(19.999, "pass"), (20, "pass"), (20.001, "unknown")])
def test_silent_sample_gap_boundary(gap, expected):
    rows = silent_rows()
    rows[4]["t_ns"] = int((21 - gap) * 1_000_000_000)
    assert results("silent-time-server", rows)["no-session-without-time"] == expected


def test_silent_contradiction_wins_over_missing_window():
    rows = [status(0, mqtt=True)]
    assert results("silent-time-server", rows)["no-session-without-time"] == "fail"


def test_upload_wrong_body_fails_even_with_incomplete_other_reply():
    rows = [
        row("step", 0, name="upload-wrong-token"),
        row("http", 1, case="wrong-token", status=401, body_class="incomplete", error=None),
        row("http", 2, case="wrong-token", status=401, body_class="other", error=None),
        row("step", 3, name="upload-missing-headers"),
    ]
    assert results("update-refusals", rows)["wrong-token"] == "fail"


def test_press_fails_even_when_subscription_is_too_short():
    rows = [
        row("control", 0, action="start-broker", phase="requested"),
        row("mqtt-session", 1, event="connected"),
        row("mqtt-session", 2, event="subscribed"),
        row("mqtt", 3, topic="garage/controller/event/press"),
        row("end", 4),
    ]
    assert results("broker-restart", rows)["no-press-observed-after-reconnect"] == "fail"


def test_outage_contradiction_wins_over_missing_baseline():
    rows = [
        row("control", 0, action="stop-broker", phase="done"),
        status(1, mqtt=True),
        row("control", 101, action="start-broker", phase="requested"),
    ]
    checks = results("broker-restart", rows)
    assert checks["guest-mqtt-outage"] == "fail"
    assert checks["guest-mqtt-recovered"] == "fail"


def test_missing_discovery_is_unknown():
    rows = [row("step", 1, name="provisioned"), sent(2),
            status(3, connected=True, ip_assigned=True), row("step", 4, name="discovery-complete")]
    assert results("provisioning", rows)["joined"] == "unknown"


def test_second_negative_reply_fails():
    rows = [
        row("step", 0, name="negative-invalid-envelope"),
        row("uart", 1, **{"class": "reply-error", "fields": {"error": "invalid"}}),
        row("uart", 2, **{"class": "reply-ok", "fields": {}}),
        row("step", 3, name="negative-unknown-command"),
    ]
    assert results("provisioning", rows)["invalid-replies"] == "fail"


def test_recovery_needs_outage_even_with_recovered_status():
    rows = [
        row("control", 0, action="start-broker", phase="requested"),
        sent(1), status(2, connected=True, ip_assigned=True, mqtt=True),
    ]
    assert results("broker-restart", rows)["guest-mqtt-recovered"] == "unknown"


def test_baseline_answer_after_stop_does_not_count():
    rows = [
        sent(0), row("control", 1, action="stop-broker", phase="requested"),
        status(2, connected=True, ip_assigned=True, mqtt=True),
        row("control", 3, action="stop-broker", phase="done"),
        sent(4), status(5, connected=True, ip_assigned=True, mqtt=False),
        row("control", 103, action="start-broker", phase="requested"),
    ]
    assert results("broker-restart", rows)["guest-mqtt-outage"] == "unknown"


def test_subscription_loss_fails_even_with_short_coverage():
    rows = [
        row("control", 0, action="start-broker", phase="requested"),
        row("mqtt-session", 1, event="connected"),
        row("mqtt-session", 2, event="subscribed"),
        row("mqtt-session", 3, event="disconnected"), row("end", 4),
    ]
    assert results("broker-restart", rows)["no-press-observed-after-reconnect"] == "fail"


def test_incomplete_upload_body_is_unknown():
    rows = [
        row("step", 0, name="upload-wrong-token"),
        row("http", 1, case="wrong-token", status=401, body_class="incomplete", error=None),
        row("step", 2, name="upload-missing-headers"),
    ]
    assert results("update-refusals", rows)["wrong-token"] == "unknown"


# Contrary evidence in the stored runs. Each case names a check, the anchors of its interval in the stored rows (None:
# the whole run), the contrary row to insert, the anchor to drop for a missing boundary, and whether evidence just
# outside the interval must leave the check as it is.
DATA = Path(__file__).resolve().parent / "data"
SCENARIOS = {name: json.loads((DATA / f"{name}-run.json").read_text())
             for name in ("provisioning", "broker-restart", "silent-time-server", "update-refusals")}


def stored_rows(scenario):
    observations = (DATA / f"{scenario}-observations.jsonl").read_bytes()
    return [dict(line) for line in parse_rows(observations, scenario)]


def parse_rows(data, scenario):
    from tracecad.esp32 import observations

    return observations.parse(data, scenario=scenario).rows


def stored_run(scenario, rows=None):
    facts = SCENARIOS[scenario]
    return SimpleNamespace(rows=rows if rows is not None else stored_rows(scenario),
                           ntp_silent=scenario == "silent-time-server",
                           actions=[(action["action"], action["exit"]) for action in facts["actions"]],
                           firmware_version="1.1.0")


def judged(scenario, rows=None):
    return {item.name: item.status for item in load_judge().judge(scenario, stored_run(scenario, rows))}


def at(time, **fields):
    return {"kind": "uart", "t_ns": time, "class": fields.pop("cls"), "fields": fields, "len": 1, "virtual_ms": None}


def status_row(time, **fields):
    return at(time, cls="status", **fields)


def reset_row(time):
    return at(time, cls="boot", marker="reset-banner")


def ok_reply(time):
    return at(time, cls="reply-ok")


def error_reply(time):
    return at(time, cls="reply-error", error="invalid")


def http_row(time, case):
    return {"kind": "http", "t_ns": time, "case": case, "status": 500, "body_class": "other", "error": None}


def session_row(time, event):
    return {"kind": "mqtt-session", "t_ns": time, "event": event, "reason_code": None}


def press_row(time):
    return {"kind": "mqtt", "t_ns": time, "topic": "garage/controller/event/press", "retained": False, "qos": 0,
            "payload_len": 0, "payload": None}


def found(predicate, after=None):
    """An anchor: the index of the first row after the anchor `after` that matches the predicate."""
    def locate(rows):
        low = 0
        if after is not None:
            floor = after(rows)
            if floor is None:
                return None
            low = floor + 1
        return next((index for index in range(low, len(rows)) if predicate(rows[index])), None)

    return locate


def step_is(name):
    return lambda row: row["kind"] == "step" and row.get("name") == name


def control_is(action, phase):
    return lambda row: row["kind"] == "control" and row.get("action") == action and row.get("phase") == phase


def sent_is(cls):
    return lambda row: row["kind"] == "uart-sent" and row.get("class") == cls


def session_is(event):
    return lambda row: row["kind"] == "mqtt-session" and row.get("event") == event


def step(name):
    return found(step_is(name))


RECONNECT = found(session_is("connected"), after=found(control_is("start-broker", "requested")))
RESUBSCRIBED = found(session_is("subscribed"), after=RECONNECT)


CASES = [
    ("provisioning", "invalid-replies", step("negative-invalid-envelope"), found(sent_is("configure")),
     lambda t: ok_reply(t), step("negative-unknown-command"), None, True),
    ("provisioning", "provisioned", found(sent_is("configure")), step("provisioned"),
     lambda t: error_reply(t), step("provisioned"), None, True),
    ("provisioning", "rebooted", None, None, lambda t: reset_row(t), found(sent_is("configure")), None, False),
    ("provisioning", "joined", None, None, lambda t: reset_row(t), step("discovery-complete"), None, False),
    ("broker-restart", "disconnect-seen", None, None, lambda t: reset_row(t),
     found(control_is("start-broker", "requested")), None, False),
    ("broker-restart", "guest-mqtt-outage", found(control_is("stop-broker", "done")),
     found(control_is("start-broker", "requested")), lambda t: status_row(t, connected=True, ip_assigned=True, mqtt=True),
     found(control_is("stop-broker", "done")), None, True),
    ("broker-restart", "guest-mqtt-recovered", found(control_is("start-broker", "requested")), None,
     lambda t: reset_row(t), found(control_is("start-broker", "requested")), None, False),
    ("broker-restart", "reconnect-after-start", RECONNECT, RESUBSCRIBED, lambda t: session_row(t, "disconnected"),
     RESUBSCRIBED, None, True),
    ("broker-restart", "no-press-observed-after-reconnect", RECONNECT, None,
     lambda t: press_row(t), RECONNECT, None, False),
    ("silent-time-server", "no-session-without-time", step("observing"), step("observation-ended"),
     lambda t: status_row(t, connected=False, ip_assigned=False), step("observation-ended"), None, True),
    ("update-refusals", "wrong-token", step("upload-wrong-token"), step("upload-missing-headers"),
     lambda t: http_row(t, "wrong-token"), step("upload-missing-headers"), None, True),
    ("update-refusals", "missing-headers", step("upload-missing-headers"), step("upload-foreign-signature"),
     lambda t: http_row(t, "missing-headers"), step("upload-foreign-signature"), None, True),
    ("update-refusals", "foreign-signature", step("upload-foreign-signature"), step("negatives-complete"),
     lambda t: http_row(t, "foreign-signature"), step("negatives-complete"), None, True),
    ("update-refusals", "no-reboot", step("provisioned"), None,
     lambda t: status_row(t, connected=True, ip_assigned=True, mqtt=True, version="1.1.0",
                          ota_pending=False, ota_healthy=False),
     step("provisioned"), lambda rows: step("upload-wrong-token")(rows) + 1, False),
]


def positions(rows, start, end):
    """Insertion indices of the interval's start, middle and end, and the indices just outside it."""
    low = start(rows) if start is not None else 0
    high = end(rows) if end is not None else None
    high = len(rows) if high is None else high
    if start is None:
        low = 0
    inside = {"start": low + 1, "middle": (low + high) // 2, "end": high}
    return inside, {"before": low, "after": high + 1}


def inject(rows, index, row):
    rows = list(rows)
    rows.insert(index, dict(row, t_ns=rows[min(index, len(rows) - 1)]["t_ns"]))
    return rows


def drop(rows, anchor):
    rows = list(rows)
    index = anchor(rows)
    if index is None:
        raise AssertionError("the stored run has no such boundary")
    del rows[index]
    return rows


def case_id(case):
    return f"{case[0]}/{case[1]}"


@pytest.mark.parametrize("case", CASES, ids=case_id)
def test_contrary_row_fails_at_the_start_middle_and_end(case):
    scenario, check, start, end, contrary, _, _, _ = case
    base = stored_rows(scenario)
    inside, _ = positions(base, start, end)
    for where, index in inside.items():
        rows = inject(base, index, contrary(base[min(index, len(base) - 1)]["t_ns"]))
        assert judged(scenario, rows)[check] == "fail", where


@pytest.mark.parametrize("case", [case for case in CASES if case[7]], ids=case_id)
def test_evidence_just_outside_the_interval_changes_nothing(case):
    scenario, check, start, end, contrary, _, _, _ = case
    base = stored_rows(scenario)
    _, outside = positions(base, start, end)
    for where, index in outside.items():
        rows = inject(base, index, contrary(base[min(index, len(base) - 1)]["t_ns"]))
        assert judged(scenario, rows)[check] == "pass", where


@pytest.mark.parametrize("case", CASES, ids=case_id)
def test_a_missing_boundary_is_unknown(case):
    scenario, check, _, _, _, missing, _, _ = case
    assert judged(scenario, drop(stored_rows(scenario), missing))[check] == "unknown"


@pytest.mark.parametrize("case", CASES, ids=case_id)
def test_contrary_evidence_wins_over_a_missing_boundary(case):
    scenario, check, start, end, contrary, missing, combo, _ = case
    base = stored_rows(scenario)
    inside, _ = positions(base, start, end)
    index = combo(base) if combo is not None else inside["middle"]  # a combo is the index to insert at
    rows = drop(inject(base, index, contrary(base[min(index, len(base) - 1)]["t_ns"])), missing)
    assert judged(scenario, rows)[check] == "fail"


def test_ntp_silence_is_judged_on_the_run_not_on_rows():
    run = stored_run("silent-time-server")
    assert judged("silent-time-server")["ntp-silent"] == "pass"
    controlled = SimpleNamespace(**{**vars(run), "actions": [("stop-broker", 0)]})
    assert {item.name: item.status for item in load_judge().judge("silent-time-server", controlled)}["ntp-silent"] == "fail"
    unsilent = SimpleNamespace(**{**vars(run), "ntp_silent": False})
    assert {item.name: item.status for item in load_judge().judge("silent-time-server", unsilent)}["ntp-silent"] == "fail"
