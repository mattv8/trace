import base64
import sqlite3
import threading
import time

import anyio
import httpx
import pytest
import test_firmware_live
from test_firmware_live import BASE, NAME, live, register, stop

from tracecad.api import create_app
from tracecad.firmware.live import LiveStore
from tracecad.firmware.service import Lab, _iso, ledger_for

live_setup = test_firmware_live.setup


@pytest.fixture
def running(live_setup):
    store, _, revision, client = live_setup
    register(client, revision)
    run = live(client, revision).json()
    ledger = ledger_for(store, NAME)
    return store, revision, client, run, ledger, LiveStore.existing(ledger.root)


def path(run):
    return f"{BASE}/runs/{run['id']}/live"


def test_live_phases_and_cursors(running, caplog):
    store, _, client, run, ledger, state = running
    assert "analog" not in run["scenario"]
    url = path(run)
    answer = client.get(url).json()
    assert answer["phase"] == "waiting" and answer["injectable"] == [] and answer["injectable_analog"] == []
    assert ledger.claim("local")["id"] == run["id"]
    assert client.get(url).json()["phase"] == "starting"
    state.begin(run["id"])
    on = client.get(url).json()
    assert on["phase"] == "on"
    assert isinstance(on["injectable_analog"], list)
    assert on["injectable"] == Lab(store, "local").status(NAME, run["id"])["injectable"]
    ledger.append(run["id"], [{"at_ns": i, "kind": "gpio", "gpio": 32, "level": "Z"} for i in range(600)])
    ledger.record(run["id"], [], b"private serial")
    first = client.get(url).json()
    assert len(first["events"]) == 512 and first["more"]
    assert base64.b64decode(first["serial"]["data"]) == b"private serial"
    second = client.get(url, params={"events_after": first["next"], "serial_after": first["serial"]["next"]}).json()
    assert len(second["events"]) == 88 and not second["more"]
    third = client.get(url, params={"events_after": second["next"], "serial_after": second["serial"]["next"]}).json()
    assert third["events"] == [] and third["serial"]["data"] == ""
    assert "private serial" not in caplog.text
    assert stop(client, run["id"]).json() == {"stopping": True}
    assert client.get(url).json()["phase"] == "stopping"
    ledger.finish(run["id"], "unknown", [{"kind": "session", "status": "unknown", "detail": "stopped"}], "")
    result = client.get(url, params={"wait": 10, "phase": "off"}).json()
    assert result["phase"] == "off" and result["session"]["reason"] == "stopped"
    assert result["session"]["elapsed_ms"] is None
    assert result["injectable"] == []
    with sqlite3.connect(state.path) as db:
        db.execute("DELETE FROM sessions WHERE run_id=?", (run["id"],))
    missing = client.get(url, params={"serial_after": 500}).json()
    assert missing["session"] is missing["serial"] is None


@pytest.mark.parametrize("change", ["event", "serial", "begin", "stop", "finish"])
def test_wait_returns_when_changed(running, change):
    _, _, client, run, ledger, state = running
    ledger.claim("local")
    url = path(run)
    if change != "begin":
        state.begin(run["id"])
    phase = "starting" if change == "begin" else "on"
    def update():
        if change == "event":
            ledger.append(run["id"], [{"at_ns": 1, "kind": "gpio", "gpio": 32, "level": 1}])
        elif change == "serial":
            ledger.record(run["id"], [], b"secret")
        elif change == "begin":
            state.begin(run["id"])
        elif change == "stop":
            ledger.ask_to_stop(run["id"], "ann")
        else:
            ledger.finish(run["id"], "unknown", [], "")
    timer = threading.Timer(0.3, update)
    timer.start()
    started = time.monotonic()
    try:
        response = client.get(url, params={"phase": phase, "wait": 10})
    finally:
        timer.join()
    assert response.status_code == 200 and time.monotonic() - started < 1.2
    body = response.json()
    if change == "event":
        assert any(event["kind"] == "gpio" and event["at_ns"] == 1 and event["level"] == 1
                   for event in body["events"])
    elif change == "serial":
        assert base64.b64decode(body["serial"]["data"]) == b"secret"
    else:
        assert body["phase"] == {"begin": "on", "stop": "stopping", "finish": "off"}[change]


def test_wait_timeout_and_refusals(running):
    _, revision, client, run, _, _ = running
    url = path(run)
    start = time.monotonic()
    assert client.get(url, params={"phase": "waiting", "wait": 0}).status_code == 200
    assert time.monotonic() - start < 0.8
    start = time.monotonic()
    assert client.get(url, params={"phase": "waiting", "wait": 1}).status_code == 200
    assert 0.9 <= time.monotonic() - start < 2
    for params in ({"wait": 11}, {"phase": "bogus"}, {"events_after": -1}):
        assert client.get(url, params=params).status_code == 400
    assert client.get(f"{BASE}/runs/{'0' * 32}/live").status_code == 404
    other = client.post(f"{BASE}/start", json={"expected": revision, "ref": "U1"}).json()
    response = client.get(path(other))
    assert response.status_code == 400 and response.json()["code"] == "not-live"


def test_wait_computes_injectable_only_for_answer(running, monkeypatch):
    from tracecad.firmware import service

    _, _, client, run, ledger, state = running
    ledger.claim("local")
    state.begin(run["id"])
    calls = []
    original = service._injectable

    def counted(*args):
        calls.append(1)
        return original(*args)

    monkeypatch.setattr(service, "_injectable", counted)
    response = client.get(path(run), params={"phase": "on", "wait": 1})
    assert response.status_code == 200
    assert response.json()["phase"] == "on"
    assert len(calls) == 1


def test_waiter_limit_and_release(running):
    from tracecad.firmware import routes

    store, _, _, run, _, _ = running
    app = create_app(store, None)
    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
            durations = []
            async def poll():
                started = time.monotonic()
                response = await client.get(path(run), params={"phase": "waiting", "wait": 2})
                assert response.status_code == 200
                durations.append(time.monotonic() - started)
            async with anyio.create_task_group() as group:
                for _ in range(5):
                    group.start_soon(poll)
            assert min(durations) < 1 and sum(value >= 1.8 for value in durations) == 4
    anyio.run(exercise)
    assert routes._live_waiters == {}


def test_waiter_released_after_read_error(running, monkeypatch):
    from tracecad.firmware import routes
    from tracecad.firmware.live_view import LiveView

    _, _, client, run, _, _ = running
    def fail(*_args):
        raise RuntimeError("read failed")
    monkeypatch.setattr(LiveView, "changed", fail)
    response = client.get(path(run), params={"phase": "waiting", "wait": 1})
    assert response.status_code == 409
    assert routes._live_waiters == {}


def test_no_creation(live_setup):
    store, _, _, client = live_setup
    root = store.evidence_dir(NAME).parent / "firmware-lab"
    assert not root.exists()
    assert client.get(f"{BASE}/runs/{'0' * 32}/live").status_code == 404
    assert not root.exists()


def test_cached_pins(running, monkeypatch):
    store, _, client, run, _, _ = running
    calls = []
    original = store.inspect
    def inspect(*args):
        calls.append(args)
        return original(*args)
    monkeypatch.setattr(store, "inspect", inspect)
    for _ in range(10):
        assert client.get(path(run)).status_code == 200
    assert len(calls) <= 1


def test_session_follows_the_clock_and_the_limit_of_the_run(running):
    _, _, client, run, ledger, state = running
    ledger.claim("local")
    waiting = client.get(path(run)).json()["session"]
    assert (waiting["elapsed_ms"], waiting["limit_ms"], waiting["reached_ns"]) == (None, 600_000, None)
    state.begin(run["id"])
    ledger.exchange(run["id"], seconds=61.5, reached_ns=60_000_000_000)
    ledger.raise_open(1200)
    session = client.get(path(run)).json()["session"]
    assert (session["elapsed_ms"], session["limit_ms"], session["reached_ns"]) == (61_500, 1_200_000, 60_000_000_000)
    ledger.ask_to_stop(run["id"], "ann")
    answer = client.get(path(run)).json()
    assert answer["phase"] == "stopping" and answer["session"]["stopping"] is True


@pytest.mark.parametrize("seconds", [1e308, 1e300, 1e13])
def test_a_limit_beyond_all_clocks_is_shown_as_the_longest_one(running, seconds):
    _, _, client, run, ledger, _ = running
    response = client.post(f"/api/projects/{NAME}/lab/limit", json={"max_seconds": seconds})
    assert response.status_code == 200, response.text
    response = client.get(path(run))
    assert response.status_code == 200
    assert response.json()["session"]["limit_ms"] == 2**53 - 1
    assert ledger.exchange(run["id"])["max_seconds"] == seconds


def test_a_view_that_was_stopped_while_it_waited_has_an_end(running):
    _, _, client, run, ledger, _ = running
    assert client.get(path(run)).json()["session"]["ended"] is None
    stop(client, run["id"])
    session = client.get(path(run)).json()["session"]
    finished = ledger.run_times([run["id"]])[run["id"]]["finished"]
    assert session["ended"] == _iso(finished) is not None and session["elapsed_ms"] is None


def test_long_output_comes_in_pages(running):
    _, _, client, run, ledger, _ = running
    ledger.claim("local")
    sent = bytes(range(256)) * 700
    ledger.record(run["id"], [], sent)
    found, after, more = b"", 0, True
    while more:
        serial = client.get(path(run), params={"serial_after": after}).json()["serial"]
        found += base64.b64decode(serial["data"])
        after, more = serial["next"], serial["more"]
        assert serial["bytes"] == len(sent) and serial["truncated"] is False
    assert found == sent


def test_a_session_of_an_older_version_keeps_its_output_and_its_limit(running):
    _, _, client, run, ledger, state = running
    ledger.claim("local")
    ledger.finish(run["id"], "unknown", [{"kind": "session", "status": "unknown", "detail": "pin-limit", "elapsed_ms": 9}], "")
    with sqlite3.connect(state.path) as db:
        db.execute("UPDATE sessions SET serial=?, truncated=1", (b"kept",))
    with sqlite3.connect(ledger.path) as db:
        db.execute("DROP TABLE work")
    answer = client.get(path(run)).json()
    assert base64.b64decode(answer["serial"]["data"]) == b"kept" and answer["serial"]["truncated"]
    session = answer["session"]
    assert (session["elapsed_ms"], session["limit_ms"], session["reason"], session["reached_ns"]) == (9, 60_000, "pin-limit", None)
