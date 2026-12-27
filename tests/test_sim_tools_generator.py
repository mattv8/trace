import json
import math
import shutil

import pytest
from lab_submit import submit
from test_sim_generator import SINE, driven, low_pass
from test_sim_interfaces import server_call

from tracecad import engine
from tracecad.mcp_server import create_server
from tracecad.sim import tools
from tracecad.store import Store

needs_ngspice = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
SETTINGS = {"bench": "free", **SINE}
GENERATOR = {"text": "100 kHz sine, 1 V amplitude, 50 ohm into IN", "net": "IN", "ref": None, "pad": None}


@pytest.fixture
def saved(tmp_path, monkeypatch):
    def generate(design, destination, earlier_no_connects=()):
        (destination / "design.json").write_text(json.dumps(design))
        for name in ("board.kicad_pro", "board.kicad_sch", "board.kicad_pcb"):
            (destination / name).write_text(name)
        return []

    monkeypatch.setattr(engine, "generate", generate)

    def save(design):
        store = Store(tmp_path)
        store.save(design, None)
        return store

    return save


@needs_ngspice
@pytest.mark.parametrize("tool", ["simulation_submit", "simulation_run"])
def test_a_run_names_its_generator_and_so_does_the_stored_result(saved, tool):
    server = create_server(saved(low_pass()))
    result = server_call(server, tool, name="low-pass", settings=SETTINGS)
    assert result["status"] == "simulated", result["limitations"]
    assert result["generator"] == GENERATOR
    assert result["settings"] == SETTINGS
    assert server_call(server, "simulation_result", name="low-pass", id=result["id"]) == result


def test_compile_names_the_generator(saved):
    report = tools.compile_design(saved(low_pass()), "low-pass", None, SETTINGS)
    assert report["status"] == "compiled"
    assert report["generator"] == GENERATOR


def test_a_net_that_starts_with_a_slash_is_no_path(saved):
    design = low_pass()
    for component in design["components"]:
        component["pins"] = {pad: "/IN" if net == "IN" else net for pad, net in component["pins"].items()}
    design["simulation_spec"]["testbenches"][0]["probes"][0]["net"] = "/IN"
    report = tools.compile_design(saved(design), "low-pass", None, {**SETTINGS, "gen_net": "/IN"})
    assert report["generator"] == {**GENERATOR, "net": "/IN", "text": GENERATOR["text"].replace("IN", "/IN")}


def test_a_refused_generator_is_stored_as_unavailable(saved):
    result = submit(saved(driven()), "low-pass", None, SETTINGS)
    assert result["status"] == "unavailable"
    assert "generator" not in result
    assert [item["source"] for item in result["diagnostics"] if item["code"] == "GENERATOR_CONFLICT"] == ["feed"]


@pytest.mark.parametrize(("wrong", "reason"), [
    ({"gen_volume": 1}, "gen_volume Extra inputs"), ({"voltage": 5}, "voltage Extra inputs"),
    ({"gen_net": ["IN"]}, "gen_net must be"), ({"gen_offset": None}, "gen_offset must be"),
    ({"gen_amplitude": math.nan}, "not JSON compliant")])
def test_unknown_keys_and_impossible_values_are_refused(saved, wrong, reason):
    store = saved(low_pass())
    with pytest.raises(ValueError, match=reason):
        submit(store, "low-pass", None, {**SETTINGS, **wrong})


def test_settings_without_a_generator_stay_as_they_were():
    assert tools._settings({"bench": "free", "corner": None}) == {"bench": "free"}
    assert tools._settings({"corner": "nominal", "bench": "free"}) == {"bench": "free", "corner": "nominal"}
