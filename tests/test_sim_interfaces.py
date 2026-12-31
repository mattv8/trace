import hashlib
import json
import sys
from types import SimpleNamespace

import anyio
import pytest
from lab_submit import submit

from tracecad import cli, engine, lab, lab_results
from tracecad.mcp_server import create_server
from tracecad.sim import models as sim_models
from tracecad.sim import tools
from tracecad.store import Store

DIGEST = "a" * 64
PRIVATE = f"private-{'b' * 64}"
SIM_TOOLS = {
    "simulation_capabilities",
    "simulation_inspect",
    "model_search",
    "model_inspect",
    "model_bind",
    "testbench_apply",
    "simulation_compile",
    "simulation_submit",
    "simulation_result",
    "simulation_compare",
    "simulation_qualify",
}
SPEC = {
    "version": 1,
    "ground": "GND",
    "bindings": {"R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}},
    "testbenches": [{"id": "dc", "analysis": "op"}],
}


@pytest.fixture
def store(tmp_path, monkeypatch):
    def generate(design, destination, earlier_no_connects=()):
        (destination / "design.json").write_text(json.dumps(design))
        for name in ("board.kicad_pro", "board.kicad_sch", "board.kicad_pcb"):
            (destination / name).write_text(name)
        return []

    monkeypatch.setattr(engine, "generate", generate)
    project = Store(tmp_path)
    project.save(
        {
            "name": "demo",
            "components": [
                {"ref": "R1", "value": "1k", "pins": {"1": "GND", "2": "VIN"},
                 "footprint": "Resistor_SMD:R_0603_1608Metric"},
            ],
        },
        None,
    )
    return project


def revision_of(store):
    return store.inspect("demo")["revision"]


def set_spec(store, spec=None, bindings=None):
    design = store.inspect("demo")["design"]
    saved = {**(spec or SPEC)}
    if bindings is not None:
        saved = {**saved, "bindings": bindings}
    return store.save({**design, "simulation_spec": saved}, revision_of(store))[
        "revision"
    ]


def fake_service(monkeypatch, **functions):
    """Patch attributes of the real service module; sys.modules stubs are bypassed once it is imported."""
    from tracecad.sim import service

    for name, function in functions.items():
        monkeypatch.setattr(service, name, function)
    return service


def fake_lab(monkeypatch, report):
    monkeypatch.setattr(lab, "_analyze", lambda design, settings, *_, **__: report(SimpleNamespace(settings=settings)))


def run_report(check_status="pass", digest="c" * 64, extra=None):
    def build(request):
        return {
            "status": "pass",
            "engine": "ngspice",
            "version": "44",
            "axis": "s",
            "x": [0.0, 1.0],
            "settings": request.settings,
            "traces": [{"name": "VOUT", "unit": "V", "values": [0.0, 1.0]}],
            "checks": [{"name": "low", "status": check_status, "detail": "ok"}],
            "diagnostics": [],
            "limitations": ["bounded"],
            "events": [],
            "coverage": {"benches": 1},
            "waveform_sha256": digest,
            "deck": ".subckt SECRET\nR1 1 0 1k",
            **(extra or {}),
        }

    return build


def server_call(server, tool_name, **arguments):
    async def invoke():
        result = await server.call_tool(tool_name, arguments)
        if isinstance(result, tuple):
            structured = result[1]
            return structured.get("result", structured)
        if isinstance(result, dict):
            return result
        return json.loads(result[0].text)

    return anyio.run(invoke)


def test_sanitizer_drops_deck_spice_and_absolute_paths():
    safe = tools._safe(
        {
            "deck": "R1 1 0 1k",
            "nested": [{"spice": ".subckt"}, {"path": "/etc"}],
            "text": "see /Users/elfy/model.lib now",
            "ratio": "1/2 V",
        }
    )
    text = json.dumps(safe)
    assert (
        "R1 1 0" not in text
        and "subckt" not in text
        and "/Users" not in text
        and "/etc" not in text
    )
    assert safe["text"] == "see [path] now"
    assert safe["ratio"] == "1/2 V"


def test_port_coverage_distinguishes_boundary_and_explicit_load(monkeypatch):
    from tracecad.sim import service

    design = {
        "components": [
            {"ref": "J1", "pins": {"1": "5V_SYS", "2": "GND"}},
            {"ref": "U1", "pins": {"1": "5V_SYS", "2": "GND"}},
            {"ref": "R1", "value": "10k", "pins": {"1": "5V_SYS", "2": "GND"}},
        ],
        "simulation_spec": {
            "version": 1, "ground": "GND",
            "bindings": {
                "J1": {"model": "port", "pin_map": {"p": "1", "n": "2"}},
                "U1": {"model": "port", "pin_map": {"p": "1", "n": "2"}},
                "R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
            },
            "testbenches": [{
                "id": "dc", "analysis": "op",
                "sources": [{"id": "supply", "net": "5V_SYS", "kind": "dc", "value": 5}],
                "loads": [{"id": "demand", "net": "5V_SYS", "current": {"kind": "dc", "value": 0.000195, "knee_v": 1}}],
                "probes": [{"id": "rail", "kind": "voltage", "net": "5V_SYS"}],
            }],
        },
    }
    info = service.inspect_design(design)
    coverage = info["coverage"]
    assert coverage["resolved"] == coverage["total"] == 3
    assert coverage["terminals"]["covered"] == coverage["terminals"]["total"] == 6
    assert next(part for part in info["models"] if part["ref"] == "U1")["fidelity"] == "port"
    port = coverage["port_only"]
    assert port["on_probed_rails"] == 1
    assert port["items"] == [
        {"ref": "U1", "nets": ["5V_SYS", "GND"], "role": "unresolved", "probed_rails": ["5V_SYS"]},
        {"ref": "J1", "nets": ["5V_SYS", "GND"], "role": "boundary", "probed_rails": ["5V_SYS"]},
    ]
    overridden_design = {**design, "simulation_spec": {**design["simulation_spec"], "boundary_refs": ["U1"]}}
    overridden = service.compile_report(overridden_design, {})["coverage"]["port_only"]
    assert overridden["boundary"] == 2 and overridden["on_probed_rails"] == 0
    compiled = service.compile_report(design, {})
    assert compiled["status"] == "compiled"
    assert compiled["compiled_sha256"] == service._hash(service._compile(design, {})[2])
    assert any(item["code"] == "PORT_ONLY_PROBED" and "(U1)" in item["message"] for item in compiled["diagnostics"])
    assert any(item["id"] == "demand" and item["kind"] == "load" for item in compiled["bench_elements"])
    bench, corner, raw = service._compile(design, {})
    verdict = SimpleNamespace(wave={"limitations": [], "x": []}, checks=[{"status": "pass"}], samples=0, waveform_sha256="a" * 64)
    monkeypatch.setattr(service, "_judged", lambda *args: (bench, corner, raw, verdict))
    report = service.run(design, {})
    assert report["compiled_sha256"] == compiled["compiled_sha256"]
    assert report["checks"] == verdict.checks
    assert report["bench_elements"] == compiled["bench_elements"]
    assert any(item["code"] == "PORT_ONLY_PROBED" for item in report["diagnostics"])
    boundary_only = {**design, "components": [component for component in design["components"] if component["ref"] != "U1"]}
    boundary_only["simulation_spec"] = {**design["simulation_spec"], "bindings": {
        ref: binding for ref, binding in design["simulation_spec"]["bindings"].items() if ref != "U1"}}
    assert not any(item["code"] == "PORT_ONLY_PROBED" for item in service.compile_report(boundary_only, {})["diagnostics"])


def test_probed_nets_follow_sources_and_device_refs():
    from tracecad.sim import service

    benches = [{"sources": [{"id": "s", "net": "VIN", "return_net": "GND"}],
                "probes": [{"kind": "current", "source": "s"},
                           {"kind": "voltage", "net": "VOUT", "return_net": "VREF"},
                           {"kind": "device_state", "ref": "U1"}]}]
    components = [{"ref": "U1", "pins": {"1": "VCC", "2": "GND"}}]
    assert service._probed_nets(benches, "GND", components) == {"VIN", "VOUT", "VREF"}


def test_port_boundary_classification_is_case_sensitive_and_declared():
    from tracecad.sim import service

    refs = ["P1", "H1", "j1", "J1", "CN1", "CON1", "X1", "TP1", "U2"]
    design = {"components": [{"ref": ref, "pins": {"1": "V", "2": "GND"}} for ref in refs],
              "simulation_spec": {"ground": "GND", "boundary_refs": ["U2"],
                                  "bindings": {ref: {"model": "port", "pin_map": {"p": "1", "n": "2"}}
                                               for ref in refs}, "testbenches": []}}
    items = service.inspect_design(design)["coverage"]["port_only"]["items"]
    roles = {item["ref"]: item["role"] for item in items}
    assert {ref for ref, role in roles.items() if role == "unresolved"} == {"P1", "H1", "j1"}
    assert {ref for ref, role in roles.items() if role == "boundary"} == set(refs) - {"P1", "H1", "j1"}


def test_digital_bench_suppresses_port_only_probed():
    from tracecad.sim import service

    design = {"components": [{"ref": "U1", "pins": {"1": "V", "2": "GND"}}],
              "simulation_spec": {"version": 1, "ground": "GND",
                                  "bindings": {"U1": {"model": "port", "pin_map": {"p": "1", "n": "2"}}},
                                  "testbenches": [{"id": "logic", "analysis": "digital", "duration_s": 1e-6,
                                                   "digital": {"gates": [], "events": []},
                                                   "probes": [{"id": "v", "kind": "logic", "net": "V"}]}]}}
    info = service.inspect_design(design)
    coverage, diagnostics = service._bench_coverage(
        design, info, design["simulation_spec"]["testbenches"][0], {"U1": {"kind": "port"}},
    )
    assert coverage["port_only"]["on_probed_rails"] == 0
    assert not any(item["code"] == "PORT_ONLY_PROBED" for item in diagnostics)


def test_approvals_environment_is_private_to_qualification(monkeypatch):
    from tracecad.sim import qualification, service

    design = {
        "components": [{"ref": "U1", "pins": {"1": "VIN", "2": "GND"}}],
        "simulation_spec": {"version": 1, "ground": "GND",
                            "bindings": {"U1": {"model": "port", "pin_map": {"p": "1", "n": "2"}}},
                            "testbenches": [{"id": "dc", "analysis": "op",
                                             "sources": [{"id": "s", "net": "VIN", "kind": "dc", "value": 5}],
                                             "probes": [{"id": "v", "kind": "voltage", "net": "VIN"}]}]},
    }
    monkeypatch.delenv("TRACE_SIM_APPROVALS", raising=False)
    calls = (lambda: service.inspect_design(design), lambda: service.compile_report(design, {}),
             lambda: service.run(design, {}))
    before = [call() for call in calls]
    monkeypatch.setenv("TRACE_SIM_APPROVALS", "/private/approvals.json")
    monkeypatch.setattr(qualification, "load_approvals", lambda: pytest.fail("private approvals were read"))
    assert [call() for call in calls] == before


def test_inspect_protected_path_exposes_state_codes_and_probes():
    from test_device_protected_path import _design

    from tracecad.sim import models, service

    design = _design()
    design["simulation_spec"]["testbenches"] = [{"id": "dc", "analysis": "op",
        "probes": [{"id": "state", "kind": "device_state", "ref": "U1", "observable": "state"}]}]
    info = service.inspect_design(design)
    assert next(part for part in info["models"] if part["ref"] == "U1")["state_codes"] == models.inspect("protected_path")["state_codes"]
    assert info["benches"][0]["probes"] == design["simulation_spec"]["testbenches"][0]["probes"]


def test_bench_elements_describe_corner_and_avoid_id_collisions():
    from tracecad.sim import service
    from tracecad.sim.compiler import stimuli

    bench = {
        "sources": [{"id": "v", "net": "V", "kind": "dc", "value": 1},
                    {"id": "p", "net": "V", "kind": "pwl", "value": 99, "points": [[0, 2], [1, 4]]}],
        "loads": [{"net": "V", "resistance_ohm": 10},
                  {"id": "load-1", "net": "V", "resistance_ohm": 20},
                  {"id": "off", "net": "V", "resistance_ohm": 10},
                  {"id": "i", "net": "V", "current": {"kind": "pwl", "value": 99, "points": [[0, 1], [1, 2]]}}],
    }
    elements = service._bench_elements(bench, {"sources": {"v": 5, "p": 8}, "load_scale": {"load-1": 2, "off": 0, "i": 2}})
    assert len({item["id"] for item in elements}) == len(elements)
    by_id = {item["id"]: item for item in elements}
    assert by_id["v"]["summary"] == "5 V dc"
    assert "2..4" in by_id["p"]["summary"]
    assert "10 Ω" in by_id["load-1"]["summary"]
    assert "off" not in by_id
    assert "2..4" in by_id["i"]["summary"]
    sources = [{**source, "net": f"V{index}"} for index, source in enumerate(bench["sources"])]
    lines, _, _ = stimuli.emit(
        {"analysis": "tran", "duration_s": 1, "step_s": 0.1, "sources": sources},
        {"sources": {"v": 5, "p": 8}}, {"V0": "1", "V1": "2"},
    )
    assert lines == ["v1 1 0 DC 5", "v2 2 0 DC 8 PWL(0 2 1 4)"]


def test_rejections_are_single_line_and_bounded(store, monkeypatch):
    set_spec(store)
    fake_service(
        monkeypatch,
        compile_report=lambda design, settings: (_ for _ in ()).throw(
            ValueError("line one\n.subckt SECRET\n" + "x" * 500)
        ),
    )
    with pytest.raises(ValueError) as error:
        tools.compile_design(store, "demo", None, {"bench": "dc"})
    assert "\n" not in str(error.value) and len(str(error.value)) <= 200


def test_capabilities_and_inspect_return_revision_and_safe_summary(store, monkeypatch):
    set_spec(store)
    fake_service(
        monkeypatch,
        capabilities=lambda: {"analyses": ["op", "tran"]},
        inspect_design=lambda design: {
            "benches": [{"id": "dc", "corners": ["nominal"]}],
            "models": [{"ref": "R1", "model": "resistor", "source": "/Users/elfy/lib"}],
        },
    )
    assert tools.capabilities() == {"analyses": ["op", "tran"]}
    result = tools.inspect_design(store, "demo", None)
    assert result["revision"] == revision_of(store)
    assert result["benches"] == [{"id": "dc", "corners": ["nominal"]}]
    assert "/Users" not in json.dumps(result)


def test_inspect_names_what_the_design_lacks_without_reading_the_approvals(store, monkeypatch):
    from tracecad.sim import qualification

    monkeypatch.setattr(qualification, "load_approvals", lambda: pytest.fail("a reader of the design learned about the approvals"))
    set_spec(store)
    found = tools.inspect_design(store, "demo", None, hosted=True)["qualification"]
    assert found["packaged"] == []
    assert "Bindings that do not pin the digest of their model: R1. Bind these parts again." in found["blockers"]
    assert not any("operator" in blocker for blocker in found["blockers"])


def test_inspect_preserves_long_preflight_instruction(store, monkeypatch):
    from tracecad.sim import qualification

    set_spec(store)
    design = store.inspect("demo")["design"]
    binding = design["simulation_spec"]["bindings"]["R1"]
    design["components"] = [{**design["components"][0], "ref": f"R{i}"} for i in range(1, 221)]
    design["simulation_spec"]["bindings"] = {
        f"R{i}": {**binding, "parameters": {"value": 1000}} for i in range(1, 221)
    }
    monkeypatch.setattr(tools, "_select", lambda *args: ("revision", design))
    fake_service(monkeypatch, inspect_design=lambda design: {})
    expected = qualification.preflight(design)
    row = next(line for line in expected["blockers"] if line.startswith("Passive parts whose binding sets the value:"))
    assert len(row) > 1000 and row.endswith("Remove it there; the value comes from the BOM.")
    assert tools.inspect_design(store, "demo")["qualification"] == expected


def test_model_search_and_inspect_exclude_private_on_hosted(monkeypatch):
    private = {
        "id": PRIVATE,
        "digest": "b" * 64,
        "private": True,
        "kind": "subckt",
        "spice": ".subckt SECRET",
    }
    builtin = {
        "id": "resistor",
        "digest": DIGEST,
        "private": False,
        "kind": "resistor",
        "terminals": ["p", "n"],
    }
    monkeypatch.setattr(sim_models, "search", lambda query: [builtin, private])
    monkeypatch.setattr(
        sim_models,
        "inspect",
        lambda model: (
            {**private, "spice": ".subckt SECRET"} if model == PRIVATE else builtin
        ),
    )

    local = tools.model_search("r", hosted=False)
    assert [item["id"] for item in local] == ["resistor", PRIVATE]
    assert "SECRET" not in json.dumps(local)
    assert [item["id"] for item in tools.model_search("r", hosted=True)] == ["resistor"]
    with pytest.raises(ValueError, match="hosted"):
        tools.model_inspect(PRIVATE, hosted=True)
    assert "SECRET" not in json.dumps(tools.model_inspect(PRIVATE, hosted=False))


def test_model_bind_pins_resolved_digest_and_saves_revision(store, monkeypatch):
    seen = {}

    def resolve(component, binding):
        seen["binding"] = binding
        return {"id": "resistor", "digest": DIGEST}

    monkeypatch.setattr(sim_models, "resolve", resolve)
    before = revision_of(store)
    result = tools.model_bind(
        store,
        "demo",
        before,
        "R1",
        {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
    )
    design = store.inspect("demo")["design"]
    assert result["revision"] != before
    assert design["simulation_spec"]["bindings"]["R1"]["digest"] == DIGEST
    assert seen["binding"]["pin_map"] == {"p": "1", "n": "2"}


def test_model_bind_rejects_unknown_ref_and_failed_resolve_without_saving(
    store, monkeypatch
):
    monkeypatch.setattr(
        sim_models,
        "resolve",
        lambda component, binding: (_ for _ in ()).throw(
            ValueError("pin mapping must cover connected pads exactly")
        ),
    )
    before = revision_of(store)
    with pytest.raises(ValueError, match="pin mapping"):
        tools.model_bind(
            store, "demo", before, "R1", {"model": "resistor", "pin_map": {"p": "1"}}
        )
    with pytest.raises(ValueError, match="unknown component"):
        tools.model_bind(
            store, "demo", before, "R9", {"model": "resistor", "pin_map": {"p": "1"}}
        )
    assert revision_of(store) == before


def test_testbench_apply_replaces_spec_and_pins_digests(store, monkeypatch):
    monkeypatch.setattr(
        sim_models,
        "resolve",
        lambda component, binding: {"id": "resistor", "digest": DIGEST},
    )
    applied = tools.testbench_apply(store, "demo", revision_of(store), SPEC)
    design = store.inspect("demo")["design"]
    assert applied["bindings"] == ["R1"] and applied["testbenches"] == ["dc"]
    assert design["simulation_spec"]["bindings"]["R1"]["digest"] == DIGEST
    assert design["simulation_spec"]["bindings"]["R1"]["model"] == "resistor"
    replaced = tools.testbench_apply(
        store, "demo", applied["revision"], {"version": 1, "ground": "GND"}
    )
    assert store.inspect("demo")["design"]["simulation_spec"]["bindings"] == {}
    assert replaced["bindings"] == []


@pytest.mark.parametrize(
    "spec",
    [
        {"version": 2, "ground": "GND"},
        {"version": 1, "ground": "GND", "deck": "R1 1 0 1k"},
        {
            "version": 1,
            "ground": "GND",
            "testbenches": [
                {
                    "id": "dc",
                    "analysis": "op",
                    "corners": [{"id": "hot", "parameters": {"ghost": {"value": 1.0}}}],
                }
            ],
        },
    ],
)
def test_testbench_apply_rejects_invalid_specs(store, monkeypatch, spec):
    monkeypatch.setattr(
        sim_models,
        "resolve",
        lambda component, binding: {"id": "resistor", "digest": DIGEST},
    )
    before = revision_of(store)
    with pytest.raises(ValueError):
        tools.testbench_apply(store, "demo", before, spec)
    assert revision_of(store) == before


def test_compile_returns_summary_without_deck(store, monkeypatch):
    set_spec(store)
    fake_service(
        monkeypatch,
        compile_report=lambda design, settings: {
            "deck": "R1 1 0 1k",
            "vectors": ["v(a)"],
            "status": "ok",
            "private": False,
            "models": {"R1": {"id": "resistor", "spice": ".subckt"}},
            "settings": settings,
        },
    )
    result = tools.compile_design(store, "demo", None, {"bench": "dc"})
    text = json.dumps(result)
    assert result["status"] == "ok" and result["revision"] == revision_of(store)
    assert "R1 1 0" not in text and "subckt" not in text and "vectors" not in text


def test_submit_persists_bounded_record_outside_projects(store, monkeypatch):
    fake_lab(monkeypatch, run_report())
    before = revision_of(store)
    result = submit(store, "demo", None, {"bench": "dc"})
    stored = (
        store.root / "simulation-results" / "demo" / before / f"{result['id']}.json"
    )
    body = stored.read_bytes()

    assert (
        result["revision"] == before
        and result["traces"] == ["VOUT"]
        and result["points"] == 2
    )
    assert "deck" not in json.dumps(result) and "SECRET" not in json.dumps(result)
    assert hashlib.sha256(body).hexdigest() == result["id"]
    assert b"SECRET" not in body and b"deck" not in body
    assert not str(stored).startswith(str(store.root / "projects"))
    assert tools.read_result(store, "demo", result["id"])["checks"] == result["checks"]


def test_submit_validates_settings_and_bounds_storage(store, monkeypatch):
    fake_lab(monkeypatch, run_report())
    for settings in (
        {"bench": "../x"},
        {"bench": "dc", "deck": "R1"},
        {"corner": "hot"},
        None,
    ):
        with pytest.raises(ValueError):
            submit(store, "demo", None, settings)
    monkeypatch.setattr(tools, "MAX_RECORD_BYTES", 64)
    answer = submit(store, "demo", None, {"bench": "dc"})
    assert answer["id"] is None and "larger than the 256 KiB" in answer["note"]
    assert [entry["id"] for entry in lab_results.list_results(store, "demo")] == [answer["lab_result"]]


def test_result_lookup_requires_digest_and_existing_record(store, monkeypatch):
    fake_lab(monkeypatch, run_report())
    with pytest.raises(ValueError, match="invalid"):
        tools.read_result(store, "demo", "../escape")
    with pytest.raises(ValueError, match="not found"):
        tools.read_result(store, "demo", DIGEST)


def test_compare_reports_changed_checks_and_waveform(store, monkeypatch):
    fake_lab(monkeypatch, run_report("pass", "c" * 64))
    before = submit(store, "demo", None, {"bench": "dc"})
    fake_lab(monkeypatch, run_report("fail", "d" * 64))
    after = submit(store, "demo", None, {"bench": "dc", "corner": "hot"})
    comparison = tools.compare(store, "demo", before["id"], after["id"])
    assert comparison["same_waveform"] is False
    assert comparison["changed_checks"] == [
        {"name": "low", "before": "pass", "after": "fail"}
    ]
    assert comparison["before"]["revision"] == comparison["after"]["revision"]


def test_qualify_queues_manufacturing_job_only_with_simulation_spec(store):
    with pytest.raises(ValueError, match="simulation_spec"):
        tools.qualify(store, "demo", None)
    revision = store.inspect("demo")["revision"]
    saved = store.save(
        {
            "name": "demo",
            "components": [
                {"ref": "R1", "value": "1k", "pins": {"1": "GND", "2": "VIN"},
                 "footprint": "Resistor_SMD:R_0603_1608Metric"}
            ],
            "simulation_spec": SPEC,
        },
        revision,
    )
    job = tools.qualify(store, "demo", None)["job"]
    assert job["kind"] == "manufacturing" and job["revision"] == saved["revision"]
    assert store.inspect("demo")["jobs"][0]["id"] == job["id"]


def test_hosted_refuses_private_bindings_for_project_operations(store, monkeypatch):
    private_spec = {
        **SPEC,
        "bindings": {"R1": {"model": PRIVATE, "pin_map": {"p": "1", "n": "2"}}},
    }
    store.save(
        {
            "name": "demo",
            "components": [
                {"ref": "R1", "value": "1k", "pins": {"1": "GND", "2": "VIN"},
                 "footprint": "Resistor_SMD:R_0603_1608Metric"}
            ],
            "simulation_spec": private_spec,
        },
        revision_of(store),
    )
    fake_service(
        monkeypatch,
        inspect_design=lambda design: {},
        compile_report=lambda design, settings: {},
        capabilities=dict,
    )
    fake_lab(monkeypatch, run_report())
    for call in (
        lambda: tools.inspect_design(store, "demo", None, hosted=True),
        lambda: tools.compile_design(store, "demo", None, {"bench": "dc"}, hosted=True),
        lambda: submit(store, "demo", None, {"bench": "dc"}, hosted=True),
        lambda: tools.qualify(store, "demo", None, hosted=True),
    ):
        with pytest.raises(ValueError, match="hosted"):
            call()
    assert tools.inspect_design(store, "demo", None)["revision"] == revision_of(store)


def test_mcp_registers_simulation_tools_without_model_import(store, tmp_path):
    for hosted in (False, True):
        server = create_server(store, hosted=hosted)
        names = {tool.name for tool in anyio.run(server.list_tools)}
        assert SIM_TOOLS <= names
        assert "model_import" not in names


def test_default_simulation_run_never_falls_through_for_general_design(tmp_path):
    store = Store(tmp_path)
    design = cli.example("led-circuit")
    design["simulation_spec"] = {"version": 1, "ground": "GND"}
    saved = store.save(design, None)
    result = server_call(create_server(store), "simulation_run", name=design["name"])
    assert result["revision"] == saved["revision"]
    assert result["status"] == "unavailable"
    assert any(d["code"] == "NO_BENCH" for d in result["diagnostics"])


def test_mcp_simulation_run_routes_general_and_preserves_legacy(store, monkeypatch):
    fake_lab(monkeypatch, run_report())
    server = create_server(store)
    general = server_call(
        server, "simulation_run", name="demo", settings={"bench": "dc"}
    )
    assert general["revision"] == revision_of(store) and general["id"]
    assert "deck" not in json.dumps(general)

    import tracecad.simulation as legacy

    monkeypatch.setattr(
        legacy, "analyze", lambda design, settings: {"legacy": settings}
    )
    assert server_call(
        server, "simulation_run", name="demo", settings={"mode": "op"}
    ) == {"legacy": {"mode": "op"}}


def test_cli_model_import_reads_explicit_payload_only(tmp_path, monkeypatch, capsys):
    payload = tmp_path / "payload.json"
    payload.write_text(json.dumps({"mpn": "X1", "spice": ".subckt tracepart a k"}))
    seen = {}

    def import_model(data):
        seen["payload"] = data
        return {
            "id": PRIVATE,
            "digest": "b" * 64,
            "kind": "subckt",
            "verified": False,
            "private": True,
            "spice": ".subckt tracepart a k",
        }

    monkeypatch.setattr(sim_models, "import_model", import_model)
    monkeypatch.setenv("TRACE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(sys, "argv", ["tracecad", "model-import", str(payload)])
    cli.main()
    printed = json.loads(capsys.readouterr().out)
    assert seen["payload"]["mpn"] == "X1"
    assert printed == {
        "id": PRIVATE,
        "digest": "b" * 64,
        "kind": "subckt",
        "verified": False,
        "private": True,
    }


def test_cli_model_import_rejects_malformed_payload(tmp_path, monkeypatch):
    payload = tmp_path / "payload.json"
    payload.write_text("{not json")
    monkeypatch.setenv("TRACE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(sys, "argv", ["tracecad", "model-import", str(payload)])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2


def test_capabilities_keep_schema_property_names_and_refs(monkeypatch):
    schema = {
        "properties": {"path": {"$ref": "#/$defs/Path"}, "values": {"type": "array"}},
        "$defs": {"Path": {"type": "string"}},
        "description": "analysis schema",
    }
    fake_service(monkeypatch, capabilities=lambda: schema)
    assert tools.capabilities() == schema


def test_inspect_without_spec_is_structured_and_skips_service(store, monkeypatch):
    def forbidden(design):
        raise AssertionError("service must not run without simulation_spec")

    fake_service(monkeypatch, inspect_design=forbidden)
    result = tools.inspect_design(store, "demo")
    assert result["revision"] == revision_of(store)
    assert result["benches"] == [] and result["models"] == []
    assert result["diagnostics"][0]["code"] == "simulation_spec_missing"


def test_compile_without_spec_is_rejected_before_service(store, monkeypatch):
    fake_service(
        monkeypatch,
        compile_report=lambda design, settings: (_ for _ in ()).throw(
            AssertionError("service must not run")
        ),
    )
    with pytest.raises(ValueError, match="simulation_spec is required"):
        tools.compile_design(store, "demo", None, {"bench": "dc"})


def test_legacy_lab_tools_refuse_private_bindings_on_hosted(store, tmp_path):
    set_spec(
        store, bindings={"R1": {"model": PRIVATE, "pin_map": {"p": "1", "n": "2"}}}
    )
    revision = revision_of(store)
    hosted = create_server(store, hosted=True)
    with pytest.raises(Exception, match="hosted"):
        server_call(hosted, "lab_inspect", name="demo")
    with pytest.raises(Exception, match="hosted"):
        server_call(hosted, "lab_run", name="demo", revision=revision, settings={})


def test_amplifier_example_is_available_but_not_seeded():
    from tracecad import cli

    design = cli.example("amplifier")
    assert design["name"] == "amplifier"
    assert "amplifier" not in cli.EXAMPLES
    with pytest.raises(ValueError, match="unknown example"):
        cli.example("not-an-example")


def test_hosted_lab_inspect_passes_the_checked_revision(store, monkeypatch):
    set_spec(
        store, bindings={"R1": {"model": PRIVATE, "pin_map": {"p": "1", "n": "2"}}}
    )
    store.save(
        {
            "name": "demo",
            "components": [
                {"ref": "R1", "value": "1k", "pins": {"1": "GND", "2": "VIN"},
                 "footprint": "Resistor_SMD:R_0603_1608Metric"}
            ],
        },
        revision_of(store),
    )
    seen = {}

    def record_inspect(store, name, revision):
        seen["revision"] = revision
        return {"revision": revision}

    monkeypatch.setattr(lab, "inspect_lab", record_inspect)
    local = create_server(store)
    server_call(local, "lab_inspect", name="demo")
    assert seen["revision"] == revision_of(store)


def test_hosted_results_deny_private_revisions_in_shared_store(store, monkeypatch):
    fake_lab(monkeypatch, run_report())
    public_revision = set_spec(store)
    public = submit(store, "demo", public_revision, {"bench": "dc"})
    private_revision = set_spec(store, bindings={"R1": {"model": PRIVATE, "pin_map": {"p": "1", "n": "2"}}})
    private = submit(store, "demo", private_revision, {"bench": "dc"})
    local, hosted = create_server(store), create_server(store, hosted=True)
    assert server_call(local, "simulation_result", name="demo", id=private["id"])["id"] == private["id"]
    assert server_call(hosted, "simulation_result", name="demo", id=public["id"], revision=public_revision)["id"] == public["id"]
    for args in ({"name": "demo", "id": private["id"]},
                 {"name": "demo", "id": private["id"], "revision": private_revision}):
        with pytest.raises(Exception, match="hosted"):
            server_call(hosted, "simulation_result", **args)
    for before, after, br, ar in ((private, public, private_revision, public_revision),
                                  (public, private, public_revision, private_revision),
                                  (private, private, None, None)):
        with pytest.raises(Exception, match="hosted"):
            server_call(hosted, "simulation_compare", name="demo", before=before["id"], after=after["id"],
                        before_revision=br, after_revision=ar)
    assert server_call(local, "simulation_compare", name="demo", before=private["id"], after=public["id"],
                       before_revision=private_revision, after_revision=public_revision)["before"]["revision"] == private_revision


def test_hosted_result_checks_selected_revision_not_new_head(store, monkeypatch):
    fake_lab(monkeypatch, run_report())
    public_revision = set_spec(store)
    public = submit(store, "demo", public_revision, {"bench": "dc"})
    private_revision = set_spec(store, bindings={"R1": {"model": PRIVATE, "pin_map": {"p": "1", "n": "2"}}})
    private = submit(store, "demo", private_revision, {"bench": "dc"})
    inspect = store.inspect
    calls = []

    def changing_head(name, revision=None):
        calls.append(revision)
        return inspect(name, public_revision if revision is None and calls.count(None) == 1 else revision)

    monkeypatch.setattr(store, "inspect", changing_head)
    result = tools.read_result(store, "demo", public["id"], hosted=True)
    assert result["revision"] == public_revision
    assert private["revision"] == private_revision


def test_result_rejects_record_claiming_another_revision(store):
    public_revision = set_spec(store)
    private_revision = set_spec(store, bindings={"R1": {"model": PRIVATE, "pin_map": {"p": "1", "n": "2"}}})
    result_id = tools._persist(store, "demo", public_revision, {"revision": private_revision, "checks": []})
    with pytest.raises(ValueError, match="invalid"):
        tools.read_result(store, "demo", result_id, public_revision, hosted=True)


def test_model_bind_cleans_boundary_refs_when_leaving_port(tmp_path, monkeypatch):
    def generate(design, destination, earlier_no_connects=()):
        (destination / "design.json").write_text(json.dumps(design))
        for name in ("board.kicad_pro", "board.kicad_sch", "board.kicad_pcb"):
            (destination / name).write_text(name)
        return []

    monkeypatch.setattr(engine, "generate", generate)
    project = Store(tmp_path)
    saved = project.save(
        {
            "name": "demo",
            "components": [
                {"ref": "P1", "value": "1k", "pins": {"1": "GND", "2": "VIN"},
                 "footprint": "Resistor_SMD:R_0603_1608Metric"},
                {"ref": "U1", "value": "1k", "pins": {"1": "GND", "2": "VIN"},
                 "footprint": "Resistor_SMD:R_0603_1608Metric"},
            ],
        },
        None,
    )
    spec = {
        "version": 1,
        "ground": "GND",
        "bindings": {
            "P1": {"model": "port", "pin_map": {"p": "1", "n": "2"}},
            "U1": {"model": "port", "pin_map": {"p": "1", "n": "2"}},
        },
        "boundary_refs": ["P1", "U1"],
        "testbenches": [{"id": "dc", "analysis": "op"}],
    }
    rev = tools.testbench_apply(project, "demo", saved["revision"], spec)["revision"]
    rev = tools.model_bind(project, "demo", rev, "U1", {"model": "resistor", "pin_map": {"p": "1", "n": "2"}})["revision"]
    assert project.inspect("demo", rev)["design"]["simulation_spec"]["boundary_refs"] == ["P1"]
    rev = tools.model_bind(project, "demo", rev, "P1", {"model": "resistor", "pin_map": {"p": "1", "n": "2"}})["revision"]
    assert "boundary_refs" not in project.inspect("demo", rev)["design"]["simulation_spec"]
