"""Conservative tracing of visible and touchable parts to MCU pins."""

import re

from tracecad.firmware.inventory import SUPPORTED_TARGETS
from tracecad.sim import models

_NO_PIN = "Its pin is not connected to a microcontroller pin."
_DRIVEN = "It is driven through another part, so its state is not known."
_NO_RAIL = "Its other side is not on ground or a supply."
_NO_MODEL = "This relay has no model with a known pinout."


def _rail(net):
    """Recognize common rail names only; unknown names are not assumed to be rails."""
    net = net.upper()
    if net in {"GND", "AGND", "DGND", "VSS"}:
        return 0
    if net in {"3V3", "+3V3", "5V", "+5V", "VCC", "VDD", "VBUS", "VIN"} or net.endswith(
        ("_3V3", "_5V")
    ):
        return 1
    return None


def _relay_model(component):
    mpn = component.get("mpn") or ""
    if not mpn:
        return None
    return next((model for model in models.search(mpn)
                 if model.get("mpn", "").upper() == mpn.upper() and not model.get("private")
                 and {"anode", "cathode"} <= set(model.get("pin_map", {}))), None)


def _resistors(components):
    return [part for part in components
            if part.get("footprint", "").split(":")[0].startswith("Resistor_")
            and len(part.get("pins", {})) == 2 and all(part["pins"].values())]


def _candidates(net, mcus, resistors):
    paths = [(net, None)]
    for resistor in resistors:
        a, b = resistor["pins"].values()
        if net == a:
            paths.append((b, resistor["ref"]))
        elif net == b:
            paths.append((a, resistor["ref"]))
    return [(mcu, int(gpio), pin_net, via) for pin_net, via in paths for mcu in mcus
            for gpio, connected in mcu["pins"].items() if pin_net and connected == pin_net]


def _natural(ref):
    return [int(piece) if piece.isdigit() else piece.lower() for piece in re.split(r"(\d+)", ref)]


def parts(design: dict, mcus: list[dict]) -> list[dict]:
    components = design.get("components", [])
    valid = [mcu for mcu in mcus if not mcu.get("issues")]
    resistors = _resistors(components)
    mcu_refs = {mcu["ref"] for mcu in valid}
    reset_nets = {}
    for part in components:
        if part.get("ref") in mcu_refs:
            for net in set(part.get("pins", {}).values()):
                if net.upper() in {"EN", "RESET", "RST", "NRST", "CHIP_EN"}:
                    reset_nets.setdefault(net, set()).add(part["ref"])
    rows = []
    for component in components:
        library = component.get("footprint", "").split(":")[0]
        model = _relay_model(component)
        kind = ("led" if library.startswith("LED_") else
                "button" if library.startswith("Button_Switch_") else
                "relay" if library.startswith("Relay_") or model else None)
        if not kind:
            continue
        row = {"ref": component["ref"], "kind": kind, "label": component.get("value", ""),
               "mcu": None, "gpio": None, "net": None, "active": None, "released": None,
               "pull": None, "via": None, "strap": False, "traced": False, "reason": _NO_PIN}
        pins = component.get("pins", {})
        if kind == "relay" and not model:
            row["reason"] = _NO_MODEL
            rows.append(row)
            continue
        if kind == "relay":
            anode = pins.get(model["pin_map"]["anode"], "")
            cathode = pins.get(model["pin_map"]["cathode"], "")
            sides = [(anode, cathode, 1), (cathode, anode, 0)]
        elif kind == "led":
            sides = [(pins.get("2", ""), pins.get("1", ""), 1),
                     (pins.get("1", ""), pins.get("2", ""), 0)]
        else:
            nets = list(dict.fromkeys(net for net in pins.values() if net))
            if len(nets) != 2:
                rows.append(row)
                continue
            if any(net in reset_nets for net in nets) and any(_rail(net) == 0 for net in nets):
                net = next(net for net in nets if net in reset_nets)
                refs = reset_nets[net]
                if len(refs) == 1:
                    row.update(kind="reset", mcu=next(iter(refs)), net=net, traced=True, reason=None)
                else:
                    row.update(kind="reset", reason="Its reset net belongs to more than one microcontroller.")
                rows.append(row)
                continue
            sides = [(nets[0], nets[1], None), (nets[1], nets[0], None)]
        candidates = [(candidate, other, active) for net, other, active in sides if _rail(net) is None
                      for candidate in _candidates(net, valid, resistors)]
        if len(candidates) == 1:
            (mcu, gpio, pin_net, via), other, active = candidates[0]
            rail = _rail(other)
            if rail is None or (kind != "button" and rail != 1 - active):
                row["reason"] = _NO_RAIL
            else:
                active = rail if kind == "button" else active
                released = 1 - active if kind == "button" else None
                pull = (any(pin_net in r["pins"].values()
                            and any(_rail(n) == released for n in r["pins"].values())
                            for r in resistors) if kind == "button" else None)
                row.update(mcu=mcu["ref"], gpio=gpio, net=pin_net, active=active, released=released,
                           pull=pull, via=via, strap=gpio == 0 and mcu["target"] in SUPPORTED_TARGETS,
                           traced=True, reason=None)
        elif not candidates:
            row["reason"] = _DRIVEN if any(
                net and any(net in p.get("pins", {}).values() and p.get("ref", "").startswith("Q")
                            for p in components) for net, _, _ in sides) else _NO_PIN
        rows.append(row)
    return sorted(rows, key=lambda row: _natural(row["ref"]))
