from tracecad.cli import example
from tracecad.firmware.human_io import parts
from tracecad.firmware.inventory import inventory


def test_garage_parts():
    design = example("garage-controller")
    rows = {row["ref"]: row for row in parts(design, inventory(design))}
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
