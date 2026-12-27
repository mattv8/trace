import hashlib
import json
import shutil

import pytest
from fastapi.testclient import TestClient

from tracecad import cosim, evidence, lab, pintrace
from tracecad.api import create_app
from tracecad.circuits.garage import model as garage_model
from tracecad.circuits.garage import rmt as garage_rmt
from tracecad.cli import example
from tracecad.store import Store


@pytest.fixture
def bench(tmp_path):
    store = Store(tmp_path)
    head = store.save(example("garage-controller"), None)
    client = TestClient(create_app(store, "lab-token"), base_url="http://localhost")
    client.headers["Authorization"] = "Bearer lab-token"
    return client, store, head


URL = "/api/projects/garage-controller/lab"


def recorded_trace(*, method="emulated-peripheral", interventions=None, extra_light=False):
    events = [
        {"t_ns": 1_000_000_000, "gpio": 25, "drive": "high", "pull": "none",
         "source": "rmt", "timed_by": "peripheral"},
        {"t_ns": 1_250_000_000, "gpio": 25, "drive": "hiz", "pull": "none",
         "source": "rmt", "timed_by": "peripheral"},
    ]
    if extra_light:
        events.extend([
            {"t_ns": 1_050_000_000, "gpio": 27, "drive": "high", "pull": "none",
             "source": "rmt", "timed_by": "peripheral"},
            {"t_ns": 1_150_000_000, "gpio": 27, "drive": "hiz", "pull": "none",
             "source": "rmt", "timed_by": "peripheral"},
        ])
    trace = pintrace.PinTrace.model_validate({
        "schema": "trace.pin-trace/1", "time_base": "virtual_ns",
        "producer": {"backend": "test", "method": method}, "duration_ns": 2_000_000_000,
        "pins": [25, 27, 32], "initial": {str(gpio): {"drive": "hiz", "pull": "none"}
                                          for gpio in (25, 27, 32)},
        "events": sorted(events, key=lambda event: event["t_ns"]), "resets": [], "audits": {},
        "interventions": interventions or [], "circuit": None, "limitations": [],
    })
    declared = evidence.StimulusInput(method=method, sha256=pintrace.digest(trace),
                                      interventions=trace.interventions)
    return trace, declared


def passive_design():
    design = example("led-circuit")
    _, first, second = design["components"]
    second.update(ref="R2", value="330", footprint=first["footprint"])
    design["components"] = [first, second]
    return design


def test_default_garage_reports_capture_stimulus():
    report = lab._analyze(example("garage-controller"), {"scenario": "door"})
    assert report["stimulus"] == {"kind": "capture", "method": "calculation",
                                  "sha256": hashlib.sha256(garage_rmt.CAPTURE.read_bytes()).hexdigest()}
    assert "capture" in report
    assert "GPIO timing replays the pinned host RMT capture, not live firmware." in report["limitations"]


def test_capture_identity_matches_snapshot_used_by_solver(tmp_path, monkeypatch):
    source = garage_rmt.CAPTURE.read_bytes()
    capture = tmp_path / "capture.json"
    capture.write_bytes(source)
    monkeypatch.setattr(garage_model, "CAPTURE", capture)
    monkeypatch.setattr(garage_rmt, "CAPTURE", capture)
    observed = {}

    def solve(design, settings, pulse_widths):
        observed.update(pulse_widths)
        capture.write_bytes(b"replacement")
        return {"status": "simulated", "limitations": []}

    monkeypatch.setattr(garage_model, "run_garage", solve)
    report = lab._analyze(example("garage-controller"), {"scenario": "door"})
    assert observed == garage_rmt.validate(json.loads(source))
    assert report["capture"] == json.loads(source)
    assert report["stimulus"]["sha256"] == hashlib.sha256(source).hexdigest()


@pytest.mark.parametrize("design", [example("led-circuit"), passive_design()])
def test_non_garage_without_trace_has_no_stimulus(design):
    assert "stimulus" not in lab._analyze(design, {})


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("extra_light", [False, True])
def test_recorded_trace_drives_garage(extra_light):
    stimulus = recorded_trace(extra_light=extra_light)
    report = lab._analyze(example("garage-controller"), {"scenario": "door"}, stimulus)
    assert report["status"] == "simulated"
    assert report["stimulus"] == {"kind": "pin-trace", "method": "emulated-peripheral",
                                  "sha256": pintrace.digest(stimulus[0]), "label": "emulated-peripheral",
                                  "steered": False, "interventions": []}
    assert "capture" not in report
    assert "GPIO timing replays a recorded pin trace; the emulator did not respond to this circuit." in report["limitations"]
    assert "GPIO timing replays the pinned host RMT capture, not live firmware." not in report["limitations"]
    checks = {check["name"]: check["status"] for check in report["checks"]}
    assert checks["Command pulse width"] == "pass"
    assert checks["Inactive outputs"] == ("fail" if extra_light else "pass")


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_steered_trace_stays_labelled():
    intervention = evidence.Intervention(id="auth", kind="guest-state", description="override",
                                         image_sha256="a" * 64, count=1, confirmed_by="observer")
    stimulus = recorded_trace(interventions=[intervention])
    report = lab._analyze(example("garage-controller"), {"scenario": "door"}, stimulus)
    assert report["status"] == "simulated" and report["stimulus"]["steered"]
    assert evidence.STEERED_LABEL in report["stimulus"]["label"]
    assert report["stimulus"] == {
        "kind": "pin-trace", "method": "emulated-peripheral", "sha256": pintrace.digest(stimulus[0]),
        "label": "emulated-peripheral; interventions: auth (guest-state); " + evidence.STEERED_LABEL,
        "steered": True, "interventions": ["auth"],
    }


def test_bad_trace_digest_is_unavailable_and_identified():
    trace, declared = recorded_trace()
    declared.sha256 = "f" * 64
    report = lab._analyze(example("garage-controller"), {"scenario": "door"}, (trace, declared))
    assert report["status"] == "unavailable" and report["traces"] == []
    assert report["stimulus"] == {"kind": "pin-trace", "sha256": pintrace.digest(trace)}
    assert "sha256" in " ".join(report["limitations"])


def test_mock_trace_is_unavailable_and_identified():
    trace, declared = recorded_trace(method="mock")
    report = lab._analyze(example("garage-controller"), {"scenario": "door"}, (trace, declared))
    assert report["status"] == "unavailable" and report["traces"] == []
    assert report["stimulus"] == {"kind": "pin-trace", "sha256": pintrace.digest(trace)}
    assert "mock" in " ".join(report["limitations"])


def test_invalid_driven_settings_are_unavailable():
    stimulus = recorded_trace()
    report = lab._analyze(example("garage-controller"), {"voltage": 31}, stimulus)
    assert report["status"] == "unavailable" and report["traces"] == []
    assert report["stimulus"] == {"kind": "pin-trace", "sha256": pintrace.digest(stimulus[0])}
    assert "voltage" in " ".join(report["limitations"])


def test_invalid_default_settings_still_raise():
    with pytest.raises(ValueError):
        lab._analyze(example("garage-controller"), {"voltage": 31})


def test_malformed_trace_state_is_unavailable():
    trace, declared = recorded_trace()
    del trace.initial["25"]
    declared.sha256 = pintrace.digest(trace)
    report = lab._analyze(example("garage-controller"), {"scenario": "door"}, (trace, declared))
    assert report["status"] == "unavailable" and report["traces"] == []
    assert report["stimulus"] == {"kind": "pin-trace", "sha256": pintrace.digest(trace)}
    assert "25" in " ".join(report["limitations"])


def test_undigestible_trace_is_unavailable_without_claimed_hash():
    trace, declared = recorded_trace()
    claimed = declared.sha256
    trace.limitations.append(object())
    report = lab._analyze(example("garage-controller"), {"scenario": "door"}, (trace, declared))
    assert report["status"] == "unavailable" and report["traces"] == []
    assert report["stimulus"] == {"kind": "pin-trace", "sha256": None}
    assert report["stimulus"]["sha256"] != claimed
    assert report["limitations"]


def test_driven_boundary_handles_error_with_broken_string(monkeypatch):
    class BrokenError(Exception):
        def __str__(self):
            raise RuntimeError("broken formatting")

    def fail(*args):
        raise BrokenError()

    monkeypatch.setattr(cosim, "trace_identity", fail)
    stimulus = recorded_trace()
    report = lab._analyze(example("garage-controller"), {"scenario": "door"}, stimulus)
    assert report["status"] == "unavailable"
    assert report["stimulus"]["sha256"] == pintrace.digest(stimulus[0])
    assert report["limitations"]


def test_invalid_driven_solver_result_is_unavailable(monkeypatch):
    monkeypatch.setattr(garage_model, "run_garage", lambda *args, **kwargs: {})
    stimulus = recorded_trace()
    report = lab._analyze(example("garage-controller"), {"scenario": "door"}, stimulus)
    assert report["status"] == "unavailable"
    assert report["stimulus"]["sha256"] == pintrace.digest(stimulus[0])


def test_fault_with_trace_is_unavailable_and_identified():
    stimulus = recorded_trace()
    report = lab._analyze(example("garage-controller"), {"scenario": "door", "fault": "open_led"}, stimulus)
    assert report["status"] == "unavailable" and report["traces"] == []
    assert report["stimulus"] == {"kind": "pin-trace", "sha256": pintrace.digest(stimulus[0])}
    assert "fault" in " ".join(report["limitations"]) and "capture" not in report


def test_driven_netlist_avoids_discarded_duration(monkeypatch):
    from tracecad.circuits.garage import model as garage_model
    from tracecad.cosim import Drive

    calls = []
    original = garage_model._duration

    def duration(*args):
        calls.append(args)
        return original(*args)

    monkeypatch.setattr(garage_model, "_duration", duration)
    drive = Drive(intervals={"door": [(0.5, 0.75)], "light": [], "lock": []},
                  pulse_ms={"door": 250.0}, limitations=[])
    garage_model.netlist(example("garage-controller"), garage_model.GarageSettings(scenario="door").model_dump(),
                       {}, "nominal", drive=drive)
    assert len(calls) == 2


@pytest.mark.parametrize(("design", "settings"), [
    (example("garage-controller"), {"scenario": "startup"}),
    (passive_design(), {}),
])
def test_unsupported_trace_use_is_unavailable_and_identified(design, settings):
    stimulus = recorded_trace()
    report = lab._analyze(design, settings, stimulus)
    assert report["status"] == "unavailable" and report["traces"] == []
    assert report["stimulus"] == {"kind": "pin-trace", "sha256": pintrace.digest(stimulus[0])}


@pytest.mark.parametrize("scenario", ["decay", "handover"])
def test_power_transition_scenarios_are_valid_settings(scenario):
    from tracecad.circuits.garage.model import GarageSettings

    assert GarageSettings(scenario=scenario).scenario == scenario


def test_lab_replays_revision_and_rejects_rewired_esp(bench):
    client, store, head = bench
    original = head["revision"]
    head["design"]["components"][0]["pins"]["13"] = "GPIO26"
    new = store.save(head["design"], original)
    assert client.get(URL).json()["profile"] == "unsupported"
    refused = client.post(URL, json={"revision": new["revision"], "settings": {}}).json()
    assert refused["status"] == "unavailable"
    assert not refused["traces"]
    info = client.get(URL, params={"revision": original}).json()
    assert info["profile"] == "garage"
    assert len(info["models"]) == 62
    result = client.post(URL, json={"revision": original, "settings": {"scenario": "lock"}}).json()
    assert result["revision"] == original
    assert result["status"] == "simulated"
    assert result["settings"]["scenario"] == "lock"
    assert result["limitations"] and result["traces"]
    assert all(len(t["values"]) == len(result["x"]) for t in result["traces"])
    assert store.inspect("garage-controller")["revision"] == new["revision"]


def test_lab_protected_and_bounded(bench):
    client, _, head = bench
    body = {"revision": head["revision"], "settings": {}}
    for bad in ({"voltage": 31}, {"voltage": True}, {"scenario": "raw"}, {"file": "/tmp/x"}):
        assert client.post(URL, json={**body, "settings": bad}).status_code == 400
    assert client.post(URL, json={"settings": {}}).status_code == 400
    assert client.post(URL, content=" " * (256 * 1024 + 1)).status_code == 413
    assert client.post(URL, json=body, headers={"Origin": "https://example.org"}).status_code == 403
    client.headers.clear()
    assert client.get(URL).status_code == 401
    assert client.post(URL, json=body).status_code == 401


def test_lab_passive_sweep_and_pinned_probes(tmp_path):
    store = Store(tmp_path)
    design = example("led-circuit")
    design["name"] = "divider"
    _, first, second = design["components"]
    second.update(ref="R2", value="330", footprint=first["footprint"])
    design["components"] = [first, second]
    head = store.save(design, None)
    client = TestClient(create_app(store, None), base_url="http://localhost")
    url = "/api/projects/divider/lab"
    settings = {"mode": "dc", "supply": "VCC", "output": "LED_A", "voltage": 5}
    result = client.post(url, json={"revision": head["revision"], "settings": settings}).json()
    json.dumps(result, allow_nan=False)
    assert result["axis"] == "V"
    assert any(t["values"][-1] == pytest.approx(2.5) for t in result["traces"])
    settings["output"] = "MISSING"
    assert client.post(url, json={"revision": head["revision"], "settings": settings}).status_code == 400
    first["value"] = "4k7"
    store.save(design, head["revision"])
    info = client.get(url).json()
    assert info["profile"] == "unsupported"
    assert "R1" in info["models"][0]["model"]


def test_cli_replays_saved_revision(bench, monkeypatch, capsys):
    from tracecad.cli import main

    _, store, head = bench
    monkeypatch.setenv("TRACE_HOME", str(store.root))
    monkeypatch.setattr("sys.argv", ["tracecad", "lab", "garage-controller", "--revision",
                                    head["revision"], "--settings", '{"scenario":"door"}'])
    main()
    report = json.loads(capsys.readouterr().out)
    assert report["revision"] == head["revision"]
    assert report["capture"]["outputs"]["door"]["pin"] == 25
    assert next(c for c in report["checks"] if c["name"] == "Command pulse width")["status"] == "pass"


def test_zero_sweep_is_unavailable(bench):
    client, _, head = bench
    body = {"revision": head["revision"], "settings": {"scenario": "sweep", "voltage": 0}}
    report = client.post(URL, json=body).json()
    assert report["status"] == "unavailable"
    assert report["x"] == []


def test_garage_models_report_fidelity_and_sources():
    from tracecad.circuits.garage.parts import part_row

    for ref, fidelity in {"R1": "spice", "C19": "spice", "L1": "spice", "D10": "spice",
                          "F1": "spice", "U6": "behavioral", "U4": "behavioral",
                          "K1": "behavioral", "SW1": "behavioral", "R24": "unsupported",
                          "D1": "unsupported", "Q1": "unsupported", "J1": "unsupported"}.items():
        result = part_row(ref)
        assert result["fidelity"] == fidelity
        cites_datasheet = fidelity != "unsupported" and ref not in {"C19", "SW1"}
        assert ("https://" in result["source"]) == cites_datasheet
        assert (result["source"] == "No model") == (fidelity == "unsupported")
