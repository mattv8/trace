import hashlib
import json
import shutil

import pytest

from tracecad.cli import example


def test_garage_layout_is_the_stamped_one_or_its_restamp():
    from tracecad.circuits.garage.policy import layout_matches

    design = example("garage-controller")
    assert layout_matches(design)
    # What a save stores once further unused pads of this board are listed as no-connects.
    design["routing"]["fingerprint"] = "8759a364639c6d72a571b8c68c804c166f9c884e3a65356cd7090d99de12d9e7"
    assert layout_matches(design)
    design["routing"]["fingerprint"] = "0" * 64
    assert not layout_matches(design)
    design = example("garage-controller")
    design["routing"]["segments"][0][1] += 0.1
    assert not layout_matches(design)
    design = example("garage-controller")
    design["components"][0]["x"] += 0.1
    assert not layout_matches(design)


@pytest.mark.parametrize("restamped", [False, True])
def test_garage_layout_pins_connected_nets_and_stamped_no_connects(restamped):
    from tracecad.circuits.garage.policy import layout_matches

    design = example("garage-controller")
    if restamped:
        design["routing"]["fingerprint"] = "8759a364639c6d72a571b8c68c804c166f9c884e3a65356cd7090d99de12d9e7"
    parts = {part["ref"]: part for part in design["components"]}
    parts["J1"]["pins"]["MP"] = ""
    assert layout_matches(design) is restamped
    del parts["J1"]["pins"]["MP"]
    parts["J1"]["pins"]["ZZZ"] = ""
    assert not layout_matches(design)
    del parts["J1"]["pins"]["ZZZ"]

    design["components"][0], design["components"][1] = design["components"][1], design["components"][0]
    assert not layout_matches(design)
    design["components"][0], design["components"][1] = design["components"][1], design["components"][0]

    for ref, pin in (("U3", "8"), ("U7", "4")):
        del parts[ref]["pins"][pin]
        assert not layout_matches(design)
        parts[ref]["pins"][pin] = ""

    original_net = parts["J1"]["pins"]["1"]
    parts["J1"]["pins"]["1"] = ""
    assert not layout_matches(design)
    parts["J1"]["pins"]["1"] = "different-net"
    assert not layout_matches(design)
    del parts["J1"]["pins"]["1"]
    assert not layout_matches(design)
    parts["J1"]["pins"]["1"] = original_net
    parts["J1"]["pins"]["3"] = original_net
    assert not layout_matches(design)


def divider():
    design = example("led-circuit")
    _, first, second = design["components"]
    second.update(ref="R2", value=first["value"], footprint=first["footprint"])
    design["components"] = [first, second]
    design["simulation"] = {
        "supply": "VCC", "output": "LED_A", "voltage": 5,
        "duration_s": 0.01, "min_v": 2.4, "max_v": 2.6,
    }
    return design


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_passive_real_solver_qualification():
    from tracecad.qualification import simulate

    design = divider()
    report = simulate(design, "revision")
    assert report["design_sha256"] == hashlib.sha256(
        json.dumps(design, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert report["revision"] == "revision"
    assert report["passed"], report["blockers"]
    assert [run["settings"]["mode"] for run in report["runs"]] == ["op", "dc", "tran"]
    assert all(run["checks"] for run in report["runs"])
    assert all(run.get("passed") is True for run in report["runs"])
    assert all("stimulus" not in run for run in report["runs"])


def test_missing_passive_settings_block():
    from tracecad.qualification import simulate

    design = divider()
    del design["simulation"]
    report = simulate(design, "revision")
    assert not report["passed"]
    assert report["blockers"]


@pytest.mark.parametrize("change", [
    {"min_v": 3}, {"max_v": float("inf")}, {"duration_s": 0}, {"voltage": True},
])
def test_bad_passive_limits_block(change):
    from tracecad.qualification import simulate

    design = divider()
    design["simulation"].update(change)
    assert not simulate(design, "revision")["passed"]


REQUIRED_GARAGE_SCENARIOS = {
    "startup", "door", "light", "lock", "brownout", "reset",
    "sweep", "usb", "both", "crash", "decay", "handover", "handover_command",
}


def garage_run_count():
    from tracecad.circuits.garage.model import GARAGE_QUALIFICATION

    return len(GARAGE_QUALIFICATION)


def check_statuses(run):
    return {check.get("name"): check.get("status") for check in run["checks"]}


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_garage_runs_scenarios_and_faults(monkeypatch):
    from tracecad.circuits.garage import model as garage_model
    from tracecad.qualification import simulate

    # This test judges results; the 12 s per-solve limit protects the server, and CI machines differ in speed by >2x.
    monkeypatch.setattr(garage_model, "_TIMEOUT_S", garage_model._BUDGET_S)
    report = simulate(example("garage-controller"), "revision")
    incomplete = [
        f"Run {index} ({run['status']}): {run['limitations']}"
        for index, run in enumerate(report["runs"], 1)
        if run["status"] != "simulated"
    ]
    assert report["passed"] and not report["blockers"], "\n".join([*incomplete, *report["blockers"]])
    assert len(report["runs"]) == garage_run_count()
    assert all(run["checks"] for run in report["runs"])
    assert all(run["stimulus"] == garage_model.capture_identity() for run in report["runs"])
    assert not incomplete and all(run["engine"] == "ngspice" for run in report["runs"]), incomplete
    scenarios = {run["settings"]["scenario"] for run in report["runs"]}
    assert REQUIRED_GARAGE_SCENARIOS <= scenarios
    assert {run["settings"]["scenario"] for run in report["runs"] if run["settings"]["load_ma"] == 500} >= {
        "lock", "usb", "brownout", "sweep", "handover", "handover_command",
    }
    assert {run["settings"]["fault"] for run in report["runs"]} == {"none", "open_led", "open_fuse"}
    handover = [run for run in report["runs"] if run["settings"]["scenario"] in {"handover", "handover_command"}]
    assert {(run["settings"]["voltage"], run["settings"]["load_ma"]) for run in handover
            if run["settings"]["scenario"] == "handover_command"} == {(20, 100), (12, 500), (20, 500), (30, 500)}
    for run in handover:
        statuses = check_statuses(run)
        assert statuses.get("Source handover") == "pass"
        assert statuses.get("Handover continuity") == "pass"
        assert run["passed"]
    assert all(run["passed"] for run in report["runs"] if run not in handover)


@pytest.mark.parametrize(("continuity", "passed"), [("pass", True), ("fail", False)])
def test_handover_continuity_gates_garage_qualification(monkeypatch, continuity, passed):
    """Known-good fixture (all checks explicitly pass) and the same fixture with only continuity failing."""
    from tracecad import lab
    from tracecad.circuits.garage import model as garage_model
    from tracecad.qualification import simulate

    identity = garage_model.capture_identity()

    def fake_analyze(design, settings):
        checks = [{"name": "Source handover", "status": "pass"}]
        if settings["scenario"] == "handover":
            checks.append({"name": "Handover continuity", "status": continuity})
        return {"status": "simulated", "engine": "ngspice", "x": [0.0, 1.0],
                "traces": [{"values": [0.0, 0.0]}], "checks": checks,
                "limitations": [], "stimulus": identity}

    monkeypatch.setattr(lab, "_analyze", fake_analyze)
    report = simulate(example("garage-controller"), "revision")
    assert report["passed"] is passed
    assert all(check_statuses(run).get("Source handover") == "pass" for run in report["runs"])
    handover = [run for run in report["runs"] if run["settings"]["scenario"] == "handover"]
    assert handover
    for run in handover:
        assert run["passed"] is passed
        assert check_statuses(run)["Source handover"] == "pass"
        assert check_statuses(run)["Handover continuity"] == continuity
    assert all(run["passed"] for run in report["runs"] if run["settings"]["scenario"] != "handover")


def test_led_is_not_qualified():
    from tracecad.qualification import simulate

    report = simulate(example("led-circuit"), "revision")
    assert not report["passed"]
    assert len(report["runs"]) == 1


def test_transient_final_bounds_are_enforced():
    from tracecad.qualification import simulate

    design = divider()
    design["simulation"]["min_v"] = 2.6
    design["simulation"]["max_v"] = 3
    report = simulate(design, "revision")
    assert not report["passed"]
    assert any("Transient final" in blocker for blocker in report["blockers"])


def test_missing_solver_blocks_even_if_lab_falls_back(monkeypatch):
    from tracecad.qualification import simulate

    monkeypatch.setattr("tracecad.qualification.shutil.which", lambda _: None)
    report = simulate(divider(), "revision")
    assert not report["passed"]
    assert any("ngspice" in blocker for blocker in report["blockers"])


@pytest.mark.parametrize("change", [
    {"x": []}, {"x": [float("nan")]}, {"traces": []},
    {"checks": [{"name": "uncertain", "status": "unknown"}]},
    {"status": "partial"}, {"engine": "Python nodal analysis"},
])
def test_invalid_lab_results_fail_closed(monkeypatch, change):
    from tracecad import lab
    from tracecad.qualification import simulate

    analyze = lab._analyze

    def broken(design, settings):
        result = analyze(design, settings)
        return {**result, **change}

    monkeypatch.setattr(lab, "_analyze", broken)
    assert not simulate(divider(), "revision")["passed"]


def test_lab_exception_is_reported(monkeypatch):
    from tracecad import lab
    from tracecad.qualification import simulate

    def broken(*_args):
        raise RuntimeError("solver failed")

    monkeypatch.setattr(lab, "_analyze", broken)
    report = simulate(divider(), "revision")
    assert not report["passed"]
    assert any("solver failed" in blocker for blocker in report["blockers"])


@pytest.mark.parametrize("stimulus", [
    None,
    {"kind": "pin-trace", "method": "calculation", "sha256": "pinned"},
    {"kind": "capture", "method": "calculation", "sha256": "a" * 64},
    {"kind": "capture", "method": "mock", "sha256": "pinned"},
    {"kind": "pin-trace", "method": "emulated-peripheral", "sha256": "a" * 64},
    {"kind": "capture", "method": "calculation"},
    "not a stimulus",
])
def test_garage_qualification_rejects_wrong_stimulus(monkeypatch, stimulus):
    from tracecad import lab
    from tracecad.circuits.garage import model as garage_model
    from tracecad.qualification import simulate

    if isinstance(stimulus, dict) and stimulus.get("sha256") == "pinned":
        stimulus = {**stimulus, "sha256": garage_model.capture_identity()["sha256"]}

    def fake_analyze(design, settings):
        result = {"status": "simulated", "engine": "ngspice", "x": [0.0, 1.0],
                  "traces": [{"values": [0.0, 0.0]}],
                  "checks": [{"name": "ok", "status": "pass"}], "limitations": []}
        if stimulus is not None:
            result["stimulus"] = stimulus
        return result

    monkeypatch.setattr(lab, "_analyze", fake_analyze)
    report = simulate(example("garage-controller"), "revision")
    assert not report["passed"]
    assert len(report["runs"]) == garage_run_count()
    assert all(not run["passed"] and any("stimulus" in blocker.lower() for blocker in run["blockers"])
               for run in report["runs"])
    assert all("stimulus" in run for run in report["runs"])
    if isinstance(stimulus, dict):
        assert all(run["stimulus"] != stimulus and run["stimulus"]["status"] == "rejected"
                   for run in report["runs"])


def test_garage_qualification_blocks_capture_read_failure(monkeypatch):
    from tracecad import lab
    from tracecad.circuits.garage import model as garage_model
    from tracecad.qualification import simulate

    monkeypatch.setattr(garage_model, "capture_identity", lambda: (_ for _ in ()).throw(OSError("capture unavailable")))
    monkeypatch.setattr(lab, "_analyze", lambda *_args: pytest.fail("capture read failure must stop qualification"))
    report = simulate(example("garage-controller"), "revision")
    assert not report["passed"]
    assert any("capture unavailable" in blocker for blocker in report["blockers"])


def test_garage_cannot_qualify_capture_with_declared_intervention(monkeypatch):
    from tracecad import lab
    from tracecad.circuits.garage import model as garage_model
    from tracecad.qualification import simulate

    stimulus = {**garage_model.capture_identity(), "interventions": ["guest-state"], "steered": True}
    monkeypatch.setattr(lab, "_analyze", lambda design, settings: {
        "status": "simulated", "engine": "ngspice", "x": [0.0, 1.0],
        "traces": [{"values": [0.0, 0.0]}], "checks": [{"status": "pass"}],
        "limitations": [], "stimulus": stimulus,
    })
    report = simulate(example("garage-controller"), "revision")
    assert not report["passed"]
    assert len(report["runs"]) == garage_run_count()
    assert all(not run["passed"] and run["stimulus"]["status"] == "rejected" and run["blockers"]
               for run in report["runs"])


def test_capture_reference_is_read_once_per_garage_qualification(monkeypatch):
    from tracecad import lab
    from tracecad.circuits.garage import model as garage_model
    from tracecad.qualification import simulate

    identity = garage_model.capture_identity()
    calls = []

    def capture():
        calls.append(True)
        return identity

    monkeypatch.setattr(garage_model, "capture_identity", capture)
    monkeypatch.setattr(lab, "_analyze", lambda design, settings: {
        "status": "simulated", "engine": "ngspice", "x": [0.0, 1.0],
        "traces": [{"values": [0.0, 0.0]}], "checks": [{"status": "pass"}],
        "limitations": [], "stimulus": identity,
    })
    report = simulate(example("garage-controller"), "revision")
    assert report["passed"]
    assert len(calls) == 1
    assert all(run["stimulus"] == identity for run in report["runs"])


def test_refused_undigestible_trace_identity_is_summarized(monkeypatch):
    from tracecad import lab
    from tracecad.qualification import simulate

    identity = {"kind": "pin-trace", "sha256": None}
    monkeypatch.setattr(lab, "_analyze", lambda design, settings: {
        "status": "unavailable", "engine": "none", "x": [], "traces": [],
        "checks": [], "limitations": ["cannot digest"], "stimulus": identity,
    })
    report = simulate(example("garage-controller"), "revision")
    assert not report["passed"]
    assert len(report["runs"]) == garage_run_count()
    assert all(not run["passed"] and run["blockers"] and run["stimulus"]["kind"] == "pin-trace"
               and run["stimulus"]["status"] == "rejected"
               for run in report["runs"])


@pytest.mark.parametrize(("change", "expected"), [
    ({"interventions": ["guest-state"]}, "interventions"),
    ({"interventions": []}, "interventions"),
    ({"steered": True}, "steered"),
    ({"steered": False}, "steered"),
    ({"label": "emulated-peripheral; steered"}, "label"),
    ({"label": ""}, "label"),
    ({"sha256": "not-a-sha256"}, "sha256"),
    ({"oversized": "x" * 10000}, "oversized"),
])
def test_noncanonical_stimulus_is_rejected_with_specific_reason(monkeypatch, change, expected):
    from tracecad import lab
    from tracecad.circuits.garage import model as garage_model
    from tracecad.qualification import simulate

    stimulus = {**garage_model.capture_identity(), **change}
    monkeypatch.setattr(lab, "_analyze", lambda design, settings: {
        "status": "simulated", "engine": "ngspice", "x": [0.0, 1.0],
        "traces": [{"values": [0.0, 0.0]}], "checks": [{"status": "pass"}],
        "limitations": [], "stimulus": stimulus,
    })
    report = simulate(example("garage-controller"), "revision")
    assert not report["passed"]
    for run in report["runs"]:
        assert not run["passed"]
        assert any(expected in blocker.lower() for blocker in run["blockers"])
        assert run["stimulus"] != stimulus
        assert len(json.dumps(run["stimulus"])) < 1000


def test_hostile_colliding_stimulus_key_blocks_each_run(monkeypatch):
    from tracecad import lab
    from tracecad.qualification import simulate

    class HostileKey:
        def __hash__(self):
            return hash("kind")

        def __eq__(self, other):
            raise RuntimeError("hostile equality")

    stimulus = {HostileKey(): "value"}
    monkeypatch.setattr(lab, "_analyze", lambda design, settings: {
        "status": "simulated", "engine": "ngspice", "x": [0.0, 1.0],
        "traces": [{"values": [0.0, 0.0]}], "checks": [{"status": "pass"}],
        "limitations": [], "stimulus": stimulus,
    })
    report = simulate(example("garage-controller"), "revision")
    assert not report["passed"] and len(report["runs"]) == garage_run_count()
    assert all(not run["passed"] and run["blockers"] for run in report["runs"])


def test_unprintable_stimulus_exception_blocks_each_run(monkeypatch):
    from tracecad import evidence, lab
    from tracecad.circuits.garage import model as garage_model
    from tracecad.qualification import simulate

    class BrokenError(Exception):
        def __str__(self):
            raise RuntimeError("cannot format")

    def fail(*args, **kwargs):
        raise BrokenError()

    stimulus = garage_model.capture_identity()
    monkeypatch.setattr(evidence, "evaluate_stimulus", fail)
    monkeypatch.setattr(lab, "_analyze", lambda design, settings: {
        "status": "simulated", "engine": "ngspice", "x": [0.0, 1.0],
        "traces": [{"values": [0.0, 0.0]}], "checks": [{"status": "pass"}],
        "limitations": [], "stimulus": stimulus,
    })
    report = simulate(example("garage-controller"), "revision")
    assert not report["passed"] and len(report["runs"]) == garage_run_count()
    assert all(not run["passed"] and "Stimulus examination failed." in run["blockers"] for run in report["runs"])


def test_unprintable_capture_error_fails_closed(monkeypatch):
    from tracecad.circuits.garage import model as garage_model
    from tracecad.qualification import simulate

    class BrokenError(Exception):
        def __str__(self):
            raise RuntimeError("cannot format")

    def fail():
        raise BrokenError()

    monkeypatch.setattr(garage_model, "capture_identity", fail)
    report = simulate(example("garage-controller"), "revision")
    assert not report["passed"] and report["blockers"]
