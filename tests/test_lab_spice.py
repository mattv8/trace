import pytest

from tracecad.lab_spice import run_passive, validate_network


def component(ref, value, first, second):
    return {"ref": ref, "value": value, "pins": {"1": first, "2": second}}


def settings(mode="op", output="OUT"):
    return {"mode": mode, "supply": "IN", "output": output, "voltage": 10, "duration_s": 0.01}


@pytest.fixture(autouse=True)
def no_ngspice(monkeypatch):
    monkeypatch.setattr("tracecad.simulation.shutil.which", lambda _: None)


def test_divider_op_and_sweep():
    design = {"components": [component("R1", "1k", "IN", "OUT"), component("R2", "1k", "OUT", "GND")]}
    result = run_passive(design, settings())
    assert result["traces"][0]["values"] == pytest.approx([5])
    assert result["x"] == [10]
    result = run_passive(design, settings("dc"))
    assert result["axis"] == "V"
    assert result["x"][-1] == pytest.approx(10)
    assert result["traces"][0]["values"][-1] == pytest.approx(5)


def test_rc_transient():
    design = {"components": [component("R1", "1k", "IN", "OUT"), component("C1", "1uF", "OUT", "GND")]}
    result = run_passive(design, settings("tran"))
    assert result["axis"] == "s"
    assert result["traces"][0]["values"][0] == 0
    assert result["traces"][0]["values"][20] == pytest.approx(6.32, abs=0.15)
    assert result["traces"][0]["values"][-1] == pytest.approx(9.99, abs=0.02)


def test_spice_backend_receives_normalized_values(monkeypatch):
    def analyze(design, settings):
        assert design["components"][0]["value"] == 1000
        assert design["components"][1]["value"] == pytest.approx(10e-9, rel=1e-6, abs=0)
        return {"status": "simulated", "points": [{"x": 0, "voltage_v": 2}]}

    monkeypatch.setattr("tracecad.simulation.analyze", analyze)
    design = {"components": [component("R1", "1k", "IN", "OUT"), component("C1", "10nF", "OUT", "GND")]}
    result = run_passive(design, settings())
    assert result["engine"] == "ngspice"
    assert result["traces"][0]["values"] == [2]


@pytest.mark.parametrize("components", [
    [component("R1", "10M", "IN", "OUT")],
    [component("L1", "1", "IN", "OUT")],
    [component("R1", "1k", "IN", "GND"), component("C1", "10nF", "OUT", "GND")],
    [component("R1", "1k", "IN", "GND"), component("R2", "1k", "X", "OUT")],
])
def test_reject_unsupported_or_floating(components):
    with pytest.raises(ValueError):
        run_passive({"components": components}, settings())


@pytest.mark.parametrize("mode", ["op", "dc", "tran"])
def test_ill_conditioned_divider_is_unavailable(mode):
    design = {"components": [
        component("R1", 1e12, "IN", "A"),
        component("R2", 1e-3, "A", "OUT"),
        component("R3", 1e12, "OUT", "GND"),
    ]}
    validate_network(design, settings(mode))
    result = run_passive(design, settings(mode))
    assert result["status"] == "unavailable"
    assert "numerical" in result["limitations"][0].lower()
    assert result["traces"] == []


@pytest.mark.parametrize(("part", "reason"), [
    ({"ref": "R4", "value": "1k", "pins": {"1": "IN"}}, "R4.*pins"),
    (component("R4", "bad", "IN", "OUT"), "R4.*value"),
    (component("R4", "1k", "", "OUT"), "R4.*net"),
])
def test_validation_identifies_part(part, reason):
    with pytest.raises(ValueError, match=reason):
        validate_network({"components": [part]}, settings())


def test_validation_names_floating_nets():
    design = {"components": [
        component("R1", "1k", "IN", "GND"),
        component("R2", "1k", "X", "OUT"),
    ]}
    with pytest.raises(ValueError, match=r"floating.*OUT.*X"):
        validate_network(design, settings())


def test_large_conductance_range_without_cancellation():
    design = {"components": [
        component("R1", 1e12, "IN", "OUT"),
        component("R2", 1e12, "OUT", "GND"),
        component("R3", 1e-3, "IN", "GND"),
    ]}
    result = run_passive(design, settings())
    assert result["status"] == "simulated"
    assert result["traces"][0]["values"] == pytest.approx([5])


def test_singular_solve_is_numerical_failure():
    from tracecad.lab_spice import _NumericalError, _solve

    with pytest.raises(_NumericalError, match="numerically singular"):
        _solve([[1.0, 1.0], [1.0, 1.0]], [1.0, 1.0])
