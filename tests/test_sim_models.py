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


def _shared_protected_path():
    part = {"mpn": "GENERIC-DSG", "footprint": "VSON-1EP",
            "pins": {"1": "OUT", "2": "EN", "3": "IN", "4": "IN",
                     "5": "FLT", "8": "GND", "9": "GND"}}
    binding = {"model": "protected_path",
               "pin_map": {"out": "1", "en": "2", "in": "3", "flt": "5", "gnd": "8"},
               "shared_pads": {"in": ["4"], "gnd": ["9"]}}
    return part, binding


def test_shared_pads_resolve_and_copy():
    part, binding = _shared_protected_path()
    manifest = models.resolve(part, binding)
    assert manifest["shared_pads"] == binding["shared_pads"]
    assert manifest["shared_pads"]["gnd"] is not binding["shared_pads"]["gnd"]


def test_efuse_qod_and_flt_shared_pad_bindings():
    # TI TPS259535DSGR / TPS259511DSGR pinout (datasheet p. 4, issue #176).
    qod_part = {
        "mpn": "TPS259535DSGR",
        "footprint": "Package_SON:WSON-8-1EP_2x2mm_P0.5mm_EP0.9x1.6mm",
        "pins": {
            "1": "DVDT", "2": "EN", "3": "VIN", "4": "VIN",
            "5": "VOUT", "6": "VOUT", "7": "ILIM", "8": "GND", "9": "GND",
        },
    }
    qod_binding = {
        "model": "efuse_qod",
        "pin_map": {"dvdt": "1", "en": "2", "in": "3", "out": "5", "qod": "6", "ilim": "7", "gnd": "8"},
        "shared_pads": {"in": ["4"], "gnd": ["9"]},
    }
    qod_manifest = models.resolve(qod_part, qod_binding)
    assert qod_manifest["kind"] == "efuse_qod"
    assert qod_manifest["shared_pads"] == {"in": ["4"], "gnd": ["9"]}

    with pytest.raises(ValueError, match="FLT device variant cannot bind qod terminal; use efuse_flt"):
        models.resolve({**qod_part, "mpn": "TPS259511DSGR"}, qod_binding)

    flt_part = {**qod_part, "mpn": "TPS259511DSGR", "pins": {**qod_part["pins"], "6": "FLT"}}
    flt_binding = {
        "model": "efuse_flt",
        "pin_map": {"dvdt": "1", "en": "2", "in": "3", "out": "5", "flt": "6", "ilim": "7", "gnd": "8"},
        "shared_pads": {"in": ["4"], "gnd": ["9"]},
    }
    flt_manifest = models.resolve(flt_part, flt_binding)
    assert flt_manifest["kind"] == "efuse_flt"
    assert flt_manifest["shared_pads"] == {"in": ["4"], "gnd": ["9"]}


def test_exposed_ground_pad_must_be_the_connected_numbered_pad():
    # R3 Major 5: pad 9 (the WSON-8-1EP exposed pad) is unconnected while
    # pad 4 is reassigned to GND, so the package's ground pad is missing.
    part = {
        "mpn": "TPS259535DSGR",
        "footprint": "Package_SON:WSON-8-1EP_2x2mm_P0.5mm_EP0.9x1.6mm",
        "pins": {
            "1": "DVDT", "2": "EN", "3": "VIN", "4": "GND",
            "5": "VOUT", "6": "VOUT", "7": "ILIM", "8": "GND", "9": "",
        },
    }
    binding = {
        "model": "efuse_qod",
        "pin_map": {"dvdt": "1", "en": "2", "in": "3", "out": "5", "qod": "6", "ilim": "7", "gnd": "8"},
        "shared_pads": {"gnd": ["4"]},
    }
    with pytest.raises(ValueError, match="missing exposed ground pad"):
        models.resolve(part, binding)

    # -16-1EP_3x3mm requires pad 17 specifically even when a higher pad number exists.
    vqfn = {
        "mpn": "GENERIC-16",
        "footprint": "Package_DFN_QFN:VQFN-16-1EP_3x3mm_P0.5mm",
        "pins": {**part["pins"], "17": "", "20": "GND"},
    }
    vqfn_binding = {**binding, "shared_pads": {"gnd": ["4", "20"]}}
    with pytest.raises(ValueError, match="missing exposed ground pad"):
        models.resolve(vqfn, vqfn_binding)


@pytest.mark.parametrize(("change", "message"), [
    ("different_net", "shared terminal pads must connect to the same net"),
    ("duplicate", "pin mapping must cover connected pads exactly"),
    ("missing", "pin mapping must cover connected pads exactly"),
    ("unknown_terminal", "shared pad terminal is not in pin mapping"),
    ("missing_ground", "missing exposed ground pad"),
    ("flt_out", "flt terminal cannot connect to in or out net; QOD is not FLT"),
    ("qod_mpn", "QOD device variant cannot bind flt terminal; use efuse_qod"),
])
def test_shared_protected_path_rejects_unsafe_bindings(change, message):
    part, binding = _shared_protected_path()
    if change == "different_net":
        part["pins"]["4"] = "OTHER"
    elif change == "duplicate":
        binding["shared_pads"]["in"].append("3")
    elif change == "missing":
        binding["shared_pads"].pop("in")
    elif change == "unknown_terminal":
        binding["shared_pads"]["other"] = ["4"]
    elif change == "missing_ground":
        binding["shared_pads"].pop("gnd")
    elif change == "flt_out":
        part["pins"]["5"] = "OUT"
    elif change == "qod_mpn":
        part["mpn"] = "TPS259535DSGR"
    with pytest.raises(ValueError, match=message):
        models.resolve(part, binding)


@pytest.mark.parametrize(("mpn", "footprint"), [
    ("GENERIC", "VSON-1EP"), ("GENERIC-DSG", "VSON"),
])
def test_exposed_ground_pad_required_for_either_package_marker(mpn, footprint):
    part, binding = _shared_protected_path()
    part.update(mpn=mpn, footprint=footprint)
    binding["shared_pads"].pop("gnd")
    with pytest.raises(ValueError, match="missing exposed ground pad"):
        models.resolve(part, binding)


@pytest.mark.parametrize("shared", [{}, {"p": []}, {"p": "3"}, {"p": [3]}, {3: ["3"]}])
def test_invalid_shared_pads(shared):
    with pytest.raises(ValueError, match="invalid shared pads"):
        models.resolve(component(), {"model": "resistor", "pin_map": {"p": "1", "n": "2"},
                                     "shared_pads": shared})


@pytest.mark.parametrize("name", ["digital", "lmr36510a"])
def test_shared_pads_unsupported_on_digital_and_packaged_models(name):
    manifest = models.inspect(name)
    mapping = manifest.get("pin_map") or {"a": "1"}
    part = {"mpn": manifest.get("mpn"), "footprint": manifest.get("footprint"),
            "pins": {pad: "NET" for pad in mapping.values()}}
    with pytest.raises(ValueError, match="shared pads are unsupported on this model"):
        models.resolve(part, {"model": name, "pin_map": mapping,
                              "shared_pads": {next(iter(mapping)): ["extra"]}})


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
    assert manifest["parameters"]["value"] == pytest.approx(expected, rel=1e-6, abs=0)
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
    assert manifest["parameters"]["value"] == pytest.approx(expected, rel=1e-6, abs=0)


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
