import shutil
import subprocess

import pytest

from tracecad.sim import models, tools
from tracecad.sim.backends import ngspice
from tracecad.sim.connectivity import Element
from tracecad.sim.contracts import Binding
from tracecad.sim.devices.protection import SMF6_0A_TSC


@pytest.mark.parametrize(("name", "digest"), [
    ("ss110", "e2ca4ecda993051787b79534ce4fcbf9079b43999e052119d326c6820e2fd087"),
    ("smaj33a", "9541c2082435d55d7d8fc241bf9a58b39858b4296ad1a6055d2540298bd5dc72"),
    ("tvs", "d9e02e9a18b6e9b6b0b46f15501650691ec045800be92a4c96374dad8e776776"),
])
def test_existing_protection_digests_are_unchanged(name, digest):
    assert models.inspect(name)["digest"] == digest


def test_historical_smaj33a_digest_is_unchanged():
    digest = "8a0bd1769ad660a9f8527e2db7d99febde39f466d5dabcc4fa61474e90b7a382"
    assert models._released("smaj33a", digest)["digest"] == digest


def test_reviewed_tvs_is_searchable_without_borrowed_stress():
    result = next(item for item in models.search("SMF6.0A") if item["id"] == "smf6_0a_tsc")
    assert result["manufacturer"] == "Taiwan Semiconductor"
    assert result["pin_map"] == {"a": "2", "k": "1"}
    assert result["states"] == {}
    assert any(item["id"] == result["id"] for item in models.search("SMF6"))


def test_package_and_manufacturer_binding():
    manifest = models.inspect("smf6_0a_tsc")
    component = {"mpn": manifest["mpn"], "footprint": manifest["footprint"],
                 "pins": {"1": "rail", "2": "gnd"}}
    binding = {"model": manifest["id"], "pin_map": manifest["pin_map"], "manufacturer": "Taiwan Semiconductor"}
    assert models.resolve(component, {**binding, "manufacturer": "taiwan semiconductor"})["id"] == manifest["id"]
    for source in ("binding", "component"):
        with pytest.raises(ValueError, match="manufacturer"):
            models.resolve({**component, **({"manufacturer": "other"} if source == "component" else {})},
                           {**binding, "manufacturer": "other" if source == "binding" else None})
    with pytest.raises(ValueError, match="footprint"):
        models.resolve({**component, "footprint": "Diode_SMD:D_SOD-123"}, binding)
    generic = models.inspect("tvs")
    assert models.resolve(
        {"manufacturer": "other", "pins": {"1": "rail", "2": "gnd"}},
        {"model": "tvs", "manufacturer": "other", "pin_map": {"a": "2", "k": "1"}},
    )["digest"] == generic["digest"]


def test_binding_requires_manufacturer_and_preserves_it():
    manifest = models.inspect("smf6_0a_tsc")
    component = {"mpn": manifest["mpn"], "footprint": manifest["footprint"], "pins": {"1": "rail", "2": "gnd"}}
    binding = {"model": manifest["id"], "pin_map": manifest["pin_map"]}
    with pytest.raises(ValueError, match="manufacturer is required"):
        models.resolve(component, binding)
    parsed = Binding.model_validate({**binding, "manufacturer": " Taiwan Semiconductor "})
    saved = parsed.model_dump(exclude_none=True)
    assert saved["manufacturer"] == "Taiwan Semiconductor"
    assert models.resolve(component, saved)["id"] == manifest["id"]
    assert "manufacturer" not in Binding.model_validate(binding).model_dump(exclude_none=True)
    with pytest.raises(ValueError):
        Binding.model_validate({**binding, "manufacturer": "  "})


def test_hosted_model_bind_persists_manufacturer():
    manifest = models.inspect("smf6_0a_tsc")
    revision = "a" * 32

    class Store:
        def __init__(self):
            self.design = {"components": [{"ref": "D1", "mpn": manifest["mpn"], "footprint": manifest["footprint"],
                                           "pins": {"1": "rail", "2": "gnd"}}]}

        def inspect(self, name, selected=None):
            return {"revision": revision, "design": self.design}

        def save(self, design, expected):
            self.design = design
            return {"revision": "b" * 32}

    store = Store()
    tools.model_bind(store, "demo", revision, "D1", {
        "model": manifest["id"], "pin_map": manifest["pin_map"], "manufacturer": " Taiwan Semiconductor ",
    }, hosted=True)
    assert store.design["simulation_spec"]["bindings"]["D1"]["manufacturer"] == "Taiwan Semiconductor"


def test_rejects_negative_knee():
    with pytest.raises(ValueError):
        SMF6_0A_TSC.validate({**SMF6_0A_TSC.DEFAULTS, "dynamic_resistance": 8000})


@pytest.mark.parametrize("invalid", [0, -1, True, float("nan"), float("inf")])
def test_rejects_invalid_parameters(invalid):
    for name in SMF6_0A_TSC.DEFAULTS:
        with pytest.raises(ValueError):
            SMF6_0A_TSC.validate({**SMF6_0A_TSC.DEFAULTS, name: invalid})


@pytest.mark.parametrize(("breakdown", "current", "expected"), [
    (6.67, 0.001, 6.67),
    (7.37, 0.001, 7.37),
    (7.37, 19.4, 10.299249),
    (7.02, 19.4, 9.949249),
])
def test_transient_clamp_and_release_against_open_port(tmp_path, breakdown, current, expected):
    if not shutil.which("ngspice"):
        pytest.skip("ngspice unavailable")
    params = {**SMF6_0A_TSC.DEFAULTS, "breakdown_voltage": breakdown}
    part = Element("D", "smf6_0a_tsc", ("0", "rail"), params, {})
    lines = SMF6_0A_TSC.emit(part, 0, None)
    output = tmp_path / "wave.txt"
    deck = "\n".join([
        "clamp transient", *lines,
        f"isurge 0 rail pulse(0 {current} 1u 1n 1n 1u 10u)",
        f"iport 0 open pulse(0 {current} 1u 1n 1n 1u 10u)",
        "rport open 0 100", "rrail rail 0 1e9",
        ".control", "tran 5n 4u", f"wrdata {output} v(rail) v(open)", "quit", ".endc", ".end",
    ])
    result = subprocess.run(["ngspice", "-b"], input=deck, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    rows = [[float(value) for value in row.split()] for row in output.read_text().splitlines()]
    pulse = min(rows, key=lambda row: abs(row[0] - 1.5e-6))
    released = min(rows, key=lambda row: abs(row[0] - 3e-6))
    assert pulse[1] == pytest.approx(expected, rel=1e-4)
    assert pulse[3] == pytest.approx(current * 100, rel=1e-4)
    assert abs(released[1]) < 1e-4


def _run_transient(lines, *, duration, step):
    if not shutil.which("ngspice"):
        pytest.skip("ngspice unavailable")
    deck = "\n".join([ngspice.COMPILER_TITLE, *lines, f".tran {step} {duration}"])
    compiled = {"deck": deck, "vectors": ["v(rail)"], "models": {}}
    bench = {"analysis": "tran", "duration_s": duration, "step_s": step,
             "probes": [{"id": "rail", "kind": "voltage"}]}
    return ngspice.run(compiled, bench)


def _clamp_lines(breakdown):
    parameters = {**SMF6_0A_TSC.DEFAULTS, "breakdown_voltage": breakdown}
    return SMF6_0A_TSC.emit(Element("D", "smf6_0a_tsc", ("0", "rail"), parameters, {}), 0, None)


@pytest.mark.parametrize("breakdown", [6.67, 7.02, 7.37])
def test_test_current_is_referenced_to_published_breakdown(breakdown):
    wave = _run_transient([*_clamp_lines(breakdown), "itest 0 rail 0.001"], duration=1e-6, step=1e-8)
    voltage = wave["traces"][0]["values"][-1]
    assert voltage == pytest.approx(breakdown, rel=1e-4, abs=0)
    assert voltage <= breakdown + 1e-6


@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize("reltol", [None, 1e-7])
@pytest.mark.parametrize("reverse_order", [False, True])
def test_published_surge_envelope_with_solver_variants(method, reltol, reverse_order):
    elements = [*_clamp_lines(7.37), "isurge 0 rail pwl(0 0 10u 19.4 1000u 9.7 2000u 0)"]
    if reverse_order:
        elements.reverse()
    options = f".options method={method}" + (f" reltol={reltol}" if reltol else "")
    wave = _run_transient([options, *elements], duration=2e-3, step=1e-6)
    peak = max(wave["traces"][0]["values"])
    assert peak <= 10.3
    assert peak == pytest.approx(10.299249, rel=1e-3, abs=0)


def test_short_release_clamps_relative_to_port():
    source = [
        "vsupply supply 0 5.5", "rsource supply lead 0.05", "llead lead rail 100n",
        "sshort rail 0 control 0 switch", ".model switch sw(ron=0.001 roff=1e9 vt=0.5 vh=0)",
        "vcontrol control 0 pwl(0 1 3.5u 1 3.501u 0 10u 0)", "rload rail 0 1000",
    ]
    protected = _run_transient([*source, *_clamp_lines(7.02)], duration=10e-6, step=5e-9)
    port = _run_transient(source, duration=10e-6, step=5e-9)
    assert max(protected["traces"][0]["values"]) < max(port["traces"][0]["values"])
