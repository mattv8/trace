from tracecad.cli import example
from tracecad.firmware.human_io import _rail, parts
from tracecad.firmware.inventory import SUPPORTED_TARGETS, inventory


def test_garage_parts():
    design = example("garage-controller")
    rows = {row["ref"]: row for row in parts(design, inventory(design))}
    assert set(rows) == {"K1", "K2", "K3", "SW1", "SW2"}
    for ref, gpio, resistor in (("K1", 25, "R1"), ("K2", 27, "R2"), ("K3", 32, "R3")):
        assert (rows[ref]["kind"], rows[ref]["gpio"], rows[ref]["active"], rows[ref]["via"]) == (
            "relay", gpio, 1, resistor
        )
    assert (rows["SW2"]["gpio"], rows["SW2"]["active"], rows["SW2"]["released"],
            rows["SW2"]["pull"], rows["SW2"]["strap"]) == (0, 0, 1, True, True)
    assert rows["SW1"] == {"ref": "SW1", "kind": "reset", "label": "RESET", "mcu": "U1", "gpio": None,
                           "net": "EN", "active": None, "released": None, "pull": None, "via": None,
                           "strap": False, "traced": True, "reason": None}


def test_reset_with_two_mcus_is_not_traced():
    design = example("garage-controller")
    original = next(part for part in design["components"] if part["ref"] == "U1")
    design["components"].append({**original, "ref": "U2"})
    row = next(row for row in parts(design, inventory(design)) if row["ref"] == "SW1")
    assert row == {"ref": "SW1", "kind": "reset", "label": "RESET", "mcu": None, "gpio": None,
                   "net": None, "active": None, "released": None, "pull": None, "via": None,
                   "strap": False, "traced": False,
                   "reason": "Its reset net belongs to more than one microcontroller."}


def test_led_without_mcu_is_not_traced():
    design = example("led-circuit")
    assert parts(design, inventory(design))[0]["traced"] is False


def test_button_pulls_led_polarity_and_natural_order():
    mcu = {"ref": "U1", "target": "unsupported", "issues": [], "pins": {"4": "GPIO"}}
    led = {"ref": "D1", "value": "LED", "footprint": "LED_SMD:X", "pins": {"1": "GPIO", "2": "3V3"}}
    button = {"ref": "SW1", "value": "Button", "footprint": "Button_Switch_SMD:X",
              "pins": {"1": "GPIO", "2": "3V3"}}
    resistor = {"ref": "R1", "footprint": "Resistor_SMD:X", "pins": {"1": "GPIO", "2": "GND"}}
    relay = {"ref": "K10", "value": "relay", "footprint": "Relay_SMD:X", "pins": {}}
    relay2 = {**relay, "ref": "K2"}
    rows = {row["ref"]: row for row in parts({"components": [relay, led, button, resistor, relay2]}, [mcu])}
    assert list(rows)[1:3] == ["K2", "K10"]
    assert rows["D1"]["active"] == 0
    assert (rows["SW1"]["active"], rows["SW1"]["released"], rows["SW1"]["pull"]) == (1, 0, True)
    assert parts({"components": [button]}, [mcu])[0]["pull"] is False


def test_ambiguous_pin_and_transistor_are_not_traced():
    led = {"ref": "D1", "value": "LED", "footprint": "LED_SMD:X",
           "pins": {"1": "GND", "2": "DRIVE"}}
    mcu = {"ref": "U1", "target": "unsupported", "issues": [], "pins": {"4": "DRIVE", "5": "DRIVE"}}
    assert not parts({"components": [led]}, [mcu])[0]["traced"]
    transistor = {"ref": "Q1", "footprint": "Package_TO_SOT_SMD:X",
                  "pins": {"1": "DRIVE", "2": "GPIO"}}
    mcu["pins"] = {"4": "GPIO"}
    row = parts({"components": [led, transistor]}, [mcu])[0]
    assert not row["traced"]
    assert row["reason"] == "It is driven through another part, so its state is not known."


def test_rail_resistor_color_and_diode_button():
    mcu = {"ref": "U1", "target": "unsupported", "issues": [], "pins": {"4": "OUT", "5": "IN"}}
    led = {"ref": "D1", "value": "SURCK", "footprint": "LED_SMD:X",
           "pins": {"1": "OUT", "2": "LED_SUPPLY"}}
    resistor = {"ref": "R1", "footprint": "Resistor_SMD:X", "pins": {"1": "LED_SUPPLY", "2": "+3.3V"}}
    button = {"ref": "SW1", "footprint": "Button_Switch_SMD:X", "pins": {"1": "BTN", "2": "PGND"}}
    diode = {"ref": "D2", "footprint": "Diode_SMD:X", "pins": {"1": "BTN", "2": "IN"}}
    addressable = {"ref": "D3", "value": "WS2812", "footprint": "LED_SMD:X", "pins": {}}
    rows = {r["ref"]: r for r in parts({"components": [led, resistor, button, diode, addressable]}, [mcu])}
    assert (rows["D1"]["via"], rows["D1"]["active"], rows["D1"]["color"]) == ("R1", 0, "red")
    assert (rows["SW1"]["via"], rows["SW1"]["active"], rows["SW1"]["released"]) == ("D2", 0, 1)
    assert "D3" not in rows


def test_analog_divider_pot_and_shared_sensor_refs():
    mcu = {"ref": "U1", "target": SUPPORTED_TARGETS[0], "issues": [],
           "pins": {"32": "POT", "33": "BAT_ADC", "34": "CC1_SNS", "35": "CC2_SNS"}}
    pot = {"ref": "RV1", "value": "10k", "footprint": "Potentiometer_SMD:X",
           "pins": {"1": "3V3", "2": "POT", "3": "GND"}}
    top = {"ref": "R1", "value": "470k", "footprint": "Resistor_SMD:X",
           "pins": {"1": "VBAT", "2": "BAT_ADC"}}
    bottom = {"ref": "R2", "value": "100k", "footprint": "Resistor_SMD:X",
              "pins": {"1": "BAT_ADC", "2": "GND"}}
    chip = {"ref": "U2", "pins": {"1": "CC1_SNS", "2": "CC2_SNS"}}
    rows = parts({"components": [pot, top, bottom, chip]}, [mcu])
    by_gpio = {row["gpio"]: row for row in rows}
    assert by_gpio[32]["analog_kind"] == "pot"
    assert by_gpio[33]["scale"] == {"unit": "V", "factor": 0.0057, "source_net": "VBAT"}
    assert by_gpio[33]["default_mv"] == 684
    assert by_gpio[34]["analog_kind"] == by_gpio[35]["analog_kind"] == "cc"
    assert len({row["ref"] for row in rows}) == len(rows)


def test_filtered_thermistor_and_input_only_gate_exclusion():
    mcu = {"ref": "U1", "target": SUPPORTED_TARGETS[0], "issues": [],
           "pins": {"36": "THERM_ADC", "37": "GATE"}}
    sensor = {"ref": "TH1", "value": "NTC", "footprint": "Thermistor_SMD:X",
              "pins": {"1": "3V3", "2": "SENSE"}}
    bias = {"ref": "R1", "value": "10k", "footprint": "Resistor_SMD:X",
            "pins": {"1": "SENSE", "2": "GND"}}
    filter_resistor = {"ref": "R2", "value": "1k", "footprint": "Resistor_SMD:X",
                       "pins": {"1": "THERM_ADC", "2": "SENSE"}}
    transistor = {"ref": "Q1", "pins": {"1": "GATE", "2": "GND", "3": "LOAD"}}
    rows = parts({"components": [sensor, bias, filter_resistor, transistor]}, [mcu])
    assert len(rows) == 1
    assert (rows[0]["analog_kind"], rows[0]["ref"], rows[0]["via"]) == ("thermistor", "TH1", "R2")


def test_digital_names_and_series_transistor_gate_are_not_analog():
    mcu = {"ref": "U1", "target": SUPPORTED_TARGETS[0], "issues": [],
           "pins": {"32": "RELAY_ADC", "34": "IRQ_N", "35": "POWER_PG", "36": "SIGNAL_OUT",
                    "37": "ADC_IRQ", "38": "CC1_INT", "39": "SNS_FLT"}}
    resistor = {"ref": "R1", "value": "1k", "footprint": "Resistor_SMD:X",
                "pins": {"1": "RELAY_ADC", "2": "RELAY_OUT"}}
    transistor = {"ref": "Q1", "pins": {"1": "RELAY_OUT", "2": "GND", "3": "LOAD"}}
    assert parts({"components": [resistor, transistor]}, [mcu]) == []


def test_supply_names_are_anchored():
    assert all(_rail(net) is None for net in ("-5V", "+15V", "SENSE_25V"))
    assert all(_rail(net) == 1 for net in ("3V3", "+5V", "USB_3V3"))


def test_divider_resistance_values_with_tolerances():
    mcu = {"ref": "U1", "target": SUPPORTED_TARGETS[0], "issues": [], "pins": {"32": "SENSE_ADC"}}
    top = {"ref": "R1", "value": "10k 1%", "footprint": "Resistor_SMD:X",
           "pins": {"1": "3V3", "2": "SENSE_ADC"}}
    bottom = {"ref": "R2", "value": "47kΩ ±1%", "footprint": "Resistor_SMD:X",
              "pins": {"1": "SENSE_ADC", "2": "GND"}}
    row = parts({"components": [top, bottom]}, [mcu])[0]
    assert row["analog_kind"] == "divider"
    assert row["default_mv"] == round(3300 / (57 / 47))
    assert row["scale"]["factor"] == round((57 / 47) / 1000, 9)


def test_shared_ic_refs_follow_gpio_order():
    mcu = {"ref": "U1", "target": SUPPORTED_TARGETS[0], "issues": [],
           "pins": {"35": "CC2_SNS", "34": "CC1_SNS"}}
    chip = {"ref": "U2", "pins": {"1": "CC1_SNS", "2": "CC2_SNS"}}
    rows = {row["gpio"]: row for row in parts({"components": [chip]}, [mcu])}
    assert rows[34]["ref"] == "U2"
    assert rows[35]["ref"] == "U1:GPIO35"


def test_divider_ignores_unrelated_grounded_gate_and_uses_five_volt_supply():
    mcu = {"ref": "U1", "target": SUPPORTED_TARGETS[0], "issues": [], "pins": {"32": "SENSE_ADC"}}
    top = {"ref": "R1", "value": "10k", "footprint": "Resistor_SMD:X",
           "pins": {"1": "5V", "2": "SENSE_ADC"}}
    bottom = {"ref": "R2", "value": "10k", "footprint": "Resistor_SMD:X",
              "pins": {"1": "SENSE_ADC", "2": "GND"}}
    transistor = {"ref": "Q1", "pins": {"1": "GND", "2": "OTHER", "3": "LOAD"}}
    for source, expected in (("5V", 2500), ("SUPPLY_5V", 2500), ("USB_5V", 0), ("3V3", 1650)):
        top["pins"]["1"] = source
        rows = parts({"components": [top, bottom, transistor]}, [mcu])
        assert len(rows) == 1
        assert rows[0]["analog_kind"] == "divider"
        assert rows[0]["default_mv"] == expected


def test_direct_gate_on_rail_is_excluded():
    mcu = {"ref": "U1", "target": SUPPORTED_TARGETS[0], "issues": [], "pins": {"32": "GND"}}
    transistor = {"ref": "Q1", "pins": {"1": "GND", "2": "OTHER", "3": "LOAD"}}
    assert parts({"components": [transistor]}, [mcu]) == []
