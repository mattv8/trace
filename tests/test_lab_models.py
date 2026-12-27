import dataclasses
import json

import anyio
import pytest

from tracecad import lab, lab_models, qualification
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
