import pytest
from driver.observe import (
    MAX_DISCOVERY_TOPICS,
    ObservationRefused,
    body_class,
    classify_uart,
    discovery_fields,
    error_class,
    http_fields,
    problem_codes,
    view_message,
)
from driver.updater import UploadResult
from netsim.peer import Message


@pytest.mark.parametrize(("raw", "expected"), [
    (b'{"ok":true}', ("reply-ok", {})),
    (b'{"ok":1}', ("other", {})),
    (b'{"error":"busy"}', ("reply-error", {"error": "busy"})),
    (b'{"error":"nope"}', ("other", {})),
    (b'{"connected":true,"mqtt":false,"version":"1.2.3","ip":"10.0.0.5"}',
     ("status", {"connected": True, "mqtt": False, "version": "1.2.3", "ip_assigned": True})),
    (b'{"connected":true,"ip":"0.0.0.0","version":"1.2.3.4"}',
     ("status", {"connected": True, "ip_assigned": False, "dropped": ["version"]})),
    (b"OTA: network unavailable; retry when connected", ("ota-log", {"message": "offline"})),
    (b"I (502) wifi: connected", ("idf-log", {"virtual_ms": 502, "level": "I", "tag": "wifi"})),
    (b"E (3826) psram: x", ("idf-log", {"virtual_ms": 3826, "level": "E", "tag": "psram"})),
    (b"E (3826) rtos: x", ("idf-log", {"virtual_ms": 3826, "level": "E", "tag": "other"})),
    (b"something else", ("other", {})),
])
def test_classifies_the_firmware_lines(raw, expected):
    assert classify_uart(raw) == expected


def test_a_status_never_keeps_a_free_text_value():
    cls, fields = classify_uart(b'{"connected":true,"version":"x y"}')
    assert cls == "status" and fields["dropped"] == ["version"]


@pytest.mark.parametrize(("address", "expected"), [
    ("127.0.0.1", False),
    ("169.254.1.1", False),
    ("224.0.0.1", False),
    ("255.255.255.255", False),
    ("192.168.1.2", True),
    ("8.8.8.8", True),
    ("not-an-address", None),
])
def test_ip_classification(address, expected):
    cls, fields = classify_uart(f'{{"connected":true,"ip":"{address}"}}'.encode())
    assert cls == "status"
    assert fields == ({"connected": True, "dropped": ["ip"]} if expected is None else
                      {"connected": True, "ip_assigned": expected})


def test_topic_labels_and_payload_views():
    assert view_message(Message("garage/controller/availability", b"online", 1, True))[0] == \
        "garage/controller/availability"
    assert view_message(Message("garage/controller/availability", b"maybe", 1, True)) == \
        ("garage/controller/availability", None)
    label, value = view_message(Message("garage/controller/update/1.2.3/state",
                                        b'{"in_progress":false,"installed_version":"1.2.3","latest_version":"x"}', 1, True))
    assert label == "garage/controller/update/1.2.3/state"
    assert value == {"in_progress": False, "installed_version": "1.2.3", "latest_version": None}
    assert view_message(Message("netsim/sentinel/0123456789abcdef", b"netsim", 1, True)) == ("sentinel", None)
    assert view_message(Message("homeassistant/status", b"online", 0, False)) == ("other", None)


@pytest.mark.parametrize(("body", "incomplete", "expected"), [
    ("Unauthorized", False, "unauthorized"),
    ("Firmware verification failed", False, "verification-failed"),
    ("Something else", False, "other"),
    ("", False, "none"),
    ("Unauthorized", True, "incomplete"),
])
def test_body_classes(body, incomplete, expected):
    assert body_class(body, incomplete) == expected


@pytest.mark.parametrize(("error", "expected"), [(None, None), ("eof", "eof"), ("weird", "other")])
def test_transport_error_classes(error, expected):
    assert error_class(error) == expected


def test_an_answer_with_a_status_has_no_transport_error():
    with pytest.raises(ObservationRefused):
        http_fields("wrong-token", UploadResult(401, "", "eof"))


def test_no_status_needs_a_closed_transport_error_and_no_body():
    with pytest.raises(ObservationRefused):
        http_fields("wrong-token", UploadResult(None, "", None))
    with pytest.raises(ObservationRefused):
        http_fields("wrong-token", UploadResult(None, "Unauthorized", "eof"))
    assert http_fields("wrong-token", UploadResult(None, "", "timeout")) == {
        "case": "wrong-token", "status": None, "body_class": "none", "error": "timeout"}


def test_http_cases_are_closed():
    with pytest.raises(ObservationRefused):
        http_fields("other-case", UploadResult(401, "", None))
    with pytest.raises(ObservationRefused):
        http_fields("wrong-token", UploadResult(99, "", None))


def test_the_body_is_never_kept():
    fields = http_fields("missing-headers", UploadResult(400, "Invalid manifest", None))
    assert fields == {"case": "missing-headers", "status": 400, "body_class": "invalid-manifest", "error": None}


def test_discovery_rows_keep_only_known_topics():
    fields = discovery_fields(["homeassistant/button/garage_controller_door/config", "homeassistant/x/y/config"],
                              ["homeassistant/x/y/config: extra entity"], [])
    assert fields == {"topics": ["homeassistant/button/garage_controller_door/config"], "problem_count": 1,
                      "problem_codes": ["unexpected-entity"]}


def test_discovery_topic_limit():
    topic = "homeassistant/button/garage_controller_door/config"
    assert len(discovery_fields([topic] * MAX_DISCOVERY_TOPICS, [], [])["topics"]) == MAX_DISCOVERY_TOPICS
    with pytest.raises(ObservationRefused, match="too many discovery topics"):
        discovery_fields([topic] * (MAX_DISCOVERY_TOPICS + 1), [], [])


def test_problem_codes_are_closed():
    codes = problem_codes([
        "a: missing entity", "b: extra entity", "c: missing unique_id", "d: invalid configuration",
        "e: incorrect unique_id", "f: inconsistent update state_topic", "g: something new",
    ], ["x"])
    assert codes == ["invalid-json", "missing-entity", "missing-field", "not-retained", "other",
                     "unexpected-entity", "wrong-value"]
