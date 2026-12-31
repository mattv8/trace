import shutil

import pytest
from power_transients_reference import circuit, part, run

from tracecad.sim import models, service

REQUIRES_NGSPICE = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")


def charging_board(mode, load, switch_ilim_ohm=19200):
    components, bindings = [], {}

    def part(ref, model, nets, **parameters):
        data = models.inspect(model)
        pins = {str(index): net for index, net in enumerate(nets.split(), 1)}
        components.append({"ref": ref, "value": model, "pins": pins, "mpn": data.get("mpn", ""),
                           "footprint": data.get("footprint", "")})
        bindings[ref] = {"model": model, "pin_map": data.get("pin_map") or {"p": "1", "n": "2"},
                         "parameters": parameters}

    part("U1", "tps22950", "USB USB GND SET IN FLT", current_scale=0.68)
    part("U2", "bq24074", "TS BAT BAT GND MODE GND PG GND CHG SYS SYS LIM IN TMR TERM ISET GND")
    resistors = [("SET GND", switch_ilim_ohm), ("LIM GND", 3000), ("ISET GND", 1000),
                 ("USB PG", 100000), ("USB CHG", 100000), ("USB FLT", 100000),
                 ("SYS GND", load), ("TS GND", 10000), ("BAT CELL", 0.1)]
    for index, (nets, value) in enumerate(resistors, 1):
        part(f"R{index}", "resistor", nets, value=value)
    for net, capacitance in [("IN", 1e-6), ("SYS", 4.7e-6), ("BAT", 4.7e-6)]:
        part(f"C_{net}", "capacitor", f"{net} GND", value=capacitance)
    # Plug in with the cell already connected: IN is empty and the cell has prebiased SYS.
    bench = {"id": "recover", "analysis": "tran", "duration_s": 0.012, "step_s": 2e-6,
             "initial_v": {"IN": 0, "SYS": 2.66, "BAT": 2.7},
             "sources": [{"kind": "dc", "net": net, "value": value, "id": net.lower()}
                         for net, value in [("USB", 5), ("MODE", mode), ("CELL", 2.7)]],
             "probes": [{"id": "switch_input", "kind": "device_current", "ref": "U1", "observable": "input"},
                        {"id": "charger_input", "kind": "device_current", "ref": "U2", "observable": "input"},
                        {"id": "charge", "kind": "device_current", "ref": "U2", "observable": "battery"},
                        {"id": "vin", "kind": "voltage", "net": "IN"},
                        {"id": "system", "kind": "voltage", "net": "SYS"},
                        {"id": "bat", "kind": "voltage", "net": "BAT"},
                        {"id": "pgood", "kind": "voltage", "net": "PG"}]}
    return {"components": components, "simulation_spec": {"version": 1, "ground": "GND",
            "bindings": bindings, "testbenches": [bench]}}


def recover(board):
    wave = service.solve(board, {"bench": "recover"}).wave
    assert wave["x"][-1] >= 0.01199
    start = next(index for index, time in enumerate(wave["x"]) if time >= 0.010)
    traces = {trace["name"]: trace["values"] for trace in wave["traces"]}
    return traces, {name: values[start:] for name, values in traces.items()}


def assert_band(samples, low, high):
    assert low <= min(samples) <= max(samples) <= high


def test_charger_maps_multi_digit_pads():
    charger = models.inspect("bq24074")
    assert charger["pin_map"]["in"] == "13"
    assert charger["pin_map"]["iset"] == "16"
    assert not charger["qualification_eligible"]


@REQUIRES_NGSPICE
@pytest.mark.parametrize("usb_v,expected", [(0, (0, 0)), (5, (0.192, 0.3))])
def test_current_limit_pins_only_source_sense_current_with_input_power(usb_v, expected):
    board = charging_board(0, 1000)
    bench = board["simulation_spec"]["testbenches"][0]
    next(source for source in bench["sources"] if source["id"] == "usb")["value"] = usb_v
    bench["probes"] = [{"id": name, "kind": "voltage", "net": name} for name in ("SET", "LIM")]
    _, tail = recover(board)
    for name, volts in zip(("SET", "LIM"), expected, strict=True):
        assert_band(tail[name], volts - 1e-4, volts + 1e-4)


@REQUIRES_NGSPICE
@pytest.mark.parametrize("vin,expected_ma", [(1.726, 2.46), (1.8, 25)])
def test_switch_lockout_reduces_the_programmed_50_ma_limit(vin, expected_ma):
    parts = {
        "U1": part("tps22950", on="USB", vin="USB", gnd="GND", ilim="SET", vout="OUT", flt="FLT"),
        "R1": part("resistor", "19200", p="SET", n="GND"),
        "R2": part("resistor", "10", p="OUT", n="GND"),
    }
    bench = {"duration_s": 1e-6, "step_s": 1e-8,
             "sources": [{"id": "usb", "net": "USB", "kind": "dc", "value": vin}],
             "probes": [{"id": "i", "kind": "device_current", "ref": "U1", "observable": "input"}]}
    current = run(circuit(parts, bench)).traces["i"]
    assert_band(current, (expected_ma - 0.05) / 1000, (expected_ma + 0.05) / 1000)


@REQUIRES_NGSPICE
def test_charger_half_on_at_lockout_supplies_half_the_external_current_limit():
    pins = dict.fromkeys(models.inspect("bq24074")["terminals"], "GND")
    pins.update({"in": "USB", "out": "SYS", "out2": "SYS", "bat": "BAT", "bat2": "BAT", "en2": "USB", "ilim": "LIM"})
    parts = {"U1": part("bq24074", **pins), "R1": part("resistor", "3k", p="LIM", n="GND"),
             "R2": part("resistor", "4", p="SYS", n="GND")}
    bench = {"duration_s": 1e-6, "step_s": 1e-8,
             "sources": [{"id": "usb", "net": "USB", "kind": "dc", "value": 3.3},
                         {"id": "cell", "net": "BAT", "kind": "dc", "value": 2.7}],
             "probes": [{"id": "i", "kind": "device_current", "ref": "U1", "observable": "input"}]}
    current = run(circuit(parts, bench)).traces["i"]
    assert_band(current, 0.257, 0.259)


@REQUIRES_NGSPICE
@pytest.mark.parametrize("load,cell_current", [(1000, 0.0298), (40, -0.0323)])
def test_usb100_regulates_weak_input_while_cell_current_changes_sign(load, cell_current):
    traces, tail = recover(charging_board(0, load))
    assert max(traces["switch_input"]) <= 0.035
    assert_band(tail["switch_input"], 0.033, 0.035)
    assert_band(tail["charger_input"], 0.033, 0.035)
    assert_band(tail["vin"], 4.46, 4.52)
    assert_band(tail["pgood"], 0, 0.4)
    assert_band(tail["charge"], cell_current - 0.002, cell_current + 0.002)
    for input_current, battery_current, system_v in zip(tail["charger_input"], tail["charge"], tail["system"], strict=True):
        assert input_current - battery_current == pytest.approx(system_v / load, rel=0.005, abs=0)
    if cell_current < 0:
        for bat_v, system_v in zip(tail["bat"], tail["system"], strict=True):
            assert 0.04 < bat_v - system_v < 0.05


@REQUIRES_NGSPICE
@pytest.mark.parametrize("load", [1000, 4])
@pytest.mark.parametrize("usb_v", [None, 2.9], ids=["disconnected", "below-uvlo"])
def test_unavailable_input_leaves_resistive_battery_path(load, usb_v):
    board = charging_board(0, load)
    bench = board["simulation_spec"]["testbenches"][0]
    if usb_v is None:
        bench["sources"] = [source for source in bench["sources"] if source["id"] != "usb"]
        next(source for source in bench["sources"] if source["id"] == "cell")["value"] = 3.6
        bench["initial_v"].update(SYS=3.6, BAT=3.6)
    else:
        next(source for source in bench["sources"] if source["id"] == "usb")["value"] = usb_v
    _, tail = recover(board)
    vin_bounds = (0, 0.001) if usb_v is None else (2.8, 2.91)
    assert_band(tail["vin"], *vin_bounds)
    assert_band(tail["charger_input"], 0, 1e-6)
    for bat_v, system_v, battery_current in zip(tail["bat"], tail["system"], tail["charge"], strict=True):
        assert system_v > 2.5
        assert battery_current == pytest.approx(-system_v / load, abs=1e-5)
        assert bat_v - system_v == pytest.approx(-0.05 * battery_current, abs=1e-3)


@REQUIRES_NGSPICE
@pytest.mark.parametrize("load,vin_floor", [(1000, 4.15), (40, 3.15)])
def test_weak_external_ilim_does_not_hold_usb_voltage(load, vin_floor):
    traces, tail = recover(charging_board(3.3, load))
    # External ILIM can pull VIN toward lockout and real hardware may cycle. This smoothed
    # model settles instead; do not treat the settled voltage as proof against cycling.
    assert max(traces["switch_input"]) <= 0.035
    assert max(traces["charger_input"]) <= 0.518
    assert_band(tail["vin"], vin_floor, vin_floor + 0.2)
    assert max(tail["vin"]) - min(tail["vin"]) < 0.02


@REQUIRES_NGSPICE
@pytest.mark.parametrize("mode,limit", [(0, 0.095), (3.3, 0.517)])
def test_charger_enforces_selected_input_current_limit(mode, limit):
    # A lower switch-set resistor makes the upstream ceiling higher than either charger ceiling.
    traces, tail = recover(charging_board(mode, 4, switch_ilim_ohm=1200))
    assert max(traces["charger_input"]) <= limit + 0.001
    assert_band(tail["charger_input"], limit - 0.001, limit + 0.001)
