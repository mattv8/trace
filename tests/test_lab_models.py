import dataclasses
import hashlib
import json

import anyio
import pytest

from tracecad import cli, lab, lab_models, pintrace, qualification
from tracecad.circuits import registry
from tracecad.circuits.garage import model as garage_model
from tracecad.circuits.garage.model import GarageSettings
from tracecad.circuits.led import LedSettings
from tracecad.cli import example
from tracecad.lab import PassiveSettings
from tracecad.lab_models import LED_FIELDS
from tracecad.mcp_server import create_server
from tracecad.store import Store


class FakeStore:
    def __init__(self, design):
        self.design = design

    def inspect(self, name, revision=None):
        return {"design": self.design, "revision": "a" * 32}


def renamed(design, name="renamed-circuit"):
    design = dict(design)
    design["name"] = name
    return design


def passive_design():
    design = example("led-circuit")
    _, first, second = design["components"]
    second.update(ref="R2", value="330", footprint=first["footprint"])
    design["components"] = [first, second]
    return design


def test_model_is_found_by_circuit_not_name():
    assert lab.model_for(renamed(example("garage-controller"))).id == "garage"
    assert lab.model_for(example("led-circuit")).id == "led"
    assert lab.model_for(passive_design()) is None
    assert lab.model_for({**example("garage-controller"), "simulation_spec": {"version": 1}}) is None


def test_profile_keeps_the_garage_id_and_defaults():
    profile, defaults, reason = lab._profile(renamed(example("garage-controller")))
    assert (profile, reason) == ("garage", "")
    assert defaults == GarageSettings().model_dump()


@pytest.mark.parametrize("model", registry.CIRCUIT_MODELS, ids=lambda model: model.id)
def test_rows_match_the_settings_bounds_and_options(model):
    fields = {field["key"]: field for field in model.fields}
    for name, info in model.settings.model_fields.items():
        row = fields.get(name)
        if row is None:
            continue
        if row["kind"] == "number":
            low = next(meta.ge for meta in info.metadata if hasattr(meta, "ge"))
            high = next(meta.le for meta in info.metadata if hasattr(meta, "le"))
            assert (row["min"], row["max"]) == (low, high), name
        else:
            assert {option[0] for option in row["options"]} == set(info.annotation.__args__), name


def test_passive_rows_match_passive_settings():
    fields = {field["key"]: field for field in lab_models.PASSIVE_FIELDS}
    mode = fields["mode"]["options"]
    assert [value for value, _ in mode] == ["op", "dc", "tran"]
    assert fields["voltage"]["min"] == 0.001 and fields["voltage"]["max"] == 1000
    assert fields["duration_s"]["when"] == {"key": "mode", "in": ["tran"]}
    assert PassiveSettings.model_fields["voltage"].metadata[0].ge == 0.001


def test_led_rows_match_led_settings():
    assert LED_FIELDS[0]["max"] == LedSettings.model_fields["voltage"].metadata[1].le


def test_inspect_gives_label_and_fields_for_each_profile():
    store = FakeStore(example("garage-controller"))
    garage = lab.inspect_lab(store, "p")
    assert (garage["profile"], garage["label"]) == ("garage", "Garage")
    assert [row["key"] for row in garage["fields"]] == [
        "scenario", "voltage", "usb_voltage", "load_ma", "tolerance_pct", "temperature_c", "fault"]
    led = lab.inspect_lab(FakeStore(example("led-circuit")), "p")
    assert (led["label"], led["fields"]) == ("LED", list(LED_FIELDS))
    passive = lab.inspect_lab(FakeStore(passive_design()), "p")
    assert (passive["profile"], passive["label"]) == ("passive", "Passive")
    assert [row["key"] for row in passive["fields"]] == ["mode", "supply", "output", "voltage", "duration_s"]


def test_unsupported_design_has_a_label_and_no_fields():
    design = example("led-circuit")
    design["components"] = design["components"][:1]
    report = lab.inspect_lab(FakeStore(design), "p")
    assert (report["profile"], report["label"], report["fields"]) == ("unsupported", "Unsupported", [])


@pytest.mark.parametrize(("scenario", "traces", "expected"), [
    ("door", ["3V3", "MCU running", "DOOR GPIO", "DOOR LED current", "DOOR contact", "a", "b", "c", "d"],
     ["3V3", "MCU running", "DOOR GPIO", "DOOR LED current", "DOOR contact"]),
    ("usb", ["3V3", "MCU running", "BUCK_3V3", "USB_3V3", "BUCK selected", "Load current demand", "x", "y", "z"],
     ["3V3", "MCU running", "BUCK_3V3", "USB_3V3", "BUCK selected", "Load current demand"]),
])
def test_featured_names_the_scenario_traces(scenario, traces, expected):
    named = [{"name": name} for name in traces]
    assert garage_model.featured_traces(named, scenario) == expected


def test_featured_is_every_trace_when_there_are_few():
    named = [{"name": "A"}, {"name": "B"}]
    assert garage_model.featured_traces(named, "lock") == ["A", "B"]


def test_garage_report_carries_featured_names():
    report = lab._analyze(example("garage-controller"), {"scenario": "door"})
    assert report["featured"] == ["3V3", "MCU running", "DOOR GPIO", "DOOR LED current", "DOOR contact"]


def test_led_report_has_no_featured_names():
    assert "featured" not in lab._analyze(example("led-circuit"), {})


def test_led_pin_trace_is_refused_with_the_model_message():
    from test_lab import recorded_trace

    report = lab._analyze(example("led-circuit"), {}, recorded_trace())
    assert report["status"] == "unavailable"
    assert report["limitations"] == ["Recorded pin traces need a circuit model that can replay them."]


def test_fault_replay_uses_registered_hook(monkeypatch):
    from test_cosim import fault_declaration, pulse, trace

    value = trace(pulse())
    declared, scenario = fault_declaration(value)
    seen = []

    def run(design, settings, trace, declared, scenario):
        seen.append(settings)
        return {"status": "simulated", "limitations": [], "stimulus": {"marker": True},
                "fault_case": scenario.id, "qualifying": False}

    hook = lab_models.FaultReplay(
        settings=lambda settings: {"normalized": settings},
        run=run,
    )
    fake = dataclasses.replace(lab.model_named("led"), fault_replay=hook)
    monkeypatch.setattr(registry, "CIRCUIT_MODELS", (fake,))
    report = lab._analyze_fault(example("led-circuit"), {"value": 1}, (value, declared, scenario))
    assert report["status"] == "simulated"
    assert report["settings"] == {"normalized": {"value": 1}}
    assert report["stimulus"] == {"marker": True}
    assert seen == [{"normalized": {"value": 1}}]


def test_fault_runner_error_preserves_normalized_settings(monkeypatch):
    from test_cosim import fault_declaration, pulse, trace

    value = trace(pulse())
    declared, scenario = fault_declaration(value)
    normalized = {"normalized": True}

    def fail(*args):
        raise ValueError("runner failed")

    fake = dataclasses.replace(lab.model_named("led"), fault_replay=lab_models.FaultReplay(
        settings=lambda settings: normalized, run=fail))
    monkeypatch.setattr(registry, "CIRCUIT_MODELS", (fake,))
    report = lab._analyze_fault(example("led-circuit"), {}, (value, declared, scenario))
    assert report == {
        "status": "unavailable", "engine": "none", "settings": normalized, "axis": "s",
        "x": [], "traces": [], "events": [], "checks": [], "limitations": ["runner failed"],
        "fault_case": scenario.id, "stimulus": {"kind": "pin-trace", "sha256": pintrace.digest(value)},
        "qualifying": False,
    }


def test_fault_replay_without_hook_is_refused():
    from test_cosim import fault_declaration, pulse, trace

    value = trace(pulse())
    declared, scenario = fault_declaration(value)
    report = lab._analyze_fault(example("led-circuit"), {}, (value, declared, scenario))
    assert report["limitations"] == ["Recorded fault replay needs a circuit model that can replay faults."]


def test_led_pin_trace_order_uses_led_profile():
    from test_lab import recorded_trace

    design = example("led-circuit")
    order = lab.order(FakeStore(design), "p", lab.Run(revision="a" * 32, settings={}), recorded_trace())
    assert order.profile == "led"
    assert order.is_built_in


def test_example_uses_registered_assembler(monkeypatch):
    fake = dataclasses.replace(lab.model_named("led"), assemble=lambda directory: {"assembled": directory.name})
    monkeypatch.setattr(registry, "CIRCUIT_MODELS", (fake,))
    assert example("led-circuit") == {"assembled": "led-circuit"}


def test_earlier_circuit_digest_selects_registered_model(monkeypatch):
    design = example("led-circuit")
    design["components"][0]["value"] = "changed"
    digest = hashlib.sha256(json.dumps(lab._circuit(design), sort_keys=True).encode()).hexdigest()
    fake = dataclasses.replace(lab.model_named("led"), earlier_circuits=frozenset({digest}))
    monkeypatch.setattr(registry, "CIRCUIT_MODELS", (fake,))

    def missing(name):
        raise FileNotFoundError("missing example")

    monkeypatch.setattr(cli, "example", missing)
    assert lab.circuit_model(design) is fake


@pytest.mark.parametrize("error_type", [FileNotFoundError, AttributeError])
def test_replay_orders_survive_model_lookup_failure(monkeypatch, error_type):
    from test_cosim import fault_declaration, pulse, trace
    from test_lab import recorded_trace

    design = example("led-circuit")
    stimulus = recorded_trace()
    value = trace(pulse())
    declared, scenario = fault_declaration(value)
    request = lab.Run(revision="a" * 32, settings={})

    def missing(name):
        raise error_type("missing example")

    monkeypatch.setattr(cli, "example", missing)
    pin_order = lab.order(FakeStore(design), "p", request, stimulus)
    fault_order = lab.order(FakeStore(design), "p", request, fault_stimulus=(value, declared, scenario))
    assert pin_order.profile == fault_order.profile == "unsupported"
    with pytest.raises(error_type, match="missing example"):
        pin_order.work()
    report = fault_order.work()
    assert report["status"] == "unavailable"
    assert report["limitations"] == ["missing example"]


def test_fault_run_uses_timeline_digest_for_unavailable(monkeypatch):
    from types import SimpleNamespace

    from tracecad.circuits.garage import fault_replay

    timeline = SimpleNamespace(identity={"sha256": "a" * 64}, scenario_id="case")
    monkeypatch.setattr(garage_model.cosim, "fault_timeline", lambda *args, **kwargs: timeline)
    monkeypatch.setattr(fault_replay, "run_fault", lambda *args: {"status": "unavailable", "limitations": []})

    def unexpected_digest(trace):
        raise AssertionError("trace was hashed again")

    monkeypatch.setattr(pintrace, "digest", unexpected_digest)
    report = garage_model._fault_run({}, {}, object(), object(), object())
    assert report == {"status": "unavailable", "limitations": [],
                      "stimulus": {"kind": "pin-trace", "sha256": "a" * 64}, "fault_case": "case"}


def test_empty_qualification_plan_blocks(monkeypatch):
    empty = dataclasses.replace(lab.model_named("garage"), qualification=())
    monkeypatch.setattr(registry, "CIRCUIT_MODELS", (empty, lab.model_named("led")))
    report = qualification.simulate(example("garage-controller"), "a" * 32)
    assert report["passed"] is False
    assert "No qualification runs are defined for this circuit model." in report["blockers"]


def test_simulation_run_without_settings_runs_lab_defaults(tmp_path, monkeypatch):
    store = Store(tmp_path)
    saved = store.save(example("led-circuit"), None)
    seen = []

    def record(design, settings, *_):
        seen.append(settings)
        return {"status": "partial"}

    monkeypatch.setattr(lab, "_analyze", record)
    server = create_server(store)

    async def call():
        result = await server.call_tool("simulation_run", {"name": "led-circuit"})
        if isinstance(result, tuple):
            return result[1].get("result", result[1])
        return json.loads(result[0].text)

    result = anyio.run(call)
    assert seen == [{}]
    assert saved["revision"] and result["revision"] == saved["revision"]
