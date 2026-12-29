import pytest

from tracecad.sim import models


def component(**kwargs):
    return {"value": "1k", "pins": {"1": "A", "2": "B"}, **kwargs}


def test_resolve_passive_and_exact_pin_mapping():
    result = models.resolve(component(), {"model": "resistor", "pin_map": {"p": "1", "n": "2"}})
    assert result["parameters"]["value"] == 1000
    assert result["verified"] is False
    with pytest.raises(ValueError):
        models.resolve(component(), {"model": "resistor", "pin_map": {"p": "1", "n": "1"}})
    with pytest.raises(ValueError):
        models.resolve(component(pins={"1": "A", "2": ""}), {"model": "resistor", "pin_map": {"p": "1", "n": "2"}})


def test_port_inspection_explains_connectivity_without_changing_manifest():
    manifest = models._builtin("port")
    description = models.inspect("port")
    assert description["digest"] == manifest["digest"]
    assert "no electrical behavior" in description["description"]
    assert all(word in description["description"] for word in ("load current", "regulation", "clamping", "switching"))


def test_active_polarity_and_native_parameters():
    c = component(pins={"1": "C", "2": "B", "3": "E"})
    result = models.resolve(c, {"model": "pnp", "pin_map": {"c": "1", "b": "2", "e": "3"}, "parameters": {"bf": 42}})
    assert result["kind"] == "pnp"
    assert result["parameters"]["bf"] == 42
    assert not result["verified"]
    with pytest.raises(ValueError):
        models.resolve(component(pins={"1": "D", "2": "G", "3": "S"}),
                       {"model": "pmos", "pin_map": {"d": "1", "g": "2", "s": "3"},
                        "parameters": {"vto": 1}})


@pytest.mark.parametrize(("kind", "value", "expected"), [
    ("resistor", "4.7k", 4700), ("capacitor", "100n", 1e-7), ("inductor", "1m", 1e-3),
])
def test_ideal_passive_characterization(kind, value, expected):
    manifest = models.resolve(component(value=value), {"model": kind, "pin_map": {"p": "1", "n": "2"}})
    assert manifest["parameters"]["value"] == pytest.approx(expected)
    assert manifest["qualification_eligible"] is False


@pytest.mark.parametrize(("kind", "value", "expected"), [
    ("resistor", "1M", 1e6),
    ("resistor", "1m", 1e-3),
    ("resistor", "4.7kΩ", 4700),
    ("capacitor", "2.2µF", 2.2e-6),
    ("inductor", "1mH", 1e-3),
])
def test_design_values_use_engineering_units(kind, value, expected):
    manifest = models.resolve(component(value=value), {"model": kind, "pin_map": {"p": "1", "n": "2"}})
    assert manifest["parameters"]["value"] == pytest.approx(expected)


@pytest.mark.parametrize(("kind", "value"), [
    ("resistor", "1F"), ("capacitor", "1Ω"), ("inductor", "1F"), ("resistor", "1Mxyz"),
])
def test_design_value_rejects_wrong_or_unknown_units(kind, value):
    with pytest.raises(ValueError):
        models.resolve(component(value=value), {"model": kind, "pin_map": {"p": "1", "n": "2"}})


@pytest.mark.parametrize("value", ["0", "-1", "1e-999", "bad", "1F", None])
def test_passive_design_value_error_is_stable(value):
    with pytest.raises(ValueError, match="^passive component requires a numeric value$"):
        models.resolve(component(value=value), {"model": "resistor", "pin_map": {"p": "1", "n": "2"}})


@pytest.mark.parametrize("value", [True, None, float("nan"), float("inf"), 0, -1, "1k"])
def test_passive_override_error_is_stable(value):
    binding = {"model": "resistor", "pin_map": {"p": "1", "n": "2"}, "parameters": {"value": value}}
    with pytest.raises(ValueError, match="^invalid model parameter$"):
        models.resolve(component(value="bad"), binding)


def test_passive_override_bypasses_design_value():
    binding = {"model": "resistor", "pin_map": {"p": "1", "n": "2"}, "parameters": {"value": 42}}
    assert models.resolve(component(value="bad"), binding)["parameters"]["value"] == 42.0


@pytest.mark.parametrize(("kind", "effects"), [
    *[(name, ["op", "dc", "tran", "ac"]) for name in
      ("resistor", "capacitor", "inductor", "diode", "led", "npn", "pnp", "nmos", "pmos", "opamp", "port")],
    *[(name, ["op", "dc", "tran"]) for name in ("regulator", "comparator", "switch")],
    ("digital", ["digital"]),
])
def test_builtin_effects_and_review_status(kind, effects):
    manifest = models.inspect(kind)
    assert manifest["effects"] == effects
    assert manifest["verified"] is False
    assert manifest["qualification_eligible"] is False
    assert any("temperature" in limitation.lower() for limitation in manifest["limitations"])


def test_opamp_discloses_idealized_model():
    limitations = " ".join(models.inspect("opamp")["limitations"]).lower()
    assert "gain" in limitations
    assert "clipping" in limitations
    assert "no amplifier dynamics" in limitations


def test_spice_m_suffix_remains_milli(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_MODEL_DIR", str(tmp_path))
    imported = models.import_model({"mpn": "R", "manufacturer": "B", "footprint": "X:Y", "source": "local",
                                    "license": "MIT", "version": "1",
                                    "spice": ".subckt x a b\nR1 a b 1M\n.ends x"})
    manifest = models.resolve(component(mpn="R", footprint="X:Y"),
                              {"model": imported["id"], "pin_map": {"a": "1", "b": "2"}})
    assert "R1 a b 0.001" in manifest["spice"]


def test_standalone_model_wrapper_and_digital_mapping(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_MODEL_DIR", str(tmp_path))
    imported = models.import_model({"mpn": "D", "manufacturer": "B", "footprint": "X:Y", "source": "local",
                                    "license": "MIT", "version": "1", "spice": ".model dm D (is=1e-14 n=1)"})
    binding = {"model": imported["id"], "pin_map": {"a": "1", "k": "2"}}
    assert "D1 a k tm" in models.resolve(component(mpn="D", footprint="X:Y"), binding)["spice"]
    digital = models.resolve(component(), {"model": "digital", "pin_map": {"a": "1", "out": "2"}})
    assert digital["terminals"] == ["a", "out"]
    with pytest.raises(ValueError):
        models.resolve(component(), {"model": "digital", "pin_map": {"bad": "1", "out": "2"}})


def test_private_import_tamper_and_safe_exposure(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_MODEL_DIR", str(tmp_path))
    payload = {"mpn": "A", "manufacturer": "B", "footprint": "X:Y", "source": "local",
               "license": "local-use", "version": "1", "spice": ".subckt foo A K\nD1 A K dm\n.model dm D (is=1e-14 n=1)\n.ends foo"}
    imported = models.import_model(payload)
    assert "spice" not in imported
    assert "spice" not in models.inspect(imported["id"])
    c = component(mpn="A", footprint="X:Y")
    binding = {"model": imported["id"], "pin_map": {"A": "1", "K": "2"}, "digest": imported["digest"]}
    assert ".subckt tracepart" in models.resolve(c, binding)["spice"]
    with pytest.raises(ValueError):
        models.resolve(component(mpn="wrong", footprint="X:Y"), binding)
    path = tmp_path / (imported["digest"] + ".json")
    path.write_text("{}")
    with pytest.raises(ValueError):
        models.inspect(imported["id"])


@pytest.mark.parametrize("spice", [
    ".subckt x a b\n.include /etc/passwd\n.ends x",
    ".subckt x a b\nR1 a b 1k\n.control\n.ends x",
    ".subckt x a b\nD1 a b missing\n.ends x",
    ".subckt x a b\nR1 a b {system(1)}\n.ends x",
])
def test_reject_unsafe_import(tmp_path, monkeypatch, spice):
    monkeypatch.setenv("TRACE_MODEL_DIR", str(tmp_path))
    with pytest.raises(ValueError):
        models.import_model({"mpn": "A", "manufacturer": "B", "footprint": "X:Y", "source": "local",
                             "license": "MIT", "version": "1", "spice": spice})


def _packaged(name, parameters):
    manifest = models.inspect(name)
    terminals = manifest["pin_map"] or {terminal: str(index) for index, terminal in enumerate(manifest["terminals"], 1)}
    part = {"ref": "U1", "mpn": manifest["mpn"], "footprint": manifest["footprint"],
            "pins": {pad: f"net{pad}" for pad in terminals.values()}}
    return models.resolve(part, {"model": name, "pin_map": terminals, "parameters": parameters})


@pytest.mark.parametrize("name", ["buck_switching", "lmr36510a_switching", "lmr36510a"])
def test_binding_may_switch_an_optional_converter_function_off_with_zero(name):
    zeros = {"forced_pwm": 0.0, "short_circuit_voltage": 0.0}
    assert {key: _packaged(name, zeros)["parameters"][key] for key in zeros} == zeros


@pytest.mark.parametrize("name, parameter", [(name, parameter) for name in models.DEVICES for parameter in models.inspect(name)["parameters"]])
def test_packaged_device_refuses_a_value_outside_its_own_range(name, parameter):
    with pytest.raises(ValueError):
        _packaged(name, {parameter: -1e30})
